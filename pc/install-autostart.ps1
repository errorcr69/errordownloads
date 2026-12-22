# Optional: start the ErrorDownloads backup server by itself every time you sign in to Windows.
# It adds a Windows "Scheduled Task" named 'ErrorDownloads backup' that runs pc\run.ps1 for you only,
# in a hidden window, with normal (not administrator) rights. Remove it again with pc\uninstall-autostart.ps1.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\errordownloads\pc\install-autostart.ps1"
# With -Auto at the end it starts the server right away without asking.
param([switch]$Auto)

$ErrorActionPreference = 'Stop'
$TaskName = 'ErrorDownloads backup'
$RunScript = Join-Path $PSScriptRoot 'run.ps1'
$PowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$User = [Security.Principal.WindowsIdentity]::GetCurrent().Name

if (-not (Test-Path $RunScript)) { Write-Host "run.ps1 was not found next to this script ($RunScript)." -ForegroundColor Red; exit 1 }

$action = New-ScheduledTaskAction -Execute $PowerShell `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$RunScript`"" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
# No time limit, keep running on battery, try again if it ever fails, never two copies at once.
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

try {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
        -Description 'Runs the ErrorDownloads backup server (pc\run.ps1) when you sign in.' -Force | Out-Null
} catch {
    Write-Host "Could not add the sign-in task: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
Write-Host "Done. The backup server will now start by itself when you sign in to Windows." -ForegroundColor Cyan

$answer = ''
if (-not $Auto) { $answer = Read-Host 'Start it now in the background? (Y/n)' }
if ($answer -notmatch '^[nN]') {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Started. Its messages are saved in $env:USERPROFILE\errordownloads-pc.log" -ForegroundColor Cyan
}
