---
name: ci-verification
description: Use when you need to run scoped lint, tests, build and browser checks after changes in FBK or a project using its CI agent; capture reproducible evidence for failures.
tags: [skill, ci, testing]
do_not_trigger:
  - "author github actions pipeline"
  - "production outage triage"
  - "interactive browser scraping"
---

# CI verification

Start from changed files and the project's documented check command. Run the smallest meaningful checks, then the broader gate required by that project. Report exact commands, exit codes, and evidence. A passing check on an unrelated target does not verify the change.

For frontend or web route changes, use Playwright CLI headless after the app is built and served. Use a named session, capture a screenshot on failure, then close the session. Do not run a browser when there is no runnable web app; report that limit.

The CI hook may start checks automatically. Read its result before repeating them. Send a failure requiring diagnosis to the orchestrator; keep the first verification run read only.
