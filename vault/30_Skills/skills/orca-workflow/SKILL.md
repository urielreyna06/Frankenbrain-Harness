---
name: orca-workflow
description: Use for FBK work inside Orca ADE when a task needs Orca-managed worktrees, terminals, agent sessions, or its embedded browser.
tags: [skill, orca, ade, wsl]
do_not_trigger:
  - "supervised backlog orchestration"
  - "playwright headless e2e"
  - "write vault note"
---

# Orca in Frankenbrain

Adapted from `stablyai/orca` `orca-cli` at `071747853f5995ee233b36751613f09a60007c2b` (2026-10-21).

Use Orca's CLI when its running workspace or session state matters. For ordinary repository files, use the normal FBK workflow.

Before orchestrating in Orca, read the operator's visual-worktree preference in [[decision-log]] (2026-10-23).

For a supervised multi-model run of a backlog item (orchestrator, council, OpenCode Go delegates, verified closure), use the `fbk-orchestration` skill.

## Resolve the CLI

Choose one executable for the session and keep using it:

1. If `ORCA_CLI_COMMAND` is set, use its value. Orca supplies this in managed WSL terminals.
2. Otherwise, in WSL/Linux use `orca-ide` if available. Never run bare `orca` on Linux: it can resolve to the GNOME screen reader.
3. On Windows use `orca`.

If the selected executable is unavailable, report that exact result. Do not silently switch to another build. Before Orca operations, run `<cli> skills get orca-cli` to load the guide matching the installed app. Use `<cli> --help` for commands the guide does not cover; prefer `--json` for machine-readable results. Do not cache CLI flags in FBK.

If the CLI says the app is not running, `<cli> open --json` and retry once. If it reports `runtime_access_denied`, retry the same call with the required sandbox permission; do not restart Orca.

## FBK workspace

The FBK repository is `A:\dev\frankenbrain` in Windows and `/mnt/a/dev/frankenbrain` in Ubuntu WSL. Select the repository folder as the Orca project; `/home/hambu` is a home directory, not this project's root. Confirm the terminal's `pwd` and the chosen runtime before launching agents or editing files.

Keep FBK's vault authoritative. Read and write its notes only through `bin/fbk` bridges, follow the re-entry chain, and route through `30_Skills/skills-index.md`. Orca's worktree, terminal, browser, and agent state belongs to Orca; use the version-matched CLI guide for those operations. Load its relevant reference before browser, automation, or publishing actions. A full agent handoff is not supervised orchestration unless the user asks to supervise it.

The upstream `orca-cli` skill installed on Windows is a separate, updateable copy. This FBK skill records the integration contract for the plugin; it does not replace Orca's own guide or imply that a Windows skill installation is visible in WSL.
