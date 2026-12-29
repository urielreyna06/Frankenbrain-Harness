---
title: Orchestration Policy
type: context
tags: [system, orchestration, governance]
---

# Orchestration Policy

Starter governance contract for supervised and unattended multi-agent work:

- **One writer per file:** isolate concurrent edits in separate git worktrees.
- **Structured handoff:** every delegated run reports done, touched files, commands with real output, unverified items, and pending work.
- **Independent advisor gate (`fail_open=false`):** non-trivial changes are reviewed by a different provider against acceptance criteria and primary evidence before closure.
- **Mechanical hard stops:** destructive, secret-bearing, or out-of-root actions are denied and logged mechanically.
