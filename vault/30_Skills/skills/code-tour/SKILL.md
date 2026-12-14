---
name: code-tour
description: Use when building a guided walkthrough of a codebase for a specific reader - produces CodeTour .tour files opening to real files and line ranges; never modifies source
origin: ECC (harvested 2026-05-31; rewritten for the vault 2026-08-03)
tags: [skill, onboarding, documentation]
do_not_trigger:
  - "review a pull request for bugs"
  - "summarize what changed in this diff"
  - "write API reference documentation"
dependencies:
  - [[spec-coding-standards]]
---
# Code Tour

Create **CodeTour** `.tour` files for codebase walkthroughs that open directly to real files and line ranges. Tours live in `.tours/` and follow the CodeTour format.

A good tour is a narrative for a specific reader:
- what they are looking at
- why it matters
- what path they should follow next

Only create `.tour` JSON files. Do not modify source code.

## When to Use

- user asks for a code tour, onboarding, architecture walkthrough, or PR tour
- user says "explain how X works" and wants a reusable guided artifact
- user wants a ramp-up path for a new engineer or reviewer
- task is better served by a guided sequence than a flat summary

## When NOT to Use

| Instead of code-tour | Use |
| --- | --- |
| A one-off explanation in chat is enough | answer directly |
| The user wants prose docs, not a `.tour` artifact | write repo docs |
| The task is implementation or refactoring | do the implementation work |

## Workflow

### 1. Discover

Explore the repo before writing anything:
- README and package/app entry points
- folder structure
- relevant config files
- the changed files if the tour is PR-focused

### 2. Infer the reader

| Request shape | Persona | Suggested depth |
| --- | --- | --- |
| "onboarding", "new joiner" | `new-joiner` | 9-13 steps |
| "quick tour", "vibe check" | `vibecoder` | 5-8 steps |
| "architecture" | `architect` | 14-18 steps |
| "tour this PR" | `pr-reviewer` | 7-11 steps |
| "why did this break" | `rca-investigator` | 7-11 steps |
| "explain how this feature works" | `feature-explainer` | 7-11 steps |

### 3. Read and verify anchors

Every file path and line anchor must be real:
- confirm the file exists
- confirm the line numbers are in range
- never guess line numbers

### 4. Write the `.tour`

Write to `.tours/<persona>-<focus>.tour`.

### 5. Validate

Before finishing:
- every referenced path exists
- every line or selection is valid
- the first step is anchored to a real file or directory
- the tour tells a coherent story rather than listing files

## Step Types

### Content (sparingly, usually closing step)

```json
{ "title": "Next Steps", "description": "You can now trace the request path end to end." }
```

### Directory (orient the reader to a module)

```json
{ "directory": "src/services", "title": "Service Layer", "description": "The core orchestration logic lives here." }
```

### File + line (default step type)

```json
{ "file": "src/auth/middleware.ts", "line": 42, "title": "Auth Gate", "description": "Every protected request passes here first." }
```

### Selection (one code block matters more than the whole file)

```json
{
  "file": "src/core/pipeline.ts",
  "selection": {
    "start": { "line": 15, "character": 0 },
    "end": { "line": 34, "character": 0 }
  },
  "title": "Request Pipeline",
  "description": "This block wires validation, auth, and downstream execution."
}
```

### Pattern (when exact lines may drift)

```json
{ "file": "src/app.ts", "pattern": "export default class App", "title": "Application Entry" }
```

### URI (for PRs, issues, or docs)

```json
{ "uri": "https://github.com/org/repo/pull/456", "title": "The PR" }
```

## Writing Rule: SMIG

Each description: **S**ituation, **M**echanism, **I**mplication, **G**otcha.

## Narrative Shape

1. orientation
2. module map
3. core execution path
4. edge case or gotcha
5. closing / next move

## Related

- Official upstream format: `microsoft/codetour`
