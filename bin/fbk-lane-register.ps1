# Idempotent registration of the unattended FBK LLM lane tasks (D111).
# Uses the shared hidden launcher (bin\fbk-hidden.vbs) and Interactive/Limited
# principal of the current user, matching the existing FBK scheduled tasks.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File bin\fbk-lane-register.ps1 -WhatIf
#   powershell -NoProfile -ExecutionPolicy Bypass -File bin\fbk-lane-register.ps1
param(
    [switch]$WhatIf,
    [string]$RepoRoot
)

$ErrorActionPreference = 'Stop'

$root = if ($RepoRoot) {
    (Resolve-Path -LiteralPath $RepoRoot).Path
} else {
    Split-Path -Parent $PSScriptRoot
}

$hiddenVbs = Join-Path $root 'bin\fbk-hidden.vbs'
$laneScript = Join-Path $root 'bin\fbk-lane.ps1'

if (-not (Test-Path -LiteralPath $hiddenVbs -PathType Leaf)) {
    [Console]::Error.WriteLine("fbk-lane-register: missing launcher: $hiddenVbs")
    exit 1
}
if (-not (Test-Path -LiteralPath $laneScript -PathType Leaf)) {
    [Console]::Error.WriteLine("fbk-lane-register: missing wrapper: $laneScript")
    exit 1
}

$dayNames = @('Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday')

function Resolve-RepairSchedule {
    $defaultDays = @('Monday')
    $defaultTime = New-TimeSpan -Hours 9 -Minutes 30
    $weeklyTask = $null
    try {
        $weeklyTask = Get-ScheduledTask -TaskName 'FBK weekly-health' -ErrorAction Stop
    } catch {
        $weeklyTask = $null
    }

    if ($weeklyTask -and $weeklyTask.Triggers) {
        foreach ($trig in $weeklyTask.Triggers) {
            $hasDays = $trig.PSObject.Properties['DaysOfWeek'] -and $trig.DaysOfWeek
            $hasBoundary = $trig.PSObject.Properties['StartBoundary'] -and $trig.StartBoundary
            if ($hasDays -and $hasBoundary) {
                try {
                    $baseDt = [DateTimeOffset]::Parse(
                        [string]$trig.StartBoundary,
                        [Globalization.CultureInfo]::InvariantCulture
                    ).LocalDateTime
                    $shifted = $baseDt.AddMinutes(60)
                    $dayShift = [int]($shifted.Date - $baseDt.Date).TotalDays
                    $mask = [int]$trig.DaysOfWeek
                    $days = @()
                    for ($i = 0; $i -lt 7; $i++) {
                        if (($mask -band (1 -shl $i)) -ne 0) {
                            $idx = (($i + $dayShift) % 7 + 7) % 7
                            $days += $dayNames[$idx]
                        }
                    }
                    if ($days.Count -gt 0) {
                        return @{
                            Days   = $days
                            Time   = $shifted.TimeOfDay
                            Source = "FBK weekly-health + 60m ($($baseDt.ToString('HH:mm')) -> $($shifted.ToString('HH:mm')))"
                        }
                    }
                } catch {
                    # Fall through to default schedule.
                }
            }
        }
    }

    return @{
        Days   = $defaultDays
        Time   = $defaultTime
        Source = 'default (Monday 09:30)'
    }
}

$repairSchedule = Resolve-RepairSchedule
$userId = $env:USERNAME
$execLimitMinutes = 70

$tasks = @(
    @{
        Name        = 'FBK lane-learning'
        Description = 'FBK unattended LLM learning lane (D111); runs bin\fbk-lane.ps1 -Mode learning.'
        Kind        = 'Daily'
        Days        = @()
        Time        = New-TimeSpan -Hours 21 -Minutes 30
        Source      = 'daily 21:30'
        Delay       = 360
        Mode        = 'learning'
    },
    @{
        Name        = 'FBK lane-repair'
        Description = 'FBK unattended LLM repair lane (D111); runs bin\fbk-lane.ps1 -Mode repair.'
        Kind        = 'Weekly'
        Days        = $repairSchedule.Days
        Time        = $repairSchedule.Time
        Source      = $repairSchedule.Source
        Delay       = 420
        Mode        = 'repair'
    }
)

foreach ($t in $tasks) {
    $timeText = '{0:00}:{1:00}' -f $t.Time.Hours, $t.Time.Minutes
    $execute = 'wscript.exe'
    $arguments = '//B //NoLogo "{0}" --delay {1} powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{2}" -Mode {3}' -f $hiddenVbs, $t.Delay, $laneScript, $t.Mode
    $scheduleText = if ($t.Kind -eq 'Daily') {
        "Daily at $timeText"
    } else {
        "Weekly ($($t.Days -join ', ')) at $timeText [$($t.Source)]"
    }

    if ($WhatIf) {
        Write-Output "WhatIf: Register-ScheduledTask '$($t.Name)'"
        Write-Output "  Schedule           : $scheduleText"
        Write-Output "  DelaySeconds       : $($t.Delay)"
        Write-Output "  StartWhenAvailable : True"
        Write-Output "  ExecutionTimeLimit : ${execLimitMinutes}m"
        Write-Output "  Principal          : UserId=$userId LogonType=Interactive RunLevel=Limited"
        Write-Output "  Action             : $execute $arguments"
        continue
    }

    $action = New-ScheduledTaskAction -Execute $execute -Argument $arguments
    $at = [datetime]::Today.Add($t.Time)
    $trigger = if ($t.Kind -eq 'Daily') {
        New-ScheduledTaskTrigger -Daily -DaysInterval 1 -At $at
    } else {
        New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek ([System.DayOfWeek[]]$t.Days) -At $at
    }
    $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Minutes $execLimitMinutes) `
        -MultipleInstances IgnoreNew

    Register-ScheduledTask `
        -TaskName $t.Name `
        -Action $action `
        -Trigger $trigger `
        -Principal $principal `
        -Settings $settings `
        -Description $t.Description `
        -Force | Out-Null

    Write-Output "Registered '$($t.Name)': $scheduleText (delay $($t.Delay)s)"
}
