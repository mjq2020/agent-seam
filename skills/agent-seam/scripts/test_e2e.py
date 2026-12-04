#!/usr/bin/env python3
"""Self-contained End-to-End verification for Agent Seam server, CLI, hooks, and guardrails."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
SERVER_DIR = SKILL_ROOT / "resources" / "server"
CLI_PATH = SKILL_ROOT / "scripts" / "seam_cli.py"
CHECK_PATH = SKILL_ROOT / "scripts" / "check_boundary.py"

sys.path.insert(0, str(SERVER_DIR))
import app as sync_server  # noqa: E402


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_cmd(cmd: list[str], cwd: Path, env: dict[str, str], stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        input=stdin_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=15,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="agent-seam-e2e-") as td:
        tmp = Path(td)
        db_path = str(tmp / "test.db")
        port = free_port()
        token = "seam_test_token_1234567890"
        project = "demo-big-proj"

        # Start server in background thread
        sync_server.BOOTSTRAP_PROJECT = project
        sync_server.BOOTSTRAP_TOKEN = token
        sync_server.init_db(db_path)
        sync_server.AgentSeamHandler.db_path = db_path
        httpd = ThreadingHTTPServer(("127.0.0.1", port), sync_server.AgentSeamHandler)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{port}"

        try:
            # 1. Health + Dashboard
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"{base_url}/health", timeout=3) as r:
                assert json.loads(r.read())["ok"] is True
            with opener.open(f"{base_url}/", timeout=3) as r:
                html = r.read().decode("utf-8")
                assert "Agent Seam Dashboard" in html
            print("[PASS] 1. Server health & dashboard")

            # 2. Setup a mock git monorepo with distributed .seam-module.json
            repo = tmp / "repo"
            repo.mkdir()
            env = dict(os.environ)
            env["HOME"] = str(tmp / "home")
            Path(env["HOME"]).mkdir()

            run_cmd(["git", "init", "-b", "main"], repo, env)
            run_cmd(["git", "config", "user.name", "tester"], repo, env)
            run_cmd(["git", "config", "user.email", "tester@example.com"], repo, env)

            (repo / ".agents").mkdir()
            (repo / ".agents" / "modules.json").write_text(
                json.dumps(
                    {
                        "project": project,
                        "server_url": base_url,
                        "default_target_branch": "main",
                        "adapt_budget": {"max_files": 2, "max_lines": 20},
                        "session_start_max_lines": 10,
                        "module_roots": ["services"],
                        "ignore_paths": [".agents/**", ".githooks/**"],
                        "modules": {},
                    }
                ),
                encoding="utf-8",
            )
            # Create order & billing modules
            (repo / "services" / "order" / "api").mkdir(parents=True)
            (repo / "services" / "order" / "internal").mkdir(parents=True)
            (repo / "services" / "order" / ".seam-module.json").write_text(
                json.dumps({"name": "order", "exports": ["api/**"], "depends_on": []}),
                encoding="utf-8",
            )
            (repo / "services" / "order" / "api" / "create.py").write_text("amount = 1.0\n", encoding="utf-8")
            (repo / "services" / "order" / "internal" / "helper.py").write_text("x = 1\n", encoding="utf-8")

            (repo / "services" / "billing" / "clients").mkdir(parents=True)
            (repo / "services" / "billing" / "api").mkdir(parents=True)
            (repo / "services" / "billing" / ".seam-module.json").write_text(
                json.dumps({"name": "billing", "exports": ["api/**"], "depends_on": ["order"]}),
                encoding="utf-8",
            )
            (repo / "services" / "billing" / "clients" / "order_client.py").write_text("def call(): pass\n", encoding="utf-8")
            (repo / "services" / "billing" / "api" / "bill.py").write_text("def bill(): pass\n", encoding="utf-8")

            run_cmd(["git", "add", "."], repo, env)
            run_cmd(["git", "commit", "-m", "initial"], repo, env)

            # 3. Init + ping + module sync
            r = run_cmd(
                [sys.executable, str(CLI_PATH), "init", "--token", token, "--author", "alice", "--module", "billing", "--non-interactive"],
                repo,
                env,
            )
            assert r.returncode == 0, r.stderr + r.stdout
            r = run_cmd([sys.executable, str(CLI_PATH), "module", "sync"], repo, env)
            assert r.returncode == 0 and "order" in r.stdout and "billing" in r.stdout, r.stdout + r.stderr
            print("[PASS] 2. Init, ping & distributed module topology sync")

            # 4. Internal-only edit -> Stop hook returns {} (0 overhead)
            (repo / "services" / "order" / "internal" / "helper.py").write_text("x = 2\n", encoding="utf-8")
            r = run_cmd(
                [sys.executable, str(CHECK_PATH), "--mode", "agy-stop"],
                repo,
                env,
                stdin_text=json.dumps({"terminationReason": "NO_TOOL_CALL", "continuationActive": False}),
            )
            assert r.returncode == 0 and json.loads(r.stdout) == {}, r.stdout
            print("[PASS] 3. Internal-only edit produces 0-overhead Stop hook")

            # 5. Export edit -> Stop hook triggers continue; continuationActive=True stops looping
            (repo / "services" / "order" / "api" / "create.py").write_text("amount_cents = 100\n", encoding="utf-8")
            r = run_cmd(
                [sys.executable, str(CHECK_PATH), "--mode", "agy-stop"],
                repo,
                env,
                stdin_text=json.dumps({"terminationReason": "NO_TOOL_CALL", "continuationActive": False}),
            )
            out = json.loads(r.stdout)
            assert out.get("decision") == "continue" and "order" in out.get("reason", ""), r.stdout

            r_loop = run_cmd(
                [sys.executable, str(CHECK_PATH), "--mode", "agy-stop"],
                repo,
                env,
                stdin_text=json.dumps({"terminationReason": "NO_TOOL_CALL", "continuationActive": True}),
            )
            assert json.loads(r_loop.stdout) == {}, r_loop.stdout
            print("[PASS] 4. Public boundary detection & anti-loop Stop hook")

            # 6. Secret redaction blocks publish
            r = run_cmd(
                [
                    sys.executable, str(CLI_PATH), "publish",
                    "--from", "order", "--key", "api:POST:/v1/orders",
                    "--severity", "breaking", "--stage", "draft",
                    "--summary", "token sk-abcdefghijklmnopqrstuvwxyz123456",
                ],
                repo,
                env,
            )
            assert r.returncode == 2 and "Security guard blocked" in r.stderr, r.stderr
            print("[PASS] 5. Client-side secret leak guardrail")

            # 7. Publish draft + supersede same contract_key (v1 -> v2) + additive silent in inbox
            r1 = run_cmd(
                [
                    sys.executable, str(CLI_PATH), "publish",
                    "--from", "order", "--key", "api:POST:/v1/orders",
                    "--severity", "breaking", "--stage", "draft",
                    "--summary", "amount changed to amount_cents",
                    "--before", "amount: float", "--after", "amount_cents: int",
                    "--action", "Convert to cents in OrderClient adapter",
                    "--refs", "services/order/api/create.py:1",
                ],
                repo,
                env,
            )
            assert r1.returncode == 0 and "[CREATED] #1 (v1)" in r1.stdout and "billing" in r1.stdout, r1.stdout + r1.stderr

            r2 = run_cmd(
                [
                    sys.executable, str(CLI_PATH), "publish",
                    "--from", "order", "--key", "api:POST:/v1/orders",
                    "--severity", "breaking", "--stage", "draft",
                    "--summary", "POST /v1/orders amount changed to amount_cents(int)",
                    "--before", "amount: float (dollars)", "--after", "amount_cents: int (cents)",
                    "--action", "Convert to cents in OrderClient adapter",
                ],
                repo,
                env,
            )
            assert r2.returncode == 0 and "[UPDATED] #1 (v2)" in r2.stdout, r2.stdout

            # Additive notice should stay silent in default compact inbox
            r_add = run_cmd(
                [
                    sys.executable, str(CLI_PATH), "publish",
                    "--from", "order", "--key", "api:GET:/v1/orders/tags",
                    "--severity", "additive", "--stage", "active",
                    "--summary", "Add optional tags field",
                ],
                repo,
                env,
            )
            assert r_add.returncode == 0
            r_inb = run_cmd([sys.executable, str(CLI_PATH), "inbox", "--module", "billing", "--format", "compact"], repo, env)
            assert "#1" in r_inb.stdout and "#2" not in r_inb.stdout, r_inb.stdout
            print("[PASS] 6. Publish, supersede deduplication (v1->v2), and additive noise filtering")

            # 8. SessionStart hook injects compact digest
            r_ss = run_cmd([sys.executable, str(CHECK_PATH), "--mode", "agy-session-start"], repo, env, stdin_text="{}")
            ss_out = json.loads(r_ss.stdout)
            assert "injectSteps" in ss_out and "#1" in ss_out["injectSteps"][0]["systemMessage"]["systemMessage"], r_ss.stdout
            print("[PASS] 7. SessionStart hook compact digest injection")

            # 9. Promote draft -> active + check newly registered module cursor doesn't get flooded
            run_cmd(["git", "add", "."], repo, env)
            run_cmd(["git", "commit", "-m", "order change"], repo, env)
            r_prom = run_cmd([sys.executable, str(CLI_PATH), "promote", "--notice-id", "1"], repo, env)
            assert r_prom.returncode == 0 and "1" in r_prom.stdout, r_prom.stdout

            # Register a brand-new module 'recommendation' AFTER notice #1 became active (sleep 1s for distinct UTC second)
            time.sleep(1.1)
            r_reg = run_cmd(
                [
                    sys.executable, str(CLI_PATH), "module", "register",
                    "--name", "recommendation", "--dir", "services/recommendation",
                    "--exports", "api/**", "--depends-on", "order",
                ],
                repo,
                env,
            )
            assert r_reg.returncode == 0, r_reg.stdout + r_reg.stderr
            r_rec_inb = run_cmd(
                [sys.executable, str(CLI_PATH), "inbox", "--module", "recommendation", "--format", "compact"],
                repo,
                env,
            )
            assert r_rec_inb.stdout.strip() == "", f"New module should not be flooded by older active notice: {r_rec_inb.stdout}"
            run_cmd(["git", "add", "services/recommendation/.seam-module.json"], repo, env)
            run_cmd(["git", "commit", "-m", "register recommendation module"], repo, env)
            print("[PASS] 8. Promote draft->active & new-module subscription cursor (anti-flooding)")

            # 10. Diff Budget Guardrail on ACK
            # 10a: Violate own exports -> blocked!
            (repo / "services" / "billing" / "api" / "bill.py").write_text("def bill_v2(): pass\n", encoding="utf-8")
            r_bad_ack = run_cmd([sys.executable, str(CLI_PATH), "ack", "1", "--module", "billing"], repo, env)
            assert r_bad_ack.returncode == 3 and "public exports" in r_bad_ack.stderr, r_bad_ack.stderr
            run_cmd(["git", "checkout", "--", "services/billing/api/bill.py"], repo, env)

            # 10b: Clean boundary-only edit within budget -> ACK passes and clears inbox!
            (repo / "services" / "billing" / "clients" / "order_client.py").write_text(
                "def call(cents: int):\n    return {'amount_cents': cents}\n", encoding="utf-8"
            )
            r_ok_ack = run_cmd([sys.executable, str(CLI_PATH), "ack", "1", "--module", "billing", "--note", "adapted in client"], repo, env)
            assert r_ok_ack.returncode == 0 and "[ACKED]" in r_ok_ack.stdout, r_ok_ack.stdout + r_ok_ack.stderr

            # Inbox now empty -> SessionStart returns {} (0 tokens!)
            r_ss2 = run_cmd([sys.executable, str(CHECK_PATH), "--mode", "agy-session-start"], repo, env, stdin_text="{}")
            assert json.loads(r_ss2.stdout) == {}, r_ss2.stdout
            print("[PASS] 9. ACK Diff Budget Guardrail (block cascade export edit, allow clean adapter edit, 0-token empty inbox)")

            # 11. Prompt export for ChatGPT/Grok + Dispute + Unregistered dir detection + Rename/Archive
            r_pr = run_cmd([sys.executable, str(CLI_PATH), "prompt", "1", "--no-copy"], repo, env)
            assert r_pr.returncode == 0 and "ANTI-OVER-EDITING GUARDRAILS" in r_pr.stdout, r_pr.stdout

            r_disp = run_cmd([sys.executable, str(CLI_PATH), "dispute", "2", "--module", "billing", "--reason", "need alignment"], repo, env)
            assert r_disp.returncode == 0 and "[DISPUTED]" in r_disp.stdout, r_disp.stdout

            # Unregistered new module directory detection
            (repo / "services" / "analytics").mkdir(parents=True)
            (repo / "services" / "analytics" / "main.py").write_text("print('hi')\n", encoding="utf-8")
            r_unreg = run_cmd([sys.executable, str(CHECK_PATH), "--mode", "check-diff"], repo, env)
            assert r_unreg.returncode == 2 and "services/analytics" in r_unreg.stdout, r_unreg.stdout

            # Rename & archive module
            r_ren = run_cmd([sys.executable, str(CLI_PATH), "module", "rename", "recommendation", "rec-engine"], repo, env)
            assert r_ren.returncode == 0 and "rec-engine" in r_ren.stdout, r_ren.stdout
            r_arc = run_cmd([sys.executable, str(CLI_PATH), "module", "archive", "rec-engine"], repo, env)
            assert r_arc.returncode == 0 and "[ARCHIVED]" in r_arc.stdout, r_arc.stdout
            print("[PASS] 10. Web-AI prompt export, dispute, unregistered dir detection, rename & archive")

            # Clean up untracked analytics & billing edits for v1.1 checks
            run_cmd(["git", "checkout", "--", "."], repo, env)
            (repo / "services" / "analytics" / "main.py").unlink()
            (repo / "services" / "analytics").rmdir()

            # 11. Content-hash survives publish -> git commit -> pre-push check-diff (zero false block), re-edit re-triggers
            (repo / "services" / "order" / "api" / "create.py").write_text("amount_cents = 200\n", encoding="utf-8")
            r_pub3 = run_cmd(
                [
                    sys.executable, str(CLI_PATH), "publish",
                    "--from", "order", "--key", "api:POST:/v1/orders/v2",
                    "--severity", "breaking", "--stage", "draft",
                    "--summary", "v2 endpoint test",
                ],
                repo,
                env,
            )
            assert r_pub3.returncode == 0, r_pub3.stderr
            run_cmd(["git", "add", "services/order/api/create.py"], repo, env)
            run_cmd(["git", "commit", "-m", "commit published export change"], repo, env)
            r_prepush_ok = run_cmd(
                [sys.executable, str(CHECK_PATH), "--mode", "check-diff", "--range", "HEAD~1..HEAD"],
                repo,
                env,
            )
            assert r_prepush_ok.returncode == 0, f"Should not false-block after commit: {r_prepush_ok.stdout}"

            # Editing export file AGAIN must re-trigger check-diff
            (repo / "services" / "order" / "api" / "create.py").write_text("amount_cents = 300\n", encoding="utf-8")
            r_reedit = run_cmd([sys.executable, str(CHECK_PATH), "--mode", "check-diff"], repo, env)
            assert r_reedit.returncode == 2, f"Re-editing export file should trigger: {r_reedit.stdout}"
            print("[PASS] 11. Per-file content-hash survives commit->push & re-triggers on subsequent edits")

            # 12. Stop hook per-conversationId anti-nag + stdin cwd resolution from outside repo
            r_stop1 = run_cmd(
                [sys.executable, str(CHECK_PATH), "--mode", "agy-stop"],
                tmp,  # Run OUTSIDE repo to prove stdin cwd works for global installs!
                env,
                stdin_text=json.dumps({"cwd": str(repo), "conversationId": "conv-abc", "terminationReason": "NO_TOOL_CALL"}),
            )
            assert json.loads(r_stop1.stdout).get("decision") == "continue", r_stop1.stdout
            r_stop2 = run_cmd(
                [sys.executable, str(CHECK_PATH), "--mode", "agy-stop"],
                tmp,
                env,
                stdin_text=json.dumps({"cwd": str(repo), "conversationId": "conv-abc", "terminationReason": "NO_TOOL_CALL"}),
            )
            assert json.loads(r_stop2.stdout) == {}, f"Same conversationId should not nag twice: {r_stop2.stdout}"
            run_cmd(["git", "checkout", "--", "."], repo, env)
            print("[PASS] 12. Stop hook per-conversationId anti-nag & stdin cwd resolution")

            # 13. Two-way dispute loop (producer sees DISPUTED-BY) + Retract clears both sides
            r_order_inb = run_cmd(
                [sys.executable, str(CLI_PATH), "inbox", "--module", "order", "--format", "compact"],
                repo,
                env,
            )
            assert "[DISPUTED-BY:billing]" in r_order_inb.stdout and "#2" in r_order_inb.stdout, r_order_inb.stdout

            r_ret = run_cmd([sys.executable, str(CLI_PATH), "retract", "2", "--reason", "abandoned"], repo, env)
            assert r_ret.returncode == 0 and "[RETRACTED]" in r_ret.stdout, r_ret.stdout + r_ret.stderr
            r_order_inb2 = run_cmd(
                [sys.executable, str(CLI_PATH), "inbox", "--module", "order", "--format", "compact"],
                repo,
                env,
            )
            assert "#2" not in r_order_inb2.stdout, r_order_inb2.stdout
            print("[PASS] 13. Two-way DISPUTED-BY feedback in producer inbox & retract workflow")

            # 14. Multi-module ownership & SessionStart top-10 hard token cap
            r_multi_init = run_cmd(
                [sys.executable, str(CLI_PATH), "init", "--token", token, "--author", "lead", "--module", "order,billing", "--non-interactive"],
                repo,
                env,
            )
            assert r_multi_init.returncode == 0, r_multi_init.stderr
            for i in range(12):
                rp = run_cmd(
                    [
                        sys.executable, str(CLI_PATH), "publish",
                        "--from", "order", "--key", f"api:GET:/v1/bulk/{i}",
                        "--severity", "breaking", "--stage", "draft",
                        "--summary", f"bulk breaking change {i}",
                    ],
                    repo,
                    env,
                )
                assert rp.returncode == 0, rp.stderr
            r_ss_cap = run_cmd(
                [sys.executable, str(CHECK_PATH), "--mode", "agy-session-start"],
                tmp,
                env,
                stdin_text=json.dumps({"cwd": str(repo)}),
            )
            ss_step = json.loads(r_ss_cap.stdout)["injectSteps"][0]["systemMessage"]
            cap_msg = ss_step["systemMessage"]
            user_md = ss_step["metadata"]["user_markdown"]
            assert "Overflow index" in cap_msg and "api:GET:/v1/bulk/" in cap_msg, cap_msg
            # Verify ALL notices are visible to user via user_markdown (zero hidden notices!)
            for i in range(12):
                assert f"bulk breaking change {i}" in user_md, f"Missing notice {i} in user_markdown"
            print("[PASS] 14. Multi-module ownership & non-hiding SessionStart overflow index + full user_markdown")

            # 15. Git worktree support (.git is a file, not a directory)
            wt_dir = tmp / "repo-wt"
            run_cmd(["git", "worktree", "add", "-b", "feat/wt-test", str(wt_dir)], repo, env)
            assert (wt_dir / ".git").is_file(), "Expected .git to be a file in git worktree"
            (wt_dir / "services" / "order" / "api" / "create.py").write_text("amount_cents = 999\n", encoding="utf-8")
            r_wt_chk1 = run_cmd([sys.executable, str(CHECK_PATH), "--mode", "check-diff"], wt_dir, env)
            assert r_wt_chk1.returncode == 2, r_wt_chk1.stdout
            r_wt_skip = run_cmd([sys.executable, str(CLI_PATH), "skip", "--reason", "wt internal"], wt_dir, env)
            assert r_wt_skip.returncode == 0, r_wt_skip.stderr
            r_wt_chk2 = run_cmd([sys.executable, str(CHECK_PATH), "--mode", "check-diff"], wt_dir, env)
            assert r_wt_chk2.returncode == 0, f"Worktree marker should mark file handled: {r_wt_chk2.stdout}"
            print("[PASS] 15. Git worktree (.git file) marker & boundary check")

            print("\nALL 15 E2E CHECKS PASSED!")
            return 0
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    sys.exit(main())
