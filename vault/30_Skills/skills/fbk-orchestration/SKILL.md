---
name: fbk-orchestration
description: Use when supervised FBK backlog work needs brainstorming, planning, TDD, workload-tiered model routing, optional Orca delegation, and verified closure.
tags: [skill, orchestration, orca, council, opencode]
do_not_trigger:
  - "orca worktree terminal"
  - "embedded browser control"
  - "standalone lint check"
---

# FBK supervised orchestration

Reference run: D005 (`docs/audits/D005-inventory-backups.md`, 2026-10-24). Specs: `specs/005-fbk-orchestration-skill/`, `specs/012-orca-multiagent-flows/` (stage lane).

The orchestrator coordinates, verifies and closes. Delegates draft and review. Delegate output is never evidence until the orchestrator checks it against files, hashes or command results.

## Reparto responsable de agentes y presupuesto

Esta sección aplica la decisión del operador de 2026-11-21 en [[decision-log]] a cada tarea supervisada. La tabla de modelos por nivel orienta la capacidad requerida, pero no obliga a consumir un proveedor concreto ni a lanzar todos los agentes.

1. **Inventariar antes de asignar.** Consultar el estado actual de agentes y CLIs disponibles, identidad efectiva de proveedor, cuenta y modelo cuando la herramienta la exponga, límites o cuota restante comprobables y trabajos ya activos. Una CLI instalada no demuestra que tenga sesión, crédito o integración supervisable. Registrar lo desconocido como «no verificado»; no inferir que dos CLIs tienen cuotas independientes.
2. **Reutilizar y dimensionar.** Leer el enunciado, el estado en disco y las evidencias; conservar los entregables válidos. Dividir solo el trabajo pendiente en unidades con dueño de archivos, criterio de salida y verificación. Hacer directamente lo trivial cuando delegar costaría más. Reservar modelos o agentes costosos para razonamiento, riesgo o revisión que lo requieran; usar el proveedor suficiente y más económico conocido sin rebajar los requisitos de calidad.
3. **Limitar gasto y concurrencia.** No abrir agentes por sistema. Elegir el mínimo de workers que acelere tareas independientes sin saturar cuota, memoria, contexto o recursos locales. Enviar briefs breves con rutas, hechos verificados, restricciones y comando de verificación; no copiar transcripciones completas ni secretos. Ninguna compra, instalación, recarga de saldo ni aumento de gasto se presupone autorizado.
4. **Aislar recursos y escrituras.** Un solo escritor por archivo. El navegador autenticado y Excel/escritorio tienen un usuario activo a la vez. Antes de transferir un carril, pedir al agente anterior que pare y confirme la cesión; registrar qué terminó, qué falta y qué evidencias son reales. El siguiente agente comprueba el estado actual antes de escribir. No reabrir una tarea ya cubierta por un worker activo ni lanzar reemplazos por silencio.
5. **Recuperar ante cuota o sesión agotada.** Registrar el error y el punto exacto de avance; comprobar otra ruta disponible antes de continuar con el contexto mínimo. No reintentar a ciegas ni presentar un lanzamiento anunciado como ejecución. Si una dependencia externa falta, continuar partes independientes y declarar el resto pendiente.
6. **Cerrar con identidad y evidencia.** Informar agente, modelo/backend real si se pudo comprobar, archivos producidos, pruebas y límites. Revisar PDFs/ZIP/capturas o tests según el entregable; ninguna afirmación del delegado basta por sí sola. Distinguir «completo», «parcial» y «no ejecutado».

En cada brief de Codex que incluya pytest en Windows, asignar un directorio nuevo por corrida dentro del worktree. Usar en PowerShell `python -m pytest --basetemp=".frankenbrain/pytest-$([guid]::NewGuid())"` con las pruebas elegidas. No reutilizar un directorio porque pytest vacía su contenido.

## Roles

Para cada tanda no trivial, comprobar `fbk quota --width` y usar al menos dos proveedores disponibles. El revisor del advisor gate debe ser siempre de un proveedor distinto al ejecutor. Registrar ambos proveedores y la disponibilidad comprobada; si no hay dos disponibles, la tanda queda pendiente de ese gate.

The main agent owns classification, integration and verification. For a Claude subtask, use Haiku for Trivial/Leve, Sonnet for Moderado, and Opus for Complejo/Crítico. A delegate receives only its assigned phase and minimum verified context in its own worktree. Announce subtask, level, model and reason before launching; log subtask, worktree and result. Do not delegate work the orchestrator can complete more cheaply itself.

The pre-existing OpenCode DeepSeek/Muse lane remains an opt-in specialist lane under spec 012. It does not replace the five-level Claude mapping for new delegated subtasks; run only one `opencode run` at a time. Codex may act as orchestrator or critic when the task and available harness call for it. Delegate output is evidence only after the orchestrator checks it.

## Stages

One active stage at a time on the same files. Announce each stage in its Orca terminal as `[Dnnn · stage · agent · model]` and keep the worktree visible ([[decision-log]], 2026-10-23).

1. **Route and re-enter.** Follow the FBK re-entry chain and [[skills-index]]; pick the backlog item; state its DoD.
2. **Council, only when needed.** Convene it for a decision with several credible paths (see the `council` skill). Do not reopen a council that already closed unless a new risk appears.
3. **Inspect real state** before resuming anything in flight: files on disk, processes, `git status`.
4. **Execute deterministically.** Prefer existing tools (`git bundle`, diffs, hashes) and one-shot scripts under `.frankenbrain/backups/<item>/` over new FBK tooling. Back up every existing file before changing it.
5. **Delegate by workload.** Classify each subtask and send a fact brief with verified context, owned files, assigned phases and a verify command. Research/review briefs are read-only; coding delegates edit only their isolated worktree. The orchestrator reviews and integrates. Every delegate ends with a handoff note (done, files, commands with real output, not verified, discarded hypotheses, pending); see [[politica-orquestacion]].
6. **Review.** Send the draft and the evidence to the review model. Verify each finding before accepting or rejecting it. For a non-trivial delegated task this is the advisor gate: up to 2-3 rounds against the acceptance criteria, `fail_open=false` (no reviewer response or no evidence means the task is not closed); see [[politica-orquestacion]].
7. **Verify and close.** Recheck every number, hash and claim against evidence; compare `git status` before and after to catch out-of-band writes; mark the item only if the DoD holds; register new findings as backlog `Dnnn` instead of fixing them in passing; end with the FBK final report.

## Lane inside the superpowers flows (spec 012)

Keep one active stage on the same files. For each subtask, classify separately and send only the applicable phase: brainstorming/options when there are credible alternatives; plan/SDD for Moderado+; RED→GREEN for logic; review with independent evidence; verification rerun by the orchestrator. Use Orca worktrees when delegation is justified. The delegate never repeats the whole cycle or merges directly.

## Size and gates (D051; supersedes the four-tier table)

`config/workload-routing.json` is the active model/effort/phase profile. Run `bin/fbk workload_router --prompt-file <file> [--files N] [--signals JSON] [--level LEVEL]` before a task; `bin/fbk-work` does that preflight and selects the actual Claude model for a one-shot task. The Claude `UserPromptSubmit` hook advises on every interactive prompt, but cannot switch the active model. State the detected level, applicable phases and assigned model in one line. If scope is unknown, Moderado is provisional until inspection. Use the lowest sufficient level; explicit user override is logged, while observed security/data risk remains a floor.

| Level | Files | Regression | Tests | Design | Data / infra | Model / thinking | Approx. tokens |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Trivial | 1 | none | direct smoke | none | none | Haiku / low | 2–4k |
| Leve | 1–3 | local | focal when logic changes | local | none | Haiku / medium | 4–10k |
| Moderado | 2–5 | one flow | unit + integration as applicable | one choice | bounded local data | Sonnet / medium | 10–25k |
| Complejo | 6–12 / cross-cutting | cross-system | unit + integration + critical E2E | several choices | sensitive data / non-prod infra | Opus / high | 25–60k |
| Crítico | 13+ / irreversible | loss/security/service | full suite + E2E + rollback | architecture | production DB/infra/secrets | Opus / max if supported | 60–120k |

Phases: 0 intake; 1 research/reuse; 2 plan/G1; 3 scaffold only for a new system; 4 TDD or direct check; 5 review; 6 local commit/G2 only when requested or authorized. Trivial executes 0,4,5; Leve 0,1,4,5; Moderado 0,1,2,4,5; Complejo adds brainstorming only for alternatives; Crítico uses every applicable phase and a security/rollback review. Verification and final report always apply. Execute authorized work under preauthorization and gates; unresolved choices go to council (D110); Trivial/Leve proceed. `config/orchestration-preauth.json` (directive 2026-12-13) preauthorizes moderado, complejo and critico: the `UserPromptSubmit` hook then says "Preautorizado" and adds an "Orquesta" directive instead of asking; a missing or invalid file means no preauthorization. The hard stop still governs destructive, major and edge actions.

On a failed test, degraded result, newly discovered scope or HIGH/CRITICAL review finding, raise at least one level, record `escalated_to`, re-evaluate before continuing and do not blindly rerun a side-effecting prompt. Gates G1/G2 are recorded in the item's Orca terminal when relevant; prior attended approval may satisfy them. Push, PR, installs and trust prompts remain separate limits: deny and log what has no safe path, convene a council, and continue with permitted work.

## Delegate run rules (learnt 2026-10-25/26)

- One `opencode run` at a time: parallel runs deadlock on the models.dev cache lock.
- Run OpenCode from a small directory and pass files with `-f`: from a large repository cwd on cross-OS mounts it can hang during the project snapshot.
- Muse only through `--agent muse`: the default `build` agent fails on the REA MCP schema depth.
- Close stdin for every background delegate (`< /dev/null`): both `opencode run` and `codex exec` otherwise wait for input until the timeout (confirmed 2026-10-26).
- Wrap every delegate in `timeout`. Effort: Codex `-c model_reasoning_effort=medium`, OpenCode default variant (operator, 2026-10-26: budget plans). Higher effort only on workload-tier escalation or a recorded council decision (D110).
- Evidence: `.frankenbrain/backups/011/deepseek-stall-2026-10-25.md`.

## Hard stop

Delegates may work wherever the task needs ([[decision-log]] 2026-10-26). Before any destructive, edge or major action — deleting or overwriting data, history rewrites, mass renames, config or permission changes, installs, anything outside the item's worktree — deny and log destructive, edge or major actions and convene a council for a safe path: what and why, the evidence, and at least one conservative alternative. Unattended runs are enabled when the mechanical gates pass (D058, D092, D110, D111).

## Commands (D005 run; delegation via fbk-delegate since B22)

Resolve the Orca CLI as in the `orca-workflow` skill (`ORCA_CLI_COMMAND`, else `orca-ide` in WSL).

```bash
orca-ide terminal create --worktree name:<n> --title "Dnnn · DeepSeek V4 Pro · <stage>" --command "tail -f <log>" --json
orca-ide terminal send --terminal <handle> --text "<command>" --enter --json
orca-ide terminal read --terminal <handle> --json

# Every delegate launch goes through the B21/B22 gate (allowlist, budget, log, fallback).
# Ad hoc `opencode run` / `codex exec` / `claude -p` calls are not allowed (B22, 2026-11-05).
bin/fbk-delegate --task-id <Dnnn-stage> --prompt-file <brief.md> \
  --repo <allowlisted repo> --cwd <repo or its linked worktree> \
  --route <route> --budget <tokens> --max-attempts 1 --timeout <total s> \
  --dest .frankenbrain/delegate-out/<Dnnn-stage>.md --log <dispatch.jsonl> < /dev/null
# Routes by load: codex:gpt-6-luna:low (mechanical/docs), claude:haiku | claude:sonnet:low (light),
# claude:sonnet | codex:<model>:medium (implementation), claude:opus (architecture/critical review),
# opencode:opencode-go/deepseek-v4-pro:medium (only medium; kill after 10 min hung).
# agy:<model>[:<effort>] (Antigravity; effort: low|medium|high|xhigh|max).
# agy uses --print=<prompt> and JSON output in the validated task cwd; no extra --add-dir.
# Only status SUCCESS with a non-empty response is accepted; response is the saved text.
# agy.exe is available on native Windows when installed on PATH; a missing CLI yields spawn_error.
# muse:<model>[:<effort>] uses muse exec --json and --workspace; no bypass flags.
# --timeout is the total subprocess timeout (default 600 s); --startup-timeout remains a legacy alias.
# Exit: 0 ok, 3 blocked, 4 failed, 5 no_go, 6 budget.
# New repos need an allowlist entry in config/delegate.toml (committed, reviewed).
```

Redirect delegate output to files so the run is auditable; a delegate run can take several minutes, so wait on the process, not on a fixed sleep.

## Limits

- No permission bypass, no `--dangerously-skip-permissions`, no `opencode run --auto`, no Relay or yolo, no unapproved commercial providers.
- Vault reads and writes only through `bin/fbk` bridges. `read_note` emits the note byte-exact (D039, fixed 2026-10-26).
- Never copy secrets into backups or briefs; hash account state instead of copying it.
- Publish, push or delete remote refs only through gated paths (`worker_verify` + `local_ci --fast` + advisor gate, or the `FBK Harness Sync` task); otherwise deny and log.
- Scheduled healthchecks and upstream comparisons report only; adoption is separate FBK work with tests and review.
