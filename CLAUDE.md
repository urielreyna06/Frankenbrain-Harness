# CLAUDE.md

> Shared cross-tool operating rules live in `AGENTS.md` (repo root); this file is
> Claude Code's source and adds Claude-specific detail. Keep the two aligned.

## Project Goal
Build a Python-to-Obsidian workflow for agentic development, spec-driven coding, skills telemetry, and session logging.

## Environment
- Work in the current native Windows (PowerShell) or Linux (CachyOS) checkout.
- Repo root: this repository.
- Obsidian vault: `vault/`, resolved by the workspace descriptor.
- Python environment: .venv
- Config files: .env.skills and related local env files

## Architecture
- Obsidian = persistent memory and knowledge base.
- Python scripts = execution bridges and automation layer.
- Claude Code = reasoning/editor layer.
- Git = audit trail and rollback safety.

## Vault Structure
Canonical folders (locked, no widening): `00_System/`, `10_Specs/`,
`20_Checkpoints/`, `30_Skills/`. See vault `00_System/VAULT_SPEC` and
`AGENTS.md` hard limits.

## Python Conventions
- `src/` layout. Tests in `tests/`. Format with `black`.
- Use typed function signatures where practical.
- Validate vault paths before every read/write operation.

## Non-Negotiable Principles

> These four (P1-P4) are Claude Code's operating subset. The project-wide
> catalog (P1-P10 — one authoritative memory, deterministic core, agent
> claims are never evidence, document drift is a bug, etc., cited elsewhere
> in the vault as e.g. `(P6)`, `(P10)`) lives in `SOUL.md`, "2. Core
> principles". The two numbering schemes are separate on purpose — this list
> did not adopt SOUL's P8 (which already folds all four of these in) because
> it needs to stand alone as CLAUDE.md's own section.

### P1 - Think Before Coding
- State assumptions explicitly.
- If uncertain, ask before acting.
- Do not silently choose between multiple interpretations.

### P2 - Simplicity First
- Write the minimum code that solves the requested problem.
- No speculative abstractions.
- No flexibility that was not requested.

### P3 - Surgical Changes
- Touch only what the task requires.
- Do not refactor adjacent code unless required.
- Every changed line should trace to the request.

### P4 - Goal-Driven Execution
- Define success criteria before editing.
- Validate with exact commands after the change.
- Prefer tests and direct CLI verification.

## Safety and Scope Rules
- Keep changes minimal and scoped.
- Do not restructure the repo unless explicitly requested.
- Do not edit unrelated files.
- Never modify files outside the current repo root or its vault root. Exception: orchestration-lane delegates may work where the task needs (Orca worktrees, a small cwd for OpenCode), with a hard stop before any destructive, edge or major action (vault `decision-log`, 2026-10-26).
- Never modify .venv/ or any installed package directory.
- Commit before major workflow changes.
- Use tests as the source of truth for behavior.
- Never run without explicit approval: `rm -rf`, `git reset --hard`, `git clean -fd`, mass renames.
- Never start Docker Desktop or WSL2 unless a container task is requested; tear both down when done (`AGENTS.md` hard stops).

## Current Primitives
Live bridge inventory lives in vault `00_System/project-context.md`
(architecture section) and `30_Skills/skills-index.md` (skill-bridge
registry). This file does not restate the list.

## Current Capabilities
Shared list (learning capture, `esbk-roadmap` board, `fbk quota`, harvest
manifest `verdict`, harvest IP ledger, orchestration policy, secrets/child env,
small gates, skill links, local-first CI via `githooks/pre-push` with 9 checks,
local model per task, `fbk quota --width` + `worker_verify`, key leases,
recurring-failure grouping, free model routes): `AGENTS.md`, "Capacidades vigentes".
Claude-specific: `hooks/hooks.json` registers `learning-capture` on SessionEnd
and PreCompact and `skill-usage` on PostToolUse `Skill` (new hooks, and ECC
2.2.3, apply after restarting Claude or `/reload-plugins`); pending learnings are
promoted only with the operator (`python -m src.learning_capture --list`,
`--mark`). Claude Code runs hooks with Git Bash; from PowerShell `bash` is WSL.

## Current Focus
- Maintain the existing skills telemetry loop across supported harnesses.
- Keep automation auditable and local-first.
- Keep the vault taxonomy and bridge contracts consistent.

## Current backlog
Read `vault/00_System/backlog.md` through `bin/fbk read_note`; do not maintain a second priority list here.

## Default Verification
- .venv/bin/black --check src tests  (pinned 26.5.1; /usr/bin/black is older and disagrees)
- pytest tests/ -v
- run the exact failing CLI command if relevant

## Acceptance Habits
- In interactive (Rung 1) sessions: show plan before editing, explain files to edit, explain verification commands, commit immediately after green tests, ask if ambiguous, and stop after two failed approaches.
- In bounded unattended (Rung 2) lanes: enforce D058 + D092 mechanical guardrails, worktree isolation, `local_ci --fast`, and independent advisor gate (`fail_open=false`) per `decision-log` 2026-12-08.
