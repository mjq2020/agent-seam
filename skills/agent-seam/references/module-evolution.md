# Dynamic Module Evolution (Add / Subscribe / Rename / Split / Archive)

> Read this file **only** when adding a new module, updating cross-module dependencies, or renaming/splitting/archiving modules.

## Design Principles: Distributed Registration + Anti-Flooding Cursors
- Each module owns its own `.seam-module.json` and declares upstream **`depends_on`**. Adding a new module never edits other modules' configs (zero Git merge conflicts).
- When a module subscribes to an upstream producer, the server records a `subscribed_at` cursor: **older historical `active` notices are never flooded into the new module's inbox**, while in-flight `draft` warnings and all future changes are routed normally.

---

## Scenario 1: Add a New Module
When a developer creates a new module directory (e.g., `services/recommendation/`) or `check_boundary.py` flags an unregistered directory:
1. Inspect the directory and confirm with the developer:
   - Module name (e.g., `recommendation`)
   - Public boundary globs `exports` (e.g., `api/**,events/**`)
   - Upstream dependencies `depends_on` (e.g., `auth,order`)
   - Optional `shared_resources` (e.g., `redis:rec:*`)
2. Register the module (writes `.seam-module.json` and syncs to server with subscription cursors):
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module register \
     --name recommendation \
     --dir services/recommendation \
     --exports "api/**,events/**" \
     --depends-on "auth,order"
   ```
3. Optional on-demand lookback (does not pollute inbox):
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py history --from order --days 7
   ```
4. Commit the new `.seam-module.json` to Git.

---

## Scenario 2: Add or Remove Upstream Dependencies
When an existing module starts calling (or stops calling) another module:
1. Update `depends_on` in that module's `.seam-module.json`.
2. Sync topology to the server (existing subscription cursors are preserved; newly added dependencies get a fresh cursor):
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module sync
   ```

---

## Scenario 3: Rename a Module
1. Update `name` in `.seam-module.json` and add the old name to `aliases: ["old_name"]`.
2. Migrate subscriptions and pending states smoothly on the server:
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module rename <old_name> <new_name>
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module sync
   ```

---

## Scenario 4: Split a Module
For example, splitting `order` into `order-core` and `order-fulfillment`:
1. Register both new modules via `seam_cli.py module register ...`.
2. Check any in-flight `draft` notices on the original module (`seam_cli.py inbox --module order`) so affected teams coordinate migration.
3. Update downstream `depends_on` entries and run `seam_cli.py module sync`.
4. Archive the retired module once traffic has moved off it.

---

## Scenario 5: Archive a Deprecated Module
Prevents retired modules from accumulating un-acknowledged "zombie" notices:
1. Set `"status": "archived"` in `.seam-module.json` (or remove the directory).
2. Archive on the server (stops future routing and closes pending unread states):
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module archive <module_name>
   ```
