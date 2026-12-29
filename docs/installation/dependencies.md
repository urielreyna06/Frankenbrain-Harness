# Dependencias

## Python (obligatorias)

Python >= 3.12 (verificado con 3.12.10 en Windows). Se instalan con
`pip install -r requirements.txt` (versiones fijadas en ese archivo).

| Paquete | Rol |
|---|---|
| `openai`, `PyYAML` | Runtime de los bridges |
| `black` (26.5.1 fijado), `pytest` | Formato y tests (desarrollo) |
| `click`, `iniconfig`, `mypy_extensions`, `packaging`, `pathspec`, `platformdirs`, `pluggy`, `Pygments`, `pytokens` | Transitivas de Black/pytest, fijadas |

Aviso: el `black` del sistema (`/usr/bin/black`) puede ser más antiguo y
discrepar; usa el del venv.

## Herramientas del sistema

| Herramienta | Estado | Notas |
|---|---|---|
| Git | Obligatoria | Varios tests y bridges invocan `git` real |
| bash | Obligatoria en Linux; en Windows, Git Bash para los hooks | `bootstrap.sh` y launchers de orquestación son bash |
| PowerShell 7 | Windows | Usa `bin\fbk.ps1` / `bin\fbk.cmd` |

## CLIs externos (opcionales)

| CLI | Para qué | Instalación |
|---|---|---|
| Claude Code | Harness principal | Windows: `irm https://claude.ai/install.ps1 \| iex`; Linux: instalador oficial |
| Codex | Harness secundario | `npm install -g @openai/codex` (requiere Node LTS) |
| OpenCode | Delegación acotada | Según su documentación; no verificado en Windows |
| Node.js LTS | Codex y hooks de plugins (ECC) | `winget install OpenJS.NodeJS.LTS` |
| Ollama | Loop local de lectura (`ollama_bridge`) | Servicio de host; no se contenedoriza |
| Obsidian | Navegar/editar el vault | App de escritorio; los bridges no la necesitan |
| Docker | Solo contenedor de tests (opcional) | Ver [../../SETUP.md](../../SETUP.md) |

## Matriz de compatibilidad

"Funcional" = verificado con tests o ejecución real el 2026-11-07.
"No verificado" = documentado o plausible, sin evidencia.

| Componente | Linux | Windows nativo | WSL | Docker |
|---|---|---|---|---|
| Suite pytest | Funcional (2353 passed / 3 skipped) | Funcional (2305 passed / 51 skipped) | Funcional (mismo entorno que Linux) | No verificado |
| Bridges Python (`fbk <bridge>`) | Funcional | Funcional (`fbk.ps1` / `fbk.cmd`) | Funcional | No verificado |
| Locking (`src/file_lock.py`) | Funcional (flock) | Funcional (msvcrt) | Funcional | No verificado |
| Hooks session-start / hardstop / workload-route | Funcional | Funcional (Git Bash + Python nativo) | Funcional | No aplica (hooks quedan en el host) |
| Hard stop con reglas PowerShell | No verificado | Funcional | No verificado | No aplica |
| `bootstrap.sh` | Funcional | No aplica (bash) | Funcional | No verificado |
| Instaladores skills/agentes (symlinks) | Funcional | Requiere Modo desarrollador; tests saltados | Funcional | No verificado |
| `fbk-work`, `fbk-delegate`, `frankenbrain-codex`, autopilot | Funcional | No disponible (bash) | Funcional | No verificado |
| `hooks/stuck-shells.py` | Funcional (/proc) | No disponible | Funcional | No verificado |
| Claude Code CLI | Funcional | Funcional | Funcional | No verificado |
| Codex CLI | Funcional | Funcional (tras ExecutionPolicy y PATH) | Funcional | No verificado |
| Ollama bridge | No verificado | No verificado | No verificado | No verificado |
| Obsidian sobre `vault/` | No verificado | No verificado | No verificado | No aplica |
| CachyOS nativo | No verificado | No aplica | No aplica | No aplica |
| Hook SessionStart de ECC | No verificado | Falla: `js-yaml` (D084) | No verificado | No aplica |
