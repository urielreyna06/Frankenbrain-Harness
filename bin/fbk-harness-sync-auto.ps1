# Autonomous, fail-closed sync from private frankenbrain-core to public Frankenbrain-Harness.
# Used by Windows Scheduled Task "FBK Harness Sync" (at logon + every 2 hours).
# Kill-switch: set FBK_HARNESS_SYNC_DISABLE=1 to pause without unregistering the task.
$ErrorActionPreference = 'Stop'

if ($env:FBK_HARNESS_SYNC_DISABLE -eq '1') {
    exit 0
}

$root = Split-Path -Parent $PSScriptRoot
# The scheduled task starts in System32; `python -m src.harness_sync` needs the repo root.
Set-Location $root
$mirror = Join-Path $root '.frankenbrain\frankenbrain-harness'
$py = if ($env:FRANKENBRAIN_PYTHON) { $env:FRANKENBRAIN_PYTHON } else { Join-Path $env:LOCALAPPDATA 'frankenbrain\venv\Scripts\python.exe' }
$state = if ($env:FBK_STATE_DIR) { $env:FBK_STATE_DIR } else { Join-Path $HOME '.local\state\frankenbrain' }
New-Item -ItemType Directory -Force -Path $state | Out-Null
$log = Join-Path $state 'harness-sync.log'

function Write-SyncLog([string]$Message) {
    $ts = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    Add-Content -Path $log -Value "$ts $Message" -Encoding UTF8
}

if (-not (Test-Path (Join-Path $mirror '.git'))) {
    Write-SyncLog "SKIP mirror not initialized at $mirror"
    exit 0
}

$env:PYTHONUTF8 = '1'
$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$dryOut = & $py -m src.harness_sync --core $root --mirror $mirror --dry-run 2>&1
$dryExit = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($dryExit -ne 0) {
    Write-SyncLog "FAIL dry-run exit=$dryExit out=$($dryOut -join ' | ')"
    exit 1
}

$dryLine = ($dryOut | Select-Object -Last 1).ToString()
if ($dryLine -match 'added=0, updated=0, removed=0') {
    Write-SyncLog "NOOP $dryLine"
    exit 0
}

# Compute next patch tag (vX.Y.(Z+1)) from latest semver tag in mirror
$tags = git -C $mirror tag -l "v*.*.*" --sort=-v:refname 2>$null
$nextTag = 'v1.0.1'
if ($tags) {
    $latest = ($tags | Select-Object -First 1).Trim()
    if ($latest -match '^v(\d+)\.(\d+)\.(\d+)$') {
        $nextTag = "v$($Matches[1]).$($Matches[2]).$([int]$Matches[3] + 1)"
    }
}

$coreSha = (git -C $root rev-parse --short HEAD 2>$null).Trim()
$msg = "chore(sync): auto-sync $nextTag from core @ $coreSha"
$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$syncOut = & $py -m src.harness_sync --core $root --mirror $mirror --commit $msg --tag $nextTag --push 2>&1
$syncExit = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($syncExit -ne 0) {
    Write-SyncLog "FAIL sync exit=$syncExit tag=$nextTag out=$($syncOut -join ' | ')"
    exit 1
}

Write-SyncLog "OK synced tag=$nextTag core=$coreSha summary=$dryLine"
exit 0
