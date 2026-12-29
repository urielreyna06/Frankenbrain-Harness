Close the session so the next one — possibly a different model, in a different
harness — resumes without re-explaining anything.

This is the expensive one. `/checkpoint` saves state; `/handoff` writes the record
a stranger will rely on.

## 1. Evidence first

```bash
cd "${FRANKENBRAIN_ROOT:-.}"
.venv/bin/black --check src tests
pytest tests/ -q | tail -1
python3 -m src.vault_links
git log --oneline -10
git status --short
```

Uncommitted work is a handoff defect. Commit it or name it explicitly as
unfinished — never leave it silently in the tree.

## 2. Write the checkpoint note

`20_Checkpoints/YYYY-MM-DD-<slug>.md`, via `new_checkpoint` or `log_session`.
Frontmatter: `title`, `type: checkpoint`, `tags`. These seven headings, in order
(see `[[spec-handoff]]`):

| Heading | Contains |
|---|---|
| `## Done` | What landed, with the numbers you measured |
| `## Remaining` | What did not, and **why** — "not reached" and "blocked" differ |
| `## Decisions` | A pointer to `[[decision-log]]`. Never a decision list |
| `## What should not be repeated` | The traps. See below |
| `## Focus` | One or two lines |
| `## Next intended block` | The next unit of work |
| `## Next session start point` | A concrete first action **plus exact verify commands** |

### What should not be repeated — the section that earns its keep

Write the trap, not the event. Each entry should stop a specific future mistake:

- Name what was assumed and why the assumption looked reasonable at the time.
- If a rule you were following turned out to be insufficient, say so — a warning
  that was already written and still failed is the most valuable entry on the page.
- Prefer the general class over the instance. "Green means the cases we wrote pass,
  never that the contract holds" beats "test X was wrong".

## 3. Record durable decisions

Anything that will constrain a future choice goes in `00_System/decision-log.md`,
newest first, with rationale — not in the checkpoint. Entries are append-only;
a wrong one gets `Status: Superseded`, never a rewrite.

If a decision is the operator's to make, record it as `Status: Proposed` rather
than letting a well-argued recommendation become a decision by default.

## 4. Update the pack and snapshot

Run `/checkpoint` with the new checkpoint's name, including `--snapshot`.

## 5. Reconcile before finishing

- **One handoff per session — but distinguish a duplicate from a continuation.**
  If a second checkpoint exists for today because someone wrote the same session up
  twice, banner the weaker one as superseded and leave its body intact.
  *Amended 2026-08-05 after the case the original wording did not cover:* a
  checkpoint that has been **committed** is history, and `checkpoint_guard` refuses
  to edit it. If substantial work follows a commit, the correct output is a **second
  checkpoint that continues the first**, cross-linked, with neither superseded —
  because the first is still accurate for what it covers. Splitting is not
  duplication. Check `git ls-files --error-unmatch <checkpoint>` before assuming you
  may edit one: exit 0 means committed, means history.
- **Update `project-context.md`** if the validated state changed: test count,
  what is live, latest checkpoint pointer.
- **Check the bars.** If a v0 bar in repo `SOUL.md` closed, mark it — and if the
  bar's own wording turned out to be wrong, amend the wording rather than quietly
  satisfying a claim nobody meant.

## 6. Verify the handoff itself

```bash
cd "${FRANKENBRAIN_ROOT:-.}"
python3 -m src.vault_links            # expect 0 broken, exit 0
git status --short -- vault          # expect clean
```

A checkpoint containing a dead link to a note that was never written is exactly the
failure this project has now shipped twice. Run the audit.

**Since 2026-08-05 this audit also fails on a stale re-entry pointer** — if
`session-pack.md`'s `Latest checkpoint:` is not the newest note in
`20_Checkpoints/`, `vault_links` exits **1** and names the later notes. That is the
step that catches you writing a checkpoint and forgetting to point at it, which
happened the day the check was built (`backlog.md` B14). **It is why step 4 is not
optional**: `/checkpoint` updates the pointer, and skipping it leaves a re-entry
chain that resolves to a real note and silently misses the work.

If it fires, re-run step 4 rather than editing `session-pack.md` by hand — the pack
is generated and a hand edit is overwritten on the next run.
