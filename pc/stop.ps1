# Stops the ErrorDownloads backup server on this PC (the sign-in task, the website and the tunnel).
# The phone is not touched. Start it again with pc\run.ps1 (or by signing in, if autostart is on).
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\errordownloads\pc\stop.ps1"

$ErrorActionPreference = 'Continue'
$Repo = Join-Path $env:USERPROFILE 'errordownloads'
$ServerPy = Join-Path $Repo 'server.py'
$Port = 7860
$EnvFile = Join-Path $env:USERPROFILE '.errordownloads.env'
if (Test-Path $EnvFile) {
    foreach ($line in [IO.File]::ReadAllLines($EnvFile)) { if ($line -match '^\s*PORT=(\d{2,5})\s*$') { $Port = [int]$Matches[1] } }
}

# 1. The sign-in task (if it was installed) and any window running run.ps1, so nothing restarts the rest.
if (Get-ScheduledTask -TaskName 'ErrorDownloads backup' -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName 'ErrorDownloads backup' -ErrorAction SilentlyContinue
}
Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe' OR Name = 'pwsh.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine -like '*errordownloads\pc\run.ps1*' } |
    ForEach-Object { & taskkill /F /PID $_.ProcessId 2>$null | Out-Null }

# 2. The website and the tunnel it started.
$n = 0
Get-CimInstance Win32_Process -Filter "Name LIKE 'python%' OR Name = 'cloudflared.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and ($_.CommandLine.Contains($ServerPy) -or $_.CommandLine.Contains("--url http://127.0.0.1:$Port")) } |
    ForEach-Object { & taskkill /T /F /PID $_.ProcessId 2>$null | Out-Null; $n++ }

Write-Host "The ErrorDownloads backup server is stopped ($n programs closed)." -ForegroundColor Cyan
