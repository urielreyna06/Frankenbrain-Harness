# Unattended FBK LLM lane wrapper for Windows Task Scheduler (D111).
# Runs src.lane_runner from the repo root using the core Python venv.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File bin\fbk-lane.ps1 -Mode repair
#   powershell -NoProfile -ExecutionPolicy Bypass -File bin\fbk-lane.ps1 -Mode learning
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('repair', 'learning')]
    [string]$Mode,

    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ExtraArgs
)

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
# Scheduled tasks start in System32; python -m src.lane_runner needs the repo root.
Set-Location -LiteralPath $root

$py = if ($env:FRANKENBRAIN_PYTHON) {
    $env:FRANKENBRAIN_PYTHON
} else {
    Join-Path $env:LOCALAPPDATA 'frankenbrain\venv\Scripts\python.exe'
}

if (-not (Test-Path -LiteralPath $py -PathType Leaf)) {
    [Console]::Error.WriteLine("fbk-lane: Python executable not found: $py")
    exit 1
}

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
# python -P drops the cwd from sys.path; the repo root must be on PYTHONPATH
# for `-m src.lane_runner` to import (same as bin/fbk-delegate.ps1).
$env:PYTHONPATH = if ($env:PYTHONPATH) { "$root;$env:PYTHONPATH" } else { $root }

$global:LASTEXITCODE = $null
if ($ExtraArgs -and $ExtraArgs.Count -gt 0) {
    & $py -P -m src.lane_runner --mode $Mode @ExtraArgs
} else {
    & $py -P -m src.lane_runner --mode $Mode
}
if ($null -eq $LASTEXITCODE) {
    exit 1
}
exit $LASTEXITCODE
