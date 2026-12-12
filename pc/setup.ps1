# ErrorDownloads backup server for a Windows PC: one-time setup (safe to run again).
# What it does, step by step:
#   1. Installs the free programs the server needs, if they are missing (Python, Git, FFmpeg, Node.js, cloudflared).
#   2. Installs or updates yt-dlp (the part that actually downloads videos).
#   3. Downloads (or updates) the ErrorDownloads code into your user folder.
#   4. Asks for your GitHub token once and keeps it in a private settings file only you can read.
# Run it in PowerShell with:
#   powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\errordownloads\pc\setup.ps1"
# (or the download command in pc\README.md the very first time).

$ErrorActionPreference = 'Continue'   # we check every step ourselves and explain what went wrong
$RepoUrl  = 'https://github.com/errorcr69/errordownloads'
$Repo     = Join-Path $env:USERPROFILE 'errordownloads'
$EnvFile  = Join-Path $env:USERPROFILE '.errordownloads.env'
# GitHub needs TLS 1.2; older Windows PowerShell does not turn it on by itself.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$ProgressPreference = 'SilentlyContinue'   # no progress bars: faster web requests in Windows PowerShell 5.1

function Say($text) { Write-Host $text -ForegroundColor Cyan }
function Fail($text) { Write-Host "STOPPED: $text" -ForegroundColor Red; exit 1 }

# Programs installed a moment ago are not yet on this window's search path: reload it.
function Update-PathNow {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user    = [Environment]::GetEnvironmentVariable('Path', 'User')
    $links   = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links'   # where winget puts ffmpeg and similar tools
    $env:Path = (@($machine, $user, $links) | Where-Object { $_ }) -join ';'
}

# Finds a real Python 3.12 or newer. Returns the full path to python.exe, or $null.
function Find-Python {
    $tries = New-Object System.Collections.ArrayList
    if (Get-Command py -ErrorAction SilentlyContinue) { [void]$tries.Add(@{ Exe = 'py'; Args = @('-3') }) }
    if (Get-Command python -ErrorAction SilentlyContinue) { [void]$tries.Add(@{ Exe = 'python'; Args = @() }) }
    foreach ($p in (Get-ChildItem -Path "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue)) {
        [void]$tries.Add(@{ Exe = $p.FullName; Args = @() })
    }
    foreach ($t in $tries) {
        $exeArgs = $t.Args
        $out = & $t.Exe @exeArgs -c "import sys; print('%d %d %s' % (sys.version_info[0], sys.version_info[1], sys.executable))" 2>$null
        if ($LASTEXITCODE -eq 0 -and "$out" -match '^(\d+) (\d+) (.+)$') {
            if ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -ge 12) { return $Matches[3].Trim() }
        }
    }
    return $null
}

# Installs one program with winget unless $present says it is already there.
function Install-IfMissing($name, $wingetId, [scriptblock]$present) {
    if (& $present) { Say "  $name is already installed."; return }
    Say "  Installing $name (this can take a few minutes)..."
    & winget install --id $wingetId --exact --silent --accept-source-agreements --accept-package-agreements
    Update-PathNow
    if (-not (& $present)) { Fail "$name did not install. Close this window, open a new PowerShell and run setup again." }
}

Say '== ErrorDownloads backup server (Windows PC): setup =='
Say 'Step 1 of 4: checking the programs it needs.'
if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Fail "'winget' is missing. Install 'App Installer' from the Microsoft Store, then run this again."
}
Update-PathNow
Install-IfMissing 'Python 3.12' 'Python.Python.3.12' { [bool](Find-Python) }
Install-IfMissing 'Git' 'Git.Git' { [bool](Get-Command git -ErrorAction SilentlyContinue) }
Install-IfMissing 'FFmpeg' 'Gyan.FFmpeg' { [bool](Get-Command ffmpeg -ErrorAction SilentlyContinue) }
# YouTube pages need a JavaScript engine for yt-dlp (the phone uses Node.js too).
Install-IfMissing 'Node.js' 'OpenJS.NodeJS.LTS' { [bool](Get-Command node -ErrorAction SilentlyContinue) }
Install-IfMissing 'cloudflared' 'Cloudflare.cloudflared' {
    [bool](Get-Command cloudflared -ErrorAction SilentlyContinue) -or
    (Test-Path "${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe") -or (Test-Path "$env:ProgramFiles\cloudflared\cloudflared.exe")
}
$Python = Find-Python
if (-not $Python) { Fail 'Python 3.12 or newer was not found. Close this window, open a new PowerShell and run setup again.' }

Say 'Step 2 of 4: installing or updating yt-dlp (the video downloader).'
& $Python -m pip install --user --upgrade --quiet 'yt-dlp[default]'
if ($LASTEXITCODE -ne 0) { Fail 'Could not install yt-dlp. Check the internet connection and run setup again.' }
# Tell yt-dlp to use Node.js for YouTube (same setting as on the phone).
$ytConfDir = Join-Path $env:APPDATA 'yt-dlp'
$ytConf = Join-Path $ytConfDir 'config'
New-Item -ItemType Directory -Force -Path $ytConfDir | Out-Null
if (-not ((Test-Path $ytConf) -and (Select-String -Path $ytConf -Pattern 'js-runtimes' -Quiet))) {
    [IO.File]::AppendAllText($ytConf, "--js-runtimes node`n", (New-Object Text.UTF8Encoding($false)))
}

Say 'Step 3 of 4: downloading the ErrorDownloads code.'
if (Test-Path (Join-Path $Repo '.git')) {
    & git -C "$Repo" pull -q --ff-only
    if ($LASTEXITCODE -ne 0) { Say '  Could not update the code right now; keeping the copy you have.' }
} elseif (Test-Path $Repo) {
    Fail "The folder '$Repo' exists but is not the ErrorDownloads code. Rename or remove it, then run setup again."
} else {
    & git clone -q $RepoUrl "$Repo"
    if ($LASTEXITCODE -ne 0) { Fail 'Could not download the code. Check the internet connection and run setup again.' }
}

Say 'Step 4 of 4: your private settings.'
# Read the settings file (KEY=value lines) so running setup again keeps what is already there.
$settings = [ordered]@{}
if (Test-Path $EnvFile) {
    foreach ($line in [IO.File]::ReadAllLines($EnvFile)) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { $settings[$Matches[1]] = $Matches[2].Trim() }
    }
}
$askToken = $true
if ("$($settings['GH_TOKEN'])" -like 'ghp_*') {
    Write-Host '  The saved token is an old "classic" token, which can change all your GitHub projects. Please make a new one.' -ForegroundColor Yellow
} elseif ($settings.Contains('GH_TOKEN') -and $settings['GH_TOKEN']) {
    $answer = Read-Host '  A GitHub token is already saved. Keep it? (Y/n)'
    if ($answer -notmatch '^[nN]') { $askToken = $false }
}
if ($askToken) {
    # Safety: this token lives on a general-purpose PC, so it must be able to touch as little as possible.
    Say '  Make a NEW token just for this PC on github.com: Settings > Developer settings > Fine-grained tokens >'
    Say '  Generate new token. Repository access: "Only select repositories" > errordownloads.'
    Say '  Permissions: "Contents" = "Read and write", nothing else. (Do not reuse the phone''s token.)'
    Say '  Type or paste that token (it starts with github_pat_), then press Enter.'
    Say '  Nothing shows on the screen while you type. That is normal and keeps it private.'
    $token = $null
    for ($i = 0; $i -lt 3 -and -not $token; $i++) {
        $secure = Read-Host -AsSecureString '  GitHub token'
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { $typed = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
        $typed = "$typed".Trim()
        if ($typed -match '^github_pat_[A-Za-z0-9_]{20,}$') { $token = $typed }
        elseif ($typed -like 'ghp_*') { Write-Host '  That is an old "classic" token (ghp_), which can change all your GitHub projects. Please make a fine-grained one as described above.' -ForegroundColor Yellow }
        else { Write-Host '  That does not look like a GitHub token (it should start with github_pat_). Try again.' -ForegroundColor Yellow }
    }
    if (-not $token) { Fail 'No valid token was typed. Run setup again when you have it.' }
    # Quick check that the token is real (the token itself is never shown). This cannot test that it may
    # write to errordownloads without writing something, so the message says what it must allow.
    try {
        $h = @{ Authorization = "Bearer $token"; 'User-Agent' = 'errordownloads-pc'; Accept = 'application/vnd.github+json' }
        Invoke-RestMethod -Uri 'https://api.github.com/repos/errorcr69/errordownloads' -Headers $h -TimeoutSec 20 -ErrorAction Stop | Out-Null
        Say '  The token is valid. It must allow "Contents: Read and write" on errordownloads, or the backup cannot save its link.'
    } catch {
        Write-Host '  GitHub did not accept the token right now. It is saved anyway; if the backup cannot publish its link, make a new token and run setup again.' -ForegroundColor Yellow
    }
    $settings['GH_TOKEN'] = $token
}

# Make the file private to this Windows user first, then write the settings into it.
if (-not (Test-Path $EnvFile)) { New-Item -ItemType File -Path $EnvFile | Out-Null }
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls "$EnvFile" /inheritance:r /grant:r "*${me}:(F)" | Out-Null
if ($LASTEXITCODE -ne 0) { Fail 'Could not make the settings file private.' }
$text = (($settings.Keys | ForEach-Object { "$_=$($settings[$_])" }) -join "`n") + "`n"
[IO.File]::WriteAllText($EnvFile, $text, (New-Object Text.UTF8Encoding($false)))
$token = $null; $typed = $null; $text = $null
Say "  Settings saved in $EnvFile (only you can open it)."

# Alerts: the PC normally gets the private alert channel from the website by itself. Typing it here makes
# the PC's "server down / back" alerts work even before that. It is the channel name your ntfy app shows.
$TopicFile = Join-Path $env:USERPROFILE '.ed_topic'
$haveTopic = (Test-Path $TopicFile) -and (([IO.File]::ReadAllText($TopicFile)).Trim() -match '^ev-[0-9a-f]{24}$')
if ($haveTopic) {
    Say '  Phone alerts are already set up on this PC.'
} else {
    Say '  Optional: the private alert channel name from your ntfy app (it starts with ev-). Press Enter to skip.'
    $secure = Read-Host -AsSecureString '  Alert channel'
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $typed = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    $typed = "$typed".Trim()
    if ($typed -match '^ev-[0-9a-f]{24}$') {
        if (-not (Test-Path $TopicFile)) { New-Item -ItemType File -Path $TopicFile | Out-Null }
        & icacls "$TopicFile" /inheritance:r /grant:r "*${me}:(F)" | Out-Null
        if ($LASTEXITCODE -ne 0) { Fail 'Could not make the alert file private.' }
        [IO.File]::WriteAllText($TopicFile, $typed, (New-Object Text.UTF8Encoding($false)))
        Say '  Alerts will come to your phone.'
    } elseif ($typed) {
        Write-Host '  That does not look like the alert channel name (ev- and 24 letters/numbers). Skipped; the PC will try to get it by itself.' -ForegroundColor Yellow
    } else {
        Say '  Skipped. The PC will get it from the website by itself when it can.'
    }
    $typed = $null
}

Write-Host ''
Say '== Setup finished. =='
Say 'Start the backup server now with:'
Write-Host "  powershell -NoProfile -ExecutionPolicy Bypass -File `"$Repo\pc\run.ps1`"" -ForegroundColor White
Say 'To start it by itself every time you sign in to Windows, run once:'
Write-Host "  powershell -NoProfile -ExecutionPolicy Bypass -File `"$Repo\pc\install-autostart.ps1`"" -ForegroundColor White
