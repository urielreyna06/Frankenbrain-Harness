---
name: using-vault-bridges
description: Use when reading, writing, searching, or scaffolding anything inside the Obsidian vault - there are tested Python bridges for these operations and raw file edits bypass path validation, taxonomy rules, and the audit trail
tags: [skill, vault, bridges]
do_not_trigger:
  - "broken wikilinks audit"
  - "frontmatter schema compliance"
  - "browser e2e testing"
dependencies:
  - [[VAULT_SPEC]]
---

# Using the Vault Bridges

The vault is not a folder you edit directly. It is the authoritative memory store
(SOUL P3), and every write to it goes through a tested bridge in
`frankenbrain/src/`. Those bridges enforce path safety, the locked taxonomy, and
no-clobber semantics. A raw `Write` to a vault path skips all three.

**Vault root:** `vault/` inside the repo root (resolved by the workspace descriptor).
**Run from:** the repo root, as `python -m src.<module>` or `bin/fbk <bridge>` (`bin/fbk.ps1` on Windows).

## When to use which

| You want to… | Use |
|---|---|
| Read or list notes | `read_note <path>` · `read_note <path> --summary` (try first on long notes: decision-log, backlog, project-context, harvest notes) · `list_notes [subfolder] [--glob '*.md']` |
| Write a note | `write_note <path> [--content … \| stdin] [--force]` |
| Find where something is written | `vault_search "term" [--tag T] [--folder F]` |
| See what you touched recently | `recent_notes [--limit N] [--folder F]` |
| Check for dead `[[links]]` | `vault_links` |
| Start a typed note | `new_note spec\|impl\|system "Title"` |
| Start today's checkpoint | `new_checkpoint [--title] [--slug] [--date]` |
| Capture a session by hand | `log_session <slug>` → writes `20_Checkpoints/` |
| Turn a transcript into a checkpoint | `summarize_session <transcript.jsonl>` |
| Refresh live state at session close | `update_session_pack --checkpoint <name> --test-count N [--snapshot]` |
| Commit only vault paths | `vault_git_snapshot [--message "msg"]` |
| Record a skill usage | `run_skill(...)` — **import only, no CLI** |
| Repair or validate vault structure | `bootstrap_vault` |

## Rules that are not optional

- **Never write outside the vault root or the repo root.** Both are hard limits in
  `AGENTS.md`.
- **Never widen the taxonomy.** `00_System/`, `10_Specs/`, `20_Checkpoints/`,
  `30_Skills/` are locked. Subfolders inside them are fine; new top-level folders
  are not.
- **Durable decisions go to `00_System/decision-log.md` and nowhere else.** Do not
  restate a decision in another note — link to it.
- **Live working state goes to `00_System/session-pack.md`**, which is overwritten
  in place, not appended.
- **`decision-log` is append-only.** Existing entries are never rewritten except to
  mark `Status: Superseded`.

## Re-entering a session

Read in this order, then stop and report where things stand:

1. `00_System/session-pack.md` — live snapshot
2. `00_System/project-context.md` — orientation
3. the latest note in `20_Checkpoints/`

For work spanning several projects, `00_System/active-projects.md` is the index.

## Closing a session

1. Write a checkpoint per `10_Specs/spec-handoff.md` (or `new_checkpoint` to scaffold)
2. `update_session_pack` to refresh live state
3. `vault_git_snapshot` to commit the memory layer

## Verification

Any change to the bridges themselves is verified with, and only with:

```bash
black --check src tests
pytest tests/ -q
```

Agent claims are not evidence (SOUL P6). Run the commands and read the output.

## Pointers

Full CLI reference and invariants: `frankenbrain/docs/GUIDE.md`.
Per-bridge implementation notes: the `impl-*` notes in `30_Skills/`.
Contracts: `10_Specs/`.
