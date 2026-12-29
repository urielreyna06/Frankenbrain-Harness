---
title: Spec — Knowledge Graph
type: spec
tags: [spec, graph]
---

# Spec — Knowledge Graph

- Derived graph artifacts (`graph.json`) live outside durable memory and are rebuilt via `python -m src.vault_graph`.
- Query read-only via `python -m src.navi_query` and audit freshness via `python -m src.status`.
