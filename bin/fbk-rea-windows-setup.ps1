# Native Windows setup for REA MCP providers (Ghidra + JADX, D003).
# Replaces the historical WSL2-only provider layout with native Windows tools
# under %LOCALAPPDATA%\frankenbrain\tools\ using the installed Windows JDK.
#
# Safe by default: runs in -DryRun mode unless -Apply is passed explicitly.
#   powershell -NoProfile -ExecutionPolicy Bypass -File bin\fbk-rea-windows-setup.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File bin\fbk-rea-windows-setup.ps1 -Apply
[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$DryRun,
    [string]$ToolsDir = (Join-Path $env:LOCALAPPDATA 'frankenbrain\tools'),
    [string]$JadxVersion = '1.5.1',
    [string]$GhidraTag = 'Ghidra_12.1.4_build',
    [string]$GhidraZip = 'ghidra_12.1.4_PUBLIC_20260921.zip'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = if ($env:FRANKENBRAIN_PYTHON) { $env:FRANKENBRAIN_PYTHON } else { Join-Path $env:LOCALAPPDATA 'frankenbrain\venv\Scripts\python.exe' }
$doApply = [bool]($Apply -and -not $DryRun)

Write-Host "=== D003 REA Windows Setup (Apply=$doApply) ==="
if (-not (Test-Path -LiteralPath $py -PathType Leaf)) {
    Write-Error "Python executable not found: $py"
    exit 1
}
foreach ($cmd in @('java', 'node', 'npm')) {
    $found = Get-Command $cmd -ErrorAction SilentlyContinue
    if (-not $found) {
        Write-Error "Missing prerequisite on Windows PATH: $cmd"
        exit 1
    }
    Write-Host "[ok] $cmd -> $($found.Source)"
}

$jadxUrl = "https://github.com/skylot/jadx/releases/download/v$JadxVersion/jadx-$JadxVersion.zip"
$ghidraUrl = "https://github.com/NationalSecurityAgency/ghidra/releases/download/$GhidraTag/$GhidraZip"
$jadxDir = Join-Path $ToolsDir "jadx-$JadxVersion"
$ghidraZipPath = Join-Path $ToolsDir $GhidraZip
$jadxZipPath = Join-Path $ToolsDir "jadx-$JadxVersion.zip"

if (-not $doApply) {
    Write-Host "[dry-run] Would ensure $ToolsDir"
    Write-Host "[dry-run] JADX:   $jadxUrl -> $jadxDir"
    Write-Host "[dry-run] Ghidra: $ghidraUrl -> $ToolsDir"
    Write-Host "[dry-run] Then run: $py -m src.rea_windows --tools-dir `"$ToolsDir`" --apply"
    & $py -m src.rea_windows --tools-dir $ToolsDir
    exit $LASTEXITCODE
}

New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null

function Test-ZipIntegrity([string]$ZipPath) {
    if (-not (Test-Path -LiteralPath $ZipPath) -or (Get-Item -LiteralPath $ZipPath).Length -eq 0) {
        return $false
    }
    & $py -m zipfile -t $ZipPath 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

if (-not (Test-Path (Join-Path $jadxDir 'bin\jadx.bat'))) {
    if (-not (Test-ZipIntegrity $jadxZipPath)) {
        Remove-Item -LiteralPath $jadxZipPath -Force -ErrorAction SilentlyContinue
        Write-Host "Downloading JADX $JadxVersion..."
        & curl.exe -fL --retry 3 -o $jadxZipPath $jadxUrl
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    Write-Host "Extracting JADX $JadxVersion..."
    New-Item -ItemType Directory -Force -Path $jadxDir | Out-Null
    & $py -m zipfile -e $jadxZipPath $jadxDir
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Remove-Item -LiteralPath $jadxZipPath -Force
}

$ghidraPrefix = ($GhidraZip -replace '_PUBLIC.*$', '')
$existingGhidra = Get-ChildItem -Path $ToolsDir -Directory -Filter "$ghidraPrefix*" -ErrorAction SilentlyContinue |
    Where-Object { Test-Path (Join-Path $_.FullName 'support\analyzeHeadless.bat') } |
    Select-Object -First 1
if (-not $existingGhidra) {
    if (-not (Test-ZipIntegrity $ghidraZipPath)) {
        Remove-Item -LiteralPath $ghidraZipPath -Force -ErrorAction SilentlyContinue
        Write-Host "Downloading Ghidra ($GhidraZip)..."
        & curl.exe -fL --retry 3 -o $ghidraZipPath $ghidraUrl
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    Write-Host "Extracting Ghidra ($GhidraZip)..."
    & $py -m zipfile -e $ghidraZipPath $ToolsDir
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Remove-Item -LiteralPath $ghidraZipPath -Force
}

Write-Host "Injecting [mcp_servers.rea.env] into ~/.codex/config.toml (with backup)..."
& $py -m src.rea_windows --tools-dir $ToolsDir --apply
exit $LASTEXITCODE
