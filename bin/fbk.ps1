#requires -Version 7.0
# Run a bridge without changing the caller's working directory.
$core = if ($env:FRANKENBRAIN_CORE) {
    $env:FRANKENBRAIN_CORE
} else {
    Split-Path -Parent $PSScriptRoot
}
$pythonBin = if ($env:FRANKENBRAIN_PYTHON) {
    $env:FRANKENBRAIN_PYTHON
} elseif ($env:LOCALAPPDATA -and (Test-Path -LiteralPath "$env:LOCALAPPDATA\frankenbrain\venv\Scripts\python.exe" -PathType Leaf)) {
    "$env:LOCALAPPDATA\frankenbrain\venv\Scripts\python.exe"
} else {
    Join-Path $core '.venv\Scripts\python.exe'
}

function Show-Usage {
    @"
Usage: fbk <bridge> [arguments...]
       fbk root

Runs python -m src.<bridge> from the Frankenbrain core at $core.

Examples:
  fbk status
  fbk route --prompt 'revisar links rotos del vault' --json
  fbk ci --fast --json
  fbk read_note 00_System/session-pack.md
  fbk list_notes 20_Checkpoints
  fbk session_bootstrap --format text

Environment overrides:
  FRANKENBRAIN_CORE    core repository path
  FRANKENBRAIN_PYTHON  Override local app data venv, then <core>\.venv
"@
}

function Fail([string] $message) {
    [Console]::Error.WriteLine("fbk: $message")
    exit 2
}

if ($args.Count -eq 0 -or $args[0] -cin @('-h', '--help')) {
    Show-Usage
    exit 0
}
if ($args[0] -ceq 'root') {
    Write-Output $core
    exit 0
}

$bridge = if ($args[0] -ceq 'route') { 'skill_router' } elseif ($args[0] -ceq 'ci') { 'local_ci' } elseif ($args[0] -ceq 'quota') { 'quota_status' } else { $args[0] }
$bridgeArgs = @($args | Select-Object -Skip 1)
if ($bridge -cnotmatch '^[a-z][a-z0-9_]*$') {
    Fail "invalid bridge name: $bridge"
}
if (-not (Test-Path -LiteralPath (Join-Path $core "src/$bridge.py") -PathType Leaf)) {
    Fail "unknown bridge: $bridge (see $core/docs/GUIDE.md)"
}
if (-not (Test-Path -LiteralPath $pythonBin -PathType Leaf)) {
    Fail "python not found: $pythonBin (create the core virtual environment)"
}

$previousPythonPath = $env:PYTHONPATH
try {
    if ($env:PYTHONPATH) {
        $env:PYTHONPATH = "$core;$env:PYTHONPATH"
    } else {
        $env:PYTHONPATH = $core
    }
    & $pythonBin -P -m "src.$bridge" @bridgeArgs
    exit $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
