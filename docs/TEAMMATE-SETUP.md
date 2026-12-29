# Teammate Setup Guide

Portable onboarding guide for cloning and running **FrankenBrain Harness** on native Windows (PowerShell 7) or Linux. For detailed platform notes and compatibility status, see [docs/installation/windows.md](installation/windows.md), [docs/installation/linux.md](installation/linux.md), [docs/installation/dependencies.md](installation/dependencies.md), and [docs/CACHYOS-RESUME.md](CACHYOS-RESUME.md).

## 1. Prerequisites and Clone

Required tools:

- **Python 3.12+**
- **Git** (on Windows, set `git config --global core.autocrlf false`; the repo enforces LF via `.gitattributes`)
- **Node.js (LTS)** (required by the `.cjs` helpers under `vault/30_Skills/skills/security-audit/`, and optional CLIs such as Codex)

Optional tools: **Obsidian** (to browse and edit Markdown notes visually; the Python bridges operate directly on disk without Obsidian or plugins) and **Ollama** (only for `src.ollama_bridge` and local learning capture).

Clone the repository:

```bash
git clone https://github.com/urielreyna06/Frankenbrain-Harness.git
cd Frankenbrain-Harness
```

On Windows PowerShell, clone into a local folder such as `C:\dev\frankenbrain`:

```powershell
git clone https://github.com/urielreyna06/Frankenbrain-Harness.git C:\dev\frankenbrain
Set-Location C:\dev\frankenbrain
```

## 2. Environment Setup

### Windows (native PowerShell 7)

Run the Windows bootstrap from the checkout. It uses `FRANKENBRAIN_PYTHON` when set, then the existing local app data environment, then the checkout's `.venv`. On a fresh machine it creates `%LOCALAPPDATA%\frankenbrain\venv` and installs the requirements. Use `-CheckOnly` to check an existing environment without installing packages.

```powershell
pwsh -File .\bootstrap.ps1
```

For the default local app data installation, set the following user variables for hooks and CLI wrappers, then open a new terminal. If you used another interpreter, substitute its path.

```powershell
[Environment]::SetEnvironmentVariable('FRANKENBRAIN_PYTHON', "$env:LOCALAPPDATA\frankenbrain\venv\Scripts\python.exe", 'User')
$p = [Environment]::GetEnvironmentVariable('Path', 'User')
[Environment]::SetEnvironmentVariable('Path', "$p;$(Get-Location)\bin", 'User')
```

`bootstrap.sh` is a bash script and does not run in PowerShell. Under Git Bash, hooks use `hooks/native-python` to prefer native Windows Python.

### Linux

`bootstrap.sh` verifies Python >= 3.12, creates `.venv`, installs `requirements.txt`, prepares `.env.skills` if missing, initializes `vault/` from `templates/vault/` if absent, validates vault structure and graph (`src.bootstrap_vault`, `src.vault_graph`), links skills and agents (`src.skills_install`, `src.agents_install`), and runs `pytest -q`, `black --check src tests`, and `python -m src.status`.

```bash
export VAULT_ROOT="$PWD/vault"
./bootstrap.sh
```

Note: Native Linux is supported; macOS is not verified in the project compatibility matrix ([docs/installation/dependencies.md](installation/dependencies.md)).

## 3. Local-Only Config (Never Committed)

Create your machine-local configuration files from the tracked templates. All of these target files are gitignored and must never be committed:

1. **Delegation allowlist (`config/delegate.toml`):**

   ```bash
   cp config/delegate.example.toml config/delegate.toml
   ```

   Edit `config/delegate.toml` and replace the placeholder with your local checkout path (under top-level `allowlist` on Linux, or `[windows].allowlist` on native Windows). Missing `config/delegate.toml` fails closed.

2. **Environment files (`.env` and `.env.skills`):**

   ```bash
   cp .env.example .env
   cp .env.skills.example .env.skills
   ```

   - `.env` holds local API credentials and ceilings (such as `OPENROUTER_API_KEY` and `OPENROUTER_DAILY_REQUESTS` for `src.mi_orquestador`, read from your shell environment).
   - `.env.skills` holds local vault and skills paths only (no tokens or secrets; note that `.env.skills` is not auto-loaded as environment variables).

3. **Enable the pre-push CI and privacy gate:**

   Run once per clone (local Git config):

   ```bash
   git config core.hooksPath githooks
   ```

   `githooks/pre-push` runs `python -m src.local_ci --fast` (resolving `$FRANKENBRAIN_PYTHON`, `.venv`, or `python3`/`python`) before every push and blocks the push if any check fails, including `privacy-guard`, `secrets-gate`, `security-check`, `black`, and core tests. Conscious escape hatch when strictly needed: `git push --no-verify`.

## 4. Local Vault Memory (Stays Private on Your Machine)

`Frankenbrain-Harness` separates shared repository assets from each developer's local memory:

- **Shared in Git:** `src/`, `tests/`, `templates/vault/` (public starter vault structure without personal notes), `vault/30_Skills/` (distributable skills and agents), and starter `README.md` files.
- **Gitignored local memory:** Personal vault directories and notes—`vault/20_Checkpoints/`, `vault/00_Frankenbrain/`, `vault/copilot/`, `vault/Dashboards/`, and personal notes inside `vault/00_System/` (along with local/app files such as `.obsidian/`, `.frankenbrain/`, and `30_Skills/usage.jsonl`)—are excluded by `.gitignore` and `vault/.gitignore`. Each teammate keeps their own persistent memory locally without committing personal context.

### Optional Custom Privacy Denylist

To block local usernames, machine paths, or private terms from ever being pushed, create `.frankenbrain/privacy-patterns.local` (inside `.frankenbrain/`, which is gitignored):

- One case-insensitive literal term per line.
- Lines starting with `#` are treated as comments.

`src/privacy_guard.py` is wired into `src/local_ci.py` as the `privacy-guard` check, so `githooks/pre-push` enforces it automatically on every push.

## 5. Link Skills to AI Harnesses

`src/skills_install.py` symlinks `vault/30_Skills/skills/<name>/` into:

- `~/.claude/skills/` (Claude Code)
- `~/.agents/skills/` (Codex, Copilot CLI, Gemini CLI)

Preview the symlink plan first with `--dry-run`, then apply:

```bash
python -m src.skills_install --vault <path-to-vault> --dry-run
python -m src.skills_install --vault <path-to-vault>
```

On Windows PowerShell:

```powershell
& $env:FRANKENBRAIN_PYTHON -m src.skills_install --vault .\vault --dry-run
& $env:FRANKENBRAIN_PYTHON -m src.skills_install --vault .\vault
```

Creating symlinks on Windows requires **Developer Mode** enabled in Windows Settings or running inside an **Administrator PowerShell** session (otherwise Windows raises `WinError 1314`). On Linux, `./bootstrap.sh` already runs both `src.skills_install` and `src.agents_install`.

## 6. Watch Upstream Repositories (Optional)

Your clone can check the upstream projects by itself every Monday, without waiting for a new harness release. The job reads public GitHub data (it needs `gh auth login`), writes gitignored reports to `docs/healthchecks/`, and never installs, commits, or changes tracked files.

```bash
bin/fbk scheduled_jobs install --dry-run   # preview
bin/fbk scheduled_jobs install             # Linux: systemd --user; Windows: Task Scheduler
bin/fbk scheduled_jobs run upstream-watch  # run once now
```

On Windows use `fbk` instead of `bin/fbk`. Read `docs/healthchecks/upstreams/<date>-resumen.md` first: `lista` has no risk flags, `revisar` needs review, and `detenida` must not be applied without a decision.

## 7. Verify

Run the local CI fast gate:

- **Linux:**

  ```bash
  .venv/bin/python -m src.local_ci --fast
  ```

- **Windows (PowerShell):**

  ```powershell
  & $env:FRANKENBRAIN_PYTHON -m src.local_ci --fast
  ```

You can also inspect workspace health with `fbk status` (or `python -m src.status`) and run the full test suite with `python -m src.local_ci --full` or `pytest tests/ -q`.
