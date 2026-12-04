#!/usr/bin/env python3
"""
Agent Seam Server — Zero-dependency lightweight cross-module contract bus.
Uses only Python 3 standard library (http.server + sqlite3).

Environment variables:
  SEAM_HOST               Bind host (default: 0.0.0.0)
  SEAM_PORT               Bind port (default: 8787)
  SEAM_DB_PATH            SQLite file path (default: ./data/agent_seam.db)
  SEAM_BOOTSTRAP_PROJECT  Optional default project name to bootstrap on startup
  SEAM_BOOTSTRAP_TOKEN    Optional token for bootstrap project (auto-generated if omitted)
  SEAM_ADMIN_TOKEN        Optional admin token for creating new projects via API
  SEAM_TTL_DAYS           Auto-archive TTL in days for inactive notices (default: 14)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

VERSION = "1.1.1"

HOST = os.environ.get("SEAM_HOST", "0.0.0.0")
PORT = int(os.environ.get("SEAM_PORT", "8787"))
DB_PATH = os.environ.get("SEAM_DB_PATH", str(Path(__file__).parent / "data" / "agent_seam.db"))
BOOTSTRAP_PROJECT = os.environ.get("SEAM_BOOTSTRAP_PROJECT", "").strip()
BOOTSTRAP_TOKEN = os.environ.get("SEAM_BOOTSTRAP_TOKEN", "").strip()
ADMIN_TOKEN = os.environ.get("SEAM_ADMIN_TOKEN", "").strip()
TTL_DAYS = int(os.environ.get("SEAM_TTL_DAYS", "14"))

VALID_SEVERITIES = {"breaking", "behavior", "deprecation", "additive"}
NOTIFY_SEVERITIES = {"breaking", "behavior"}
VALID_STAGES = {"draft", "active"}
VALID_STATES = {"unread", "acked", "disputed", "ignored"}

MAX_BODY_BYTES = 64 * 1024  # 64KB hard cap per request
MAX_SUMMARY_LEN = 200
MAX_FIELD_LEN = 600


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get_conn(db_path: str = DB_PATH) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(db_path: str = DB_PATH) -> tuple[str | None, str | None]:
    """Initialize tables and optional bootstrap project. Returns (project, plaintext_token_if_generated)."""
    conn = get_conn(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                name TEXT PRIMARY KEY,
                token_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS modules (
                project TEXT NOT NULL,
                name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                aliases_json TEXT NOT NULL DEFAULT '[]',
                paths_json TEXT NOT NULL DEFAULT '[]',
                exports_json TEXT NOT NULL DEFAULT '[]',
                depends_on_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (project, name)
            );

            CREATE TABLE IF NOT EXISTS subscriptions (
                project TEXT NOT NULL,
                consumer_module TEXT NOT NULL,
                producer_module TEXT NOT NULL,
                subscribed_at TEXT NOT NULL,
                PRIMARY KEY (project, consumer_module, producer_module)
            );

            CREATE TABLE IF NOT EXISTS notices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                contract_key TEXT NOT NULL,
                from_module TEXT NOT NULL,
                to_modules_json TEXT NOT NULL DEFAULT '[]',
                severity TEXT NOT NULL,
                stage TEXT NOT NULL DEFAULT 'draft',
                summary TEXT NOT NULL,
                before_text TEXT NOT NULL DEFAULT '',
                after_text TEXT NOT NULL DEFAULT '',
                action_required TEXT NOT NULL DEFAULT '',
                refs_json TEXT NOT NULL DEFAULT '[]',
                branch TEXT NOT NULL DEFAULT '',
                target_branch TEXT NOT NULL DEFAULT 'main',
                commit_sha TEXT NOT NULL DEFAULT '',
                author TEXT NOT NULL DEFAULT '',
                version INTEGER NOT NULL DEFAULT 1,
                archived INTEGER NOT NULL DEFAULT 0,
                retracted INTEGER NOT NULL DEFAULT 0,
                retract_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_notices_lookup
                ON notices(project, contract_key, branch, archived);

            CREATE INDEX IF NOT EXISTS idx_notices_project_stage
                ON notices(project, archived, stage, updated_at);

            CREATE TABLE IF NOT EXISTS notice_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                notice_id INTEGER NOT NULL,
                version INTEGER NOT NULL,
                snapshot_json TEXT NOT NULL,
                archived_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notice_states (
                notice_id INTEGER NOT NULL,
                module TEXT NOT NULL,
                target_branch TEXT NOT NULL DEFAULT 'main',
                status TEXT NOT NULL DEFAULT 'unread',
                note TEXT NOT NULL DEFAULT '',
                adapt_commit TEXT NOT NULL DEFAULT '',
                updated_by TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (notice_id, module, target_branch)
            );
            """
        )
        conn.commit()

        # Backward-compatible schema migration for existing v1.0 SQLite databases
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(notices)").fetchall()}
        if "retracted" not in cols:
            conn.execute("ALTER TABLE notices ADD COLUMN retracted INTEGER NOT NULL DEFAULT 0")
        if "retract_reason" not in cols:
            conn.execute("ALTER TABLE notices ADD COLUMN retract_reason TEXT NOT NULL DEFAULT ''")
        conn.commit()

        generated_token: str | None = None
        boot_proj = BOOTSTRAP_PROJECT
        if boot_proj:
            row = conn.execute("SELECT name FROM projects WHERE name = ?", (boot_proj,)).fetchone()
            if not row:
                tok = BOOTSTRAP_TOKEN or f"seam_{secrets.token_urlsafe(24)}"
                if not BOOTSTRAP_TOKEN:
                    generated_token = tok
                conn.execute(
                    "INSERT INTO projects(name, token_hash, created_at) VALUES(?, ?, ?)",
                    (boot_proj, hash_token(tok), utc_now()),
                )
                conn.commit()
            return boot_proj, generated_token
        return None, None
    finally:
        conn.close()


def archive_expired_notices(conn: sqlite3.Connection, project: str) -> None:
    if TTL_DAYS <= 0:
        return
    cutoff = (datetime.now(timezone.utc) - timedelta(days=TTL_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Archive notices older than TTL that have no disputed states
    conn.execute(
        """
        UPDATE notices
        SET archived = 1
        WHERE project = ?
          AND archived = 0
          AND updated_at < ?
          AND id NOT IN (
              SELECT DISTINCT notice_id FROM notice_states WHERE status = 'disputed'
          )
        """,
        (project, cutoff),
    )


def resolve_module_name(conn: sqlite3.Connection, project: str, name: str) -> str:
    """Resolve an alias to the canonical module name if registered."""
    row = conn.execute(
        "SELECT name FROM modules WHERE project = ? AND name = ?",
        (project, name),
    ).fetchone()
    if row:
        return row["name"]
    rows = conn.execute(
        "SELECT name, aliases_json FROM modules WHERE project = ? AND status = 'active'",
        (project,),
    ).fetchall()
    for r in rows:
        aliases = json.loads(r["aliases_json"] or "[]")
        if name in aliases:
            return r["name"]
    return name


def serialize_notice(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    states_rows = conn.execute(
        """
        SELECT module, target_branch, status, note, adapt_commit, updated_by, updated_at
        FROM notice_states
        WHERE notice_id = ?
        ORDER BY module, target_branch
        """,
        (row["id"],),
    ).fetchall()
    states = [dict(s) for s in states_rows]
    status_by_module = {s["module"]: s["status"] for s in states}
    return {
        "id": row["id"],
        "project": row["project"],
        "contract_key": row["contract_key"],
        "from_module": row["from_module"],
        "to_modules": json.loads(row["to_modules_json"] or "[]"),
        "severity": row["severity"],
        "stage": row["stage"],
        "summary": row["summary"],
        "before": row["before_text"],
        "after": row["after_text"],
        "action_required": row["action_required"],
        "refs": json.loads(row["refs_json"] or "[]"),
        "branch": row["branch"],
        "target_branch": row["target_branch"],
        "commit_sha": row["commit_sha"],
        "author": row["author"],
        "version": row["version"],
        "archived": bool(row["archived"]),
        "retracted": bool(row["retracted"]) if "retracted" in row.keys() else False,
        "retract_reason": row["retract_reason"] if "retract_reason" in row.keys() else "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "status_by_module": status_by_module,
        "states": states,
    }


def format_compact_line(n: dict[str, Any], state_status: str = "unread") -> str:
    if n.get("_disputed_by"):
        by = n["_disputed_by"]
        reason = n.get("_dispute_note", "")
        reason_s = f" (reason: {reason})" if reason else ""
        return f"[#{n['id']}][DISPUTED-BY:{by}][{n['from_module']}->{by}] {n['summary']}{reason_s}"
    sev = n["severity"].upper()
    stg = n["stage"].upper()
    st_tag = f"[{state_status.upper()}]" if state_status != "unread" else ""
    to_mod = n.get("_inbox_module", ",".join(n["to_modules"]))
    return (
        f"[#{n['id']}][{sev}][{stg}]{st_tag}[{n['from_module']}->{to_mod}] "
        f"{n['summary']} (key: {n['contract_key']}, v{n['version']})"
    )


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Agent Seam Dashboard</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --muted:#94a3b8; --text:#f1f5f9; --border:#334155; --accent:#38bdf8; --red:#f87171; --amber:#fbbf24; --green:#34d399; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:ui-sans-serif,system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }
  header { padding:16px 24px; border-bottom:1px solid var(--border); display:flex; flex-wrap:wrap; gap:12px; align-items:center; justify-content:space-between; }
  h1 { font-size:18px; margin:0; }
  main { max-width:1100px; margin:20px auto; padding:0 16px 48px; }
  .bar, .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px 16px; margin-bottom:14px; }
  .row { display:flex; flex-wrap:wrap; gap:10px; align-items:center; }
  input, select, textarea, button { background:#0b1220; color:var(--text); border:1px solid var(--border); border-radius:6px; padding:7px 10px; font-size:13px; }
  button { cursor:pointer; background:#0284c7; border-color:#0284c7; font-weight:600; }
  button.sec { background:transparent; border-color:var(--border); color:var(--text); }
  button.danger { background:#991b1b; border-color:#991b1b; }
  .tag { display:inline-block; padding:2px 7px; border-radius:999px; font-size:11px; font-weight:700; text-transform:uppercase; margin-right:5px; }
  .sev-breaking { background:rgba(248,113,113,.2); color:var(--red); }
  .sev-behavior { background:rgba(251,191,36,.2); color:var(--amber); }
  .sev-deprecation { background:rgba(148,163,184,.2); color:var(--muted); }
  .sev-additive { background:rgba(52,211,153,.2); color:var(--green); }
  .stg-draft { border:1px dashed var(--amber); color:var(--amber); }
  .stg-active { background:rgba(56,189,248,.18); color:var(--accent); }
  .st-disputed { background:rgba(248,113,113,.3); color:#fecaca; }
  .st-acked { background:rgba(52,211,153,.2); color:var(--green); }
  .st-unread { background:rgba(251,191,36,.2); color:var(--amber); }
  .meta { font-size:12px; color:var(--muted); margin-top:4px; }
  .diff { display:grid; grid-template-columns:1fr 1fr; gap:10px; margin-top:10px; }
  .box { background:#0b1220; border:1px solid var(--border); border-radius:6px; padding:8px 10px; font-size:12px; white-space:pre-wrap; }
  .tabs { display:flex; gap:8px; margin-bottom:14px; }
  .tabs button.active { background:#0284c7; border-color:#0284c7; }
  .hidden { display:none; }
  .toast { position:fixed; bottom:20px; right:20px; background:#0284c7; color:#fff; padding:10px 14px; border-radius:8px; font-size:13px; display:none; }
  @media (max-width:720px){ .diff { grid-template-columns:1fr; } }
</style>
</head>
<body>
<header>
  <h1>Agent Seam Bus</h1>
  <div class="row">
    <input id="proj" placeholder="Project" style="width:140px" />
    <input id="tok" type="password" placeholder="X-Project-Token" style="width:200px" />
    <button onclick="saveAuth()">Connect / Refresh</button>
  </div>
</header>
<main>
  <div class="tabs">
    <button id="t-notices" class="active" onclick="showTab('notices')">Notices</button>
    <button id="t-publish" class="sec" onclick="showTab('publish')">+ Publish Notice</button>
    <button id="t-modules" class="sec" onclick="showTab('modules')">Module Graph</button>
  </div>

  <section id="sec-notices">
    <div class="bar row">
      <input id="f-mod" placeholder="Filter target module (e.g. billing)" />
      <select id="f-stage"><option value="">All stages</option><option value="active">active</option><option value="draft">draft</option></select>
      <select id="f-sev"><option value="">All severities</option><option value="breaking">breaking</option><option value="behavior">behavior</option><option value="deprecation">deprecation</option><option value="additive">additive</option></select>
      <label style="font-size:12px;color:var(--muted)"><input type="checkbox" id="f-arch" /> Include archived</label>
      <button class="sec" onclick="loadNotices()">Search</button>
    </div>
    <div id="list"></div>
  </section>

  <section id="sec-publish" class="hidden">
    <div class="card">
      <h3 style="margin-top:0">Publish Cross-Module Contract Notice (Web AI Friendly)</h3>
      <div class="row" style="margin-bottom:8px">
        <input id="p-from" placeholder="Source module (from_module)*" />
        <input id="p-to" placeholder="Target modules CSV (optional, auto-routed)" style="width:280px" />
        <input id="p-key" placeholder="contract_key* (e.g. api:POST:/v1/orders)" style="width:260px" />
      </div>
      <div class="row" style="margin-bottom:8px">
        <select id="p-sev"><option value="breaking">breaking</option><option value="behavior">behavior</option><option value="deprecation">deprecation</option><option value="additive">additive</option></select>
        <select id="p-stage"><option value="draft">draft (heads-up)</option><option value="active">active (merged)</option></select>
        <input id="p-branch" placeholder="Branch (e.g. feat/order)" />
        <input id="p-author" placeholder="Author" />
      </div>
      <div style="margin-bottom:8px"><input id="p-sum" placeholder="One-line summary (<=60 chars)*" style="width:100%" /></div>
      <div class="diff" style="margin-bottom:8px">
        <textarea id="p-before" rows="3" placeholder="Before (previous contract)"></textarea>
        <textarea id="p-after" rows="3" placeholder="After (new contract)"></textarea>
      </div>
      <div style="margin-bottom:8px"><textarea id="p-act" rows="2" style="width:100%" placeholder="Minimal adaptation action required by consumers"></textarea></div>
      <div class="row">
        <input id="p-refs" placeholder="Code refs CSV (e.g. api/order.py:42)" style="flex:1" />
        <button onclick="publishNotice()">Publish</button>
      </div>
    </div>
  </section>

  <section id="sec-modules" class="hidden">
    <div id="mod-list"></div>
  </section>
</main>
<div id="toast" class="toast"></div>
<script>
const $ = id => document.getElementById(id);
function toast(msg){ const t=$('toast'); t.textContent=msg; t.style.display='block'; setTimeout(()=>t.style.display='none',2200); }
function headers(){ return {'Content-Type':'application/json','X-Project':$('proj').value.trim(),'X-Project-Token':$('tok').value.trim()}; }
function saveAuth(){
  localStorage.setItem('seam_proj', $('proj').value.trim());
  localStorage.setItem('seam_tok', $('tok').value.trim());
  loadNotices(); loadModules();
}
function showTab(name){
  ['notices','publish','modules'].forEach(k=>{
    $('sec-'+k).classList.toggle('hidden', k!==name);
    $('t-'+k).className = k===name ? 'active' : 'sec';
  });
  if(name==='modules') loadModules();
}
function esc(s){ return String(s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
async function api(path, opts={}){
  const r = await fetch(path, {headers:headers(), ...opts});
  const data = await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(data.error || ('HTTP '+r.status));
  return data;
}
async function loadNotices(){
  if(!$('proj').value || !$('tok').value) return;
  const q = new URLSearchParams();
  if($('f-mod').value) q.set('to_module', $('f-mod').value.trim());
  if($('f-stage').value) q.set('stage', $('f-stage').value);
  if($('f-sev').value) q.set('severity', $('f-sev').value);
  if($('f-arch').checked) q.set('include_archived', '1');
  try{
    const res = await api('/v1/notices?'+q.toString());
    const el = $('list');
    if(!res.notices.length){ el.innerHTML='<div class="card" style="color:var(--muted)">No matching contract notices.</div>'; return; }
    el.innerHTML = res.notices.map(n=>{
      const states = (n.states||[]).map(s=>`<span class="tag st-${esc(s.status)}">${esc(s.module)}:${esc(s.status)}${s.note?' ('+esc(s.note)+')':''}</span>`).join('');
      return `<div class="card">
        <div class="row" style="justify-content:space-between">
          <div>
            <span class="tag sev-${esc(n.severity)}">${esc(n.severity)}</span>
            <span class="tag stg-${esc(n.stage)}">${esc(n.stage)}</span>
            <strong>#${n.id} ${esc(n.summary)}</strong>
          </div>
          <div class="row">
            <button class="sec" onclick='copyPrompt(${JSON.stringify(n)})'>Copy AI Guarded Prompt</button>
          </div>
        </div>
        <div class="meta">${esc(n.from_module)} -> ${esc((n.to_modules||[]).join(', '))} | key: <code>${esc(n.contract_key)}</code> | v${n.version} | branch: ${esc(n.branch||'-')} | by ${esc(n.author||'-')} | ${esc(n.updated_at)}</div>
        <div class="diff">
          <div class="box"><strong>Before:</strong>\n${esc(n.before||'-')}</div>
          <div class="box"><strong>After:</strong>\n${esc(n.after||'-')}</div>
        </div>
        <div class="meta" style="margin-top:8px"><strong>Action:</strong> ${esc(n.action_required||'-')} | <strong>Refs:</strong> ${esc((n.refs||[]).join(', '))}</div>
        <div style="margin-top:8px">${states || '<span class="meta">No consumer states</span>'}</div>
      </div>`;
    }).join('');
  }catch(e){ toast('Failed to load: '+e.message); }
}
function copyPrompt(n){
  const p = [
    `[Agent Seam #${n.id} | ${n.severity.toUpperCase()} | ${n.stage.toUpperCase()}]`,
    `Producer: ${n.from_module} | Key: ${n.contract_key}`,
    `Summary: ${n.summary}`,
    `Before: ${n.before}`,
    `After: ${n.after}`,
    `Action: ${n.action_required}`,
    `Refs: ${(n.refs||[]).join(', ')}`,
    ``,
    `[MANDATORY ANTI-OVER-EDITING GUARDRAILS]`,
    n.stage==='draft' ? `1. DRAFT notice (READ-ONLY): Do NOT edit any code; provide risk analysis only.` : `1. Read-only triage first: output an Impact & Modification Budget table (files, functions, estimated lines, Out-of-Scope) and wait for my approval before proposing edits.`,
    `2. Prioritize Client/Adapter/DTO boundary conversion; do NOT ripple renames into internal domain logic.`,
    `3. Keep edits minimal (<=5 files / <=100 lines) and do NOT alter this module's own public exports.`
  ].join('\n');
  navigator.clipboard.writeText(p).then(()=>toast('Copied guarded AI prompt to clipboard'));
}
async function publishNotice(){
  try{
    const body = {
      from_module: $('p-from').value.trim(),
      to_modules: $('p-to').value.split(',').map(s=>s.trim()).filter(Boolean),
      contract_key: $('p-key').value.trim(),
      severity: $('p-sev').value,
      stage: $('p-stage').value,
      branch: $('p-branch').value.trim(),
      author: $('p-author').value.trim(),
      summary: $('p-sum').value.trim(),
      before: $('p-before').value.trim(),
      after: $('p-after').value.trim(),
      action_required: $('p-act').value.trim(),
      refs: $('p-refs').value.split(',').map(s=>s.trim()).filter(Boolean)
    };
    const res = await api('/v1/notices', {method:'POST', body:JSON.stringify(body)});
    toast('Published #' + res.notice.id);
    showTab('notices'); loadNotices();
  }catch(e){ toast('Publish failed: '+e.message); }
}
async function loadModules(){
  if(!$('proj').value || !$('tok').value) return;
  try{
    const res = await api('/v1/modules');
    const el = $('mod-list');
    if(!res.modules.length){ el.innerHTML='<div class="card" style="color:var(--muted)">No modules synced yet (run seam_cli.py module sync).</div>'; return; }
    el.innerHTML = res.modules.map(m=>`<div class="card">
      <strong>${esc(m.name)}</strong> <span class="tag stg-${m.status==='active'?'active':'draft'}">${esc(m.status)}</span>
      <div class="meta">depends_on: ${esc((m.depends_on||[]).join(', ')||'-')}</div>
      <div class="meta">subscribers: ${esc((m.subscribers||[]).join(', ')||'-')}</div>
      <div class="meta">exports: ${esc((m.exports||[]).join(', ')||'-')}</div>
    </div>`).join('');
  }catch(e){ toast('Failed to load modules: '+e.message); }
}
$('proj').value = localStorage.getItem('seam_proj') || '';
$('tok').value = localStorage.getItem('seam_tok') || '';
if($('proj').value && $('tok').value) loadNotices();
</script>
</body>
</html>
"""


class AgentSeamHandler(BaseHTTPRequestHandler):
    db_path: str = DB_PATH

    def address_string(self) -> str:
        # Avoid slow reverse DNS lookups on internal networks
        return self.client_address[0]

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[{utc_now()}] {self.address_string()} {fmt % args}\n")

    def _send_json(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_text(self, code: int, text: str, content_type: str = "text/plain; charset=utf-8") -> None:
        raw = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise ValueError(f"Payload too large (max {MAX_BODY_BYTES} bytes)")
        body = self.rfile.read(length)
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _authenticate(self, conn: sqlite3.Connection) -> str | None:
        project = (self.headers.get("X-Project") or "").strip()
        token = (self.headers.get("X-Project-Token") or "").strip()
        if not project or not token:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Missing X-Project or X-Project-Token header"})
            return None
        row = conn.execute("SELECT token_hash FROM projects WHERE name = ?", (project,)).fetchone()
        if not row or not hmac.compare_digest(row["token_hash"], hash_token(token)):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid project or token"})
            return None
        return project

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/":
            self._send_text(HTTPStatus.OK, DASHBOARD_HTML, "text/html; charset=utf-8")
            return
        if path == "/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "version": VERSION})
            return

        conn = get_conn(self.db_path)
        try:
            project = self._authenticate(conn)
            if not project:
                return
            archive_expired_notices(conn, project)
            conn.commit()

            if path == "/v1/ping":
                self._send_json(HTTPStatus.OK, {"ok": True, "project": project, "version": VERSION})
                return

            if path == "/v1/modules":
                self._handle_list_modules(conn, project)
                return

            if path == "/v1/notices/inbox":
                self._handle_inbox(conn, project, qs)
                return

            if path == "/v1/notices":
                self._handle_list_notices(conn, project, qs)
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 3 and parts[0] == "v1" and parts[1] == "notices" and parts[2].isdigit():
                self._handle_get_notice(conn, project, int(parts[2]))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})
        except ValueError as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Server error: {e}"})
        finally:
            conn.close()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        conn = get_conn(self.db_path)
        try:
            # Admin endpoint to provision new project
            if path == "/v1/admin/projects":
                self._handle_create_project(conn)
                return

            project = self._authenticate(conn)
            if not project:
                return

            if path == "/v1/modules/sync":
                self._handle_sync_modules(conn, project)
                return
            if path == "/v1/modules/rename":
                self._handle_rename_module(conn, project)
                return
            if path == "/v1/modules/archive":
                self._handle_archive_module(conn, project)
                return
            if path == "/v1/notices":
                self._handle_publish_notice(conn, project)
                return
            if path == "/v1/notices/promote":
                self._handle_promote_notices(conn, project)
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "notices" and parts[2].isdigit():
                notice_id = int(parts[2])
                action = parts[3]
                if action in {"ack", "dispute", "ignore"}:
                    status_map = {"ack": "acked", "dispute": "disputed", "ignore": "ignored"}
                    self._handle_update_state(conn, project, notice_id, status_map[action])
                    return
                if action == "retract":
                    self._handle_retract_notice(conn, project, notice_id)
                    return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})
        except ValueError as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Server error: {e}"})
        finally:
            conn.close()

    def _handle_create_project(self, conn: sqlite3.Connection) -> None:
        if not ADMIN_TOKEN:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Admin API disabled (SEAM_ADMIN_TOKEN not set)"})
            return
        hdr = (self.headers.get("X-Admin-Token") or "").strip()
        if not hmac.compare_digest(hdr, ADMIN_TOKEN):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid X-Admin-Token"})
            return
        data = self._read_json()
        name = str(data.get("project", "")).strip()
        if not name:
            raise ValueError("Missing 'project'")
        tok = str(data.get("token", "")).strip() or f"seam_{secrets.token_urlsafe(24)}"
        conn.execute(
            "INSERT OR REPLACE INTO projects(name, token_hash, created_at) VALUES(?, ?, ?)",
            (name, hash_token(tok), utc_now()),
        )
        conn.commit()
        self._send_json(HTTPStatus.CREATED, {"project": name, "token": tok})

    def _handle_list_modules(self, conn: sqlite3.Connection, project: str) -> None:
        rows = conn.execute(
            "SELECT * FROM modules WHERE project = ? ORDER BY status, name",
            (project,),
        ).fetchall()
        subs = conn.execute(
            "SELECT consumer_module, producer_module, subscribed_at FROM subscriptions WHERE project = ?",
            (project,),
        ).fetchall()
        subscribers_map: dict[str, list[str]] = {}
        for s in subs:
            subscribers_map.setdefault(s["producer_module"], []).append(s["consumer_module"])

        modules = []
        for r in rows:
            modules.append(
                {
                    "name": r["name"],
                    "status": r["status"],
                    "aliases": json.loads(r["aliases_json"] or "[]"),
                    "paths": json.loads(r["paths_json"] or "[]"),
                    "exports": json.loads(r["exports_json"] or "[]"),
                    "depends_on": json.loads(r["depends_on_json"] or "[]"),
                    "subscribers": sorted(set(subscribers_map.get(r["name"], []))),
                    "updated_at": r["updated_at"],
                }
            )
        self._send_json(HTTPStatus.OK, {"project": project, "modules": modules})

    def _handle_sync_modules(self, conn: sqlite3.Connection, project: str) -> None:
        data = self._read_json()
        mod_list = data.get("modules")
        if not isinstance(mod_list, list):
            raise ValueError("'modules' must be a list")
        now = utc_now()
        synced: list[str] = []

        for m in mod_list:
            if not isinstance(m, dict) or not m.get("name"):
                raise ValueError("Each module must be an object with 'name'")
            name = str(m["name"]).strip()
            status = str(m.get("status", "active")).strip() or "active"
            aliases = [str(x).strip() for x in m.get("aliases", []) if str(x).strip()]
            paths = [str(x).strip() for x in m.get("paths", []) if str(x).strip()]
            exports = [str(x).strip() for x in m.get("exports", []) if str(x).strip()]
            depends_on = [str(x).strip() for x in m.get("depends_on", []) if str(x).strip() and str(x).strip() != name]

            conn.execute(
                """
                INSERT INTO modules(project, name, status, aliases_json, paths_json, exports_json, depends_on_json, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project, name) DO UPDATE SET
                    status=excluded.status,
                    aliases_json=excluded.aliases_json,
                    paths_json=excluded.paths_json,
                    exports_json=excluded.exports_json,
                    depends_on_json=excluded.depends_on_json,
                    updated_at=excluded.updated_at
                """,
                (
                    project,
                    name,
                    status,
                    json.dumps(aliases, ensure_ascii=False),
                    json.dumps(paths, ensure_ascii=False),
                    json.dumps(exports, ensure_ascii=False),
                    json.dumps(depends_on, ensure_ascii=False),
                    now,
                ),
            )

            # Update subscriptions while preserving existing subscribed_at cursors
            if status == "active":
                existing = {
                    r["producer_module"]
                    for r in conn.execute(
                        "SELECT producer_module FROM subscriptions WHERE project = ? AND consumer_module = ?",
                        (project, name),
                    ).fetchall()
                }
                desired = set(depends_on)
                for to_add in desired - existing:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO subscriptions(project, consumer_module, producer_module, subscribed_at)
                        VALUES(?, ?, ?, ?)
                        """,
                        (project, name, to_add, now),
                    )
                for to_del in existing - desired:
                    conn.execute(
                        "DELETE FROM subscriptions WHERE project = ? AND consumer_module = ? AND producer_module = ?",
                        (project, name, to_del),
                    )
                # Optional backward compatibility: if consumed_by is explicitly provided
                for consumer in m.get("consumed_by", []) or []:
                    c = str(consumer).strip()
                    if c and c != name:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO subscriptions(project, consumer_module, producer_module, subscribed_at)
                            VALUES(?, ?, ?, ?)
                            """,
                            (project, c, name, now),
                        )
            else:
                conn.execute(
                    "DELETE FROM subscriptions WHERE project = ? AND consumer_module = ?",
                    (project, name),
                )
            synced.append(name)

        conn.commit()
        self._send_json(HTTPStatus.OK, {"ok": True, "synced": synced})

    def _handle_rename_module(self, conn: sqlite3.Connection, project: str) -> None:
        data = self._read_json()
        old_name = str(data.get("old_name", "")).strip()
        new_name = str(data.get("new_name", "")).strip()
        if not old_name or not new_name or old_name == new_name:
            raise ValueError("Provide distinct 'old_name' and 'new_name'")
        now = utc_now()
        row = conn.execute(
            "SELECT * FROM modules WHERE project = ? AND name = ?",
            (project, old_name),
        ).fetchone()
        if row:
            aliases = json.loads(row["aliases_json"] or "[]")
            if old_name not in aliases:
                aliases.append(old_name)
            conn.execute(
                """
                INSERT OR REPLACE INTO modules(project, name, status, aliases_json, paths_json, exports_json, depends_on_json, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project,
                    new_name,
                    row["status"],
                    json.dumps(aliases, ensure_ascii=False),
                    row["paths_json"],
                    row["exports_json"],
                    row["depends_on_json"],
                    now,
                ),
            )
            conn.execute("DELETE FROM modules WHERE project = ? AND name = ?", (project, old_name))

        # Migrate subscriptions and unread/disputed notice states
        conn.execute(
            "UPDATE OR IGNORE subscriptions SET consumer_module = ? WHERE project = ? AND consumer_module = ?",
            (new_name, project, old_name),
        )
        conn.execute(
            "UPDATE OR IGNORE subscriptions SET producer_module = ? WHERE project = ? AND producer_module = ?",
            (new_name, project, old_name),
        )
        conn.execute(
            """
            UPDATE OR IGNORE notice_states
            SET module = ?, updated_at = ?
            WHERE module = ?
              AND notice_id IN (SELECT id FROM notices WHERE project = ?)
            """,
            (new_name, now, old_name, project),
        )
        conn.commit()
        self._send_json(HTTPStatus.OK, {"ok": True, "old_name": old_name, "new_name": new_name})

    def _handle_archive_module(self, conn: sqlite3.Connection, project: str) -> None:
        data = self._read_json()
        name = str(data.get("name", "")).strip()
        if not name:
            raise ValueError("Missing 'name'")
        now = utc_now()
        conn.execute(
            "UPDATE modules SET status = 'archived', updated_at = ? WHERE project = ? AND name = ?",
            (now, project, name),
        )
        conn.execute(
            "DELETE FROM subscriptions WHERE project = ? AND consumer_module = ?",
            (project, name),
        )
        conn.execute(
            """
            UPDATE notice_states
            SET status = 'ignored', note = 'module archived', updated_at = ?
            WHERE module = ? AND status = 'unread'
              AND notice_id IN (SELECT id FROM notices WHERE project = ?)
            """,
            (now, name, project),
        )
        conn.commit()
        self._send_json(HTTPStatus.OK, {"ok": True, "archived": name})

    def _handle_publish_notice(self, conn: sqlite3.Connection, project: str) -> None:
        data = self._read_json()
        from_module = resolve_module_name(conn, project, str(data.get("from_module", "")).strip())
        contract_key = str(data.get("contract_key", "")).strip()
        severity = str(data.get("severity", "breaking")).strip().lower()
        stage = str(data.get("stage", "draft")).strip().lower()
        summary = str(data.get("summary", "")).strip()
        before_text = str(data.get("before", "")).strip()
        after_text = str(data.get("after", "")).strip()
        action_required = str(data.get("action_required", "")).strip()
        branch = str(data.get("branch", "")).strip()
        target_branch = str(data.get("target_branch", "main")).strip() or "main"
        commit_sha = str(data.get("commit_sha", "")).strip()
        author = str(data.get("author", "")).strip()
        refs = [str(x).strip() for x in (data.get("refs") or []) if str(x).strip()]

        if not from_module or not contract_key or not summary:
            raise ValueError("Required fields: from_module, contract_key, summary")
        if severity not in VALID_SEVERITIES:
            raise ValueError(f"Invalid severity '{severity}', expected one of {sorted(VALID_SEVERITIES)}")
        if stage not in VALID_STAGES:
            raise ValueError(f"Invalid stage '{stage}', expected one of {sorted(VALID_STAGES)}")
        if len(summary) > MAX_SUMMARY_LEN:
            raise ValueError(f"summary too long ({len(summary)} > {MAX_SUMMARY_LEN} chars); keep it concise")
        for fname, val in (("before", before_text), ("after", after_text), ("action_required", action_required)):
            if len(val) > MAX_FIELD_LEN:
                raise ValueError(f"{fname} too long ({len(val)} > {MAX_FIELD_LEN} chars); avoid pasting raw code")

        # Determine routed consumers: explicit to_modules + subscribed active modules
        explicit_to = [
            resolve_module_name(conn, project, str(m).strip())
            for m in (data.get("to_modules") or [])
            if str(m).strip()
        ]
        sub_rows = conn.execute(
            """
            SELECT s.consumer_module
            FROM subscriptions s
            LEFT JOIN modules m ON m.project = s.project AND m.name = s.consumer_module
            WHERE s.project = ? AND s.producer_module = ? AND COALESCE(m.status, 'active') = 'active'
            """,
            (project, from_module),
        ).fetchall()
        routed = sorted({m for m in explicit_to + [r["consumer_module"] for r in sub_rows] if m and m != from_module})

        now = utc_now()
        existing = conn.execute(
            """
            SELECT * FROM notices
            WHERE project = ? AND contract_key = ? AND branch = ? AND archived = 0
            ORDER BY id DESC LIMIT 1
            """,
            (project, contract_key, branch),
        ).fetchone()

        if existing:
            notice_id = existing["id"]
            # Archive previous version snapshot
            conn.execute(
                "INSERT INTO notice_history(notice_id, version, snapshot_json, archived_at) VALUES(?, ?, ?, ?)",
                (notice_id, existing["version"], json.dumps(dict(existing), ensure_ascii=False), now),
            )
            content_changed = (
                existing["summary"] != summary
                or existing["before_text"] != before_text
                or existing["after_text"] != after_text
                or existing["action_required"] != action_required
                or existing["severity"] != severity
            )
            new_ver = existing["version"] + 1
            merged_to = sorted(set(json.loads(existing["to_modules_json"] or "[]")) | set(routed))
            conn.execute(
                """
                UPDATE notices
                SET from_module=?, to_modules_json=?, severity=?, stage=?, summary=?,
                    before_text=?, after_text=?, action_required=?, refs_json=?,
                    target_branch=?, commit_sha=?, author=?, version=?, updated_at=?
                WHERE id=?
                """,
                (
                    from_module,
                    json.dumps(merged_to, ensure_ascii=False),
                    severity,
                    stage,
                    summary,
                    before_text,
                    after_text,
                    action_required,
                    json.dumps(refs, ensure_ascii=False),
                    target_branch,
                    commit_sha or existing["commit_sha"],
                    author or existing["author"],
                    new_ver,
                    now,
                    notice_id,
                ),
            )
            for mod in merged_to:
                st_row = conn.execute(
                    "SELECT status FROM notice_states WHERE notice_id=? AND module=? AND target_branch=?",
                    (notice_id, mod, target_branch),
                ).fetchone()
                if not st_row:
                    conn.execute(
                        """
                        INSERT INTO notice_states(notice_id, module, target_branch, status, updated_at)
                        VALUES(?, ?, ?, 'unread', ?)
                        """,
                        (notice_id, mod, target_branch, now),
                    )
                elif content_changed and st_row["status"] == "acked":
                    # Re-open acked state when contract changed meaningfully
                    conn.execute(
                        """
                        UPDATE notice_states
                        SET status='unread', note='contract updated to v' || ?, updated_at=?
                        WHERE notice_id=? AND module=? AND target_branch=?
                        """,
                        (str(new_ver), now, notice_id, mod, target_branch),
                    )
            action_taken = "updated"
        else:
            cur = conn.execute(
                """
                INSERT INTO notices(
                    project, contract_key, from_module, to_modules_json, severity, stage,
                    summary, before_text, after_text, action_required, refs_json,
                    branch, target_branch, commit_sha, author, version, archived, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?)
                """,
                (
                    project,
                    contract_key,
                    from_module,
                    json.dumps(routed, ensure_ascii=False),
                    severity,
                    stage,
                    summary,
                    before_text,
                    after_text,
                    action_required,
                    json.dumps(refs, ensure_ascii=False),
                    branch,
                    target_branch,
                    commit_sha,
                    author,
                    now,
                    now,
                ),
            )
            notice_id = cur.lastrowid
            for mod in routed:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO notice_states(notice_id, module, target_branch, status, updated_at)
                    VALUES(?, ?, ?, 'unread', ?)
                    """,
                    (notice_id, mod, target_branch, now),
                )
            action_taken = "created"

        conn.commit()
        row = conn.execute("SELECT * FROM notices WHERE id = ?", (notice_id,)).fetchone()
        self._send_json(
            HTTPStatus.OK if action_taken == "updated" else HTTPStatus.CREATED,
            {"ok": True, "action": action_taken, "notice": serialize_notice(conn, row)},
        )

    def _handle_inbox(self, conn: sqlite3.Connection, project: str, qs: dict[str, list[str]]) -> None:
        raw_mod = (qs.get("module", [""])[0]).strip()
        if not raw_mod:
            raise ValueError("Missing query param 'module'")
        modules = []
        for m in raw_mod.split(","):
            m = m.strip()
            if m:
                rm = resolve_module_name(conn, project, m)
                if rm not in modules:
                    modules.append(rm)
        if not modules:
            raise ValueError("Missing valid module name")

        target_branch = (qs.get("target_branch", [""])[0]).strip()
        include_draft = (qs.get("include_draft", ["1"])[0]).lower() not in {"0", "false", "no"}
        include_additive = (qs.get("include_additive", ["0"])[0]).lower() in {"1", "true", "yes"}
        fmt = (qs.get("format", ["json"])[0]).strip().lower()

        items: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, int, str]] = set()

        # 1. Two-way dispute loop: surface outgoing notices published by caller's module(s) that consumers disputed
        placeholders = ",".join("?" for _ in modules)
        disp_rows = conn.execute(
            f"""
            SELECT n.*, ns.module AS disputed_by, ns.note AS dispute_note
            FROM notices n
            JOIN notice_states ns ON ns.notice_id = n.id
            WHERE n.project = ? AND n.archived = 0
              AND n.from_module IN ({placeholders})
              AND ns.status = 'disputed'
              AND (? = '' OR ns.target_branch = ?)
            ORDER BY ns.updated_at DESC
            """,
            (project, *modules, target_branch, target_branch),
        ).fetchall()
        for r in disp_rows:
            k = ("disputed_out", r["id"], r["disputed_by"])
            if k in seen_keys:
                continue
            seen_keys.add(k)
            item = serialize_notice(conn, r)
            item["_inbox_module"] = r["from_module"]
            item["_inbox_status"] = "disputed_out"
            item["_disputed_by"] = r["disputed_by"]
            item["_dispute_note"] = r["dispute_note"]
            items.append(item)

        # 2. Incoming notices for each owned module
        for module in modules:
            sub_cursors = {
                r["producer_module"]: r["subscribed_at"]
                for r in conn.execute(
                    "SELECT producer_module, subscribed_at FROM subscriptions WHERE project = ? AND consumer_module = ?",
                    (project, module),
                ).fetchall()
            }
            query = """
                SELECT n.*, ns.status AS mod_status, ns.note AS mod_note, ns.target_branch AS state_branch
                FROM notices n
                LEFT JOIN notice_states ns
                    ON ns.notice_id = n.id AND ns.module = ?
                    AND (? = '' OR ns.target_branch = ?)
                WHERE n.project = ? AND n.archived = 0
                ORDER BY
                    CASE n.severity WHEN 'breaking' THEN 0 WHEN 'behavior' THEN 1 WHEN 'deprecation' THEN 2 ELSE 3 END,
                    n.updated_at DESC
            """
            rows = conn.execute(query, (module, target_branch, target_branch, project)).fetchall()

            for r in rows:
                to_mods = json.loads(r["to_modules_json"] or "[]")
                is_explicit = module in to_mods
                sub_ts = sub_cursors.get(r["from_module"])
                if not is_explicit and not sub_ts:
                    continue
                if not include_draft and r["stage"] == "draft":
                    continue
                if not include_additive and r["severity"] not in NOTIFY_SEVERITIES:
                    continue

                mod_status = r["mod_status"] or "unread"
                if mod_status not in {"unread", "disputed"}:
                    continue

                # Cursor rule: if newly subscribed after an active notice was already published (and not explicitly targeted), skip
                if sub_ts and not is_explicit and r["stage"] == "active" and r["created_at"] < sub_ts:
                    continue

                k = ("in", r["id"], module)
                if k in seen_keys:
                    continue
                seen_keys.add(k)
                item = serialize_notice(conn, r)
                item["_inbox_module"] = module
                item["_inbox_status"] = mod_status
                items.append(item)

        if fmt == "compact":
            lines = [format_compact_line(it, it["_inbox_status"]) for it in items]
            self._send_text(HTTPStatus.OK, "\n".join(lines))
            return

        self._send_json(
            HTTPStatus.OK,
            {"project": project, "module": ",".join(modules), "modules": modules, "count": len(items), "notices": items},
        )

    def _handle_list_notices(self, conn: sqlite3.Connection, project: str, qs: dict[str, list[str]]) -> None:
        from_mod = (qs.get("from_module", [""])[0]).strip()
        to_mod = (qs.get("to_module", [""])[0]).strip()
        stage = (qs.get("stage", [""])[0]).strip()
        severity = (qs.get("severity", [""])[0]).strip()
        include_archived = (qs.get("include_archived", ["0"])[0]).lower() in {"1", "true", "yes"}
        days = int(qs.get("days", ["0"])[0] or "0")
        limit = min(int(qs.get("limit", ["50"])[0] or "50"), 200)

        clauses = ["project = ?"]
        params: list[Any] = [project]
        if not include_archived:
            clauses.append("archived = 0")
        if from_mod:
            clauses.append("from_module = ?")
            params.append(resolve_module_name(conn, project, from_mod))
        if stage:
            clauses.append("stage = ?")
            params.append(stage)
        if severity:
            clauses.append("severity = ?")
            params.append(severity)
        if days > 0:
            since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            clauses.append("updated_at >= ?")
            params.append(since)

        sql = f"SELECT * FROM notices WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()

        resolved_to = resolve_module_name(conn, project, to_mod) if to_mod else ""
        notices = []
        for r in rows:
            n = serialize_notice(conn, r)
            if resolved_to and resolved_to not in n["to_modules"]:
                continue
            notices.append(n)
        self._send_json(HTTPStatus.OK, {"project": project, "count": len(notices), "notices": notices})

    def _handle_get_notice(self, conn: sqlite3.Connection, project: str, notice_id: int) -> None:
        row = conn.execute(
            "SELECT * FROM notices WHERE id = ? AND project = ?",
            (notice_id, project),
        ).fetchone()
        if not row:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Notice #{notice_id} not found"})
            return
        hist_rows = conn.execute(
            "SELECT version, archived_at FROM notice_history WHERE notice_id = ? ORDER BY version DESC",
            (notice_id,),
        ).fetchall()
        payload = serialize_notice(conn, row)
        payload["history_versions"] = [dict(h) for h in hist_rows]
        self._send_json(HTTPStatus.OK, {"notice": payload})

    def _handle_update_state(
        self, conn: sqlite3.Connection, project: str, notice_id: int, new_status: str
    ) -> None:
        row = conn.execute(
            "SELECT * FROM notices WHERE id = ? AND project = ?",
            (notice_id, project),
        ).fetchone()
        if not row:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Notice #{notice_id} not found"})
            return
        data = self._read_json()
        raw_mod = str(data.get("module", "")).strip()
        if not raw_mod:
            raise ValueError("Missing 'module'")
        module = resolve_module_name(conn, project, raw_mod)
        target_branch = str(data.get("target_branch", row["target_branch"] or "main")).strip() or "main"
        note = str(data.get("note", "")).strip()[:MAX_FIELD_LEN]
        adapt_commit = str(data.get("adapt_commit", "")).strip()
        updated_by = str(data.get("author", "")).strip()
        if new_status == "disputed" and not note:
            raise ValueError("Dispute requires a non-empty 'note' (reason)")

        now = utc_now()
        conn.execute(
            """
            INSERT INTO notice_states(notice_id, module, target_branch, status, note, adapt_commit, updated_by, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(notice_id, module, target_branch) DO UPDATE SET
                status=excluded.status,
                note=excluded.note,
                adapt_commit=excluded.adapt_commit,
                updated_by=excluded.updated_by,
                updated_at=excluded.updated_at
            """,
            (notice_id, module, target_branch, new_status, note, adapt_commit, updated_by, now),
        )

        # Auto-archive active notices once every routed consumer has acked or ignored
        if row["stage"] == "active" and new_status in {"acked", "ignored"}:
            states = conn.execute(
                "SELECT status FROM notice_states WHERE notice_id = ?",
                (notice_id,),
            ).fetchall()
            if states and all(s["status"] in {"acked", "ignored"} for s in states):
                conn.execute("UPDATE notices SET archived = 1, updated_at = ? WHERE id = ?", (now, notice_id))

        conn.commit()
        updated_row = conn.execute("SELECT * FROM notices WHERE id = ?", (notice_id,)).fetchone()
        self._send_json(HTTPStatus.OK, {"ok": True, "notice": serialize_notice(conn, updated_row)})

    def _handle_retract_notice(self, conn: sqlite3.Connection, project: str, notice_id: int) -> None:
        row = conn.execute(
            "SELECT * FROM notices WHERE id = ? AND project = ?",
            (notice_id, project),
        ).fetchone()
        if not row:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Notice #{notice_id} not found"})
            return
        data = self._read_json()
        reason = str(data.get("reason", "")).strip()[:MAX_FIELD_LEN] or "retracted by author"
        author = str(data.get("author", "")).strip()
        now = utc_now()
        conn.execute(
            "INSERT INTO notice_history(notice_id, version, snapshot_json, archived_at) VALUES(?, ?, ?, ?)",
            (notice_id, row["version"], json.dumps(dict(row), ensure_ascii=False), now),
        )
        conn.execute(
            "UPDATE notices SET archived = 1, retracted = 1, retract_reason = ?, updated_at = ? WHERE id = ?",
            (reason, now, notice_id),
        )
        conn.execute(
            """
            UPDATE notice_states
            SET status = 'ignored', note = ?, updated_by = CASE WHEN ? != '' THEN ? ELSE updated_by END, updated_at = ?
            WHERE notice_id = ? AND status IN ('unread', 'disputed')
            """,
            (f"retracted: {reason}", author, author, now, notice_id),
        )
        conn.commit()
        updated_row = conn.execute("SELECT * FROM notices WHERE id = ?", (notice_id,)).fetchone()
        self._send_json(HTTPStatus.OK, {"ok": True, "notice": serialize_notice(conn, updated_row)})

    def _handle_promote_notices(self, conn: sqlite3.Connection, project: str) -> None:
        data = self._read_json()
        branch = str(data.get("branch", "")).strip()
        notice_id = data.get("notice_id")
        commit_sha = str(data.get("commit_sha", "")).strip()
        target_branch = str(data.get("target_branch", "main")).strip() or "main"
        if not branch and not notice_id:
            raise ValueError("Provide 'branch' or 'notice_id'")
        now = utc_now()
        if notice_id:
            cur = conn.execute(
                """
                UPDATE notices
                SET stage='active', target_branch=?, commit_sha=CASE WHEN ?!='' THEN ? ELSE commit_sha END, updated_at=?
                WHERE id=? AND project=? AND archived=0
                """,
                (target_branch, commit_sha, commit_sha, now, int(notice_id), project),
            )
        else:
            cur = conn.execute(
                """
                UPDATE notices
                SET stage='active', target_branch=?, commit_sha=CASE WHEN ?!='' THEN ? ELSE commit_sha END, updated_at=?
                WHERE project=? AND branch=? AND stage='draft' AND archived=0
                """,
                (target_branch, commit_sha, commit_sha, now, project, branch),
            )
        conn.commit()
        self._send_json(HTTPStatus.OK, {"ok": True, "promoted_count": cur.rowcount})


def run_server(host: str = HOST, port: int = PORT, db_path: str = DB_PATH) -> None:
    proj, gen_tok = init_db(db_path)
    AgentSeamHandler.db_path = db_path
    server = ThreadingHTTPServer((host, port), AgentSeamHandler)
    print(f"Agent Seam Server v{VERSION} listening on http://{host}:{port}", flush=True)
    print(f"SQLite database: {db_path}", flush=True)
    if proj:
        print(f"Bootstrap project ready: {proj}", flush=True)
        if gen_tok:
            print(f"Generated project token (save this securely): {gen_tok}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    run_server()
