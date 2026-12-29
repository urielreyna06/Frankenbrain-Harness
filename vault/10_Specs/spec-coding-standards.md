---
title: Spec — Coding Standards
type: spec
tags: [spec, coding]
---

# Spec — Coding Standards

- Python `src/` + `tests/` layout, formatted with `black` (pinned in `requirements.txt`).
- Type annotations on public functions; validate vault paths before reading or writing.
- Tests are the source of truth for behavior; verify every claim with real command output.
