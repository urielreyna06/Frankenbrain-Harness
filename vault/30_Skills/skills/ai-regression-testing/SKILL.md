---
name: ai-regression-testing
description: Use after an AI agent modifies API routes or backend logic, or after fixing a bug that must not reappear - covers the blind spots created when the same model both writes and reviews the code
origin: ECC (harvested 2026-05-31; rewritten for the vault 2026-08-03)
tags: [skill, testing, regression, ai]
do_not_trigger:
  - "run lint and build after a local edit"
  - "write a first unit test for a new feature"
  - "triage a production outage"
dependencies:
  - [[spec-coding-standards]]
  - [[spec-debugging]]
---
# AI Regression Testing

Testing patterns for AI-assisted development, where the same model writes code and reviews it — creating systematic blind spots that only automated tests can catch.

## When to Activate

- AI agent has modified API routes or backend logic
- A bug was found and fixed — need to prevent re-introduction
- Project has a sandbox/mock mode for DB-free testing
- Running review after code changes
- Multiple code paths exist (sandbox vs production, feature flags, etc.)

## The Core Problem

When an AI writes code and then reviews its own work, it carries the same assumptions into both steps:

```
AI writes fix → AI reviews fix → AI says "looks correct" → Bug still exists
```

The pattern: **sandbox/production path inconsistency** is the #1 AI-introduced regression.

## Regression Test Patterns (pytest)

### Testing Response Shape

```python
# tests/test_api_profile.py
REQUIRED_FIELDS = [
    "id", "email", "full_name", "phone",
    "role", "created_at", "notification_settings",
]


class TestUserProfile:
    def test_returns_all_required_fields(self, client):
        response = client.get("/api/user/profile")
        assert response.status_code == 200
        data = response.json()
        for field in REQUIRED_FIELDS:
            assert field in data

    def test_notification_settings_not_undefined(self, client):
        response = client.get("/api/user/profile")
        data = response.json()
        assert "notification_settings" in data
```

### Testing Sandbox/Production Parity

Most common AI regression: fixing production path but forgetting sandbox path (or vice versa).

```python
def test_sandbox_production_return_same_fields(self, sandbox_client):
    response = sandbox_client.get("/api/user/profile")
    data = response.json()
    for field in REQUIRED_FIELDS:
        assert field in data
```

## Common AI Regression Patterns

### Pattern 1: Sandbox/Production Path Mismatch

**Most common** — AI adds field to production path only.

```python
# FAIL: AI adds field to production path only
if is_sandbox_mode():
    return {"data": {"id": id, "email": email, "name": name}}
# Production path
return {"data": {"id": id, "email": email, "name": name, "notification_settings": ns}}

# PASS: Both paths return the same shape
if is_sandbox_mode():
    return {"data": {"id": id, "email": email, "name": name, "notification_settings": None}}
return {"data": {"id": id, "email": email, "name": name, "notification_settings": ns}}
```

### Pattern 2: SELECT Clause Omission

Adding a column to response but not to the database query.

```python
# FAIL
data = db.query("SELECT id, email, name FROM users WHERE id = ?", uid)
return {**data, "notification_settings": data["notification_settings"]}
# → notification_settings is always None

# PASS: Select new field explicitly
data = db.query("SELECT id, email, name, notification_settings FROM users WHERE id = ?", uid)
```

### Pattern 3: Error State Leakage

```python
# FAIL: Error state set but old data not cleared
except DatabaseError:
    set_error("Failed to load")
    # data still shows previous values!

# PASS: Clear related state on error
except DatabaseError:
    set_data([])
    set_error("Failed to load")
```

## Strategy: Test Where Bugs Were Found

Don't aim for 100% coverage. Instead:

```
Bug found in /api/user/profile     → Write test for profile API
Bug found in /api/user/messages    → Write test for messages API
No bug in /api/user/notifications  → Don't write test (yet)
```

**Why this works with AI development:**
1. AI tends to make the **same category of mistake** repeatedly
2. Bugs cluster in complex areas (auth, multi-path logic, state management)
3. Once tested, that exact regression **cannot happen again**
4. Test count grows organically with bug fixes — no wasted effort

## Procedure: Recurring Failure to Regression Case

When the same failure comes back (a bug that was fixed and returned, or the same failure episode repeating), turn it into a regression case with evidence that can be checked. A case that never failed proves nothing.

1. Write the test from the failure and name it after the bug. Keep it small and deterministic.
2. Prove it fails on the previous commit. Check out the commit before the fix in a separate worktree (`git worktree add <dir> <sha_before>`), copy the test there and run `python -m pytest <test_file>::<test_name> -q`. It must fail. Record `<sha_before>`.
3. Prove it passes on the fix. Run the same command on the fix commit. It must pass. Record `<sha_after>`.
4. Run `python -m src.diff_guard --root .` (add `--staged` to check only the index). The verdict must be `CLEAN`: no deleted `def test_*`, no deleted `assert`, no new `skip`/`xfail` without a reason.

Put both SHAs in the test docstring or the commit message. If step 2 passes, the test does not capture the bug: fix the test, not the claim.

Real example: `tests/test_regression_retry_episodes.py` — session 3ea0a36e (2026-08-30), a PreToolUse hook deny (`BLOCKED: --no-verify`) classified as `other` instead of `hook-denied`. It fails on `1f8ad7fe7014365f03ec5af71b481085adc9870c` and passes on `16baa571536a77616d4fcb18a354bad8ba69939e` (T13 fix); both SHAs are in the test docstring and `diff_guard` reported CLEAN.

## Quick Reference

| AI Regression Pattern | Test Strategy | Priority |
|---|---|---|
| Sandbox/production mismatch | Assert same response shape in both modes | High |
| SELECT clause omission | Assert all required fields in response | High |
| Error state leakage | Assert state cleanup on error | Medium |
| Missing rollback | Assert state restored on API failure | Medium |

## DO / DON'T

**DO:**
- Write tests immediately after finding a bug (before fixing it if possible)
- Test the API response shape, not the implementation
- Run tests as the first step of every bug-check
- Keep tests fast (sandbox mode, no DB needed)
- Name tests after the bug they prevent

**DON'T:**
- Write tests for code that has never had a bug
- Trust AI self-review as a substitute for automated tests
- Skip sandbox path testing because "it's just mock data"
- Aim for coverage percentage — aim for regression prevention
