# Agent Seam

> **Align at module seams, leave internals untouched.**  
> Zero-dependency cross-module contract sync bus & Agent Skill for multi-developer AI coding — high-signal digests, near-zero token overhead, and built-in anti-over-editing guardrails.

[English](./README.md) | [简体中文](./README_ZH.md)

---

## Why Agent Seam?

When multiple developers build a large modular project with AI coding agents (Antigravity, Claude Code, Codex, Cursor, ChatGPT/Grok, etc.):
1. **Fast parallel changes break seams**: One developer's agent modifies an API, schema, event, or shared convention and breaks downstream modules.
2. **Dumping context wastes tokens**: Sharing full git diffs, Slack threads, or giant docs across every agent bloats context windows and degrades reasoning.
3. **Agents over-edit**: Given an upstream change notice, an eager agent often refactors 20 internal files instead of applying a minimal boundary adaptation.

**Agent Seam** solves this with a tiny, self-hosted contract bus and a progressive-disclosure Agent Skill:
- **0 baseline token overhead (without hiding notices)**: Internal-only code changes never wake the skill; empty inboxes inject 0 tokens. Pending notices inject compact 1-line summaries (up to configurable `session_start_max_lines`, default `20`, `0` = unlimited), while any overflow is preserved as an ultra-dense `ID + contract_key` index for the agent and shown in full to the user via `user_markdown`.
- **Zero pip dependencies**: Both server and CLI run on pure **Python 3 standard library + SQLite**.
- **Works with any AI tool**: Native support for Antigravity, Claude Code, Codex, Cursor, **and** web-based LLMs (ChatGPT / Grok) via universal Git hooks, CLI, and a built-in Web Dashboard.
- **Anti-over-editing guardrails**: Two-phase Read-Only Triage -> Human Approval -> Adapter-Layer Priority -> Diff Budget Check (`max_files` / `max_lines` / module boundary / no cascade export edits) -> `dispute` escape hatch.
- **Brownfield & Multi-repo ready**: Incremental module adoption, distributed `.seam-module.json`, subscription cursors (no historical flooding for newly added modules), and multi-repo support out of the box.

---

## Architecture

```text
Developer A (Producer)                  Shared Seam Server (Python3 + SQLite)          Developer B (Consumer)
┌───────────────────────────┐          ┌─────────────────────────────────────┐         ┌───────────────────────────┐
│ 1. Edit code              │          │  Agent Seam Server (zero pip deps)  │         │ 1. SessionStart / git pull│
│ 2. Boundary gate (0 tok)  │          │  - Reverse dependency routing       │         │    0 unread -> 0 tokens   │
│    └─ Internal only? Skip │          │  - Deduplicate/supersede by key     │         │    N unread -> 1-line L1  │
│    └─ Touched exports?    │─publish─>│  - Per-(module,branch) ACK/Dispute  │─digest─>│ 2. Relevant to task?      │
│ 3. Load agent-seam Skill  │          │  - draft / active promotion (CI)    │─detail─>│    show <id> -> Triage    │
│    5-line preview -> send │          │  - Built-in Web Dashboard (/)       │         │ 3. Approved -> Adapter fix│
└───────────────────────────┘          └─────────────────────────────────────┘         │ 4. ack (Diff Guardrail)   │
                                                                                       └───────────────────────────┘
```

---

## Quick Start

### 1. Install the Skill into Your Project

Using `skills` CLI (if installed):
```bash
npx skills add mjq2020/agent-seam
```

Or copy directly into your project's `.agents/skills/` directory:
```bash
git clone https://github.com/mjq2020/agent-seam.git /tmp/agent-seam
mkdir -p <your-project>/.agents/skills
cp -r /tmp/agent-seam/skills/agent-seam <your-project>/.agents/skills/
```

### 2. First-Time Setup (Project Lead — Done Once)

Tell your coding agent:
> "Use the `agent-seam` skill to deploy the shared server to `<host-or-localhost>` and initialize this repository."

The agent will automatically load [deploy-server.md](./skills/agent-seam/references/deploy-server.md) (never loaded during daily coding!) and:
1. Deploy the zero-dep server via Docker Compose, systemd, or standalone `python3 app.py` (with SQLite persistence & random project token).
2. Generate `.agents/modules.json` (non-secret `server_url` + `project`), per-module `.seam-module.json`, `.agents/hooks.json`, and universal `.githooks/`.
3. Sync the initial module graph to the server.

### 3. Developer Onboarding (15 Seconds per Teammate)

After pulling the repo, tell your agent:
> "Use `agent-seam` to onboard me to this project."

Or run one command directly:
```bash
python3 .agents/skills/agent-seam/scripts/seam_cli.py init \
  --token <team-project-token> --author <your-name> --module <your-module> --install-hooks
```

---

## Compatibility Across AI Tools

| Developer's Tool | Integration |
| :--- | :--- |
| **Antigravity (AGY)** | Native `.agents/skills/agent-seam/` + `.agents/hooks.json` (`SessionStart` & `Stop`) |
| **Claude Code** | Symlink `.claude/skills/agent-seam` or include 3-line snippet in `CLAUDE.md` + Git hooks |
| **Codex CLI** | Native `.agents/skills/agent-seam/` + Git hooks |
| **Cursor** | Copy `resources/templates/bridges/agent-seam.mdc` to `.cursor/rules/` + Git hooks |
| **ChatGPT / Grok Web** | Run `seam_cli.py prompt <id>` (copies a compact guarded prompt) or use the built-in Web Dashboard (`http://<server>:8787/`) |

---

## Anti-Over-Editing Guardrails

Agent Seam prevents agents from going off the rails when adapting to upstream changes:

1. **Draft = Read-Only**: Notices with `stage=draft` are awareness-only; code edits are strictly forbidden.
2. **Two-Phase Execution**: Agents must output a read-only **Impact & Modification Budget Table** (files, functions, estimated lines, explicit Out-of-Scope) and get developer approval before touching any file.
3. **Adapter-Layer Priority**: Adapt field/protocol changes at Client / Adapter / DTO Mapper boundaries instead of renaming across internal domain code.
4. **Hard Diff Budget Gate on `ack`**: `seam_cli.py ack` inspects `git diff` before acknowledging — blocking automatically if changes exceed `max_files`/`max_lines`, touch files outside the module's `paths`, or modify the module's own `exports` (preventing A -> B -> C cascade ripples).
5. **Dispute Escape Hatch**: If an upstream change is too costly or conflicts with business logic, run `seam_cli.py dispute <id> --reason "..."` instead of forcing fragile workarounds.

---

## Key CLI Commands

```bash
# Check connectivity
python3 .agents/skills/agent-seam/scripts/seam_cli.py ping

# Publish or supersede a contract change (auto-routes to subscribed modules)
python3 .agents/skills/agent-seam/scripts/seam_cli.py publish \
  --from order --key "api:POST:/v1/orders" --severity breaking --stage draft \
  --summary "Change amount (float) to amount_cents (int)" \
  --before "amount: number" --after "amount_cents: integer" \
  --action "Convert in OrderClient adapter layer" --refs "services/order/api/create.py:48"

# Consumer: L1 compact inbox -> L2 detail -> guarded ACK (or dispute)
python3 .agents/skills/agent-seam/scripts/seam_cli.py inbox --format compact
python3 .agents/skills/agent-seam/scripts/seam_cli.py show 1
python3 .agents/skills/agent-seam/scripts/seam_cli.py ack 1 --note "adapted in OrderClient"
python3 .agents/skills/agent-seam/scripts/seam_cli.py dispute 1 --reason "rounding conflict"

# Producer: retract an abandoned draft / cancelled notice
python3 .agents/skills/agent-seam/scripts/seam_cli.py retract 1 --reason "approach abandoned"

# Multi-module ownership (comma-separated)
python3 .agents/skills/agent-seam/scripts/seam_cli.py init --module "order,billing" --token <token>

# Export compact guarded prompt for ChatGPT / Grok web UI
python3 .agents/skills/agent-seam/scripts/seam_cli.py prompt 1

# Dynamic module lifecycle (add / sync / rename / archive)
python3 .agents/skills/agent-seam/scripts/seam_cli.py module register \
  --name recommendation --dir services/recommendation --exports "api/**" --depends-on "auth,order"
python3 .agents/skills/agent-seam/scripts/seam_cli.py module sync
python3 .agents/skills/agent-seam/scripts/seam_cli.py module rename old_mod new_mod
python3 .agents/skills/agent-seam/scripts/seam_cli.py module archive legacy_mod
```

---

## Verification

Run the built-in zero-dependency end-to-end test suite (covers server, CLI, hooks, secret redaction, superseding, subscription cursors, diff budget guardrails, dispute, rename, and archive):

```bash
python3 skills/agent-seam/scripts/test_e2e.py
```

---

## License

[MIT](./LICENSE)
