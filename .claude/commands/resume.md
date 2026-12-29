Resume work from vault memory. Read only — change nothing until the operator says so.

Read repo `CLAUDE.md` first (`${FRANKENBRAIN_ROOT:-.}/CLAUDE.md`), then repo `SOUL.md`
for the principles and the v0 bars.

## Read in this order, and do not skip ahead

The order is the point: live state, then orientation, then history. Read each
note through the bridge, from any directory:
`"${FRANKENBRAIN_ROOT:-.}/bin/fbk" read_note <path>` (or `./bin/fbk read_note <path>` from the repo root).

1. `00_System/session-pack.md` — the live snapshot:
   files touched last block, open questions, validation status.
2. `00_System/project-context.md` — architecture,
   constraints, validated state, next likely block.
3. The checkpoint named at the end of the session pack, in `20_Checkpoints/`.
   Read its **What should not be repeated** section carefully; it exists because
   each item cost a session once already.

Do **not** re-derive `REPO-HARVEST.md`. It is a settled analysis.

## Then verify, before trusting any of it

Claims in a document are not state. Run:

```bash
cd "${FRANKENBRAIN_ROOT:-.}"
.venv/bin/black --check src tests && pytest tests/ -q
python3 -m src.vault_links
git log --oneline -5
git log --oneline -3 -- vault && git status --short -- vault
```

> **If you are in Cowork, do not run `git status` on these mounts.** It refreshes
> the index, creating `.git/index.lock`, and the mount cannot unlink it — the lock
> then blocks the operator's next WSL commit with a misleading "another git process
> seems to be running". Cost two failed commits on 2026-08-05. Use
> `git --no-optional-locks -C <dir> log --oneline -5` instead, and skip the status
> line. In WSL the commands above are fine as written.

If the test count disagrees with `project-context`, **that is a finding, not a
detail** — documentation drift is a bug (P10). Report it before doing anything else.

## Report back

State, in this order:

1. **Where we are** — current block, and which v0 bars are closed vs open.
2. **What the docs claim vs what the commands printed** — name any disagreement.
3. **The first concrete action**, taken from the checkpoint's *Next session start
   point*, not invented.
4. **Anything that cannot be done from this environment** — check the mounts before
   promising work that touches `~/.claude` or `~/.agents`.

Then stop and wait. Resuming is orientation, not permission.
