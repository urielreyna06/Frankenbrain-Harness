Save the current state to vault memory mid-session. Cheap, repeatable, non-final.

Use this at a natural boundary — a task landed, tests are green, context is about to
be compacted. For closing a session entirely, use `/handoff` instead.

## Gather evidence first — do not report numbers you did not measure

```bash
cd "${FRANKENBRAIN_ROOT:-.}"
.venv/bin/black --check src tests            # note the file count it prints
pytest tests/ -q | tail -1         # note the actual passing count
git log --oneline -5
git status --short
```

If anything is red, **stop and say so**. A checkpoint that records a green suite
which is not green poisons the next session's starting assumptions — and the next
session will trust it, because that is what the vault is for.

> **In Cowork, skip `git status` on these mounts** — it leaves a `.git/index.lock`
> the mount cannot unlink, which blocks the operator's next WSL commit. Use
> `git --no-optional-locks -C <dir> log --oneline -5`. See `project-context`
> Constraints.

## Write the pack through the bridge, not by hand

Capture the vault HEAD **before** reading anything and pass it to the bridge.
This is B13: if another session commits between your read and your write, the
bridge refuses instead of silently overwriting the newer view.

```bash
cd "${FRANKENBRAIN_ROOT:-.}"
VAULT_HEAD=$(git -C "$(python3 -m src.vault_resolve)" rev-parse HEAD)
python3 -m src.update_session_pack \
  --checkpoint <latest-checkpoint-name-without-.md> \
  --test-count <measured> --black-files <measured> --black-clean --snapshot \
  --expect-head "$VAULT_HEAD" \
  --files-touched '`path` — what changed and why' \
  --open-questions '1. <question that is genuinely open>'
```

- `--expect-head` is what makes the staleness guard mechanical. Omit it only when
  the vault is not under git (the guard fails open there anyway).
- `--files-touched` and `--open-questions` are repeatable; one per bullet.
- `--snapshot` git-commits the vault after the rewrite. Use it.
- Editing `session-pack.md` by hand instead bypasses the bridge, which is the thing
  `using-vault-bridges` exists to prevent.

## Rules

- **Owns files-touched and open-questions only.** Everything else in the pack is a
  pointer. Do not restate the checkpoint or `project-context` (see
  `[[spec-session-pack]]`).
- **Open questions must be genuinely open.** A list that never shrinks is a list
  nobody reads; a question that was answered gets removed, not left for symmetry.
- **Do not invent a checkpoint name.** `--checkpoint` must name a note that exists
  in `20_Checkpoints/`.

## Verify

```bash
cd "${FRANKENBRAIN_ROOT:-.}"
git log --oneline -1 -- vault && git status --short -- vault
python3 -m src.vault_links   # expect 0 broken, exit 0
```

**A non-zero exit here after `--checkpoint` is the pointer check firing** (B14): the
name you passed is not the newest note in `20_Checkpoints/`. Either you named an
older checkpoint by mistake, or a newer one exists that nobody indexed. The audit
lists them — read the list before assuming which.

Then report the commit hash and the measured numbers — not "checkpoint saved".
