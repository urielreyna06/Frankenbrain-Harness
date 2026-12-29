<p align="center">
  <img src="assets/banner.svg" width="100%" alt="FrankenBrain Harness — local-first, auditable Python + Obsidian agentic harness" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-0b0f1a?style=flat-square&color=6d5dff" alt="Python 3.12">
  <img src="https://img.shields.io/badge/memoria-Obsidian-0b0f1a?style=flat-square&color=22d3ee" alt="Memoria en Obsidian">
  <img src="https://img.shields.io/badge/skills-33-0b0f1a?style=flat-square&color=a78bfa" alt="33 Skills">
  <img src="https://img.shields.io/badge/gates-privacy%20%2B%20secrets%20%2B%20SAST-0b0f1a?style=flat-square&color=22c55e" alt="Privacy, Secrets and SAST Gates">
</p>

<p align="center">
  <em>Un harness local-first, auditable y portátil para trabajo agéntico con Obsidian, Python y Git (Windows y Linux).</em>
</p>

---

**FrankenBrain Harness** es la distribución pública, limpia y versionada del entorno de trabajo FrankenBrain: conecta agentes de IA (Claude Code, Codex, Gemini CLI, Muse Code, OpenCode, Antigravity) con un vault local de Obsidian mediante bridges Python deterministas, **33 skills** reutilizables, **9 agentes** especializados, hooks de seguridad y gates mecánicos en `pre-push`.

```text
agente → skills + hooks → bridge Python → vault local (gitignored) → local CI + privacy/secrets/SAST → Git
```

## Inicio rápido

- **Instalación nueva (Windows o Linux):** [docs/TEAMMATE-SETUP.md](docs/TEAMMATE-SETUP.md)
- **Guía Linux / CachyOS (dual-OS con Windows):** [docs/CACHYOS-RESUME.md](docs/CACHYOS-RESUME.md)
- **Migración desde `frankenbrain-core`:** [docs/MIGRATION-FROM-CORE.md](docs/MIGRATION-FROM-CORE.md)
- **Contrato operativo cross-tool:** [AGENTS.md](AGENTS.md)
- **Historial de versiones (SemVer):** [CHANGELOG.md](CHANGELOG.md)

### Instalación en un paso (Claude Code >= 2.1.275)

```text
/plugin install frankenbrain --marketplace urielreyna06/Frankenbrain-Harness
```

## Qué incluye

| Componente | Función | Punto de entrada |
|---|---|---|
| `src/` | Bridges Python deterministas, `local_ci`, `privacy_guard`, `secrets_gate`, `security_check`, `skills_install`, `quota_status` | `python -m src.<modulo>` |
| `vault/30_Skills/skills/` | **33 skills auto-descubribles** (incluye `humanizer`, `diagram-design`, `security-audit`, `fbk-orchestration`, `council`, `code-graph`, `parallel-readonly-scouts`, `incident-triage`, `observability-*`, `using-vault-bridges`) | `python -m src.skills_install --vault vault --dry-run` |
| `vault/30_Skills/agents/` | **9 agentes especializados** (`coder`, `debugger`, `python-reviewer`, `planner`, `mentor`, `ci`, `doc-drift`, `incident-investigator`, `study-coach`) | `python -m src.agents_install --vault vault` |
| `hooks/` & `githooks/` | `hardstop`, `learning-capture`, `skill-usage`, `ci-check`, `codex_hook.py` y gate `pre-push` (`local_ci --fast`) | `git config core.hooksPath githooks` |
| `config/` | Políticas de `hardstop`, enrutamiento por carga, rutas de council, waivers de seguridad, `delegate.example.toml` y `orchestration-preauth.example.json` (opt-in; sin preautorización por defecto) | Copiar `delegate.example.toml` a `delegate.toml` (gitignored); opcionalmente copiar `orchestration-preauth.example.json` a `orchestration-preauth.json` activando `directive: true` y `preauthorized_levels` |
| `templates/vault/` & `vault/` | Estructura canónica inicial lista para `python -m src.status` y `local_ci --fast` sin memoria personal | `python -m src.bootstrap_vault` |
| `tests/` | Suite de contratos, seguridad, privacidad y quality gates de skills y bridges | `pytest tests/ -q` |

## Privacidad y seguridad por diseño

- **Cero rutas personales hardcodeadas:** `src/privacy_guard.py` bloquea rutas de usuario (`C:\Users\<user>`, `/home/<user>/`) en `config/`, `.claude/`, `.opencode/`, `hooks/`, `vault/00_System/`, `vault/30_Skills/skills/`, `vault/30_Skills/agents/`, `templates/vault/`, `.env.skills.example` y `docs/TEAMMATE-SETUP.md`, y bloquea montajes WSL (`/mnt/<drive>`) en `config/`, `.claude/`, `.opencode/`, `vault/30_Skills/skills/`, `vault/30_Skills/agents/`, `templates/vault/` y `.env.skills.example`.
- **Tu memoria personal se queda en tu máquina:** `vault/20_Checkpoints/`, `vault/00_Frankenbrain/`, `vault/copilot/`, `vault/Dashboards/`, notas personales de `vault/00_System/`, `.env*` y `config/delegate.toml` están en `.gitignore`.
- **Bloqueo automático antes de cada push (`githooks/pre-push`):** `python -m src.local_ci --fast` ejecuta 11 checks mecánicos (`vault-links`, `lesson-memory`, `black`, `secrets-gate`, `security-check`, `diff-guard`, `privacy-guard`, `harvest-ledger`, `harvest-manifest`, `measurable-gate`, `pytest`).
- **Lista privada opcional por máquina:** puedes crear `.frankenbrain/privacy-patterns.local` (ignorado por Git) con términos propios bloqueados que `privacy-guard` verificará antes de cualquier push.

## Licencia

[MIT](LICENSE)
