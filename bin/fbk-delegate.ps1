#requires -Version 7.0
# Run one bounded delegated task from the live FBK core (mirrors bin/fbk-delegate).
$core = if ($env:FRANKENBRAIN_CORE) { $env:FRANKENBRAIN_CORE } else { Split-Path -Parent $PSScriptRoot }
$pythonBin = if ($env:FRANKENBRAIN_PYTHON) { $env:FRANKENBRAIN_PYTHON } else { Join-Path $core '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $pythonBin -PathType Leaf)) {
    [Console]::Error.WriteLine("fbk-delegate: python not found: $pythonBin")
    exit 2
}
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = if ($env:PYTHONPATH) { "$core;$env:PYTHONPATH" } else { $core }
    & $pythonBin -P -m src.delegate_dispatch @args
    exit $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
