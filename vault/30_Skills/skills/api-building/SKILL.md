---
name: api-building
description: Use when designing or building an HTTP API - design-first OpenAPI 3.1 spec, request validation, and bounded idempotency-aware retry/backoff for 429 and 5xx
origin: "sickn33/agentic-awesome-skills @ 6844ad2b0e37 (harvested 2026-10-31; MIT; rewritten for FBK)"
tags: [skill, api, openapi]
do_not_trigger:
  - "production outage triage"
  - "browser e2e verification"
  - "vault frontmatter audit"
dependencies:
  - "`ci-verification`"
---
# API building

Local contract. Sources: `openapi-spec-generation` and `api-rate-limit-handler`
(sickn33/agentic-awesome-skills), reduced to FBK rules. Deep guidance is linked,
not copied.

## When to Use

- Designing a new HTTP API or changing an existing contract.
- Writing a client that must survive 429 or transient 5xx responses.

## Compose with installed skills

- Resource and error design: `ecc:api-design`.
- Contract before code: `ecc:contract-first`.
- Service structure: `ecc:backend-patterns`; FastAPI specifics: `ecc:fastapi-patterns`.
- Health, CORS and telemetry: `cors-health-checklist` and `telemetry-review`
  (observability skills, other branch).

## Design first

1. Write the OpenAPI 3.1 spec before the handlers; start from
   `templates/openapi-skeleton.yaml`. 3.1 uses JSON Schema 2020-12 (`type: [string, "null"]`,
   not `nullable`).
2. One shared error schema; every operation documents its 4xx/5xx and a `429`
   with `Retry-After` where limits apply.
3. Validate requests and responses against the spec at the boundary (schema-based,
   fail fast with a clear message); never trust client input.
4. Keep the spec the single source: generate docs/SDKs from it, and add a test
   that the running app matches it.

## Retry and backoff (client side)

- Classify: 2xx success; 400/401/403/404 terminal, never retry; 408/429/500/502/503/504
  retryable.
- Honor `Retry-After` (seconds or HTTP-date) before computing your own delay.
- Otherwise exponential backoff with full jitter, a capped delay and a hard attempt
  limit (for example 5). Unbounded retry is a bug.
- Retry non-idempotent calls (POST) only with an idempotency key, or not at all.
- Log status and attempt number, never tokens or request bodies with secrets.
- Test with a fake clock and a stub server returning 429 then 200; assert the
  attempt cap and that terminal errors are not retried.

## Hard stops

Deploying, publishing a public API, or calling a paid third-party API for testing is
an operator decision. Check results with `ci-verification` and report exact
commands. Containers or k8s: see ecc `deployment-patterns`, `docker-patterns`.
