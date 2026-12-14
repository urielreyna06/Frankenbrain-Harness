#requires -Version 7.0
# Run one attended, workload-routed Claude task from the live FBK core (mirrors bin/fbk-work).
$core = if ($env:FRANKENBRAIN_CORE) { $env:FRANKENBRAIN_CORE } else { Split-Path -Parent $PSScriptRoot }
$pythonBin = if ($env:FRANKENBRAIN_PYTHON) { $env:FRANKENBRAIN_PYTHON } else { Join-Path $core '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $pythonBin -PathType Leaf)) {
    [Console]::Error.WriteLine("fbk-work: python not found: $pythonBin")
    exit 2
}
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = if ($env:PYTHONPATH) { "$core;$env:PYTHONPATH" } else { $core }
    & $pythonBin -P -m src.workload_run @args
    exit $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
