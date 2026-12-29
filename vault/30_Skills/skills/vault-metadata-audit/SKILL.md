---
name: vault-metadata-audit
description: Use when auditing or validating the vault's metadata layer - checking frontmatter schema compliance, finding broken wikilinks, or verifying a task's closure checklist. Run this whenever you touch notes, close a task, or need to prove the vault is structurally sound before committing. Make sure to use this skill whenever the user mentions frontmatter, metadata, broken links, schema validation, or "is the vault clean", even if they don't explicitly ask for an audit.
tags: [skill, vault, metadata, audit]
do_not_trigger:
  - "write new vault note"
  - "create session checkpoint"
  - "environment config drift"
dependencies:
  - [[VAULT_SPEC]]
---

# Vault Metadata Audit

The vault's metadata layer is what makes it queryable: every note carries
frontmatter that must match its document type, and every `[[link]]` must
resolve. This skill is the read-only audit workflow for that layer. It never
writes or rewrites notes — it reports, and the operator decides.

**Vault root:** `./vault` inside your repository checkout (resolved via `.frankenbrain/frankenbrain-workspace.yaml` or `VAULT_ROOT`).
**Run from:** the repository root, as `python -m src.<module>`.

## When to use this

- Before closing any task that touched notes (the closure checklist).
- After bulk edits, renames, or template changes that could break frontmatter.
- When a note fails to render or a Dataview query returns nothing.
- Whenever the operator asks "is the vault clean?" or "did anything break?".

## The audit

Run both tools and read their output. Agent claims are not evidence (SOUL P6).

### 1. Frontmatter schema

```bash
python -m src.frontmatter_schema --vault ./vault
```

Exit code `0` means the vault is structurally sound: no new parse failures and
no schema violations inside the four canonical folders (`00_System`,
`10_Specs`, `20_Checkpoints`, `30_Skills`).

Read the report:

- **parse failures** — a note whose frontmatter does not parse. The five
  catalogued checkpoints are immutable history and are reported as
  `catalogued`; any *new* parse failure is blocking.
- **schema violations** — a note missing required keys for its type. Only
  violations inside the canonical folders block; violations elsewhere are
  reported but non-blocking.
- **type counts** — the derived counters per document type. A type that
  appears or disappears unexpectedly is a signal worth investigating.

Exit code `1` is blocking: fix the new failures before committing.

### 2. Broken links

```bash
python -m src.vault_links --vault ./vault
```

Every `[[wikilink]]` must resolve to a real note. A broken link is a dangling
reference: the note renders with a red link and the graph view loses an edge.
The goal is `0 broken`.

## Interpreting the results

| Signal | Meaning | Action |
|---|---|---|
| `0` exit, `0 broken` | Vault is structurally sound | Proceed; record the counts |
| new parse failure | A note's frontmatter broke | Fix the note's frontmatter |
| canonical schema violation | Missing required key | Add the key per the type schema |
| broken link | Dangling `[[link]]` | Fix the target or the reference |
| catalogued parse failure | Immutable history | Leave it; do not rewrite |

## Rules that are not optional

- **Never rewrite a note to "fix" the audit.** This skill is read-only. The
  five catalogued checkpoints are immutable history; rewriting them is
  forbidden.
- **Never widen the taxonomy.** The four canonical folders are locked.
- **Report, don't repair.** The audit names the problem; the operator decides
  the fix.

## Verification

Any change to the audit tools themselves is verified with, and only with:

```bash
black --check src tests
pytest tests/ -q
```

## Pointers

- Schema definitions and catalogued failures: `src/frontmatter_schema.py`.
- Link resolution: `src/vault_links.py`.
- Task closure checklist: `00_System/session-pack.md`.
