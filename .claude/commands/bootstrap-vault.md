Read `CLAUDE.md` first.

> **Corrected 2026-08-04.** This command previously created the pre-taxonomy folder
> set (`Agents`, `Skills`, `Tools`, `Specs`, `Claude_Sessions`, `Codex_Logs`,
> `opencode_cmds`, `Pending`). The vault taxonomy was locked to four canonical
> folders on 2026-05-30 and is enforced by `00_System/vault_manifest.json`, so
> running the old version would have created eight folders the manifest forbids.
> Stale automation is worse than no automation: it looks maintained.

Task:
Bootstrap the Obsidian vault safely, through the bridge rather than by hand.

Instructions:

1. Use the bridge; do not create folders manually:

   ```bash
   cd "${FRANKENBRAIN_ROOT:-.}"
   python3 -m src.bootstrap_vault
   ```

   `vault_structure` is the single source of truth for what the vault contains
   (`decision-log`, 2026-05-30). Creating folders any other way duplicates
   structural logic and drifts from the manifest.

2. The canonical folders are exactly these four:

   - `00_System` — system specs, decision log, session pack, project context
   - `10_Specs` — one spec per bridge or workflow
   - `20_Checkpoints` — session handoffs
   - `30_Skills` — skills, agents, indices, telemetry

   If the manifest and this list ever disagree, the manifest wins and this file is
   the bug.

3. Never overwrite an existing note without approval.

4. Verify, then summarise:

   ```bash
   python3 -m src.vault_links   # expect 0 broken
   git status --short -- vault
   ```

   Report what already existed, what was created, and anything that still needs
   manual review. Report the command output, not your expectation of it.
