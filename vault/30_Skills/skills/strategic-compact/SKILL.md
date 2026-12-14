---
name: strategic-compact
description: Use when a long session approaches context limits, when switching between unrelated tasks mid-session, or after completing a major milestone - compact deliberately instead of relying on auto-compaction
origin: ECC (harvested 2026-05-31; rewritten for the vault 2026-08-03)
tags: [skill, context, compaction, session]
do_not_trigger:
  - "retrieve codebase context for a subagent"
  - "write a session checkpoint note"
  - "summarize a long document"
dependencies:
  - [[spec-coding-standards]]
  - [[spec-session-pack]]
---
# Strategic Compact Skill

Suggests manual context compaction at strategic points in your workflow rather than relying on arbitrary auto-compaction.

## When to Activate

- Running long sessions that approach context limits
- Working on multi-phase tasks (research → plan → implement → test)
- Switching between unrelated tasks within the same session
- After completing a major milestone and starting new work
- When responses slow down or become less coherent (context pressure)

## Why Strategic Compaction?

Auto-compaction triggers at arbitrary points:
- Often mid-task, losing important context
- No awareness of logical task boundaries
- Can interrupt complex multi-step operations

Strategic compaction at logical boundaries:
- **After exploration, before execution** — compact research context, keep implementation plan
- **After completing a milestone** — fresh start for next phase
- **Before major context shifts** — clear exploration context before different task

## The Hook (mechanical, not advice)

`suggest-compact.sh` ships in this directory. It counts tool calls per session and
prints a suggestion to stderr at a threshold — turning the guidance above into
something that fires on its own instead of relying on you remembering it (SOUL P9).

Add to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "Edit|Write",
      "hooks": [{
        "type": "command",
        "command": "~/.claude/skills/strategic-compact/suggest-compact.sh"
      }]
    }]
  }
}
```

That path resolves through the symlink `skills_install` creates, so the vault stays
the only copy.

**Tuning:** `COMPACT_THRESHOLD` sets the first suggestion (default 50). After the
threshold it reminds every 25 calls. Counter state lives in
`/tmp/claude-tool-count-$CLAUDE_SESSION_ID`.

**Verify it works before trusting it:**

```bash
export CLAUDE_SESSION_ID=probe
rm -f /tmp/claude-tool-count-probe
for i in 1 2 3 4; do COMPACT_THRESHOLD=3 bash suggest-compact.sh; done
# expect exactly one "[StrategicCompact] 3 tool calls reached" line, on call 3
```

> **Donor bug, do not reintroduce.** ECC's own `SKILL.md` documented this hook as
> `"command": "node …/suggest-compact.js"`. There is no `.js` file and the script is
> bash — that config fails silently, which is worse than no hook, because the hook
> appears to be installed. The block above comes from the script's own header and is
> the one that runs.

## Compaction Decision Guide

| Phase Transition | Compact? | Why |
|---|---|---|
| Research → Planning | Yes | Research context is bulky; plan is the distilled output |
| Planning → Implementation | Yes | Plan is in the task list or a file; free up context for code |
| Implementation → Testing | Maybe | Keep if tests reference recent code; compact if switching focus |
| Debugging → Next feature | Yes | Debug traces pollute context for unrelated work |
| Mid-implementation | No | Losing variable names, file paths, and partial state is costly |
| After a failed approach | Yes | Clear the dead-end reasoning before trying a new approach |

## What Survives Compaction

| Persists | Lost |
|---|---|
| AGENTS.md / CLAUDE.md instructions | Intermediate reasoning and analysis |
| Task list (todowrite) | File contents previously read |
| Files on disk | Multi-step conversation context |
| Git state (commits, branches) | Tool call history and counts |
| Vault notes (20_Checkpoints/) | Nuanced user preferences stated verbally |

## Best Practices

1. **Compact after planning** — once plan is finalized, compact to start fresh
2. **Compact after debugging** — clear error-resolution context before continuing
3. **Don't compact mid-implementation** — preserve context for related changes
4. **Write before compacting** — save important context to vault notes or checkpoint files before compacting
5. **Use checkpoint notes** — write a session checkpoint to `20_Checkpoints/` before compacting so context is recoverable

## Token Optimization Patterns

### Context Composition Awareness

Monitor what's consuming your context window:
- **AGENTS.md / instruction files** — always loaded, keep lean
- **Loaded skills** — each skill adds 1-5K tokens
- **Conversation history** — grows with each exchange
- **Tool results** — file reads, search results add bulk

### Duplicate Instruction Detection

Common sources of duplicate context:
- Same rules in both project root and tool-specific instruction files
- Skills that repeat AGENTS.md instructions
- Multiple skills covering overlapping domains
