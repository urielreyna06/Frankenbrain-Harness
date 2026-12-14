---
name: ci-cd-workflows
description: Use when adding or changing a CI pipeline (GitHub Actions) for FBK or a project - runs the repo's own verify commands with pinned actions and least-privilege permissions; proposes the workflow, never enables it
origin: "sickn33/agentic-awesome-skills @ 6844ad2b0e37 (harvested 2026-10-31; MIT; rewritten for FBK)"
tags: [skill, ci, github-actions]
do_not_trigger:
  - "run lint and tests after a local edit"
  - "validate a deploy and decide rollback"
  - "write a pre-commit hook"
dependencies:
  - "`ci-verification`"
---
# CI/CD workflows

Contract for writing a GitHub Actions pipeline. Sources: `github-actions-templates`
and `ci-cd-and-automation` (sickn33/agentic-awesome-skills), reduced to FBK rules.

## When to Use

- A project (or FBK) needs a CI workflow added or changed.
- A CI failure must be traced to the workflow definition.

Not for running checks after a local edit: use `ci-verification`.

## Operator decision

FBK has no `.github/workflows/` today. Adding a workflow file, enabling Actions or
pushing it is an operator decision. Draft the YAML, show it, and stop. Do not push,
open a PR, or edit repo settings. Deployment and publish jobs are out of scope
unless the operator authorizes them explicitly.

## Rules

1. **Mirror local verify.** CI runs the repo's own commands, not new ones. FBK:
   `.venv/bin/black --check src tests` (black pinned 26.5.1) and `pytest tests/ -q`.
   Install the pinned versions from the repo's requirements; never rely on the
   runner's default black.
2. **Pin actions** by full commit SHA, or at minimum a major tag (`@v4`). Verify a
   SHA against the action's repo before adopting it; do not copy one blindly.
3. **Least privilege.** Top-level `permissions: contents: read`; widen per job only
   with a stated reason. `persist-credentials: false` on checkout.
4. **No secrets in logs.** Untrusted PR jobs get no secrets; never `echo` env or
   enable shell tracing around secret use; keep production credentials out of
   test jobs.
5. **Bound it.** Set `timeout-minutes`; matrix only over versions the project
   supports; no blanket `continue-on-error`; do not skip a failing gate.
6. **Fail order.** Cheap static checks (format) before tests, tests before build.

## Procedure

1. Read the project's documented check commands and Python version.
2. Start from `templates/python-ci.yml`; adjust paths and versions.
3. Validate locally: YAML parses, and each `run:` command passes on this tree.
4. Prove the gate bites: on a topic branch (operator-approved) a deliberate failure
   must turn the check red. Report it as not verified if not done.
5. Hand the draft to the operator with the exact files and the commands run.

## Routing

Containers, k8s or release patterns: ecc `deployment-patterns`, `docker-patterns`,
`kubernetes-patterns`, and `engineering:deploy-checklist`. IaC review belongs to
observability release-validation, not here.
