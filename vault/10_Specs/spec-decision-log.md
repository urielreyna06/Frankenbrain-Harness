---
title: Spec — Decision Log
type: spec
tags: [spec, decisions]
---

# Spec — Decision Log

- Durable decisions live in [[decision-log]] and are append-only.
- Each entry records date, decision, rationale/origin, and `Status: Accepted` (or `Accepted (council)` / `Superseded`).
