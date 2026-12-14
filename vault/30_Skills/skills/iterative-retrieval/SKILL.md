---
name: iterative-retrieval
description: Use when spawning subagents that need codebase context they cannot predict upfront, when hitting context-too-large or missing-context failures, or when designing retrieval pipelines for code exploration
origin: ECC (harvested 2026-05-31; rewritten for the vault 2026-08-03)
tags: [skill, context, retrieval, subagent]
do_not_trigger:
  - "compact the session before the context limit"
  - "search the vault for a note by keyword"
  - "build a guided walkthrough of the codebase"
dependencies:
  - [[spec-coding-standards]]
---
# Iterative Retrieval Pattern

Solves the "context problem" in multi-agent workflows where subagents don't know what context they need until they start working.

## When to Activate

- Spawning subagents that need codebase context they cannot predict upfront
- Building multi-agent workflows where context is progressively refined
- Encountering "context too large" or "missing context" failures
- Designing retrieval pipelines for code exploration
- Optimizing token usage in agent orchestration

## The Problem

Subagents are spawned with limited context. They don't know:
- Which files contain relevant code
- What patterns exist in the codebase
- What terminology the project uses

Standard approaches fail:
- **Send everything**: Exceeds context limits
- **Send nothing**: Agent lacks critical information
- **Guess what's needed**: Often wrong

## The Solution: Iterative Retrieval

A 4-phase loop that progressively refines context:

```
┌─────────────────────────────────────────────┐
│                                             │
│   ┌──────────┐      ┌──────────┐            │
│   │ DISPATCH │─────│ EVALUATE │            │
│   └──────────┘      └──────────┘            │
│        ▲                  │                 │
│        │                  ▼                 │
│   ┌──────────┐      ┌──────────┐            │
│   │   LOOP   │─────│  REFINE  │            │
│   └──────────┘      └──────────┘            │
│                                             │
│        Max 3 cycles, then proceed           │
└─────────────────────────────────────────────┘
```

### Phase 1: DISPATCH

Initial broad query to gather candidate files:

```python
initial_query = {
    "patterns": ["src/**/*.py", "lib/**/*.py"],
    "keywords": ["authentication", "user", "session"],
    "excludes": ["*.pyc", "__pycache__"]
}

candidates = vault_search(initial_query)
```

### Phase 2: EVALUATE

Assess retrieved content for relevance:

```python
def evaluate_relevance(files, task):
    return [
        {
            "path": f.path,
            "relevance": score_relevance(f.content, task),
            "reason": explain_relevance(f.content, task),
            "missing_context": identify_gaps(f.content, task),
        }
        for f in files
    ]
```

Scoring criteria:
- **High (0.8-1.0)**: Directly implements target functionality
- **Medium (0.5-0.7)**: Contains related patterns or types
- **Low (0.2-0.4)**: Tangentially related
- **None (0-0.2)**: Not relevant, exclude

### Phase 3: REFINE

Update search criteria based on evaluation:

```python
def refine_query(evaluation, previous_query):
    return {
        "patterns": previous_query["patterns"] + extract_patterns(evaluation),
        "keywords": previous_query["keywords"] + extract_keywords(evaluation),
        "excludes": previous_query["excludes"] + [
            e["path"] for e in evaluation if e["relevance"] < 0.2
        ],
        "focus_areas": list(set(
            gap for e in evaluation for gap in e["missing_context"]
        )),
    }
```

### Phase 4: LOOP

Repeat with refined criteria (max 3 cycles):

```python
async def iterative_retrieve(task, max_cycles=3):
    query = create_initial_query(task)
    best_context = []

    for cycle in range(max_cycles):
        candidates = await retrieve_files(query)
        evaluation = evaluate_relevance(candidates, task)

        high_relevance = [e for e in evaluation if e["relevance"] >= 0.7]
        if len(high_relevance) >= 3 and not has_critical_gaps(evaluation):
            return high_relevance

        query = refine_query(evaluation, query)
        best_context = merge_context(best_context, high_relevance)

    return best_context
```

## Practical Examples

### Example 1: Bug Fix Context

```
Task: "Fix the authentication token expiry bug"

Cycle 1:
  DISPATCH: Search for "token", "auth", "expiry" in src/**
  EVALUATE: Found auth.py (0.9), tokens.py (0.8), user.py (0.3)
  REFINE: Add "refresh", "jwt" keywords

Cycle 2:
  DISPATCH: Search refined terms
  EVALUATE: Found session_manager.py (0.95), jwt_utils.py (0.85)
  REFINE: Sufficient context

Result: auth.py, tokens.py, session_manager.py, jwt_utils.py
```

### Example 2: Feature Implementation

```
Task: "Add rate limiting to API endpoints"

Cycle 1:
  DISPATCH: Search "rate", "limit", "api" in routes/**
  EVALUATE: No matches — codebase uses "throttle" terminology
  REFINE: Add "throttle", "middleware" keywords

Cycle 2:
  DISPATCH: Search refined terms
  EVALUATE: Found throttle.py (0.9), middleware/__init__.py (0.7)
  REFINE: Need router patterns

Cycle 3:
  DISPATCH: Search "router", "blueprint" patterns
  EVALUATE: Found router_setup.py (0.8)
  REFINE: Sufficient context

Result: throttle.py, middleware/__init__.py, router_setup.py
```

## Best Practices

1. **Start broad, narrow progressively** — don't over-specify initial queries
2. **Learn codebase terminology** — first cycle often reveals naming conventions
3. **Track what's missing** — explicit gap identification drives refinement
4. **Stop at "good enough"** — 3 high-relevance files beats 10 mediocre ones
5. **Exclude confidently** — low-relevance files won't become relevant
