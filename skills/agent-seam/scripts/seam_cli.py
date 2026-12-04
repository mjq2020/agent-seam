#!/usr/bin/env python3
"""
Agent Seam CLI — Zero-dependency client for cross-module AI agent coordination.
Supports Antigravity, Claude Code, Codex, Cursor, and web-based LLMs (ChatGPT/Grok).
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

USER_CONFIG_PATH = Path.home() / ".config" / "agent-seam" / "config.json"

SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "Private key block"),
    (re.compile(r"\b(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"), "API key/token"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "JWT token"),
    (re.compile(r"(?i)(password|passwd|secret_key|api_secret|db_password)\s*[:=]\s*['\"]?[^\s'\"]{6,}"), "Credential assignment"),
    (re.compile(r"(?i)(postgres|mysql|mongodb|redis)://[^:\s]+:[^@\s]+@"), "Database URL with password"),
]

DEFAULT_BUDGET = {"max_files": 5, "max_lines": 100}


def find_repo_root(start: Path | None = None) -> Path:
    cur = (start or Path.cwd()).resolve()
    for p in [cur, *cur.parents]:
        if (p / ".git").exists() or (p / ".agents" / "modules.json").exists():
            return p
    return cur


def run_git(args: list[str], cwd: Path) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
        return proc.returncode, proc.stdout.strip()
    except Exception:
        return 1, ""


def match_glob(path_str: str, pattern: str) -> bool:
    """Match a POSIX relative path against glob patterns including '**'."""
    p = path_str.replace("\\", "/").lstrip("./")
    pat = pattern.replace("\\", "/").lstrip("./")
    if fnmatch.fnmatch(p, pat):
        return True
    if pat.endswith("/**"):
        prefix = pat[:-3].rstrip("/")
        if p == prefix or p.startswith(prefix + "/"):
            return True
    if "/**/" in pat:
        # Handle a/**/b matching a/b as well as a/x/y/b
        collapsed = pat.replace("/**/", "/")
        if fnmatch.fnmatch(p, collapsed):
            return True
    return False


def load_project_topology(repo_root: Path) -> dict[str, Any]:
    """Load root .agents/modules.json and merge distributed **/.seam-module.json files."""
    root_cfg_path = repo_root / ".agents" / "modules.json"
    topo: dict[str, Any] = {
        "project": "",
        "server_url": "",
        "default_target_branch": "main",
        "adapt_budget": dict(DEFAULT_BUDGET),
        "session_start_max_lines": 20,
        "module_roots": [],
        "ignore_paths": [".agents/**", ".githooks/**", ".github/**", "docs/**", "README*"],
        "modules": {},
    }
    if root_cfg_path.exists():
        raw = json.loads(root_cfg_path.read_text(encoding="utf-8"))
        for k in ("project", "server_url", "default_target_branch", "session_start_max_lines", "module_roots", "ignore_paths"):
            if k in raw:
                topo[k] = raw[k]
        if isinstance(raw.get("adapt_budget"), dict):
            topo["adapt_budget"].update(raw["adapt_budget"])
        if isinstance(raw.get("modules"), dict):
            for mname, mdata in raw["modules"].items():
                entry = dict(mdata)
                entry.setdefault("name", mname)
                entry.setdefault("status", "active")
                entry.setdefault("paths", [])
                entry.setdefault("exports", [])
                entry.setdefault("depends_on", [])
                entry.setdefault("aliases", [])
                entry.setdefault("shared_resources", [])
                topo["modules"][mname] = entry

    # Discover distributed per-module manifests (.seam-module.json)
    skip_dirs = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        if ".seam-module.json" in filenames:
            mf = Path(dirpath) / ".seam-module.json"
            try:
                mdata = json.loads(mf.read_text(encoding="utf-8"))
            except Exception:
                continue
            mname = str(mdata.get("name", "")).strip() or Path(dirpath).name
            rel_dir = Path(dirpath).relative_to(repo_root).as_posix()
            default_path = f"{rel_dir}/**" if rel_dir != "." else "**"
            entry = topo["modules"].get(mname, {})
            entry.update(mdata)
            entry["name"] = mname
            entry.setdefault("status", "active")
            if not entry.get("paths"):
                entry["paths"] = [default_path]
            else:
                # Normalize relative paths inside the module folder
                norm_paths = []
                for p in entry["paths"]:
                    if rel_dir != "." and not p.startswith(rel_dir + "/") and not p.startswith("/"):
                        norm_paths.append(f"{rel_dir}/{p}")
                    else:
                        norm_paths.append(p)
                entry["paths"] = norm_paths
            if entry.get("exports"):
                norm_exp = []
                for e in entry["exports"]:
                    if rel_dir != "." and not e.startswith(rel_dir + "/") and not e.startswith("/"):
                        norm_exp.append(f"{rel_dir}/{e}")
                    else:
                        norm_exp.append(e)
                entry["exports"] = norm_exp
            else:
                entry["exports"] = []
            entry.setdefault("depends_on", [])
            entry.setdefault("aliases", [])
            entry.setdefault("shared_resources", [])
            topo["modules"][mname] = entry

    return topo


def load_user_config() -> dict[str, Any]:
    if USER_CONFIG_PATH.exists():
        try:
            return json.loads(USER_CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_user_config(cfg: dict[str, Any]) -> None:
    USER_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    USER_CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(USER_CONFIG_PATH, 0o600)
    except Exception:
        pass


def parse_modules_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        items = [str(x).strip() for x in raw]
    else:
        items = [x.strip() for x in str(raw or "").split(",")]
    out: list[str] = []
    for x in items:
        if x and x not in out:
            out.append(x)
    return out


def resolve_runtime_config(repo_root: Path, args: argparse.Namespace | None = None) -> dict[str, Any]:
    topo = load_project_topology(repo_root)
    ucfg = load_user_config()
    project = (
        getattr(args, "project", None)
        or os.environ.get("AGENT_SEAM_PROJECT")
        or topo.get("project")
        or ucfg.get("default_project", "")
    )
    proj_ucfg = ucfg.get("projects", {}).get(project, {}) if project else {}

    server_url = (
        getattr(args, "server", None)
        or os.environ.get("AGENT_SEAM_URL")
        or proj_ucfg.get("server_url")
        or topo.get("server_url")
        or ucfg.get("server_url", "")
    ).rstrip("/")
    token = (
        getattr(args, "token", None)
        or os.environ.get("AGENT_SEAM_TOKEN")
        or proj_ucfg.get("token")
        or ucfg.get("token", "")
    )
    author = (
        getattr(args, "author", None)
        or os.environ.get("AGENT_SEAM_AUTHOR")
        or proj_ucfg.get("author")
        or ucfg.get("author", "")
    )
    if not author:
        _, git_name = run_git(["config", "user.name"], repo_root)
        author = git_name or os.environ.get("USER", "dev")

    raw_mod = (
        getattr(args, "module", None)
        or os.environ.get("AGENT_SEAM_MODULE")
        or proj_ucfg.get("modules")
        or proj_ucfg.get("module")
        or ucfg.get("modules")
        or ucfg.get("module", "")
    )
    modules = parse_modules_list(raw_mod)
    return {
        "project": project,
        "server_url": server_url,
        "token": token,
        "author": author,
        "module": modules[0] if modules else "",
        "modules": modules,
        "topology": topo,
    }


def api_request(
    cfg: dict[str, Any],
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 8.0,
    expect_text: bool = False,
) -> Any:
    if not cfg.get("server_url"):
        raise RuntimeError("Missing server_url. Run `seam_cli.py init` or check `.agents/modules.json`.")
    if not cfg.get("project") or not cfg.get("token"):
        raise RuntimeError("Missing project or token. Run `seam_cli.py init`.")
    url = f"{cfg['server_url']}{path}"
    headers = {
        "X-Project": cfg["project"],
        "X-Project-Token": cfg["token"],
    }
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    use_proxy = os.environ.get("AGENT_SEAM_USE_PROXY", "").lower() in {"1", "true", "yes"}
    opener = urllib.request.build_opener() if use_proxy else urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return raw if expect_text else (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        try:
            err_msg = json.loads(err_body).get("error", err_body)
        except Exception:
            err_msg = err_body
        raise RuntimeError(f"HTTP {e.code}: {err_msg}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Cannot reach Agent Seam server {cfg['server_url']}: {e.reason}") from None


def check_secrets(texts: list[str]) -> list[str]:
    hits: list[str] = []
    combined = "\n".join(t for t in texts if t)
    for pat, label in SECRET_PATTERNS:
        if pat.search(combined):
            hits.append(label)
    return hits


def resolve_git_dir(repo_root: Path) -> Path | None:
    """Resolve actual git dir (works for normal repos, git worktrees, and submodules)."""
    rc, out = run_git(["rev-parse", "--git-dir"], repo_root)
    if rc == 0 and out:
        gd = Path(out)
        if not gd.is_absolute():
            gd = (repo_root / gd).resolve()
        if gd.is_dir():
            return gd
    fallback = repo_root / ".git"
    return fallback if fallback.is_dir() else None


def file_content_hash(repo_root: Path, rel_path: str) -> str:
    p = repo_root / rel_path
    if not p.is_file():
        return "DELETED"
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    except Exception:
        return "UNREADABLE"


def load_local_marker(repo_root: Path) -> dict[str, Any]:
    git_dir = resolve_git_dir(repo_root)
    if not git_dir:
        return {}
    marker_file = git_dir / ".agent-seam-marker.json"
    if not marker_file.exists():
        return {}
    try:
        data = json.loads(marker_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_local_marker(repo_root: Path, data: dict[str, Any]) -> None:
    git_dir = resolve_git_dir(repo_root)
    if not git_dir:
        return
    marker_file = git_dir / ".agent-seam-marker.json"
    try:
        marker_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def get_working_changed_files(repo_root: Path) -> list[str]:
    files: set[str] = set()
    for args in (["diff", "--name-only"], ["diff", "--cached", "--name-only"], ["ls-files", "--others", "--exclude-standard"]):
        _, out = run_git(args, repo_root)
        files.update(x.strip() for x in out.splitlines() if x.strip())
    if not files:
        # If developer already committed before running publish/skip, also capture latest commit files
        rc, out = run_git(["diff", "--name-only", "HEAD~1", "HEAD"], repo_root)
        if rc == 0:
            files.update(x.strip() for x in out.splitlines() if x.strip())
    return sorted(files)


def record_local_marker(repo_root: Path, kind: str, detail: str = "", files: list[str] | None = None) -> None:
    """Record per-file content hashes so publish/skip survives git commit -> git push without false blocks."""
    marker = load_local_marker(repo_root)
    handled_files: dict[str, str] = dict(marker.get("handled_files") or {})
    target_files = files if files is not None else get_working_changed_files(repo_root)
    for f in target_files:
        handled_files[f] = file_content_hash(repo_root, f)
    # Cap stored file hashes to keep marker tiny
    if len(handled_files) > 200:
        for k in list(handled_files.keys())[:-200]:
            handled_files.pop(k, None)
    marker["handled_files"] = handled_files
    marker["last_kind"] = kind
    marker["last_detail"] = detail
    save_local_marker(repo_root, marker)


def infer_from_module_from_diff(repo_root: Path, topo: dict[str, Any], preferred_modules: list[str]) -> str:
    changed = get_working_changed_files(repo_root)
    modules = topo.get("modules") or {}
    export_hits: list[str] = []
    path_hits: list[str] = []
    for f in changed:
        for mname, mcfg in modules.items():
            if mcfg.get("status", "active") != "active":
                continue
            if any(match_glob(f, ex) for ex in (mcfg.get("exports") or [])):
                if mname not in export_hits:
                    export_hits.append(mname)
            if any(match_glob(f, mp) for mp in (mcfg.get("paths") or [])):
                if mname not in path_hits:
                    path_hits.append(mname)
    for cand_list in (export_hits, path_hits):
        for pm in preferred_modules:
            if pm in cand_list:
                return pm
        if len(cand_list) == 1:
            return cand_list[0]
    return preferred_modules[0] if preferred_modules else ""


def copy_to_clipboard(text: str) -> bool:
    for cmd in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text, text=True, check=True, timeout=3)
                return True
            except Exception:
                continue
    return False


def inspect_adaptation_diff(repo_root: Path, topo: dict[str, Any], module: str) -> dict[str, Any]:
    """Inspect uncommitted diff (or HEAD commit diff if working tree is clean) against guardrails."""
    _, status_out = run_git(["status", "--porcelain"], repo_root)
    has_uncommitted = bool(status_out.strip())
    if has_uncommitted:
        _, numstat = run_git(["diff", "--numstat", "HEAD"], repo_root)
        # Also include untracked files if any
        _, untracked = run_git(["ls-files", "--others", "--exclude-standard"], repo_root)
        scope_label = "working tree (vs HEAD)"
    else:
        _, numstat = run_git(["diff", "--numstat", "HEAD~1", "HEAD"], repo_root)
        untracked = ""
        scope_label = "latest commit (HEAD~1..HEAD)"

    files: list[str] = []
    total_lines = 0
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            add_s, del_s, fname = parts[0], parts[1], parts[2]
            files.append(fname)
            if add_s.isdigit():
                total_lines += int(add_s)
            if del_s.isdigit():
                total_lines += int(del_s)
    for uf in untracked.splitlines():
        uf = uf.strip()
        if uf and uf not in files:
            files.append(uf)
            try:
                total_lines += len((repo_root / uf).read_text(encoding="utf-8", errors="ignore").splitlines())
            except Exception:
                pass

    budget = topo.get("adapt_budget") or DEFAULT_BUDGET
    max_files = int(budget.get("max_files", DEFAULT_BUDGET["max_files"]))
    max_lines = int(budget.get("max_lines", DEFAULT_BUDGET["max_lines"]))

    mod_cfg = topo.get("modules", {}).get(module, {})
    mod_paths = mod_cfg.get("paths") or []
    mod_exports = mod_cfg.get("exports") or []
    ignore_paths = topo.get("ignore_paths") or []

    out_of_module: list[str] = []
    touched_own_exports: list[str] = []
    for f in files:
        if any(match_glob(f, ig) for ig in ignore_paths):
            continue
        if mod_paths and not any(match_glob(f, mp) for mp in mod_paths):
            out_of_module.append(f)
        if mod_exports and any(match_glob(f, ex) for ex in mod_exports):
            touched_own_exports.append(f)

    violations: list[str] = []
    if len(files) > max_files:
        violations.append(f"Changed file count exceeds budget: {len(files)} > {max_files}")
    if total_lines > max_lines:
        violations.append(f"Changed line count exceeds budget: {total_lines} > {max_lines}")
    if out_of_module:
        violations.append(f"Modified files outside module '{module}' paths: {', '.join(out_of_module)}")
    if touched_own_exports:
        violations.append(
            f"Modified own public exports during consumer adaptation (anti-cascade guard): {', '.join(touched_own_exports)}"
        )

    return {
        "scope": scope_label,
        "file_count": len(files),
        "line_count": total_lines,
        "files": files,
        "max_files": max_files,
        "max_lines": max_lines,
        "out_of_module": out_of_module,
        "touched_own_exports": touched_own_exports,
        "violations": violations,
    }


# ---------------- Subcommands ----------------


def cmd_init(args: argparse.Namespace, repo_root: Path) -> int:
    topo = load_project_topology(repo_root)
    ucfg = load_user_config()

    project = getattr(args, "project", None) or topo.get("project") or ""
    server_url = getattr(args, "server", None) or topo.get("server_url") or ""
    token = getattr(args, "token", None) or ""
    author = getattr(args, "author", None) or ""
    module = getattr(args, "module", None) or ""

    if not args.non_interactive:
        if not project:
            project = input("Project name: ").strip()
        if not server_url:
            server_url = input("Shared Server URL (e.g. http://192.168.1.50:8787): ").strip()
        if not token:
            token = input("Project Token (X-Project-Token): ").strip()
        if not author:
            _, git_name = run_git(["config", "user.name"], repo_root)
            default_author = git_name or os.environ.get("USER", "")
            author = input(f"Your author name [{default_author}]: ").strip() or default_author
        if not module:
            known = sorted(topo.get("modules", {}).keys())
            hint = f" ({', '.join(known)})" if known else ""
            module = input(f"Your module(s), comma-separated for multiple{hint}: ").strip()

    if not project or not server_url or not token:
        print("Error: project, server_url, and token are all required.", file=sys.stderr)
        return 1

    modules = parse_modules_list(module)
    ucfg.setdefault("projects", {})[project] = {
        "server_url": server_url.rstrip("/"),
        "token": token,
        "author": author,
        "module": modules[0] if modules else "",
        "modules": modules,
    }
    ucfg["default_project"] = project
    save_user_config(ucfg)
    print(f"Saved local config to {USER_CONFIG_PATH} (project={project}, modules={','.join(modules) or '-'})")

    # Optionally configure git hooksPath if .githooks exists
    if args.install_hooks and (repo_root / ".githooks").is_dir():
        rc, _ = run_git(["config", "core.hooksPath", ".githooks"], repo_root)
        if rc == 0:
            print("Enabled universal repository Git hooks: core.hooksPath=.githooks")

    # Test connection
    cfg = resolve_runtime_config(repo_root, args)
    try:
        res = api_request(cfg, "GET", "/v1/ping", timeout=5.0)
        print(f"Server connectivity verified: {cfg['server_url']} (v{res.get('version')}, project={res.get('project')})")
    except Exception as e:
        print(f"Warning: config saved, but server ping failed: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_ping(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    res = api_request(cfg, "GET", "/v1/ping", timeout=5.0)
    print(json.dumps(res, ensure_ascii=False))
    return 0


def cmd_publish(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    if args.from_json:
        raw = sys.stdin.read() if args.from_json == "-" else Path(args.from_json).read_text(encoding="utf-8")
        payload = json.loads(raw)
    else:
        _, branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_root)
        _, commit_sha = run_git(["rev-parse", "--short", "HEAD"], repo_root)
        from_mod = args.from_module or infer_from_module_from_diff(repo_root, cfg["topology"], cfg["modules"])
        if not from_mod:
            raise RuntimeError("Specify --from <module> or configure default module(s) via `seam_cli.py init`.")
        to_mods = [m.strip() for m in (args.to or "").split(",") if m.strip()]
        refs = [r.strip() for r in (args.refs or "").split(",") if r.strip()]
        payload = {
            "from_module": from_mod,
            "to_modules": to_mods,
            "contract_key": args.key,
            "severity": args.severity,
            "stage": args.stage,
            "summary": args.summary,
            "before": args.before or "",
            "after": args.after or "",
            "action_required": args.action or "",
            "refs": refs,
            "branch": args.branch or branch,
            "target_branch": args.target_branch or cfg["topology"].get("default_target_branch", "main"),
            "commit_sha": args.commit or commit_sha,
            "author": cfg["author"],
        }

    # Client-side secret scanner
    secret_hits = check_secrets(
        [
            payload.get("summary", ""),
            payload.get("before", ""),
            payload.get("after", ""),
            payload.get("action_required", ""),
            " ".join(payload.get("refs") or []),
        ]
    )
    if secret_hits:
        print(f"Security guard blocked publish: suspected secrets detected ({', '.join(secret_hits)}). Redact and retry.", file=sys.stderr)
        return 2

    res = api_request(cfg, "POST", "/v1/notices", body=payload)
    n = res["notice"]
    record_local_marker(repo_root, "published", f"#{n['id']}:{n['contract_key']}")
    print(
        f"[{res['action'].upper()}] #{n['id']} (v{n['version']}) "
        f"[{n['severity'].upper()}][{n['stage'].upper()}] "
        f"{n['from_module']} -> {', '.join(n['to_modules']) or '(no subscribers)'}: {n['summary']}"
    )
    return 0


def cmd_inbox(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    mods = parse_modules_list(args.module) if args.module else cfg["modules"]
    if not mods:
        raise RuntimeError("Specify --module or configure module(s) via `seam_cli.py init`.")
    q: dict[str, str] = {
        "module": ",".join(mods),
        "format": args.format,
        "include_draft": "0" if args.active_only else "1",
        "include_additive": "1" if args.include_additive else "0",
    }
    if args.target_branch:
        q["target_branch"] = args.target_branch
    qs = urllib.parse.urlencode(q)
    if args.format == "compact":
        text = api_request(cfg, "GET", f"/v1/notices/inbox?{qs}", expect_text=True)
        if text.strip():
            print(text.strip())
    else:
        res = api_request(cfg, "GET", f"/v1/notices/inbox?{qs}")
        print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_show(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    res = api_request(cfg, "GET", f"/v1/notices/{args.notice_id}")
    n = res["notice"]

    # Local safety checks
    warnings: list[str] = []
    if n["stage"] == "draft":
        warnings.append("READ-ONLY heads-up (stage=draft): Do NOT modify any code based on this draft notice.")
    elif n.get("commit_sha"):
        # Only run git ancestor check when producer module lives in the same local repository (skip in multi-repo setups)
        same_repo = n["from_module"] in (cfg["topology"].get("modules") or {})
        if same_repo:
            rc, _ = run_git(["merge-base", "--is-ancestor", n["commit_sha"], "HEAD"], repo_root)
            if rc != 0:
                warnings.append(
                    f"Upstream commit {n['commit_sha']} is not yet in your local branch. Run git pull/merge before adapting."
                )
    _, st_out = run_git(["status", "--porcelain"], repo_root)
    if st_out.strip():
        warnings.append("Working tree has uncommitted changes; commit or stash first to keep adaptation isolated.")

    if args.json:
        n["_local_warnings"] = warnings
        print(json.dumps(n, indent=2, ensure_ascii=False))
        return 0

    print(f"=== Contract Notice #{n['id']} (v{n['version']}) ===")
    print(f"Severity: {n['severity'].upper()} | Stage: {n['stage'].upper()} | Key: {n['contract_key']}")
    print(f"Route:    {n['from_module']} -> {', '.join(n['to_modules'])}")
    print(f"Git:      branch={n['branch'] or '-'} | target={n['target_branch']} | commit={n['commit_sha'] or '-'} | by {n['author'] or '-'}")
    print(f"Summary:  {n['summary']}")
    print(f"Before:   {n['before'] or '-'}")
    print(f"After:    {n['after'] or '-'}")
    print(f"Action:   {n['action_required'] or '-'}")
    print(f"Refs:     {', '.join(n['refs']) or '-'}")
    if n.get("states"):
        st_str = ", ".join(f"{s['module']}:{s['status']}" + (f"({s['note']})" if s.get("note") else "") for s in n["states"])
        print(f"States:   {st_str}")
    for w in warnings:
        print(f"[WARNING] {w}")
    return 0


def cmd_ack(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    mod = args.module or cfg["module"]
    if not mod:
        raise RuntimeError("Specify --module or run `seam_cli.py init`.")

    if not args.no_diff_check:
        report = inspect_adaptation_diff(repo_root, cfg["topology"], mod)
        print(
            f"[Diff Guardrail] {report['scope']}: {report['file_count']} files / {report['line_count']} lines "
            f"(budget: {report['max_files']} files / {report['max_lines']} lines)"
        )
        filtered_violations = []
        for v in report["violations"]:
            if args.allow_cross_module and "outside module" in v:
                continue
            if args.allow_export_change and "public exports" in v:
                continue
            filtered_violations.append(v)
        if filtered_violations and not args.force:
            print("Guardrail blocked ACK due to potential over-editing:", file=sys.stderr)
            for v in filtered_violations:
                print(f"  - {v}", file=sys.stderr)
            print("Reduce edit scope, or re-run with `--force` after explicit developer review.", file=sys.stderr)
            return 3

    _, head_sha = run_git(["rev-parse", "--short", "HEAD"], repo_root)
    payload = {
        "module": mod,
        "target_branch": args.target_branch or cfg["topology"].get("default_target_branch", "main"),
        "note": args.note or "adapted",
        "adapt_commit": args.commit or head_sha,
        "author": cfg["author"],
    }
    res = api_request(cfg, "POST", f"/v1/notices/{args.notice_id}/ack", body=payload)
    print(f"[ACKED] Notice #{args.notice_id} marked acked (module={mod}, archived={res['notice']['archived']})")
    return 0


def cmd_dispute(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    mod = args.module or cfg["module"]
    if not mod:
        raise RuntimeError("Specify --module.")
    payload = {
        "module": mod,
        "target_branch": args.target_branch or cfg["topology"].get("default_target_branch", "main"),
        "note": args.reason,
        "author": cfg["author"],
    }
    api_request(cfg, "POST", f"/v1/notices/{args.notice_id}/dispute", body=payload)
    print(f"[DISPUTED] Notice #{args.notice_id} marked disputed for human alignment (reason: {args.reason})")
    return 0


def cmd_ignore(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    mod = args.module or cfg["module"]
    if not mod:
        raise RuntimeError("Specify --module.")
    payload = {
        "module": mod,
        "target_branch": args.target_branch or cfg["topology"].get("default_target_branch", "main"),
        "note": args.reason or "not applicable",
        "author": cfg["author"],
    }
    api_request(cfg, "POST", f"/v1/notices/{args.notice_id}/ignore", body=payload)
    print(f"[IGNORED] Notice #{args.notice_id} marked ignored (module={mod})")
    return 0


def cmd_retract(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    payload = {
        "reason": args.reason or "retracted by author",
        "author": cfg["author"],
    }
    api_request(cfg, "POST", f"/v1/notices/{args.notice_id}/retract", body=payload)
    print(f"[RETRACTED] Notice #{args.notice_id} retracted and archived (reason: {payload['reason']})")
    return 0


def cmd_promote(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    _, branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_root)
    _, sha = run_git(["rev-parse", "--short", "HEAD"], repo_root)
    payload: dict[str, Any] = {
        "target_branch": args.target_branch or cfg["topology"].get("default_target_branch", "main"),
        "commit_sha": args.commit or sha,
    }
    if args.notice_id:
        payload["notice_id"] = args.notice_id
    else:
        payload["branch"] = args.branch or branch
    res = api_request(cfg, "POST", "/v1/notices/promote", body=payload)
    print(f"[PROMOTED] Promoted {res.get('promoted_count', 0)} notice(s) to active")
    return 0


def cmd_history(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    q: dict[str, str] = {"limit": str(args.limit)}
    if args.from_module:
        q["from_module"] = args.from_module
    if args.to_module:
        q["to_module"] = args.to_module
    if args.days:
        q["days"] = str(args.days)
    if args.include_archived:
        q["include_archived"] = "1"
    res = api_request(cfg, "GET", "/v1/notices?" + urllib.parse.urlencode(q))
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    for n in res.get("notices", []):
        print(
            f"[#{n['id']}][{n['severity'].upper()}][{n['stage'].upper()}]"
            f"{'[ARCHIVED]' if n['archived'] else ''} "
            f"[{n['from_module']}->{','.join(n['to_modules'])}] {n['summary']} ({n['updated_at']})"
        )
    if not res.get("notices"):
        print("(no matching notices)")
    return 0


def cmd_prompt(args: argparse.Namespace, repo_root: Path) -> int:
    """Generate a compact copy-paste prompt with over-edit guardrails for ChatGPT / Grok web users."""
    cfg = resolve_runtime_config(repo_root, args)
    res = api_request(cfg, "GET", f"/v1/notices/{args.notice_id}")
    n = res["notice"]
    budget = cfg["topology"].get("adapt_budget") or DEFAULT_BUDGET
    guard_line = (
        "1. DRAFT notice (READ-ONLY): Do NOT edit any code; output risk analysis only."
        if n["stage"] == "draft"
        else "1. Read-only triage first: output an Impact & Modification Budget table (files, functions, estimated lines, Out-of-Scope) and wait for my approval before proposing edits."
    )
    prompt_text = "\n".join(
        [
            f"[Agent Seam #{n['id']} | {n['severity'].upper()} | {n['stage'].upper()}]",
            f"Producer: {n['from_module']} | Key: {n['contract_key']} | Commit: {n['commit_sha'] or '-'}",
            f"Summary: {n['summary']}",
            f"Before: {n['before'] or '-'}",
            f"After: {n['after'] or '-'}",
            f"Action: {n['action_required'] or '-'}",
            f"Refs: {', '.join(n['refs']) or '-'}",
            "",
            "[MANDATORY ANTI-OVER-EDITING GUARDRAILS]",
            guard_line,
            "2. Prioritize Client/Adapter/DTO boundary conversion; do NOT ripple renames into internal domain logic.",
            f"3. Keep edits within budget (<={budget['max_files']} files / <={budget['max_lines']} lines) and do NOT modify this module's own public exports.",
            "4. If adaptation is too costly or conflicts with business logic, do NOT force workarounds; explain the conflict so I can file a dispute.",
        ]
    )
    copied = copy_to_clipboard(prompt_text) if not args.no_copy else False
    print(prompt_text)
    if copied:
        print("\n(Copied to clipboard — paste directly into ChatGPT / Grok)", file=sys.stderr)
    return 0


def cmd_skip(args: argparse.Namespace, repo_root: Path) -> int:
    record_local_marker(repo_root, "skipped", args.reason or "no external contract impact")
    print(f"[SKIPPED] Recorded no-impact marker for current diff ({args.reason or 'no external contract impact'})")
    return 0


def cmd_module(args: argparse.Namespace, repo_root: Path) -> int:
    cfg = resolve_runtime_config(repo_root, args)
    topo = cfg["topology"]

    if args.mod_action == "list":
        res = api_request(cfg, "GET", "/v1/modules")
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0
        for m in res.get("modules", []):
            print(
                f"- {m['name']} [{m['status']}] "
                f"depends_on=[{', '.join(m['depends_on'])}] "
                f"subscribers=[{', '.join(m['subscribers'])}]"
            )
        if not res.get("modules"):
            print("(No registered modules on server yet; run `seam_cli.py module sync`)")
        return 0

    if args.mod_action == "sync":
        mods = list(topo.get("modules", {}).values())
        if not mods:
            print("Warning: no module definitions found (.agents/modules.json or .seam-module.json).", file=sys.stderr)
            return 1
        res = api_request(cfg, "POST", "/v1/modules/sync", body={"modules": mods})
        print(f"[SYNCED] Synced {len(res.get('synced', []))} module(s) to server: {', '.join(res.get('synced', []))}")
        return 0

    if args.mod_action == "register":
        mod_dir = (repo_root / args.dir).resolve()
        mod_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = mod_dir / ".seam-module.json"
        exports = [e.strip() for e in (args.exports or "").split(",") if e.strip()]
        depends_on = [d.strip() for d in (args.depends_on or "").split(",") if d.strip()]
        shared = [s.strip() for s in (args.shared_resources or "").split(",") if s.strip()]
        manifest = {
            "name": args.name,
            "status": "active",
            "exports": exports,
            "depends_on": depends_on,
            "shared_resources": shared,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote module manifest: {manifest_path.relative_to(repo_root)}")
        if not args.local_only:
            updated_topo = load_project_topology(repo_root)
            res = api_request(cfg, "POST", "/v1/modules/sync", body={"modules": [updated_topo["modules"][args.name]]})
            print(f"[REGISTERED] Module '{args.name}' registered on server with subscription cursor (depends_on={depends_on})")
        return 0

    if args.mod_action == "rename":
        res = api_request(
            cfg,
            "POST",
            "/v1/modules/rename",
            body={"old_name": args.old_name, "new_name": args.new_name},
        )
        print(f"[RENAMED] {res['old_name']} -> {res['new_name']} (subscriptions and unread states migrated)")
        return 0

    if args.mod_action == "archive":
        res = api_request(cfg, "POST", "/v1/modules/archive", body={"name": args.name})
        print(f"[ARCHIVED] Module '{res['archived']}' archived; routing disabled")
        return 0

    return 1


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--server", default=argparse.SUPPRESS, help="Override server URL")
    common.add_argument("--project", default=argparse.SUPPRESS, help="Override project name")
    common.add_argument("--token", default=argparse.SUPPRESS, help="Override project token")
    common.add_argument("--author", default=argparse.SUPPRESS, help="Override author name")

    p = argparse.ArgumentParser(prog="seam_cli.py", description="Agent Seam CLI", parents=[common])
    sub = p.add_subparsers(dest="cmd", required=True)

    # init
    sp = sub.add_parser("init", parents=[common], help="Initialize local developer config")
    sp.add_argument("--module", help="Module name(s), comma-separated for multiple (e.g. order,billing)")
    sp.add_argument("--install-hooks", action="store_true", help="Configure git core.hooksPath=.githooks")
    sp.add_argument("--non-interactive", action="store_true")

    # ping
    sub.add_parser("ping", parents=[common], help="Check server connectivity & auth")

    # publish
    sp = sub.add_parser("publish", parents=[common], help="Publish or update a contract change notice")
    sp.add_argument("--from", dest="from_module", help="Source module")
    sp.add_argument("--to", help="Comma-separated target modules (optional, auto-routed via subscriptions)")
    sp.add_argument("--key", help="Stable contract_key (e.g. api:POST:/v1/orders)")
    sp.add_argument("--severity", default="breaking", choices=["breaking", "behavior", "deprecation", "additive"])
    sp.add_argument("--stage", default="draft", choices=["draft", "active"])
    sp.add_argument("--summary", help="Concise 1-line summary (<=60 chars)")
    sp.add_argument("--before", default="", help="Before contract")
    sp.add_argument("--after", default="", help="After contract")
    sp.add_argument("--action", default="", help="Required action for consumers")
    sp.add_argument("--refs", default="", help="Comma-separated file:line refs")
    sp.add_argument("--branch", default="", help="Source git branch")
    sp.add_argument("--target-branch", default="", help="Target branch (default main)")
    sp.add_argument("--commit", default="", help="Commit SHA")
    sp.add_argument("--from-json", help="Read notice payload from JSON file or '-' for stdin")

    # inbox
    sp = sub.add_parser("inbox", parents=[common], help="Fetch unread notices for a module")
    sp.add_argument("--module", help="Target module")
    sp.add_argument("--format", default="compact", choices=["compact", "json"])
    sp.add_argument("--target-branch", default="")
    sp.add_argument("--active-only", action="store_true", help="Exclude draft notices")
    sp.add_argument("--include-additive", action="store_true", help="Include additive/deprecation notices")

    # show
    sp = sub.add_parser("show", parents=[common], help="Show full details of a notice + local safety checks")
    sp.add_argument("notice_id", type=int)
    sp.add_argument("--json", action="store_true")

    # ack
    sp = sub.add_parser("ack", parents=[common], help="Acknowledge adaptation (runs Diff Budget Guardrail first)")
    sp.add_argument("notice_id", type=int)
    sp.add_argument("--module", help="Consumer module")
    sp.add_argument("--target-branch", default="")
    sp.add_argument("--note", default="adapted")
    sp.add_argument("--commit", default="")
    sp.add_argument("--no-diff-check", action="store_true", help="Skip git diff budget check")
    sp.add_argument("--allow-cross-module", action="store_true")
    sp.add_argument("--allow-export-change", action="store_true")
    sp.add_argument("--force", action="store_true", help="Override guardrail after explicit human approval")

    # dispute
    sp = sub.add_parser("dispute", parents=[common], help="Mark a notice as disputed instead of forcing bad edits")
    sp.add_argument("notice_id", type=int)
    sp.add_argument("--module", help="Consumer module")
    sp.add_argument("--target-branch", default="")
    sp.add_argument("--reason", required=True, help="Conflict reason")

    # ignore
    sp = sub.add_parser("ignore", parents=[common], help="Mark a notice as not applicable")
    sp.add_argument("notice_id", type=int)
    sp.add_argument("--module", help="Consumer module")
    sp.add_argument("--target-branch", default="")
    sp.add_argument("--reason", default="not applicable")

    # retract
    sp = sub.add_parser("retract", parents=[common], help="Retract/withdraw a published notice (e.g. abandoned draft)")
    sp.add_argument("notice_id", type=int)
    sp.add_argument("--reason", default="retracted by author", help="Retraction reason")

    # promote
    sp = sub.add_parser("promote", parents=[common], help="Promote draft notices to active (for PR merge / CI)")
    sp.add_argument("--branch", default="", help="Feature branch to promote")
    sp.add_argument("--notice-id", type=int, default=0)
    sp.add_argument("--target-branch", default="")
    sp.add_argument("--commit", default="")

    # history
    sp = sub.add_parser("history", parents=[common], help="Query historical/active notices on demand")
    sp.add_argument("--from", dest="from_module", default="")
    sp.add_argument("--to", dest="to_module", default="")
    sp.add_argument("--days", type=int, default=0)
    sp.add_argument("--limit", type=int, default=30)
    sp.add_argument("--include-archived", action="store_true")
    sp.add_argument("--json", action="store_true")

    # prompt
    sp = sub.add_parser("prompt", parents=[common], help="Export compact guarded prompt for ChatGPT / Grok web UI")
    sp.add_argument("notice_id", type=int)
    sp.add_argument("--no-copy", action="store_true")

    # skip
    sp = sub.add_parser("skip", parents=[common], help="Record that current diff has no external contract impact")
    sp.add_argument("--reason", default="internal change only")

    # module
    mp = sub.add_parser("module", parents=[common], help="Manage dynamic module topology")
    msub = mp.add_subparsers(dest="mod_action", required=True)
    sp = msub.add_parser("list", parents=[common], help="List modules & dependency graph from server")
    sp.add_argument("--json", action="store_true")
    msub.add_parser("sync", parents=[common], help="Sync all repo module manifests to server")
    sp = msub.add_parser("register", parents=[common], help="Create .seam-module.json for a new module and register it")
    sp.add_argument("--name", required=True)
    sp.add_argument("--dir", required=True, help="Relative directory path of module (e.g. services/recommendation)")
    sp.add_argument("--exports", default="", help="Comma-separated export globs relative to module dir")
    sp.add_argument("--depends-on", default="", help="Comma-separated upstream module names")
    sp.add_argument("--shared-resources", default="", help="Comma-separated shared resource patterns")
    sp.add_argument("--local-only", action="store_true")
    sp = msub.add_parser("rename", parents=[common], help="Rename a module on server and migrate states")
    sp.add_argument("old_name")
    sp.add_argument("new_name")
    sp = msub.add_parser("archive", parents=[common], help="Archive a deprecated module")
    sp.add_argument("name")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    repo_root = find_repo_root()
    handlers = {
        "init": cmd_init,
        "ping": cmd_ping,
        "publish": cmd_publish,
        "inbox": cmd_inbox,
        "show": cmd_show,
        "ack": cmd_ack,
        "dispute": cmd_dispute,
        "ignore": cmd_ignore,
        "retract": cmd_retract,
        "promote": cmd_promote,
        "history": cmd_history,
        "prompt": cmd_prompt,
        "skip": cmd_skip,
        "module": cmd_module,
    }
    try:
        return handlers[args.cmd](args, repo_root)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
