#!/usr/bin/env python3
"""
Boundary Detector & Lifecycle Hook Adapter for Agent Seam.

Modes:
  --mode check-diff        Check git diff for public boundary (exports), shared resources,
                           or unregistered new module directories. Exit 0 if clean/marked, 2 if action needed.
  --mode agy-session-start Antigravity SessionStart hook: injects compact unread digest only if >0 unread (0 tokens otherwise).
  --mode agy-stop          Antigravity Stop hook: asks agent to evaluate agent-seam ONLY if boundary touched & not yet handled.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from pathlib import Path
from typing import Any

# Import helpers from sibling seam_cli.py
sys.path.insert(0, str(Path(__file__).parent))
import seam_cli  # noqa: E402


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


def get_diff_text(repo_root: Path, git_range: str = "") -> str:
    if git_range:
        _, out = seam_cli.run_git(["diff", git_range], repo_root)
        return out
    _, out1 = seam_cli.run_git(["diff"], repo_root)
    _, out2 = seam_cli.run_git(["diff", "--cached"], repo_root)
    return out1 + "\n" + out2


def is_already_handled(repo_root: Path) -> bool:
    marker_file = repo_root / ".git" / ".agent-seam-marker.json"
    if not marker_file.exists():
        return False
    try:
        data = json.loads(marker_file.read_text(encoding="utf-8"))
        return data.get("diff_hash") == seam_cli.current_git_diff_hash(repo_root)
    except Exception:
        return False


def analyze_changes(repo_root: Path, git_range: str = "") -> dict[str, Any]:
    topo = seam_cli.load_project_topology(repo_root)
    changed = get_changed_files(repo_root, git_range)
    ignore_paths = topo.get("ignore_paths") or []
    modules = topo.get("modules") or {}
    module_roots = topo.get("module_roots") or []

    touched_exports: dict[str, list[str]] = {}
    unregistered_dirs: set[str] = set()
    matched_shared: dict[str, list[str]] = {}

    diff_text = ""
    has_shared_defs = any(m.get("shared_resources") for m in modules.values())
    if has_shared_defs and changed:
        diff_text = get_diff_text(repo_root, git_range)

    for f in changed:
        if any(seam_cli.match_glob(f, ig) for ig in ignore_paths):
            continue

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

    if diff_text:
        for mname, mcfg in modules.items():
            for res_pat in mcfg.get("shared_resources") or []:
                if res_pat and res_pat in diff_text:
                    matched_shared.setdefault(mname, []).append(res_pat)

    return {
        "changed_count": len(changed),
        "touched_exports": touched_exports,
        "matched_shared": matched_shared,
        "unregistered_dirs": sorted(unregistered_dirs),
        "handled": is_already_handled(repo_root),
    }


def mode_check_diff(repo_root: Path, git_range: str, as_json: bool) -> int:
    res = analyze_changes(repo_root, git_range)
    if as_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    needs_action = bool(res["touched_exports"] or res["matched_shared"] or res["unregistered_dirs"])
    if not needs_action or res["handled"]:
        return 0
    if not as_json:
        if res["touched_exports"]:
            print("[AgentSeam] 检测到以下模块的公共边界 (exports) 发生改动:")
            for m, flist in res["touched_exports"].items():
                print(f"  - {m}: {', '.join(flist[:5])}" + (f" (+{len(flist)-5} more)" if len(flist) > 5 else ""))
        if res["matched_shared"]:
            print("[AgentSeam] 检测到 diff 命中共享资源声明 (shared_resources):")
            for m, rlist in res["matched_shared"].items():
                print(f"  - {m}: {', '.join(rlist)}")
        if res["unregistered_dirs"]:
            print(f"[AgentSeam] 检测到未注册的新模块目录: {', '.join(res['unregistered_dirs'])}")
        print("请运行 `seam_cli.py publish` 发布跨模块变更，或确认无外部影响后运行 `seam_cli.py skip --reason \"...\"`。")
    return 2


def read_hook_stdin() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def mode_agy_session_start(repo_root: Path) -> int:
    """Fail-open SessionStart hook: 0 tokens if offline or 0 unread."""
    _ = read_hook_stdin()
    cfg = seam_cli.resolve_runtime_config(repo_root)
    topo = cfg["topology"]

    # If project has agent-seam configured (.agents/modules.json), but user hasn't run init yet:
    if topo.get("project") and topo.get("server_url") and (not cfg.get("token") or not cfg.get("module")):
        msg = (
            "[AgentSeam] 本项目已启用跨模块契约同步，但本机尚未初始化。"
            "如需接入，请激活 `agent-seam` Skill 按 onboard-dev 流程完成 15 秒配置。"
        )
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False))
        return 0

    if not cfg.get("server_url") or not cfg.get("token") or not cfg.get("module"):
        print("{}")
        return 0

    try:
        qs = urllib.parse.urlencode({"module": cfg["module"], "format": "compact"})
        compact = seam_cli.api_request(cfg, "GET", f"/v1/notices/inbox?{qs}", timeout=2.0, expect_text=True).strip()
    except Exception:
        # Fail-open: never block session start if server is unreachable
        print("{}")
        return 0

    if not compact:
        print("{}")
        return 0

    msg = (
        f"[AgentSeam] 模块 '{cfg['module']}' 有以下未读跨模块变更摘要（仅在与当前任务相关时激活 agent-seam 拉取详情；"
        "严格遵守只读评估→人工确认→最小边界适配护栏）：\n"
        f"{compact}"
    )
    print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False))
    return 0


def mode_agy_stop(repo_root: Path) -> int:
    """Fail-open Stop hook: only interrupts once when public boundary or new module dir was touched."""
    payload = read_hook_stdin()
    # Never loop if Stop hook already triggered continuation in this turn
    if payload.get("continuationActive"):
        print("{}")
        return 0
    if payload.get("terminationReason") not in (None, "", "NO_TOOL_CALL"):
        print("{}")
        return 0

    res = analyze_changes(repo_root)
    if res["handled"]:
        print("{}")
        return 0

    parts: list[str] = []
    if res["touched_exports"]:
        mods = ", ".join(f"{m}({len(fs)} files)" for m, fs in res["touched_exports"].items())
        parts.append(f"公共边界改动: {mods}")
    if res["matched_shared"]:
        smods = ", ".join(f"{m}({','.join(rs)})" for m, rs in res["matched_shared"].items())
        parts.append(f"命中共享资源: {smods}")
    if res["unregistered_dirs"]:
        parts.append(f"发现未注册新模块目录: {', '.join(res['unregistered_dirs'])}")

    if not parts:
        print("{}")
        return 0

    reason = (
        "[AgentSeam 边界检查] 检测到本次工作区改动触发跨模块边界（"
        + "；".join(parts)
        + "）。请激活 `agent-seam` Skill 评估：若会影响其他模块，向用户展示 5 行预览确认后发布；"
        "若确认不影响外部模块，执行 `seam_cli.py skip --reason \"...\"` 标记后结束。"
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

    repo_root = seam_cli.find_repo_root(Path(args.cwd) if args.cwd else None)
    if args.mode == "check-diff":
        return mode_check_diff(repo_root, args.range, args.json)
    if args.mode == "agy-session-start":
        return mode_agy_session_start(repo_root)
    if args.mode == "agy-stop":
        return mode_agy_stop(repo_root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
