# AGENTS.md

Shared operating contract for **all AI tools** in this repository. Codex,
OpenCode, and any `AGENTS.md`-aware agent read this file directly. Other tools
defer here for the shared rules: Claude Code → `CLAUDE.md`, Gemini CLI →
`GEMINI.md`, GitHub Copilot → `.github/copilot-instructions.md`. Muse Code
gets FBK skills from `~/.agents/skills`/`~/.claude/skills` and imports
`hooks/hooks.json`; which instruction file it reads is not verified
(`docs/PLAN_MULTIHARNESS.md`, "Muse"). Orca hosts the other agents and has no
instruction file of its own here.

This file is the single source of truth for cross-tool rules. It points to depth
rather than restating it — do not copy its content into the other instruction
files.

## What this is

A local-first, auditable Python ↔ Obsidian workflow for agentic, spec-driven
work. Four layers: the Obsidian vault is persistent memory, Python `src/` is the
deterministic bridge layer, the AI tool is the reasoning/editing layer, and Git
is the audit trail. Didactic overview + CLI cheat sheet: `docs/GUIDE.md`.

## Environment

- Development targets: native Windows (PowerShell, primary daily host since D085/D088) and native Linux (CachyOS). Repo root: the current checkout; vault: `vault/` resolved by `.frankenbrain/frankenbrain-workspace.yaml`. See `docs/CACHYOS-RESUME.md`.
- Python venv: `.venv`. Config: `.env.skills` and local env files.
- `src/` layout, tests in `tests/`, formatted with `black`.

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
`exit_code` values in `src/ollama_bridge.py`. In the current baseline the
vault is read-only from the model's perspective (graph queries and note reads
only); bounded writes via bridges for local models are gated on P5 + D058
(`decision-log` 2026-12-08, Option 1). Full contract: vault
`10_Specs/spec-ollama-bridge.md`; invocation example: `README.md#bridge-de-ollama`.

## Non-negotiable principles

1. **Think before coding** — state assumptions; ask when uncertain; never
   silently choose between interpretations.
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

Full detail: `CLAUDE.md`. These four are the operating subset used day to day;
the project-wide P1-P10 catalog (cited elsewhere as e.g. `(P6)`, `(P10)`)
lives in `SOUL.md`, "2. Core principles".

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

At the end of each task, apply the operator's final-report decision in vault
`00_System/decision-log.md` (entry 2026-09-26). The re-entry pointer is in
`00_System/project-context.md`.

## Safety and scope (hard limits)

- Never modify files outside the repo root or the vault root. Exceptions: (1) orchestration-lane delegates may work where the task needs (Orca worktrees, a small cwd for OpenCode), with a hard stop before any destructive, edge or major action (vault `decision-log`, 2026-10-26); (2) governed upstream updates (`upstream_apply`, spec 015 / D046 Escalón 3+) touching plugin/tool state under explicit approval or D058+rollback gates (`decision-log`, 2026-12-08).
- Never modify `.venv/` or any installed package directory.
- Never run without explicit approval: `rm -rf`, `git reset --hard`,
  `git clean -fd`, or mass renames.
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
  (`FBK_LEARNING_MODEL`). Promotion only with the operator
  (`python -m src.learning_capture --list`, `--mark`). On Windows test the hook
  with Git Bash, not WSL bash: `docs/learning/learning-capture.md`. Recurring
  failures across sessions: `python -m src.retry_episodes --transcripts DIR --group`
  (`failure_signature`).
- **Board** — `esbk-roadmap` has four views, the last "Arquitectura y
  gobernanza" with live data (`src/esbk_roadmap.py`, `docs/esbk-roadmap/`, vault
  `00_Frankenbrain/14_TABLERO_ARQUITECTURA`); with `fbk quota` it is the live
  observability of the harness. On Windows the user task `FBK esbk-roadmap`
  (`bin/esbk-roadmap-ensure.ps1`, at logon + daily 08:00) keeps it serving at
  `http://127.0.0.1:8765/`; do not start a second server by hand.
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
  (9 checks: vault-links, lesson-memory, black, secrets-gate, diff-guard,
  harvest-ledger, harvest-manifest, measurable-gate, pytest) and blocks the push if it fails. Enable once per clone with
  `git config core.hooksPath githooks` (already active in this checkout);
  conscious escape: `git push --no-verify`. `.github/workflows/ci.yml` is manual
  only (`workflow_dispatch`, Ubuntu; Windows optional via input) so the private
  repo does not burn billable minutes.
- **Local model per task** — Ollama models are chosen per task, not globally:
  capture uses `qwen3:4b`; tool research in vault checkpoint
  `20_Checkpoints/2026-11-30_fbk-aprendizaje-arquitectura`.

## Where to read more

- `CLAUDE.md` — full project rules (Claude's source; the shared parts mirror here).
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
