<p align="center">
  <img src="assets/banner.svg" width="100%" alt="FrankenBrain Harness — local-first, auditable Python + Obsidian agentic harness" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-0b0f1a?style=flat-square&color=6d5dff" alt="Python 3.12">
  <img src="https://img.shields.io/badge/memoria-Obsidian-0b0f1a?style=flat-square&color=22d3ee" alt="Memoria en Obsidian">
  <img src="https://img.shields.io/badge/skills-29-0b0f1a?style=flat-square&color=a78bfa" alt="29 Skills">
  <img src="https://img.shields.io/badge/gates-privacy%20%2B%20secrets-0b0f1a?style=flat-square&color=22c55e" alt="Privacy and Secrets Gates">
</p>

<p align="center">
  <em>Un harness local-first, auditable y portátil para trabajo agéntico con Obsidian, Python y Git.</em>
</p>

---

**FrankenBrain Harness** es la distribución pública, limpia y versionada del entorno de trabajo FrankenBrain: conecta agentes de IA (Claude Code, Codex, Gemini CLI, Muse Code, OpenCode, Antigravity) con un vault local de Obsidian mediante bridges Python deterministas, 29 skills reutilizables, hooks de seguridad y gates mecánicos en `pre-push`.

```text
agente → skills + hooks → bridge Python → vault local (gitignored) → local CI + privacy-guard → Git
```

## Inicio rápido

- **Instalación nueva (Windows o Linux):** [docs/TEAMMATE-SETUP.md](docs/TEAMMATE-SETUP.md)
- **Migración desde `frankenbrain-core`:** [docs/MIGRATION-FROM-CORE.md](docs/MIGRATION-FROM-CORE.md)
- **Contrato operativo cross-tool:** [AGENTS.md](AGENTS.md)

## Qué incluye

| Componente | Función | Punto de entrada |
|---|---|---|
| `src/` | Bridges Python deterministas, `local_ci`, `privacy_guard`, `secrets_gate`, `skills_install`, `quota_status` | `python -m src.<modulo>` |
| `vault/30_Skills/skills/` | **29 skills auto-descubribles** (incluye `humanizer`, `diagram-design`, `security-audit`, `fbk-orchestration`, `incident-triage`, `observability-*`, `using-vault-bridges`) | `python -m src.skills_install --vault vault --dry-run` |
| `vault/30_Skills/agents/` | **9 agentes especializados** (`coder`, `debugger`, `python-reviewer`, `planner`, `mentor`, `ci`, `doc-drift`, `incident-investigator`, `study-coach`) | `python -m src.agents_install --vault vault` |
| `hooks/` & `githooks/` | `hardstop`, `learning-capture`, `skill-usage`, `ci-check` y gate `pre-push` (`local_ci --fast`) | `git config core.hooksPath githooks` |
| `config/delegate.example.toml` | Plantilla fail-closed para delegación controlada | Copiar a `config/delegate.toml` (gitignored) |
| `tests/` | Suite de contratos y quality gates de skills y bridges | `pytest tests/ -q` |

## Privacidad y seguridad por diseño

- **Tu memoria personal se queda en tu máquina:** `vault/20_Checkpoints/`, `vault/00_Frankenbrain/`, `vault/copilot/`, `vault/Dashboards/`, notas personales de `vault/00_System/`, `.env*` y `config/delegate.toml` están en `.gitignore`.
- **Bloqueo automático antes de cada push (`githooks/pre-push`):** `python -m src.local_ci --fast` ejecuta `privacy-guard`, `secrets-gate`, `vault-links`, `black` y `pytest`.
- **Lista privada opcional por máquina:** puedes crear `.frankenbrain/privacy-patterns.local` (ignorado por Git) con términos propios bloqueados que `privacy-guard` verificará antes de cualquier push.

## Licencia

[MIT](LICENSE)
