# Instalación en Windows nativo (PowerShell 7)

Frankenbrain corre en Windows nativo sin WSL. Estado verificado el 2026-11-07:
suite completa en Windows nativo (venv Python 3.12.10) **2305 passed / 51
skipped / 0 failed**. Los skips son esperados: creación de symlinks (requiere
Modo desarrollador, `WinError 1314`), launchers bash, bits de modo POSIX y
nombres de archivo con `:`.

Para Linux, ver [linux.md](linux.md). Dependencias y matriz de compatibilidad:
[dependencies.md](dependencies.md). Guía portable:
[../TEAMMATE-SETUP.md](../TEAMMATE-SETUP.md).

## 1. Requisitos (winget)

```powershell
winget install Microsoft.PowerShell
winget install Git.Git
winget install Python.Python.3.12
winget install OpenJS.NodeJS.LTS
git config --global core.autocrlf false   # el repo fija LF vía .gitattributes
```

Claude Code (instalador nativo; instala en `%USERPROFILE%\.local\bin`, añádelo
al PATH si falta):

```powershell
irm https://claude.ai/install.ps1 | iex
```

Codex (opcional):

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned   # evita "npm.ps1 is not digitally signed"
npm install -g @openai/codex
npm prefix -g    # este directorio debe estar en PATH
```

## 2. Clonar y crear el venv (fuera del repo)

Configuración usada y verificada: el venv vive **fuera** del repo.

```powershell
git clone https://github.com/urielreyna06/Frankenbrain-Harness.git C:\dev\frankenbrain
py -3.12 -m venv "$env:LOCALAPPDATA\frankenbrain\venv"
& "$env:LOCALAPPDATA\frankenbrain\venv\Scripts\python.exe" -m pip install -r C:\dev\frankenbrain\requirements.txt
```

## 3. Variables de entorno de usuario

```powershell
[Environment]::SetEnvironmentVariable('FRANKENBRAIN_PYTHON', "$env:LOCALAPPDATA\frankenbrain\venv\Scripts\python.exe", 'User')
$p = [Environment]::GetEnvironmentVariable('Path','User')
[Environment]::SetEnvironmentVariable('Path', "$p;C:\dev\frankenbrain\bin", 'User')
```

Abre una terminal nueva. `bin\fbk.ps1` y `bin\fbk.cmd` reflejan `bin/fbk`:
aceptan `-h/--help` y `root`, validan el nombre del bridge y respetan
`FRANKENBRAIN_CORE` y `FRANKENBRAIN_PYTHON`. Sin `FRANKENBRAIN_PYTHON` usan
`<core>\.venv\Scripts\python.exe`.

## 4. Verificación

```powershell
fbk vault_graph
fbk status
fbk read_note 00_System/README.md
& $env:FRANKENBRAIN_PYTHON -m pytest tests/ -q
```

## 5. Hooks de Claude Code

Bajo Git Bash, `hooks/session-start`, `hooks/hardstop` y `hooks/workload-route`
usan `hooks/native-python` para preferir el Python nativo de Windows (vía
`cygpath`); WSL queda solo como fallback. El hard stop falla cerrado: pregunta
en modo atendido y deniega en modo desatendido o Codex. Incluye reglas para
PowerShell (`src/hardstop_powershell.py`) y el matcher PreToolUse cubre la
herramienta `PowerShell`.

`src/file_lock.py` usa `msvcrt` en Windows y `flock` en POSIX; se niega a
operar sin un lock real.

## 6. Limitaciones conocidas

- `bin\fbk-work.ps1`/`.cmd`, `bin\fbk-delegate.ps1`/`.cmd` y
  `bin\frankenbrain-codex.ps1`/`.cmd` reflejan sus gemelos bash (D088). El gate
  resuelve `codex.cmd` de npm vía `shutil.which` y rechaza argumentos con
  metacaracteres de `cmd.exe` (`spawn_error`).
- `hooks/stuck-shells.py` también corre en Windows nativo (`iter_windows_processes`
  vía `Get-CimInstance Win32_Process`, sin `/proc`).
- Solo Linux (bash): scripts de autopilot.
- `skills_install` / `agents_install` crean symlinks: en Windows requieren
  Modo desarrollador. `bootstrap.sh` es bash y no se ejecuta en pwsh.
- Hook SessionStart de ECC: `Cannot find module 'js-yaml'` (backlog D084).
- Claves SSH restauradas: `icacls <clave> /inheritance:r /grant:r "${env:USERNAME}:F"` (con llaves: `"$env:USERNAME:F"` no expande bien).
