#requires -Version 7.0
<#
Run pwsh -File .\bootstrap.ps1 to prepare Python for the Windows bridges.
Use -CheckOnly to verify an existing environment without installing packages.
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$python = $env:FRANKENBRAIN_PYTHON
$localVenv = Join-Path $env:LOCALAPPDATA 'frankenbrain\venv'
$localPython = Join-Path $localVenv 'Scripts\python.exe'
$repoPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not $python) {
    $python = if (Test-Path -LiteralPath $localPython -PathType Leaf) {
        $localPython
    } elseif (Test-Path -LiteralPath $repoPython -PathType Leaf) {
        $repoPython
    } else {
        if ($CheckOnly) { throw 'No se encontro el entorno de FBK.' }
        $base = if (Get-Command py.exe -ErrorAction SilentlyContinue) { 'py.exe' } else { 'python.exe' }
        & $base -m venv $localVenv
        if ($LASTEXITCODE) { throw 'No se pudo crear el entorno de FBK.' }
        $localPython
    }
}
& $python -c 'import sys; sys.exit(sys.version_info < (3, 12) or sys.prefix == sys.base_prefix)'
if ($LASTEXITCODE) { throw 'Se requiere un entorno virtual con Python 3.12 o posterior.' }
if (-not $CheckOnly) {
    & $python -m pip install -r (Join-Path $PSScriptRoot 'requirements.txt')
    if ($LASTEXITCODE) { throw 'Fallo la instalacion de dependencias.' }
}
& $python -m pip check
if ($LASTEXITCODE) { throw 'Dependencias incompatibles.' }
& $python -c 'import black, pytest, yaml, openai'
if ($LASTEXITCODE) { throw 'Faltan dependencias de FBK.' }
Write-Output "FBK Python OK ($python)"
