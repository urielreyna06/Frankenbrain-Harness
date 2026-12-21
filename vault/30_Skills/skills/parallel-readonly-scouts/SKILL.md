---
name: parallel-readonly-scouts
description: Use for parallel read-only investigations — varios scouts de solo lectura investigan alternativas en paralelo sin cambiar archivos, y el orquestador compara y une sus resultados; several read-only scouts research alternatives concurrently and the orchestrator merges their results
tags: [paralelo, parallel, scouts, readonly, investigar, investigaciones, investigations, alternativas, opciones, comparar, compare, hallazgos, findings]
do_not_trigger:
  - "implement the change in code"
  - "modificar el código fuente"
  - "single sequential investigation"
  - "supervised backlog orchestration"
---

# Parallel read-only scouts

Replaces the Firstmate scout route ([[decision-log]] 2026-12-21, D110/D113): Firstmate needs a global npm install plus WSL, this native skill needs neither.

## When this applies

- Two or more independent questions that can be answered at the same time: "investiga en paralelo", "varias investigaciones independientes", parallel research, read-only audits, or comparing library and queue options side by side before deciding.
- Everything stays read-only. A scout that concludes a change is needed reports it; it never makes the change.

## Procedure

1. Split the request into independent scout briefs, one file per scout under `.frankenbrain/scouts/<task>/brief-<n>.md`. Each brief is self-contained: the question, the exact scope, and the evidence it must bring back.
2. Ask for the width before launching: `fbk quota --width --json`. The number is `width.width` (the JSON `width` field is an object with `width`, `resource_width` and `quota_width`): the maximum number of parallel workers (min of local resources and available provider quota). Never launch more scouts than the width; if width is 0, wait or run one scout at a time.
3. Dispatch one scout per brief through `bin/fbk-delegate`, each on a different provider route so the investigations stay independent:

```bash
bin/fbk-delegate --task-id <task>-scout-<n> --prompt-file <brief.md> \
  --repo <allowlisted repo> --cwd <repo or its linked worktree> \
  --route <provider>:<model> --budget <tokens> \
  --dest .frankenbrain/scouts/<task>/out-<n>.md < /dev/null
```

Routes follow the dispatcher format (`claude:<model>`, `codex:<model>`, `agy:<model>`, `muse:<model>`, `opencode:<model>`); vary the provider per scout. Close stdin (`< /dev/null`) and let the dispatcher timeout bound each run.

4. Every brief orders the same handoff note, returned on stdout by the scout (the dispatcher writes `--dest`) as its only deliverable:
   - **Findings** — the answer, in a few lines.
   - **Evidence** — files, paths and commands that back each claim.
   - **Not verified** — what the scout could not check.
   - **Open questions** — anything the orchestrator must resolve while merging.
5. Merge as orchestrator: deduplicate the findings, resolve contradictions against files or command output (delegate output is not evidence until checked), and report one consolidated answer that names what each scout covered.

## Read-only contract

- Scouts never write files, edit, commit, install, delete, rename, push or change config; they only read, search and run read-only commands.
- One brief per question: if two scouts would need the same answer, they are one scout.
- No permission bypass flags on any route, and no scout writes into the vault directly; vault writes stay with the orchestrator through the `bin/fbk` bridges.
- Destructive, edge or major follow-ups discovered while scouting are denied and logged for a council, per the hard-stop rule in [[decision-log]] (D110).
