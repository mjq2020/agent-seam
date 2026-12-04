#!/usr/bin/env python3
"""
Boundary Detector & Lifecycle Hook Adapter for Agent Seam.

Modes:
  --mode check-diff        Check git diff for unhandled public boundary (exports), shared resources,
                           or unregistered new module directories. Exit 0 if clean/handled, 2 if action needed.
  --mode agy-session-start Antigravity SessionStart hook: injects unread/disputed digest (0 tokens if none).
                           Never hides notices: displays full 1-line summaries up to session_start_max_lines
                           (default 20, 0 = unlimited), and compresses any overflow into a dense ID+key index
                           while rendering the full list for the user via metadata.user_markdown.
  --mode agy-stop          Antigravity Stop hook: prompts agent to evaluate agent-seam ONCE per session when
                           unhandled public boundary changes exist.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.parse
from pathlib import Path
from typing import Any

# Import helpers from sibling seam_cli.py
sys.path.insert(0, str(Path(__file__).parent))
import seam_cli  # noqa: E402

DEFAULT_SESSION_START_MAX_LINES = 20


def get_changed_files(repo_root: Path, git_range: str = "") -> list[str]:
    files: set[str] = set()
    if git_range:
        _, out = seam_cli.run_git(["diff", "--name-only", git_range], repo_root)
        files.update(x.strip() for x in out.splitlines() if x.strip())
    else:
        _, out1 = seam_cli.run_git(["diff", "--name-only"], repo_root)
        _, out2 = seam_cli.run_git(["diff", "--cached", "--name-only"], repo_root)
        _, out3 = seam_cli.run_git(["ls-files", "--others", "--exclude-standard"], repo_root)
        for out in (out1, out2, out3):
            files.update(x.strip() for x in out.splitlines() if x.strip())
    return sorted(files)


def get_diff_text(repo_root: Path, git_range: str = "", files: list[str] | None = None) -> str:
    extra = ["--", *files] if files else []
    if git_range:
        _, out = seam_cli.run_git(["diff", git_range, *extra], repo_root)
        return out
    _, out1 = seam_cli.run_git(["diff", *extra], repo_root)
    _, out2 = seam_cli.run_git(["diff", "--cached", *extra], repo_root)
    return out1 + "\n" + out2


def is_file_handled(repo_root: Path, rel_path: str, handled_files: dict[str, str]) -> bool:
    recorded = handled_files.get(rel_path)
    if not recorded:
        return False
    return recorded == seam_cli.file_content_hash(repo_root, rel_path)


def analyze_changes(repo_root: Path, git_range: str = "") -> dict[str, Any]:
    topo = seam_cli.load_project_topology(repo_root)
    changed = get_changed_files(repo_root, git_range)
    ignore_paths = topo.get("ignore_paths") or []
    modules = topo.get("modules") or {}
    module_roots = topo.get("module_roots") or []

    marker = seam_cli.load_local_marker(repo_root)
    handled_files: dict[str, str] = marker.get("handled_files") or {}

    touched_exports: dict[str, list[str]] = {}
    unregistered_dirs: set[str] = set()
    matched_shared: dict[str, list[str]] = {}
    unhandled_changed: list[str] = []

    for f in changed:
        if any(seam_cli.match_glob(f, ig) for ig in ignore_paths):
            continue
        if is_file_handled(repo_root, f, handled_files):
            continue
        unhandled_changed.append(f)

        covered_by_any = False
        for mname, mcfg in modules.items():
            if mcfg.get("status", "active") != "active":
                continue
            mpaths = mcfg.get("paths") or []
            if any(seam_cli.match_glob(f, mp) for mp in mpaths):
                covered_by_any = True
            exports = mcfg.get("exports") or []
            if any(seam_cli.match_glob(f, ex) for ex in exports):
                touched_exports.setdefault(mname, []).append(f)

        # Detect newly added unregistered directories under module_roots (e.g. services/<new_mod>/...)
        if not covered_by_any and module_roots:
            parts = Path(f).parts
            for mr in module_roots:
                mr_parts = Path(mr.rstrip("/")).parts
                if len(parts) > len(mr_parts) and parts[: len(mr_parts)] == mr_parts:
                    cand = "/".join(parts[: len(mr_parts) + 1])
                    unregistered_dirs.add(cand)

    has_shared_defs = any(m.get("shared_resources") for m in modules.values())
    if has_shared_defs and unhandled_changed:
        diff_text = get_diff_text(repo_root, git_range, unhandled_changed)
        for mname, mcfg in modules.items():
            for res_pat in mcfg.get("shared_resources") or []:
                if res_pat and res_pat in diff_text:
                    matched_shared.setdefault(mname, []).append(res_pat)

    # Stable fingerprint of current unhandled boundary triggers (used for per-session anti-nag)
    fp_items: list[str] = []
    for m in sorted(touched_exports):
        for f in sorted(touched_exports[m]):
            fp_items.append(f"E:{m}:{f}:{seam_cli.file_content_hash(repo_root, f)}")
    for m in sorted(matched_shared):
        fp_items.append(f"S:{m}:{','.join(sorted(matched_shared[m]))}")
    for d in sorted(unregistered_dirs):
        fp_items.append(f"U:{d}")
    fingerprint = hashlib.sha256("\n".join(fp_items).encode("utf-8")).hexdigest()[:16] if fp_items else ""

    return {
        "changed_count": len(changed),
        "unhandled_count": len(unhandled_changed),
        "touched_exports": touched_exports,
        "matched_shared": matched_shared,
        "unregistered_dirs": sorted(unregistered_dirs),
        "fingerprint": fingerprint,
        "handled": not bool(fp_items),
    }


def mode_check_diff(repo_root: Path, git_range: str, as_json: bool) -> int:
    res = analyze_changes(repo_root, git_range)
    if as_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["handled"]:
        return 0
    if not as_json:
        if res["touched_exports"]:
            print("[AgentSeam] Detected unhandled changes in public boundary (exports):")
            for m, flist in res["touched_exports"].items():
                print(f"  - {m}: {', '.join(flist[:5])}" + (f" (+{len(flist)-5} more)" if len(flist) > 5 else ""))
        if res["matched_shared"]:
            print("[AgentSeam] Detected diff matching shared_resources declarations:")
            for m, rlist in res["matched_shared"].items():
                print(f"  - {m}: {', '.join(rlist)}")
        if res["unregistered_dirs"]:
            print(f"[AgentSeam] Detected unregistered new module directories: {', '.join(res['unregistered_dirs'])}")
        print('Run `seam_cli.py publish` to notify consumers, or `seam_cli.py skip --reason "..."` if no external impact.')
    return 2


def read_hook_stdin() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def resolve_hook_repo_root(payload: dict[str, Any], cli_cwd: str) -> Path:
    """Prefer Antigravity hook payload cwd / workspacePaths so global installations still find the right repo."""
    if cli_cwd:
        return seam_cli.find_repo_root(Path(cli_cwd))
    p_cwd = payload.get("cwd")
    if isinstance(p_cwd, str) and p_cwd.strip() and Path(p_cwd).exists():
        return seam_cli.find_repo_root(Path(p_cwd))
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for wp in ws_paths:
            if isinstance(wp, str) and wp.strip() and Path(wp).exists():
                return seam_cli.find_repo_root(Path(wp))
    return seam_cli.find_repo_root()


def format_notice_line(n: dict[str, Any]) -> str:
    if n.get("_disputed_by"):
        by = n["_disputed_by"]
        reason = n.get("_dispute_note", "")
        reason_s = f" (reason: {reason})" if reason else ""
        return f"[#{n['id']}][DISPUTED-BY:{by}][{n['from_module']}->{by}] {n['summary']}{reason_s}"
    sev = str(n.get("severity", "")).upper()
    stg = str(n.get("stage", "")).upper()
    st = str(n.get("_inbox_status", "unread"))
    st_tag = f"[{st.upper()}]" if st != "unread" else ""
    to_mod = n.get("_inbox_module", ",".join(n.get("to_modules") or []))
    return (
        f"[#{n['id']}][{sev}][{stg}]{st_tag}[{n['from_module']}->{to_mod}] "
        f"{n['summary']} (key: {n['contract_key']}, v{n.get('version', 1)})"
    )


def format_dense_overflow_entry(n: dict[str, Any]) -> str:
    if n.get("_disputed_by"):
        return f"#{n['id']}[DISPUTED:{n['from_module']}->{n['_disputed_by']} {n['contract_key']}]"
    to_mod = n.get("_inbox_module", ",".join(n.get("to_modules") or []))
    return f"#{n['id']}[{n['from_module']}->{to_mod} {n['contract_key']}]"


def mode_agy_session_start(cli_cwd: str) -> int:
    """Fail-open SessionStart hook: 0 tokens if offline or 0 unread; never hides overflow notices."""
    payload = read_hook_stdin()
    repo_root = resolve_hook_repo_root(payload, cli_cwd)
    cfg = seam_cli.resolve_runtime_config(repo_root)
    topo = cfg["topology"]

    # If project has agent-seam configured (.agents/modules.json), but user hasn't run init yet:
    if topo.get("project") and topo.get("server_url") and (not cfg.get("token") or not cfg.get("modules")):
        msg = (
            "[AgentSeam] This project uses Agent Seam for cross-module contract sync, "
            "but your machine is not initialized yet. Activate the `agent-seam` skill "
            "and follow `references/onboard-dev.md` for 15-second setup."
        )
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False))
        return 0

    if not cfg.get("server_url") or not cfg.get("token") or not cfg.get("modules"):
        print("{}")
        return 0

    mod_csv = ",".join(cfg["modules"])
    try:
        qs = urllib.parse.urlencode({"module": mod_csv, "format": "json"})
        data = seam_cli.api_request(cfg, "GET", f"/v1/notices/inbox?{qs}", timeout=2.0)
    except Exception:
        # Fail-open: never block session start if server is unreachable
        print("{}")
        return 0

    notices: list[dict[str, Any]] = data.get("notices") or []
    if not notices:
        print("{}")
        return 0

    max_lines = int(topo.get("session_start_max_lines", DEFAULT_SESSION_START_MAX_LINES))
    full_lines = [format_notice_line(n) for n in notices]
    total = len(notices)

    if max_lines > 0 and total > max_lines:
        shown = full_lines[:max_lines]
        overflow = [format_dense_overflow_entry(n) for n in notices[max_lines:]]
        shown.append(
            f"Overflow index ({len(overflow)} more — run `seam_cli.py show <id>` or `inbox` for full summary): "
            + ", ".join(overflow)
        )
        model_digest = "\n".join(shown)
    else:
        model_digest = "\n".join(full_lines)

    msg = (
        f"[AgentSeam] {total} pending cross-module notice(s) for '{mod_csv}' "
        "(activate `agent-seam` to inspect details only if relevant to the current task; "
        "always follow Read-Only Triage -> User Approval -> Minimal Boundary Adaptation):\n"
        f"{model_digest}"
    )

    # Provide full untruncated list to the user UI via metadata.user_markdown (0 extra model tokens)
    user_md = f"**[AgentSeam] {total} pending cross-module notice(s) for `{mod_csv}`**\n" + "\n".join(
        f"- `{ln}`" for ln in full_lines
    )
    print(
        json.dumps(
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": msg,
                            "metadata": {"user_markdown": user_md},
                        }
                    }
                ]
            },
            ensure_ascii=False,
        )
    )
    return 0


def mode_agy_stop(cli_cwd: str) -> int:
    """Fail-open Stop hook: interrupts at most once per conversation for a given unhandled boundary fingerprint."""
    payload = read_hook_stdin()
    if payload.get("continuationActive"):
        print("{}")
        return 0
    if payload.get("terminationReason") not in (None, "", "NO_TOOL_CALL"):
        print("{}")
        return 0

    repo_root = resolve_hook_repo_root(payload, cli_cwd)
    res = analyze_changes(repo_root)
    if res["handled"]:
        print("{}")
        return 0

    # Per-conversationId anti-nag deduplication for dirty WIP worktrees
    conv_id = str(payload.get("conversationId") or "").strip()
    fp = res["fingerprint"]
    if conv_id and fp:
        marker = seam_cli.load_local_marker(repo_root)
        reminded: dict[str, str] = dict(marker.get("reminded_sessions") or {})
        if reminded.get(conv_id) == fp:
            print("{}")
            return 0
        reminded[conv_id] = fp
        if len(reminded) > 50:
            for k in list(reminded.keys())[:-50]:
                reminded.pop(k, None)
        marker["reminded_sessions"] = reminded
        seam_cli.save_local_marker(repo_root, marker)

    parts: list[str] = []
    if res["touched_exports"]:
        mods = ", ".join(f"{m}({len(fs)} files)" for m, fs in res["touched_exports"].items())
        parts.append(f"public exports changed: {mods}")
    if res["matched_shared"]:
        smods = ", ".join(f"{m}({','.join(rs)})" for m, rs in res["matched_shared"].items())
        parts.append(f"shared_resources matched: {smods}")
    if res["unregistered_dirs"]:
        parts.append(f"unregistered new module dir(s): {', '.join(res['unregistered_dirs'])}")

    if not parts:
        print("{}")
        return 0

    reason = (
        "[AgentSeam Boundary Check] Unhandled cross-module boundary changes detected ("
        + "; ".join(parts)
        + "). Activate the `agent-seam` skill to evaluate: if other modules are affected, show a 5-line preview "
        "for user confirmation before publishing; if no external impact, run `seam_cli.py skip --reason \"...\"`."
    )
    print(json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Agent Seam boundary detector & hook adapter")
    parser.add_argument("--mode", default="check-diff", choices=["check-diff", "agy-session-start", "agy-stop"])
    parser.add_argument("--range", default="", help="Git diff range (e.g. origin/main..HEAD)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--cwd", default="", help="Override working directory")
    args = parser.parse_args()

    if args.mode == "agy-session-start":
        return mode_agy_session_start(args.cwd)
    if args.mode == "agy-stop":
        return mode_agy_stop(args.cwd)

    repo_root = seam_cli.find_repo_root(Path(args.cwd) if args.cwd else None)
    return mode_check_diff(repo_root, args.range, args.json)


if __name__ == "__main__":
    sys.exit(main())
