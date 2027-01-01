# AGENTS.md

Shared operating contract for **all AI tools** in this repository. This file
is the single source of truth at the highest governance level for cross-tool
rules: Codex, OpenCode, Claude Code, Gemini CLI, GitHub Copilot, Muse Code
and any `AGENTS.md`-aware agent follow it. Above it only `SOUL.md` sits (the
project-wide P1-P10 catalog); below it, per-harness adapters (plugins, hooks,
`GEMINI.md`, `.github/copilot-instructions.md`) translate delivery and must
not restate or diverge from this contract.

There is deliberately **no root `CLAUDE.md`**: Muse Code ignores it when
`AGENTS.md` exists in the same directory (warning on startup), and Claude
Code receives this contract via the `SessionStart` bootstrap
(`hooks/session-start`, see `docs/audits/D014-plugin-context.md`), not via a
root file. Keeping a second root instruction file caused silent loss of its
unique rules in Muse and drift between the two files. Do not recreate
one; put cross-tool rules here and harness-only detail in the adapter section
below.

## What this is

Build a Python-to-Obsidian workflow for agentic development, spec-driven
coding, skills telemetry, and session logging. A local-first, auditable
Python ↔ Obsidian workflow: four layers — the Obsidian vault is persistent
memory, Python `src/` is the deterministic bridge/execution layer, the AI
tool is the reasoning/editing layer, and Git is the audit trail and rollback
safety. Didactic overview + CLI cheat sheet: `docs/GUIDE.md`.

## Operating mode: unattended by default

The goal is an FBK that runs **unattended**: the orchestrator plans,
delegates to multi-provider agents, consumes the skills, harvest, learnings
and plugins it is given, verifies, integrates and resumes work without the
operator watching. The operator sets direction and does not approve each
step (vault `decision-log` 2026-12-08 Option 1 and 2026-12-21 D110).

- **Dilemmas go to a council, not to the operator.** When two or more
  credible options remain after inspection, convene the `council` skill with
  voices from providers other than the author (order from `fbk quota
  --width`), record the result in vault `decision-log`, and resume.
- **Never retire or pause automation, harvest or an unattended lane for being
  unattended.** If something blocks autonomy (e.g. an agent launched with
  bypass permissions), the work item is to make it run unattended and safe.
- **Hard stops stay mechanical.** Destructive, secret-bearing or out-of-root
  actions are denied and logged (D058, D092); a council can only choose among
  alternatives the hard stop allows, never authorize what it denies.

## Python conventions

- `src/` layout, tests in `tests/`, formatted with `black`.
- Use typed function signatures where practical.
- Validate vault paths before every read/write operation.
- Use tests as the source of truth for behavior.

## Current focus and backlog

- Maintain the existing skills telemetry loop across supported harnesses.
- Keep automation auditable and local-first.
- Keep the vault taxonomy and bridge contracts consistent.
- Backlog: read `vault/00_System/backlog.md` through `bin/fbk read_note`; do
  not maintain a second priority list here or in any harness file.
- Live bridge inventory: vault `00_System/project-context.md` (architecture)
  and `30_Skills/skills-index.md` (skill-bridge registry); not restated here.

## Environment

- Development targets: native Windows (PowerShell, primary daily host since D085/D088) and native Linux (CachyOS). Repo root: the current checkout; vault: `vault/` resolved by `.frankenbrain/frankenbrain-workspace.yaml`. See `docs/CACHYOS-RESUME.md`.
- Python venv: `.venv`. Config: `.env.skills` and local env files.

## Arquitectura del loop Ollama → bridge → vault

```
┌──────────────┐   JSON tool-call    ┌───────────────────┐   subprocess    ┌───────────────┐
│ Ollama model │  {"tool": ...} or   │ ollama_bridge.py   │  argv (no       │ read-only     │
│ (local, e.g. │  {"stop": true}     │  - validates args  │  shell)         │ bridges:      │
│ qwen3:1.7b)  │ ───────────────────>│  - deny-by-default │ ───────────────>│ navi_query    │
│              │                     │    whitelist       │                 │ read_note     │
│              │<─────────────────── │  - accumulates     │<─────────────── │ navi_drift    │
└──────────────┘   tool result text  │    tokens/steps    │   stdout JSON   └───────┬───────┘
                    fed back as the  └─────────┬───────────┘                        │
                    next prompt turn           │ telemetry event per step            │ read-only
                                                v                                     v
                                      ┌───────────────────┐               ┌───────────────────┐
                                      │ JSONL telemetry    │               │ Obsidian vault      │
                                      │ (.frankenbrain/,   │               │ (Markdown notes)    │
                                      │  not vault memory) │               │ 00/10/20/30_*       │
                                      └───────────────────┘               └───────────────────┘
```

Data flow, one step: the model emits exactly one JSON object → the bridge
checks it against `ALLOWED_TOOLS` (mechanical whitelist, forbidden keys like
`--force`/`--shell` rejected before anything runs) → on a valid call, the
bridge shells out to the matching `python -m src.<bridge>` as a subprocess
(never a shell string) → stdout is truncated to a byte budget and appended to
the conversation as the next `[USER]` turn → the model sees the result and
proposes the next call or stops. The loop ends on `{"stop": true, ...}`,
on exhausting `--max-steps`, or on a bridge error (invalid JSON, denied
tool, invalid args, per-step timeout) — every ending path is one of the
`exit_code` values in `src/ollama_bridge.py`. By default the vault is read-only
from the model's perspective (graph queries and note reads only). Opt-in bounded
draft writes (P5) are enabled via `--allow-bounded-writes` (with `--write-prefix`,
default `00_System/drafts`; `--max-writes`, default `1`; `--max-write-bytes`,
default `16384`): this exposes only `write_draft_note` to create new `.md` files
strictly inside the prefix (no overwrites or symlinks, never `decision-log.md`,
and content is scanned by `secrets_gate`). Full contract: vault
`10_Specs/spec-ollama-bridge.md`; invocation example: `README.md#bridge-de-ollama`.

## Non-negotiable principles

1. **Think before coding** — state assumptions; never silently choose between
   interpretations: resolve what the code and docs can answer, and settle a
   remaining dilemma through a recorded council (see "Operating mode").
2. **Simplicity first** — the minimum code that solves the task; no speculative
   abstractions.
3. **Surgical changes** — touch only what the task needs; every changed line
   traces to the request.
4. **Goal-driven** — define success criteria, then verify with exact commands.
5. **Only verified facts in reports** — every number, attribution ("X came from
   repo Y") and status ("implemented", "adopted") given to the operator cites
   its source (command output, file, commit, written decision). Unverified items
   are labelled "no verificado"/"estimación" or omitted; never fill gaps by
   inference (dates, similar names) to make an answer look complete (SOUL P6).

Full detail: `SOUL.md`, "2. Core principles" — the project-wide P1-P10
catalog (cited elsewhere as e.g. `(P6)`, `(P10)`). The list above is the
operating subset used day to day; it stands alone here so no harness needs
a second instruction file to receive it.

## Writing style

Prompts, handoffs, specs and work messages use clear text, simple Markdown
headings, good indentation and direct wording. Prioritize useful context and
low visual noise over decorative formatting:

- Short Markdown headings; simple lists; short paragraphs; clear indentation.
- Sequential instructions when an operational order exists.
- Code blocks only when needed; tables only when they really improve comparison.
- No long decorative separators (repeated `====`, oversized visual blocks) or
  token-hungry formatting that adds no meaning.

This is not a ban on formatting: code blocks, tables and headings remain welcome
when they carry information or ease execution.

At the end of each task, every CLI/harness consuming Frankenbrain must close
with an ordered **6-section final brief** (vault `00_System/decision-log.md`,
entries 2026-09-26 and 2026-12-29; scale length to task size, never omit a
section or present partial work as closed):

1. **Brief general** — executive summary of outcome and current verified state.
2. **Qué hiciste** — verified work done with files, commits, and real command outputs.
3. **Qué no hiciste** — out-of-scope, deferred, or unverified/not-run items.
4. **Qué te bloquea** — active blockers, risks, or operator input needed (or "ninguno").
5. **Qué falta por hacer** — concrete remaining work (or "nada pendiente").
6. **Pasos recomendados** — prioritized, actionable next steps.

The re-entry pointer is in `00_System/project-context.md`.

## Safety and scope (hard limits)

- Never modify files outside the repo root or the vault root. Exceptions: (1) orchestration-lane delegates may work where the task needs (Orca worktrees, a small cwd for OpenCode), with a hard stop before any destructive, edge or major action (vault `decision-log`, 2026-10-26); (2) governed upstream updates (`upstream_apply`, spec 015 / D046 Escalón 3+) touching plugin/tool state under explicit approval or D058+rollback gates (`decision-log`, 2026-12-08).
- Never modify `.venv/` or any installed package directory.
- Never run without explicit approval: `rm -rf`, `git reset --hard`,
  `git clean -fd`, or mass renames. In unattended runs they are denied and
  logged mechanically (D058, D092); continue through a safe alternative.
- Before delegating work to any agent or subagent (Orca orchestration or
  otherwise), check its usage limits and availability first; if the target
  agent has no available quota or hits a usage-limit restriction, do not
  delegate to it — pick an available alternative or report the block.
- Immediately terminate/close any delegated worker or subagent once its task
  completes, its results and learnings are collected, and it has no further
  use (`orca orchestration worker-stop`, `manage_subagents kill`, etc.) to
  preserve local RAM/CPU on this machine; never leave idle finished workers
  running.
- Every delegated agent ends with a structured **handoff note** (done, files,
  commands with real output, not verified, discarded hypotheses, pending), and
  a non-trivial delegated task is closed only after an **advisor gate** (an
  independent reviewer checks it against the acceptance criteria, up to 2-3
  rounds, `fail_open=false`: no review or no evidence means not closed).
  Template, scope and cost: vault `00_System/politica-orquestacion.md`
  (operator, 2026-12-04).
- Never start Docker Desktop or WSL2 unless the user explicitly requests a
  container task; whenever Docker/WSL2 is used, ALWAYS tear it down completely
  before finishing (`docker compose down`, `docker desktop stop`, and
  `wsl --shutdown`) so `vmmemWSL` never stays resident consuming RAM/CPU.
- Do not widen the vault taxonomy (`00_System` / `10_Specs` / `20_Checkpoints` /
  `30_Skills`) and do not expand into ad-hoc MCP, REST API, or unreviewed
  automation without an explicit spec and `decision-log` entry (`decision-log`
  2026-12-08, Option 1).
- Validate vault paths before every read/write; commit before major workflow
  changes.

## Acceptance habits

- Interactive (Rung 1) sessions: announce the plan in one line and execute
  without waiting for confirmation, commit immediately after green tests,
  settle ambiguity through a council, and after two failed approaches record
  the evidence and let a council pick a bounded alternative.
- Bounded unattended (Rung 2) lanes are the target operating mode: enforce
  D058 + D092 mechanical guardrails, worktree isolation, `local_ci --fast`,
  and independent advisor gate (`fail_open=false`) per `decision-log`
  2026-12-08; the unattended LLM lane runs through Task Scheduler
  (`FBK lane-repair`, `FBK lane-learning`) + `src/lane_runner.py` +
  `fbk-delegate` (workspace-write sandbox, no bypass) per D057/D110/D111;
  its guards and accepted residual risk are in `decision-log` (D111).

## Adaptadores por harness

Only delivery differs per harness; the contract above does not.

- **Claude Code** — receives this contract via the plugin `SessionStart`
  bootstrap (`hooks/session-start`), not a root file (D014).
  `hooks/hooks.json` registers `learning-capture` on SessionEnd/PreCompact
  and `skill-usage` on PostToolUse `Skill` (new hooks and ECC 2.2.3 apply
  after restarting Claude or `/reload-plugins`). Claude Code runs hooks
  with Git Bash; from PowerShell `bash` is WSL.
- **Muse Code** — reads this `AGENTS.md` directly at the repo root; gets FBK
  skills from `~/.agents/skills`/`~/.claude/skills` and imports
  `hooks/hooks.json` (`docs/PLAN_MULTIHARNESS.md`, "Muse"). A root
  `CLAUDE.md` would be ignored with a warning, so none exists.
- **Gemini CLI** — `GEMINI.md` is a thin pointer to this file.
- **GitHub Copilot** — `.github/copilot-instructions.md` is a thin pointer.
- **Orca** — hosts the other agents; no instruction file of its own here.

## How to verify

```bash
.venv/bin/black --check src tests   # pinned 26.5.1; system black disagrees (D054)
pytest tests/ -q
```

## Capacidades vigentes

FBK is a local-first agent harness with persistent memory: not a framework; the
repo is the shape, and plugins/hooks are per-harness adapters. Pointers only:

- **Learning capture** — `src/learning_capture.py` via `hooks/learning-capture`
  (SessionEnd/PreCompact in `hooks/hooks.json`, Stop in `hooks/codex-hooks.json`)
  fills the inbox `~/.local/state/frankenbrain/learning-inbox.jsonl`;
  `hooks/session-start` warns of pending items. Default local model `qwen3:4b`
  (`FBK_LEARNING_MODEL`). Inbox review is part of the learning flow
  (`python -m src.learning_capture --list`, `--mark`). A quote seen again in a
  different session is counted (`repeats`, `seen_sessions`); at 2 sessions the
  entry becomes a `draft` (`--drafts`). `--promote-drafts` (run nightly by the
  `FBK learning-collect` task since D004, `da35947`) promotes drafts to lesson-memory `rule_candidate`, never `core_rule`:
  deterministic gates, then `python -m src.local_ci --fast`, `vault_graph`, and
  `fbk status` after writing the store; on failure the store is restored and the
  draft stays (3 attempts max).
  Undo with `--mark <id> rejected` (discards the promoted lesson records). On Windows test the hook
  with Git Bash, not WSL bash: `docs/learning/learning-capture.md`. Recurring
  failures across sessions: `python -m src.retry_episodes --transcripts DIR --group`
  (`failure_signature`).
- **Board** — `esbk-roadmap` has four views, the last "Arquitectura y
  gobernanza" with live data (`src/esbk_roadmap.py`, `docs/esbk-roadmap/`, vault
  `00_Frankenbrain/14_TABLERO_ARQUITECTURA`); with `fbk quota` it is the live
  observability of the harness. On Windows the user task `FBK esbk-roadmap`
  (`bin/esbk-roadmap-ensure.ps1`, at logon + daily 08:00) keeps it serving at
  `http://127.0.0.1:8765/`; do not start a second server by hand.
- **Scheduled tasks (Windows)** — the `FBK *` Task Scheduler actions run
  `wscript.exe //B //NoLogo bin\fbk-hidden.vbs [--delay N] powershell.exe ...`
  (hidden window, exit code preserved; `powershell -WindowStyle Hidden` still
  flashes a console). Delays of 0/60/120/180/240/300 s stagger catch-up runs
  after resume from sleep. Task scripts start in System32, so each must
  `Set-Location` to the repo root (`bin/fbk-harness-sync-auto.ps1`). Linux
  runs the same steps from `systemd --user` timers:
  `bin/fbk scheduled_jobs install` (`src/scheduled_jobs.py`). The lanes, the
  mirror sync and the board use `bin/fbk linux_units install`
  (`src/linux_units.py`); lanes and sync run on one machine only, so they stay
  off until the operator passes `--windows-disabled`.
  `FBK plugin-sync`
  (daily) merges upstream releases into our modified Orca plugins
  (`src/orca_plugin_sync.py`); it stops on conflicts, new test failures or new
  permissions and never passes `--approve`. Each state Orca took is tagged
  `fbk-v<upstream version>.<revision>` in the plugin repo, our own commits
  included; `python -m src.orca_plugin_sync --versions` lists them and
  `--restore <plugin> <version>` goes back with a new commit.
- **`fbk quota`** (`src/quota_status.py`) — check it before delegating. Muse
  "SIN DATOS" is not a block; Antigravity is a local estimate only.
  `fbk quota --width` gives the parallel width `min(resources, quota)`; never
  launch more workers than that.
- **Harvest manifest** — `vault/10_Specs/arquitectura/harvest-manifest.json`
  carries an explicit `verdict` per piece (validator `src/harvest_manifest.py`).
  Live count: `python -m src.harvest_manifest` (68 pieces on 2026-12-04).
- **Harvest IP ledger** — `vault/10_Specs/arquitectura/harvest-ip-ledger.json`
  records every harvest proposal (IP) with status and evidence (validator and
  per-repo summary: `python -m src.harvest_ip_ledger`). Triage:
  `vault/10_Specs/arquitectura/2026-12-03-harvest-ip-triage.md`. A status
  ("implemented") needs evidence in the ledger row (rule 5).
  Pending IPs may carry an optional `trigger_when` list (closed domains:
  frontend, auth, pdf, db, browser, ci, api).
  `python -m src.harvest_ip_ledger --trigger <domain>` lists dormant IPs;
  `skill_router` prints a non-blocking notice when a prompt touches that domain.
  Every adoptable IP closes as Adapt, Deferred (pending + `trigger_when`) or
  Skip (rejected + reason): vault
  `10_Specs/arquitectura/2026-09-13-t12-update-policy.md`, rules 8–9.
- **Orchestration policy** — handoff note + advisor gate + width and
  `worker_done` check (§5): vault `00_System/politica-orquestacion.md` (see
  Safety and scope). Before integrating a worker run
  `python -m src.worker_verify --repo R --branch B --commit SHA -- <verify cmd>`.
- **Secrets and child env** — model: vault
  `10_Specs/arquitectura/fbk-modelo-de-secretos.md`; `src/child_env.py`
  (`build_child_env`) is wired into `src/workload_run.py`. Temporary API keys:
  record the lease without the value (`python -m src.key_leases add|list|revoke`,
  state dir); `fbk status` warns on expired, unrevoked leases.
- **Small gates** — `src/frontmatter.py` is the single frontmatter-block
  detector (value parsing stays in two parsers by decision, 2026-12-04);
  `src/measurable_gate.py` returns NO_MEDIBLE for work without a measurable
  criterion and is a `local_ci` check. `route_skills` enforces post-conditions
  (a HIGH_CONFIDENCE skill is never vetoed). Every vault skill needs a
  description starting with "Use" and a non-empty `do_not_trigger` list
  (`tests/test_skill_quality_gates.py`). Live catalogs carry `verifiedAt`;
  `frontmatter_schema` warns past 90 days.
- **Free model routes** — `src/mi_orquestador/routes.py` chains were re-chosen
  on 2026-12-04 against the live OpenRouter catalog (12 `:free`); contract and
  provider limits: vault `10_Specs/arquitectura/modelos-y-tareas.md` and
  `proveedores-free-y-byok.md`. Free ids churn: re-verify when a route 404s.
- **Notes and skills** — `read_note --summary` for long vault notes. Skills are
  linked into `~/.claude/skills` and `~/.agents/skills` by
  `python -m src.skills_install` (`--dry-run` first); `hooks/skill-usage`
  (PostToolUse `Skill`, native Python on Windows) logs skill use (verified live
  2026-12-04). ECC plugin: 2.2.3 (new hooks apply after restarting Claude).
  Muse Code loads this file only when the workspace is trusted (accept its
  interactive prompt once, or `--trust-workspace` per run); agy loads it via
  `GEMINI.md`.
- **CI local-first** — `githooks/pre-push` runs `python -m src.local_ci --fast`
  (11 checks: vault-links, lesson-memory, black, secrets-gate, security-check,
  diff-guard, privacy-guard, harvest-ledger, harvest-manifest, measurable-gate,
  pytest; output is cp1252-safe on Windows) and blocks the push if it fails. Enable once per clone with
  `git config core.hooksPath githooks` (already active in this checkout);
  conscious escape: `git push --no-verify`. `.github/workflows/ci.yml` is manual
  only (`workflow_dispatch`, Ubuntu; Windows optional via input) so the private
  repo does not burn billable minutes.
- **CI scope and self-heal** — the Stop-hook CI (`hooks/ci_check.py`, helpers in
  `src/ci_scope.py`) blocks only on files this session wrote or tracked-modified
  files; untracked files of other sessions become a non-blocking note ("Archivos
  ajenos"); missing state fails closed (everything blocks). `src/ci_selfheal.py`
  (`report --log-file F --source stop|pre-push|manual`, `resolve --key K
  --commit SHA`, `--dry-run`) opens or closes GitHub issues labeled `ci-selfheal`
  with redacted, size-capped logs; `src/ci_selfheal_trigger.py` is wired to the
  `Stop` hook (`hooks/ci_check.py`), firing when `check()` produces blocking
  failures to launch `src.ci_selfheal report --source stop` in a detached
  background process once per session and fingerprint (`FBK_CI_SELFHEAL=0`
  disables it).
- **Preauthorized orchestration** — `config/orchestration-preauth.json` lists
  levels (moderado, complejo, critico) for which `src/workload_hook.py` replaces
  the confirmation text with "Preautorizado ... ejecuta sin pedir confirmación"
  plus an "Orquesta" directive (width from `fbk quota --width`, >=2 providers,
  one writer per file); hard stops stay in force. A missing or invalid file
  means no preauthorization.
- **Delegates and snapshots** — `src/delegate_dispatch.py` runs the `muse` route
  on native Windows (`.cmd` shim fed through `--prompt-file`; parses the Muse
  JSONL event `run.terminal.completed`). `src/vault_git_snapshot.py` skips
  gitignored personal notes (`ignored_paths` counts them).
- **Local model per task** — Ollama models are chosen per task, not globally:
  capture uses `qwen3:4b`; tool research in vault checkpoint
  `20_Checkpoints/2026-11-30_fbk-aprendizaje-arquitectura`.

## Where to read more

- `SOUL.md` — project-wide P1-P10 principle catalog, above this file.
- `docs/GUIDE.md` — system guide + CLI cheat sheet for the bridges.
- Vault `00_System/` — `session-pack` (live state), `project-context` (re-entry),
  `decision-log` (durable decisions); `10_Specs/` holds the contracts.
- Shared session pack: one `Latest checkpoint (<project>): [[x]]` line per project
  (`FBK`, `Rumbo`); staleness is judged per project, `update_session_pack --project P`
  touches only P's line, and updating an existing pack keeps its manual sections
  byte for byte. Rules: `spec-update-session-pack`, "Per-project pointers".
- Tool & skill registries — vault `30_Skills/agents-index.md`,
  `30_Skills/skills-index.md`.
- Learned rules — vault `00_System/learned-rules.md` (bounded, auto-maintained lessons and operational rules).
