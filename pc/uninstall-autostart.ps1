# Removes the 'ErrorDownloads backup' sign-in task added by install-autostart.ps1 and stops the backup server.
# Nothing else is deleted (the code, settings and programs stay; run setup/run again any time).
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\errordownloads\pc\uninstall-autostart.ps1"

$TaskName = 'ErrorDownloads backup'
& (Join-Path $PSScriptRoot 'stop.ps1')
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host 'The sign-in task is removed. The backup server will no longer start by itself.' -ForegroundColor Cyan
} else {
    Write-Host 'There was no sign-in task to remove.' -ForegroundColor Cyan
}
