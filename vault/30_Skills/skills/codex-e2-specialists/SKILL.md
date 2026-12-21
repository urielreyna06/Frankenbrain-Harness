---
name: codex-e2-specialists
description: Use when a task needs a specialist agent instead of a generalist — elegir al especialista E2 de Codex según nivel y propósito (arquitectura, seguridad, fiabilidad SRE, pruebas de API, QA, DevOps, revisión de código, documentación técnica); choose a Codex specialist agent by tier and purpose (architecture, security, reliability, API testing, QA, DevOps, code review)
tags: [especialista, specialist, agent, tier, arquitectura, architecture, seguridad, security, sre, fiabilidad, reliability, pruebas, testing, api, revisar, review]
do_not_trigger:
  - "source-first security audit"
  - "auditoría de seguridad del código"
  - "run local ci lint test build checks"
  - "supervised backlog orchestration waves"
  - "playwright browser e2e screenshots"
---

# Codex E2 specialists

Bridge to the 12 curated Codex specialist agents (`agency-agents`, MIT) installed in `C:\Users\ureyn\.codex\agents\*.toml`; each of those 12 files carries the header `# managed-by: fbk-carril-e` with its tier (other files in that folder belong to `frankenbrain-core` or local Codex defaults). Each file defines `name`, `model`, `description` and `developer_instructions`. The adoption record lives in [[decision-log]] (2026-10-20 and 2026-12-21); this skill is the executable route to those agents.

## The 12 specialists

| Archivo | Nivel | Modelo | Úsalo para |
|---|---|---|---|
| security-architect | heavy | gpt-6-astra | Arquitectura de seguridad: threat modeling, trust boundaries, diseño seguro; security architecture reviews |
| sre-site-reliability-engineer | heavy | gpt-6-astra | SRE: SLOs, error budgets, observability, fiabilidad de sistemas en producción |
| software-architect | heavy | gpt-6-astra | Arquitectura de software: system design, domain-driven design, decisiones técnicas |
| multi-agent-systems-architect | heavy | gpt-6-astra | Sistemas multi-agente: topología, coordinación, gobernanza de agentes |
| api-tester | medium | gpt-6.1-sol | Pruebas de API: validación funcional, performance y QA de endpoints e integraciones |
| code-reviewer | medium | gpt-6.1-sol | Revisión de código: correctitud, mantenibilidad, seguridad y performance del diff |
| devops-automator | medium | gpt-6.1-sol | DevOps: automatización de infraestructura, pipelines CI/CD y operaciones cloud |
| technical-writer | medium | gpt-6.1-sol | Documentación técnica: referencias de API, README y tutoriales |
| test-automation-engineer | medium | gpt-6.1-sol | Automatización E2E: Playwright y Cypress, selectores resilientes, flakes |
| evidence-collector | light | gpt-6-luna | QA con evidencia: issues reproducibles, capturas y alcance declarado no probado |
| minimal-change-engineer | light | gpt-6-luna | Cambio mínimo: el arreglo acotado que se pidió, sin scope creep; minimal fix |
| support-responder | light | gpt-6-luna | Soporte: respuestas a usuarios y resolución de incidencias de cliente |

## Selection: tier first, then purpose

- **light** (gpt-6-luna): tarea mecánica y acotada — un arreglo mínimo, recoger evidencia, responder soporte.
- **medium** (gpt-6.1-sol): revisión, pruebas, documentación o implementación ya planificada.
- **heavy** (gpt-6-astra): arquitectura, seguridad, fiabilidad o diseño de sistemas.

Examples: "arquitectura de seguridad" goes to security-architect; "pruebas de API" to api-tester; "SRE, SLOs y fiabilidad" to sre-site-reliability-engineer; "arreglo mínimo" to minimal-change-engineer.

## Launch: the dispatcher has no agent flag

`src/delegate_dispatch.py` validates routes as `codex:<model>` with an optional effort segment (`minimal`, `low`, `medium`, `high`, `xhigh`) and sends the prompt on stdin; there is no flag to select a Codex agent profile. So the profile travels inside the brief:

1. Pick the agent from the table and open `C:\Users\ureyn\.codex\agents\<slug>.toml`.
2. Build the brief file: paste the file's `developer_instructions` verbatim at the top, then the task with scope, repo paths and the verification command.
3. Launch through the B21/B22 gate, using the `model` field of the chosen agent file as the route model:

```bash
bin/fbk-delegate --task-id <task>-e2 --prompt-file <brief.md> \
  --repo <allowlisted repo> --cwd <repo or its linked worktree> \
  --route codex:<model from the toml> --budget <tokens> \
  --dest .frankenbrain/delegate-out/<task>-e2.md < /dev/null
```

4. Verify the output against files or command results before reporting; a specialist's answer alone is not evidence.

## Boundaries

- A source-first vulnerability audit of this codebase belongs to the `security-audit` skill; running scoped lint, test and build checks after an edit belongs to `ci-verification`; supervised backlog waves belong to `fbk-orchestration`; browser E2E in this session belongs to `playwright-cli-workflow`.
- This skill only routes and briefs. It never edits the agent files in `~/.codex/agents`; those are managed upstream (`fbk-carril-e`) and refresh through the harvest lane.
