---
name: council
description: Use when a decision has multiple credible paths and no obvious winner, when tradeoffs need surfacing explicitly, or when the user asks for dissent, second opinions, or a go/no-go challenged adversarially - not for code review or implementation planning
origin: ECC (harvested 2026-05-31; rewritten for the vault 2026-08-03)
tags: [skill, decision, deliberation]
do_not_trigger:
  - "code review bugs"
  - "implementation step planning"
  - "routine bug fix"
dependencies:
  - [[spec-coding-standards]]
  - [[spec-decision-log]]
---
# Council

Convene three external advisors for ambiguous decisions, from providers
other than the orchestrator, chosen by `fbk quota --width` order:
- a Skeptic voice
- a Pragmatist voice
- a Critic voice

Unattended mode (directive 2026-12-21, D110): never ask the operator. The
council decides, the decision is logged in [[decision-log]] with
`Status: Accepted (council)`, and the workflow resumes. Mechanical hard
stops are never overridable by a council; a council only selects among
alternatives the hard stop allows.

For **decision-making under ambiguity** — not code review, implementation planning, or architecture design.

## When to Use

Use council when:
- a decision has multiple credible paths and no obvious winner
- you need explicit tradeoff surfacing
- the user asks for second opinions, dissent, or multiple perspectives
- conversational anchoring is a real risk
- a go / no-go call would benefit from adversarial challenge

Examples:
- monorepo vs polyrepo
- ship now vs hold for polish
- feature flag vs full rollout
- simplify scope vs keep strategic breadth

## When NOT to Use

| Instead of council | Use |
| --- | --- |
| Verifying whether output is correct | the `ai-regression-testing` skill |
| Breaking a feature into implementation steps | plan it directly; no planner agent exists yet |
| Reviewing code for bugs or security | review directly; no reviewer agent exists yet |
| Straight factual questions | answer directly |
| Obvious execution tasks | do the task |

## Roles

| Voice | Lens |
| --- | --- |
| Skeptic | premise challenge, simplification, assumption breaking |
| Pragmatist | shipping speed, user impact, operational reality |
| Critic | edge cases, downside risk, failure modes |

Each voice gets **only the frozen brief** plus its role line, never the conversation or the author's position. That is the anti-anchoring mechanism.

## Workflow

### 1. Extract the real question

Reduce the decision to one explicit prompt: what are we deciding, which 2-4 options, which constraints, what counts as success.

### 2. Gather only the necessary context

Codebase-specific decisions get compact file:line evidence; strategic ones skip repo snippets unless they change the answer.

### 3. Freeze the brief

Write one immutable brief: a `# Title` line, the question, 2-4 options, constraints, success criterion and compact evidence. Add `Reversible default: <option>` when one option is the lowest-scope reversible choice. Record its sha256; that hash identifies the council in the log. Do not share your own position with any voice.

### 4. Run the council

```text
python -m src.council --brief-file <brief.md> --level <moderado|complejo|critico> --author <your provider>
```

`src/council.py` picks three voices from providers other than the author (routes in `config/council-routes.json`), dispatches them through `fbk-delegate` machinery, validates each JSON vote and redacts secrets. `--dry-run` shows the selected voices without dispatching.

Synthesis rules (in code): a 2-of-3 majority wins; a `safety_veto` blocks the option it vetoes even with a majority; a tie uses the declared reversible default; fewer than 2 valid voices from 2 providers ends `Blocked`. Exit 0 decided, 3 blocked, 2 usage error.

### 5. Log and resume

Append the printed entry to [[decision-log]] through the vault bridge (brief sha256, voices, routes, confidences, `Status: Accepted (council)` or `Blocked`). Then execute the first action of the decision without asking the operator. On `Blocked`, take the reversible default if one was declared; otherwise keep the item open as `Bloqueado-council` and continue with other work.

## Persistence Rule

In unattended mode every council is logged in [[decision-log]]; raw briefs and replies stay in the state dir audit (`<state>/council/<sha256>.jsonl`). Do not create ad-hoc notes elsewhere.

## Multi-Round Follow-up

Default is one round. A split council can get a second round with a third provider as tie-breaker (2026-12-21: Muse broke the Graphify and `core_rule` ties).

## Anti-Patterns

- using council for code review
- using council when the task is just implementation work
- feeding the voices the conversation transcript or the author's position
- using a council to override a hard stop
- hiding disagreement in the logged entry

## Related

- `ai-regression-testing` skill — adversarial verification
- [[spec-decision-log]] — durable decision storage
