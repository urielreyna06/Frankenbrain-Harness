---
title: Vault Specification
type: spec
tags: [system, spec, vault]
---

# Vault Specification

Canonical four-folder taxonomy for a Frankenbrain local-first vault:

- `00_System/` — operating state, decisions, learned rules, and indexes.
- `10_Specs/` — contracts, architecture specifications, and structured ledgers.
- `20_Checkpoints/` — immutable session handoffs (gitignored for private memory).
- `30_Skills/` — reusable skills and specialist agent definitions.

## Invariants

- Never widen the top-level taxonomy without a recorded decision in [[decision-log]].
- Read and write vault notes through the deterministic Python bridges in `src/` (`bin/fbk <bridge>`).
- Keep personal checkpoints, live session state, and credentials out of Git (`vault/.gitignore` + `src/privacy_guard.py`).
