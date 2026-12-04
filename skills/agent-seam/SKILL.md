---
name: agent-seam
description: >-
  Zero-dependency, low-token cross-module contract sync skill for multi-developer
  AI coding. Activate when: (1) code edits touch public module boundaries (API,
  schema, events, shared types, error codes, required config, shared resources)
  that may affect other modules; (2) reviewing or safely adapting to unread
  cross-module notices or disputes; (3) deploying the shared server or onboarding
  a developer; (4) registering, renaming, splitting, or archiving modules. Do NOT
  activate for purely internal module edits.
---

# Agent Seam (Cross-Module Contract Sync)

Align at module seams while leaving internal implementations untouched. Built for minimal token overhead across multi-developer, multi-agent teams.

## Progressive Disclosure Router (Read Only What Matches)

- **First-time server deployment & repo initialization** -> read [deploy-server.md](./references/deploy-server.md)
- **New developer local onboarding** -> read [onboard-dev.md](./references/onboard-dev.md)
- **Adding, subscribing, renaming, splitting, or archiving modules** -> read [module-evolution.md](./references/module-evolution.md)
- **Field conventions & good/bad examples** -> read [schema-and-examples.md](./references/schema-and-examples.md)
- **Daily publish / consume / dispute workflow** -> follow the sections below directly; do NOT preload other reference files.

CLI script location: `scripts/seam_cli.py` inside this skill's directory (default project path: `.agents/skills/agent-seam/scripts/seam_cli.py`; zero third-party dependencies, Python 3 only).

---

## 1. Publishing & Retracting Changes (Producer)

### Admission Filter (Strict Noise Control)
- **MUST publish (any one)**: public API route, request/response field, type, requiredness, HTTP status, or error code changes; shared types/Proto/DB schema/MQ event changes; behavioral contract changes affecting callers (auth, idempotency, defaults, pagination, nullability, rate limits); new required env vars/config; shared DB table/Redis key/topic (`shared_resources`) changes.
- **NEVER publish (skip directly)**: internal refactors, private helper changes, comments/formatting/unit-test-only edits, behavior-preserving optimizations, or routine internal bug fixes. If a hook flags a boundary file with no external contract impact, mark it skipped:
  ```bash
  python3 .agents/skills/agent-seam/scripts/seam_cli.py skip --reason "<brief reason>"
  ```

### Publish Procedure (Hard Token Budget)
1. Choose a stable `contract_key` (`<type>:<identifier>`, e.g., `api:POST:/v1/orders`, `event:order.created`, `schema:orders.amount`) so repeated edits on the same branch automatically supersede the previous version without spam.
2. Keep payloads ultra-compact: `summary` <= 60 chars, `before`/`after`/`action` <= 120 chars each. **Never paste raw code blocks or secrets** — cite `file:line` references only.
3. Set `--stage draft` while changes remain unmerged on a feature branch; set `--stage active` once merged (or immediately merging) to the shared target branch.
4. **Human Confirmation Gate**: before publishing `breaking` or `behavior` notices, show a 5-line preview (Key, Severity/Stage, Affected Modules, Before -> After, Required Action) and wait for explicit developer confirmation:
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py publish \
     --from <my_module> --key "<contract_key>" \
     --severity <breaking|behavior|deprecation|additive> \
     --stage <draft|active> \
     --summary "..." --before "..." --after "..." --action "..." \
     --refs "path/to/file:line"
   ```
   *(Subscribers are routed automatically by the server; pass `--to mod1,mod2` only to notify extra unsubscribed modules. Multi-module owners may omit `--from` to auto-infer from `git diff`.)*

### Retracting Abandoned Changes & Handling Downstream Disputes
- **Cancelled approach / closed PR**: retract the notice immediately so consumers stop seeing stale drafts:
  ```bash
  python3 .agents/skills/agent-seam/scripts/seam_cli.py retract <id> --reason "approach abandoned"
  ```
- **Seeing `[DISPUTED-BY:<mod>]` in inbox**: a downstream consumer objected to your contract change. Run `show <id>` to read their reason, align with them, and either update the contract (re-publish with the same `contract_key`) or `retract`.

---

## 2. Consuming Notices (Consumer)

1. **Check L1 compact digest** (skip if already injected by `SessionStart` hook; multi-module owners automatically see all owned modules):
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py inbox --format compact
   ```
2. **Pull L2 details on demand** (fetch ONLY IDs relevant to the current task):
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py show <id>
   ```
   *(If the CLI prints a `[WARNING]` that the upstream commit is not yet in your local branch, tell the user to `git pull` first; never adapt blindly.)*
3. **Follow the Anti-Over-Editing Guardrails below** to adapt and verify tests.
4. **Acknowledge adaptation (runs built-in Diff Budget Guardrail)**:
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py ack <id> --note "adapted at client boundary"
   ```
   *(For web-based ChatGPT / Grok workflows, run `seam_cli.py prompt <id>` to export a compact guarded prompt.)*

---

## 3. Consumer Anti-Over-Editing Guardrails (Mandatory)

1. **Draft Is Read-Only**: `stage=draft` notices are heads-up awareness only. **Never edit any code** for a draft notice.
2. **Triage First, Approve Second, Edit Last**: after reading notice details, perform read-only impact analysis and present a concise **Impact & Modification Budget Table** (files, functions, estimated lines, boundary strategy, explicit Out-of-Scope). **Do NOT edit any file until the developer approves.**
3. **Boundary / Adapter-Layer Priority**: convert fields or protocols at the Client / Adapter / DTO Mapper layer. **Never ripple upstream renames into internal domain code** unless explicitly requested.
4. **Hard Edit Budget & Anti-Cascade Rule**: keep each adaptation within the configured budget (default `<= 5 files / <= 100 lines`), strictly inside the current module's `paths`, and **never alter this module's own public `exports`** during an adaptation (prevents A -> B -> C cascade ripples).
5. **Escalate via Dispute**: if safe adaptation exceeds budget or conflicts with business logic, **stop editing immediately** and propose filing a dispute:
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py dispute <id> --reason "<conflict and cost summary>"
   ```
6. **Clean Workspace Isolation**: if the working tree has unrelated uncommitted feature work, ask the developer to commit or stash first so contract adaptation stays in a clean, reviewable diff.

---

## 4. Implicit New Dependency Detection

When a module introduces its first import or call to another module's API/Client/Proto that is not yet listed in its `.seam-module.json` `depends_on`, prompt the developer to update subscriptions using [module-evolution.md](./references/module-evolution.md).
