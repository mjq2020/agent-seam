# Developer Local Onboarding (Runbook)

> Read this file **only** when onboarding a developer's machine to an already-deployed Agent Seam project (~15 seconds, one-time).

## Step 1: Read Project Config
Read `.agents/modules.json` (and any `.seam-module.json` files) in the repository:
- Auto-populate `project`, `server_url`, and available module names.
- If the developer provided a different `server_url`, use that value.

## Step 2: Collect 3 Local Details
Ask only for what is missing:
1. **Author name (`author`)**: default to `git config user.name`.
2. **Owned module(s) (`module`)**: list existing repo modules (supports comma-separated multi-module ownership, e.g., `order,billing`; if creating a brand-new module, register it via [module-evolution.md](./module-evolution.md)).
3. **Project Token (`X-Project-Token`)**: obtained from the project lead.

## Step 3: Initialize & Verify
```bash
python3 .agents/skills/agent-seam/scripts/seam_cli.py init \
  --project "<project>" \
  --server "<server_url>" \
  --token "<token>" \
  --author "<author>" \
  --module "<module_or_comma_list>" \
  --install-hooks \
  --non-interactive
```
Notes:
- Credentials are saved locally to `~/.config/agent-seam/config.json` (`0600`, never committed to Git).
- `--install-hooks` runs `git config core.hooksPath .githooks`, enabling universal `post-merge` and `pre-push` hooks across all AI tools.
- The CLI automatically pings `/v1/ping` to confirm connectivity and auth.

## Step 4: Check Pending Digest
```bash
python3 .agents/skills/agent-seam/scripts/seam_cli.py inbox --format compact
```
- If empty: confirm onboarding succeeded with 0 pending notices.
- If non-empty: display the compact lines only — **do NOT edit code** until the developer chooses which notice to address.

## Notes for Web-Based AI Users (ChatGPT / Grok)
1. Run the same one-time `seam_cli.py init` (omit flags for interactive prompts).
2. For any pending notice ID, run `python3 .agents/skills/agent-seam/scripts/seam_cli.py prompt <id>` to copy a compact, guardrail-wrapped prompt directly into ChatGPT/Grok.
3. Open `<server_url>/` in a browser to inspect the dashboard, copy prompts, or publish notices via the web form.
