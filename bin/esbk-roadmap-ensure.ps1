# Start the esbk-roadmap board (loopback only) if it is not already serving.
# Used by the Windows scheduled task "FBK esbk-roadmap" (at logon + daily).
# The board reads its sources live, so keeping the server up keeps it current.
$ErrorActionPreference = 'Stop'
$port = 8765
$root = Split-Path -Parent $PSScriptRoot
$py = if ($env:FRANKENBRAIN_PYTHON) { $env:FRANKENBRAIN_PYTHON } else { Join-Path $env:LOCALAPPDATA 'frankenbrain\venv\Scripts\python.exe' }
# python.exe (not pythonw.exe): under pythonw sys.stderr is None and every
# request fails in BaseHTTPRequestHandler.log_message. Output goes to a log.
$state = if ($env:FBK_STATE_DIR) { $env:FBK_STATE_DIR } else { Join-Path $HOME '.local\state\frankenbrain' }
New-Item -ItemType Directory -Force -Path $state | Out-Null

$listening = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:$port/" -UseBasicParsing -TimeoutSec 10 | Out-Null
        exit 0
    } catch {
        # Listening but not answering: replace the stuck server.
        $listening | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 2
    }
}

$env:PYTHONUTF8 = '1'
Start-Process -FilePath $py -ArgumentList '-m', 'src.esbk_roadmap', '--port', $port -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $state 'esbk-roadmap.out.log') -RedirectStandardError (Join-Path $state 'esbk-roadmap.err.log')
