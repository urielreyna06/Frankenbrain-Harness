# Reanudar Frankenbrain en CachyOS (flujo dual Windows + Linux)

Guía vigente (`2026-12-29`) para trabajar con Frankenbrain en **CachyOS (Linux nativo)** en paralelo con **Windows nativo**, sin sobrescribir ni romper la configuración de Windows.

- **Contrato compartido:** `AGENTS.md` (fuente única; no existe `CLAUDE.md` raíz, D014).
- **Rama canónica:** `master` (= `origin/master`).
- **Vault versionado:** `vault/` dentro del monorepo (resuelto automáticamente por `.frankenbrain/frankenbrain-workspace.yaml`).
- **Separación por SO:** Windows mantiene sus lanzadores `.ps1`/`.cmd`, Task Scheduler y `%LOCALAPPDATA%\frankenbrain\venv`; Linux/CachyOS usa `.venv/bin/python`, `bin/fbk`, `hooks/*` (con detección automática de `.venv/bin/python`) y `systemd --user`.

---

## Fase 1 — Instalación mínima (Orca + CLIs base)

Instala primero lo mínimo para operar el flujo multiagente en CachyOS:

1. **Dependencias base del sistema (pacman):**
   ```bash
   sudo pacman -S --needed git github-cli python nodejs npm base-devel ripgrep jq
   python3 --version   # requiere >= 3.12
   ```
2. **Autenticación Git y GitHub:**
   ```bash
   gh auth login
   git config --global user.name "<tu nombre>"
   git config --global user.email "<tu correo>"
   ```
3. **Orca ADE (Linux):**
   - Instala Orca desde su distribución oficial vigente para Linux (AppImage / paquete oficial en el sitio de Orca) y verifica que el binario `orca` quede en `PATH`:
     ```bash
     orca --version
     ```
4. **CLIs de agentes (según suscripciones/cuotas activas):**
   - Instala con sus comandos oficiales vigentes y autentica sesión en cada una:
     - **Codex CLI:** `npm install -g @openai/codex` → `codex --version` y `codex login`
     - **Claude Code:** instalador oficial vigente → `claude --version` y `claude auth status`
     - **OpenCode / Muse / Antigravity (opcionales):** instala según sus guías oficiales y verifica `opencode --version`, `muse --version`, `agy --version` antes de usarlos.

---

## Fase 2 — Clonar y ejecutar `./bootstrap.sh`

Clona en una ruta de al menos 3 segmentos bajo tu usuario (p. ej. `~/dev/frankenbrain`, requisito de allowlist de `src/delegate_dispatch.py`; no clones directo en `$HOME` ni `/tmp`):

```bash
mkdir -p ~/dev
git clone https://github.com/urielreyna06/Frankenbrain-Harness.git ~/dev/frankenbrain
cd ~/dev/frankenbrain
./bootstrap.sh
bin/fbk status
```

`bootstrap.sh` es idempotente y nunca sobreescribe archivos locales existentes:
1. Verifica `python3 >= 3.12`, crea `.venv` e instala `requirements.txt` (incluye `black==26.5.1`, `pytest`, `pyyaml`).
2. Crea `.env.skills` desde `.env.skills.example` si falta.
3. Crea `config/delegate.toml` (gitignored) con `allowlist = ["<ruta resuelta del checkout>"]` si falta.
4. Escribe `~/.config/frankenbrain/core` apuntando al checkout Linux si falta (necesario para que los hooks de plugins desde caché encuentren el core vivo).
5. Activa `git config core.hooksPath githooks` (gate `pre-push` con `local_ci --fast`).
6. Ejecuta `bootstrap_vault`, `vault_graph`, `skills_install`, `agents_install`, `pytest -q`, `black --check src tests` y `python -m src.status`.

Añade `~/dev/frankenbrain/bin` a tu `PATH` en `~/.bashrc` o `~/.zshrc` (o `~/.config/fish/config.fish`) para invocar `fbk`, `fbk-delegate`, `fbk-work` y `fbk-local` desde cualquier directorio.

> No copies la carpeta `.venv/` desde Windows ni WSL: cada SO mantiene su propio entorno virtual.

---

## Fase 3 — Harnesses, plugins y hooks en Linux

```bash
cd ~/dev/frankenbrain

# Claude Code plugin (directorio vivo, sin copia congelada)
claude plugin marketplace add "$PWD"
claude plugin install frankenbrain@frankenbrain

# Skills y agentes (revisa primero con --dry-run)
bin/fbk skills_install --vault "$PWD/vault" --dry-run
bin/fbk agents_install --vault "$PWD/vault" --dry-run
bin/fbk agents_install --vault "$PWD/vault" --codex --dry-run
```

Si los destinos son correctos, repite las tres últimas sin `--dry-run`.

- **Codex (`~/.codex/config.toml`):** configura `approval_policy = "never"` y `sandbox_mode = "workspace-write"` (mismo contrato desatendido sin bypass que en Windows, D111) y verifica el registro de agentes TOML de `~/.codex/agents/`.
- **Hook de shells atascadas (Claude Code):** en `~/.claude/settings.json`, añade a `UserPromptSubmit`:
  ```json
  {"type":"command","command":"~/dev/frankenbrain/.venv/bin/python ~/dev/frankenbrain/hooks/stuck-shells.py","timeout":10}
  ```
  (expande `~` a tu ruta absoluta real).
- **Orca:** abre `~/dev/frankenbrain` en Orca ADE, verifica `orca worktree list` y en Orca Settings ajusta `Codex → Own` (`agentPermissionOverrides.codex="own"`) si activas automatizaciones.
- **Cuota y estado:**
  ```bash
  bin/fbk quota --width
  bin/fbk status
  ```

---

## Fase 4 — Notas personales gitignored del vault (evitar falsos fallos de `vault-links`)

Por diseño (`vault/.gitignore` y `src/privacy_guard.py`), las notas personales/por máquina **nunca se suben a Git**:
- `vault/00_System/{session-pack,project-context,backlog,active-projects,linux-migration,claude-memory-export,repos-checklist,thermal-diagnosis,handoff-local-runtime}.md` (y cualquier nota personal de proyecto listada en `vault/.gitignore`)
- `vault/20_Checkpoints/*`, `vault/00_Frankenbrain/*`, `vault/Dashboards/*`

En un clon fresco de **FrankenBrain Harness** (`templates/vault/` ya siembra contratos iniciales y ledgers vacíos en `vault/`), tras `./bootstrap.sh` (o `bin/fbk vault_graph` en Windows) `bin/fbk status` pasa 4/4 y `bin/fbk ci --fast` pasa 11/11 PASS sin necesidad de notas personales.

Si además estás migrando desde un checkout privado previo que ya tiene historial propio:

- **Ruta recomendada (continuidad total):** transfiere tus notas personales gitignored por canal privado (USB, `rsync`/SSH, Syncthing o archivo cifrado — **nunca** por Git) a `~/dev/frankenbrain/vault/`, y luego ejecuta:
  ```bash
  bin/fbk vault_graph
  bin/fbk ci --fast
  ```
- **Re-entrada de primera sesión:**
  ```bash
  bin/fbk read_note 00_System/README.md
  # Si migraste tus notas privadas:
  bin/fbk read_note 00_System/session-pack.md
  ```

---

## Fase 5 — Dependencias opcionales y equivalentes Linux de Windows

Instala sólo lo que vayas a usar:

- **Obsidian (Linux):** AppImage o Flatpak (`flatpak install flathub md.obsidian.Obsidian`) abriendo `~/dev/frankenbrain/vault`.
- **Ollama local:** `sudo pacman -S ollama` (o instalador oficial), `systemctl --user enable --now ollama` (o servicio del sistema), y `ollama pull qwen3:4b` para `learning_capture` / `local_draft` (y `qwen3:1.7b` si usas `ollama_bridge`).
- **Playwright CLI (CI browser):** `npm install -g @playwright/cli` (o `npx`) y Chromium del sistema/Playwright.
- **REA (reverse engineering, opcional):** `sudo pacman -S jdk-openjdk radare2 rizin` + `ghidra`/`jadx` (AUR/paquetes) y `npx rea-agents doctor`.
- **Tablero `esbk-roadmap` y tareas programadas (equivalente a Task Scheduler de Windows):**
  - El tablero se sirve con `bin/fbk esbk_roadmap --port 8765` (o unidad `systemd --user` en `~/.config/systemd/user/fbk-esbk-roadmap.service`).
  - Los jobs periódicos de Windows se instalan como timers de `systemd --user` (mismos pasos, `src/scheduled_jobs.py`). Requiere `gh auth login`. Revisa primero con `--dry-run`:
    ```bash
    bin/fbk scheduled_jobs install --dry-run weekly-health learning-collect security-check
    bin/fbk scheduled_jobs install weekly-health learning-collect security-check
    systemctl --user list-timers 'fbk-*'
    ```
    `weekly-health` ya incluye la vigilancia de upstreams. Para que corran sin sesión abierta: `loginctl enable-linger "$USER"`.

## Conflictos dual-OS resueltos en el repo

- Permisos ejecutables (`100755`) fijados en Git para `bootstrap.sh`, `bin/fbk*`, `hooks/*` y `scripts/*.sh`.
- Todos los hooks bash (`hooks/ci-check`, `hooks/hardstop`, `hooks/skill-usage`, `hooks/learning-capture`, `hooks/session-start`) y `hooks/codex_hook.py` priorizan `FRANKENBRAIN_PYTHON` y luego `$CORE/.venv/bin/python` en Linux (compatible con Arch/CachyOS PEP 668) sin alterar las ramas `MINGW*`/`MSYS*`/Windows nativo.
- `config/delegate.toml` es local por máquina (gitignored) y `bootstrap.sh` lo genera automáticamente para el checkout Linux; en Windows conserva `[windows].allowlist`.
