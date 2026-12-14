# Migration from `frankenbrain-core` to Frankenbrain-Harness

`frankenbrain-core` is deprecated for external use. Use the clean public repo instead:

```bash
git clone https://github.com/urielreyna06/Frankenbrain-Harness.git
```

Follow these steps in order. Do not delete the old clone until the backup in Step 1 is verified.

## 1. Back up local-only config and personal notes

Back up these files from the old `frankenbrain-core` folder if they exist:

- `.env`
- `.env.skills`
- `config/delegate.toml`
- Personal notes under `vault/` (especially gitignored local memory: checkpoints, personal system notes and dashboards)

### Windows PowerShell

```powershell
$old = "<old-path>\frankenbrain-core"
$backup = "$HOME\frankenbrain-backup"
New-Item -ItemType Directory -Force $backup | Out-Null

foreach ($file in @(".env", ".env.skills", "config\delegate.toml")) {
    $src = Join-Path $old $file
    if (Test-Path $src) {
        $dest = Join-Path $backup ($file -replace "\\", "_")
        Copy-Item $src $dest -Force
    }
}

# Back up the whole local vault so no personal note is lost
Copy-Item (Join-Path $old "vault") (Join-Path $backup "vault") -Recurse -Force
Get-ChildItem -Recurse $backup | Select-Object FullName
```

### Linux

```bash
OLD="<old-path>/frankenbrain-core"
BACKUP="$HOME/frankenbrain-backup"
mkdir -p "$BACKUP"

for file in .env .env.skills config/delegate.toml; do
    [ -f "$OLD/$file" ] && cp "$OLD/$file" "$BACKUP/$(echo "$file" | tr '/' '_')"
done

cp -a "$OLD/vault" "$BACKUP/vault"
ls -R "$BACKUP"
```

Verify the backup contains your `.env`, `.env.skills`, `delegate.toml` copy and your vault notes before continuing. These files are gitignored and must never be committed.

## 2. Cleanly uninstall the old clone

### 2a. Remove old skill symlinks

Remove only symlinks that point into the old `frankenbrain-core` path. Real files and directories are left untouched.

Windows PowerShell:

```powershell
$old = "<old-path>\frankenbrain-core"
foreach ($target in @("$HOME\.claude\skills", "$HOME\.agents\skills")) {
    if (Test-Path $target) {
        Get-ChildItem -Force $target | Where-Object {
            $_.LinkType -eq "SymbolicLink" -and (($_.Target -join ";") -like "$old*")
        } | Remove-Item -Force
    }
}
```

Linux:

```bash
OLD="<old-path>/frankenbrain-core"
for target in "$HOME/.claude/skills" "$HOME/.agents/skills"; do
    [ -d "$target" ] && find "$target" -maxdepth 1 -type l -lname "$OLD/*" -delete
done
```

### 2b. Remove the old directory

Windows PowerShell:

```powershell
$old = "<old-path>\frankenbrain-core"
Resolve-Path $old   # confirm this is the old clone, not the new one
Remove-Item $old -Recurse -Force
```

Linux:

```bash
OLD="<old-path>/frankenbrain-core"
realpath "$OLD"     # confirm this is the old clone, not the new one
rm -rf "$OLD"
```

## 3. Clone and set up Frankenbrain-Harness

### 3a. Clone

```bash
git clone https://github.com/urielreyna06/Frankenbrain-Harness.git
cd Frankenbrain-Harness
```

On Windows, also set `git config --global core.autocrlf false` if you have not already; the repo enforces LF line endings.

### 3b. Restore local config and point it at the new path

Copy the backed-up `.env` and `.env.skills` into the new clone (see Step 1). Do not commit them.

Create the delegation allowlist from the template and update it to the new `Frankenbrain-Harness` path:

```bash
cp config/delegate.example.toml config/delegate.toml
```

- Linux: replace the placeholder in the top-level `allowlist`.
- Windows: replace the placeholder under `[windows].allowlist`.

A missing `config/delegate.toml` fails closed, so this file is required for delegation.

### 3c. Python environment

Windows PowerShell — reuse the shared venv outside the checkout at `%LOCALAPPDATA%\frankenbrain\venv`, or create it if it does not exist:

```powershell
if (-not (Test-Path "$env:LOCALAPPDATA\frankenbrain\venv")) {
    py -3.12 -m venv "$env:LOCALAPPDATA\frankenbrain\venv"
}
& "$env:LOCALAPPDATA\frankenbrain\venv\Scripts\python.exe" -m pip install -r .\requirements.txt
[Environment]::SetEnvironmentVariable('FRANKENBRAIN_PYTHON', "$env:LOCALAPPDATA\frankenbrain\venv\Scripts\python.exe", 'User')
```

Open a new terminal after setting `FRANKENBRAIN_PYTHON`.

Linux — `bootstrap.sh` creates or reuses `.venv`, installs dependencies, links skills and runs the checks:

```bash
export VAULT_ROOT="$PWD/vault"
./bootstrap.sh
```

### 3d. Re-link all 29 skills

Preview first, then apply:

```bash
python -m src.skills_install --vault <new-path>/vault --dry-run
python -m src.skills_install --vault <new-path>/vault
```

Skills are linked from the vault into `~/.claude/skills/` and `~/.agents/skills/`, never copied, so they cannot drift from the vault.

On Windows, creating symlinks requires Developer Mode enabled or an Administrator PowerShell session; otherwise Windows raises `WinError 1314`.

If the dry run reports `conflict` for a symlink that still points at the old clone, re-run Step 2a or apply with `--force` (it replaces symlinks only, never real directories).

### 3e. Enable hooks and verify

Enable the pre-push gate once per clone, then run the fast local CI:

```bash
git config core.hooksPath githooks
python -m src.local_ci --fast
```

On Windows PowerShell, if `python` is not on `PATH`, use `& $env:FRANKENBRAIN_PYTHON -m src.local_ci --fast`.

`githooks/pre-push` runs `python -m src.local_ci --fast` before every push, including the `privacy-guard` and `secrets-gate` checks, and blocks the push if any check fails.

## 4. Receive future versioned updates

Track the latest state:

```bash
git pull --ff-only
```

Or pin a release:

```bash
git fetch --tags
git checkout vX.Y.Z
```

After every update:

1. Reinstall dependencies if `requirements.txt` changed: `pip install -r requirements.txt`.
2. Re-link skills when new skills are added: `python -m src.skills_install --vault <new-path>/vault`.
3. Re-verify: `python -m src.local_ci --fast`.

Your local files (`.env`, `.env.skills`, `config/delegate.toml` and your personal vault notes) are gitignored and are not overwritten by `git pull`.
