# Deterministic FBK jobs for Windows Task Scheduler (no language-model agent, no bypass).
# Replaces the Orca automations paused by D057. Each job runs fixed, read-only or
# bridge-only commands, writes a report to <state dir>\reports\ and a log to the state dir,
# and never repairs, commits, pushes or deletes; bounded repair runs in the unattended LLM lane (FBK lane-repair, D111).
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File bin\fbk-scheduled.ps1 <job>
#   jobs: weekly-health | upstream-watch | pc-health | learning-collect | security-check | plugin-sync
# Linux twin: src/scheduled_jobs.py (steps kept equal by tests/test_scheduled_jobs.py).
param([Parameter(Mandatory = $true)][ValidateSet('weekly-health', 'upstream-watch', 'pc-health', 'learning-collect', 'security-check', 'plugin-sync')][string]$Job)

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = if ($env:FRANKENBRAIN_PYTHON) { $env:FRANKENBRAIN_PYTHON } else { Join-Path $env:LOCALAPPDATA 'frankenbrain\venv\Scripts\python.exe' }
$state = if ($env:FBK_STATE_DIR) { $env:FBK_STATE_DIR } else { Join-Path $HOME '.local\state\frankenbrain' }
$date = Get-Date -Format 'yyyy-MM-dd'
# Reports stay local (state dir): they hold machine paths, processes and redacted
# session snippets that must not reach git. Upstream proposals (spec 014) are public
# data and keep their own docs/healthchecks/upstreams/ output.
$reports = Join-Path $state 'reports'
New-Item -ItemType Directory -Force -Path $state, $reports | Out-Null
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$weeklyVault = Join-Path $root 'vault'
$weeklyArgs = @('-m', 'src.weekly_review', '--transcripts', (Join-Path $HOME '.claude\projects'), '--vault', $weeklyVault, '--usage-log', (Join-Path $state 'usage.jsonl'), '--lesson-store', (Join-Path $weeklyVault '10_Specs\arquitectura\lesson-memory.json'))

$steps = switch ($Job) {
    'weekly-health' { @(
            @{ name = 'vault_graph (rebuild)'; args = @('-m', 'src.vault_graph', '--no-telemetry') },
            @{ name = 'fbk status'; args = @('-m', 'src.status') },
            @{ name = 'local_ci --fast'; args = @('-m', 'src.local_ci', '--fast') },
            @{ name = 'upstream_prepare'; args = @('-m', 'src.upstream_prepare') },
            # --author muse: muse implemented this auto-apply feature, so the
            # advisor gate must exclude muse and use a different provider.
            @{ name = 'upstream_apply auto-low-risk'; args = @('-m', 'src.upstream_apply', '--auto-low-risk', '--author', 'muse') },
            @{ name = 'harvest_refresh (D012)'; args = @('-m', 'src.harvest_refresh', '--fail-on-untriaged', '--sync-ledger') },
            @{ name = 'local_draft_measure (D061)'; args = @('-m', 'src.local_draft_measure', '--commits', '8', '--skip-if-unreachable', '--out', (Join-Path $reports "local-draft-measure-$date.json")) },
            @{ name = 'weekly_review (B5)'; args = $weeklyArgs }
        ) }
    # Read-only for the repo: no --sync-ledger, so a clone stays clean and can pull.
    'upstream-watch' { @(
            @{ name = 'upstream_prepare'; args = @('-m', 'src.upstream_prepare') },
            @{ name = 'harvest_refresh'; args = @('-m', 'src.harvest_refresh', '--fail-on-untriaged') }
        ) }
    'pc-health' { @(
            @{ name = 'pc_health_audit'; args = @('-m', 'src.pc_health_audit', '--summarize', '--model', 'qwen3:1.7b', '--out', (Join-Path $reports "pc-health-$date.md")) }
        ) }
    'learning-collect' { @(
            @{ name = 'learn_collect --collect'; args = @('-m', 'src.learn_collect', '--collect') },
            @{ name = 'learning inbox (pending)'; args = @('-m', 'src.learning_capture', '--count') },
            @{ name = 'learning promote-drafts (rule_candidate)'; args = @('-m', 'src.learning_capture', '--promote-drafts') }
        ) }
    'security-check' { @(
            @{ name = 'security_check'; args = @('-m', 'src.security_check', '--summarize', '--model', 'qwen3.5:4b', '--out', (Join-Path $reports "security-check-$date.md")) }
        ) }
    # Merges upstream releases into our modified Orca plugins; never passes --approve.
    'plugin-sync' { @(
            @{ name = 'orca_plugin_sync'; args = @('-m', 'src.orca_plugin_sync') }
        ) }
}

$lines = @("# FBK $Job - $date", '', "Runner: ``bin/fbk-scheduled.ps1 $Job`` (determinista, sin agente). Python: ``$py``.", '')
$failed = 0
if (-not (Test-Path -LiteralPath $py -PathType Leaf)) {
    Write-Error "Python executable not found: $py"
    exit 1
}
foreach ($s in $steps) {
    $start = Get-Date
    $code = 1
    $out = ''
    try {
        $global:LASTEXITCODE = $null
        $out = & $py @($s.args) 2>&1 | Out-String
        if ($null -ne $LASTEXITCODE) { $code = $LASTEXITCODE }
    }
    catch {
        $out = $_ | Out-String
        $code = 1
    }
    $secs = [int]((Get-Date) - $start).TotalSeconds
    if ($code -ne 0) { $failed++ }
    $mark = if ($code -eq 0) { 'OK' } else { "FALLO (exit $code)" }
    $tail = ($out.TrimEnd() -split "`r?`n" | Select-Object -Last 40) -join "`n"
    $lines += "## $($s.name) - $mark, ${secs}s", '', '```', $tail, '```', ''
}
$summary = if ($failed) { "**$failed paso(s) con fallo: revisar.** Este runner determinista no repara; la reparacion acotada la intenta el carril LLM desatendido (FBK lane-repair, D111)." } else { 'Todos los pasos terminaron con exit 0.' }
$lines = $lines[0..1] + @($summary, '') + $lines[2..($lines.Count - 1)]
$report = Join-Path $reports "$Job-$date.md"
if ($Job -eq 'pc-health') { $report = Join-Path $reports "pc-health-$date.run.md" }
if ($Job -eq 'security-check') { $report = Join-Path $reports "security-check-$date.run.md" }
Set-Content -Path $report -Value ($lines -join "`n") -Encoding utf8
Add-Content -Path (Join-Path $state 'fbk-scheduled.log') -Value "$(Get-Date -Format s) $Job failed=$failed report=$report"
exit $failed
