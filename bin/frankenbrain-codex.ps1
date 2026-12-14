# Start Codex only after the Frankenbrain workspace prerequisites are healthy.
$Core = if ($env:FRANKENBRAIN_CORE) { $env:FRANKENBRAIN_CORE } else { Split-Path -Parent $PSScriptRoot }

function Fail([string] $message) {
    [Console]::Error.WriteLine("frankenbrain-codex: $message")
    exit 1
}

function Show-Usage {
    @'
Usage: frankenbrain-codex [--check] [codex arguments...]

Validates the Frankenbrain core, vault, write access, GitHub DNS, and GitHub
authentication before starting Codex in the core workspace.

Environment overrides:
  FRANKENBRAIN_CORE   core repository path
  FRANKENBRAIN_VAULT  Obsidian vault path
'@
}

function Require-Directory([string] $directory, [string] $name) {
    if (-not (Test-Path -LiteralPath $directory -PathType Container)) {
        Fail "$name directory does not exist: $directory"
    }
}

function Require-WritableDirectory([string] $directory, [string] $name) {
    $probe = Join-Path $directory ('.frankenbrain-codex-writecheck.' + [guid]::NewGuid().ToString('N'))
    try {
        $stream = [System.IO.File]::Open($probe, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        $stream.Dispose()
    } catch {
        Fail "$name is not writable: $directory"
    }
    try {
        [System.IO.File]::Delete($probe)
    } catch {
        Fail "$name write check could not remove its probe: $probe"
    }
}

function Require-WritableGitWorktree([string] $directory, [string] $name) {
    $gitDirectory = & git -C $directory rev-parse --path-format=absolute --git-dir 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $gitDirectory) {
        Fail "$name is not a Git worktree: $directory"
    }
    Require-WritableDirectory $gitDirectory "$name Git metadata"
}

if ($args.Count -gt 0 -and $args[0] -cin @('--help', '-h')) {
    Show-Usage
    exit 0
}
if ($args.Count -gt 1 -and $args[0] -ceq '--check') {
    Fail '--check does not accept Codex arguments'
}

Require-Directory $Core 'core'
$pythonBin = if ($env:FRANKENBRAIN_PYTHON) { $env:FRANKENBRAIN_PYTHON } else { Join-Path $Core '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $pythonBin -PathType Leaf)) {
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pythonCommand) { Fail 'python is required to resolve the vault' }
    $pythonBin = $pythonCommand.Source
}
$vaultArgs = if ($env:FRANKENBRAIN_VAULT) { @('--vault', $env:FRANKENBRAIN_VAULT) } else { @() }
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = if ($previousPythonPath) { "$Core;$previousPythonPath" } else { $Core }
    $Vault = & $pythonBin -m src.vault_resolve --print --core-root $Core @vaultArgs 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $Vault) {
        Fail 'could not resolve the vault from the workspace descriptor'
    }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}

Require-Directory $Vault 'vault'
Require-WritableDirectory $Core 'core'
Require-WritableDirectory $Vault 'vault'
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail 'git is required to validate the workspace'
}
Require-WritableGitWorktree $Core 'core'
Require-WritableGitWorktree $Vault 'vault'

try {
    $addresses = [System.Net.Dns]::GetHostAddresses('github.com')
    if ($addresses.Count -eq 0) { Fail 'GitHub DNS lookup failed for github.com' }
} catch {
    Fail 'GitHub DNS lookup failed for github.com'
}
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
    Fail 'GitHub CLI (gh) is not installed or not on PATH'
}
& gh api --method GET /user 1>$null 2>$null
if ($LASTEXITCODE -ne 0) {
    Fail 'GitHub authentication failed; run: gh auth login -h github.com'
}

if ($args.Count -gt 0 -and $args[0] -ceq '--check') {
    Write-Output "Frankenbrain local workspace checks passed: core=$Core vault=$Vault"
    Write-Output 'GitHub checks passed: DNS + gh authentication.'
    exit 0
}
if (-not (Get-Command codex -ErrorAction SilentlyContinue)) {
    Fail 'Codex CLI is not installed or not on PATH'
}
& codex --cd $Core @args
exit $LASTEXITCODE
