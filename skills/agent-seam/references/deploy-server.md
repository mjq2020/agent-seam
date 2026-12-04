# First-Time Server Deployment & Repository Initialization (Runbook)

> Read this file **only** when enabling Agent Seam on a project for the first time. Once initialized and committed to Git, teammates only need [onboard-dev.md](./onboard-dev.md).

## Server Overview
- Source: `../resources/server/app.py` (**Python 3 standard library + SQLite only — zero pip dependencies**).
- Includes HTTP API + single-page Web Dashboard at `http://<host>:<port>/`.
- Footprint: < 30 MB RAM; runs on any internal Linux host, dev machine, or Docker container.

## Step 1: Confirm Deployment Target (Ask Before Executing)
Confirm with the user:
1. Deployment method:
   - **Option A (Recommended, Docker Compose)**: target machine has Docker; automatic restart & volume persistence.
   - **Option B (Native Python + systemd)**: internal Linux server without Docker.
   - **Option C (Standalone / quick trial)**: run `python3 app.py` directly.
2. Target host (local machine or SSH target like `user@192.168.1.50`), port (default `8787`), and project name (e.g., `mall-platform`).

## Step 2: Generate a High-Entropy Project Token
Generate a strong random token (**never commit tokens to Git**):
```bash
python3 -c "import secrets; print('seam_' + secrets.token_urlsafe(24))"
```

## Step 3: Deploy the Server

### Option A: Docker Compose (Recommended)
Copy `../resources/server/` to the target host (e.g., `/opt/agent-seam`), write `.env`, and start:
```bash
cat > /opt/agent-seam/.env <<'EOF'
SEAM_PORT=8787
SEAM_BOOTSTRAP_PROJECT=<project_name>
SEAM_BOOTSTRAP_TOKEN=<generated_token>
SEAM_TTL_DAYS=14
EOF
cd /opt/agent-seam && docker compose up -d --build
```
*(SQLite data persists at `/opt/agent-seam/data/agent_seam.db`.)*

### Option B: Native Python + systemd (Zero Container Dependencies)
1. Copy `../resources/server/app.py` to `/opt/agent-seam/app.py`.
2. Render `../resources/server/agent-seam.service.tmpl` replacing `__INSTALL_DIR__`, `__PORT__`, `__PROJECT__`, and `__TOKEN__` into `/etc/systemd/system/agent-seam.service`.
3. Enable and start:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now agent-seam
   ```

### Option C: Standalone Process
```bash
SEAM_PORT=8787 SEAM_BOOTSTRAP_PROJECT=<project_name> SEAM_BOOTSTRAP_TOKEN=<generated_token> \
  nohup python3 /path/to/app.py > /tmp/agent-seam.log 2>&1 &
```

## Step 4: Verify Server Health
```bash
curl -fsS http://<server_host>:8787/health
```
Expected response: `{"ok": true, "version": "1.1.1"}`.

## Step 5: Initialize Repository Configuration

> **Brownfield (Existing Large Codebase) & Multi-Repo Principles:**
> 1. **Never deep-scan the whole repo**: inspect only top 2-3 directory levels and package manifests (`package.json`, `go.mod`, `pyproject.toml`) to avoid burning tokens during setup.
> 2. **Start incrementally**: register only the **2-4 most frequently colliding modules** first, and leave `"module_roots": []` in `.agents/modules.json` initially so legacy directories don't trigger unregistered-dir nags.
> 3. **Zero historical backfill**: subscription cursors (`subscribed_at`) ensure only forward changes are tracked from today onward.
> 4. **Multi-repo microservices / split frontend-backend**: point each repo's `.agents/modules.json` at the **same `project` and `server_url`**, then run `seam_cli.py module sync` per repo (server upserts incrementally without deleting other repos' modules).

1. Identify initial modules, their public boundaries (`exports`, e.g., `api/**`, `proto/**`, `schema/**`, `routes/*.py`, `src/types/*.ts`), and upstream `depends_on`.
2. Create `.agents/modules.json` from `../resources/templates/modules.json.tmpl`:
   - Fill `project`, `server_url`, `adapt_budget`, and `session_start_max_lines` (default `20`; set `0` for unlimited full lines; overflow beyond the limit is still shown as a dense ID+key index and full `user_markdown` so nothing is hidden).
   - **Never put `token` into `.agents/modules.json` or any Git-tracked file.**
3. Create `.seam-module.json` inside each participating module directory using `../resources/templates/seam-module.json.tmpl`.
4. Install hooks and cross-agent bridges:
   - Copy `../resources/templates/hooks.json.tmpl` to `.agents/hooks.json` (Antigravity `SessionStart` & `Stop`).
   - Copy `../resources/templates/githooks/post-merge` and `pre-push` to `.githooks/` and run `chmod +x` (universal across all AI tools).
   - Optionally add `../resources/templates/bridges/` snippets to `CLAUDE.md` / `.cursor/rules/`.
5. Initialize the lead's local machine and sync module topology:
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py init \
     --project <project_name> --server http://<server_host>:8787 \
     --token <generated_token> --module <your_module> --install-hooks --non-interactive
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module sync
   ```
6. **Handoff**:
   - Commit `.agents/`, `.githooks/`, and per-module `.seam-module.json` files to Git.
   - Share **Server URL + Project Token** with teammates via a secure internal channel.

## Optional: CI Webhook to Auto-Promote `draft` -> `active` on PR Merge
Add this single `curl` step to your merge CI job:
```bash
curl -fsS -X POST "$AGENT_SEAM_URL/v1/notices/promote" \
  -H "Content-Type: application/json" \
  -H "X-Project: $AGENT_SEAM_PROJECT" \
  -H "X-Project-Token: $AGENT_SEAM_TOKEN" \
  -d "{\"branch\":\"$PR_SOURCE_BRANCH\",\"target_branch\":\"$PR_TARGET_BRANCH\",\"commit_sha\":\"$MERGE_COMMIT_SHA\"}"
```
