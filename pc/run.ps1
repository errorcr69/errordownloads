# ErrorDownloads backup server for a Windows PC (the PC version of phone/run.sh).
# Runs the website and a free Cloudflare tunnel, restarts them if they stop, and publishes the tunnel link to
# backup.txt on the 'tunnel' branch. The phone stays the main server (tunnel.txt) while it answers. When the main
# link stays dead, this PC writes its own link there too, so the website's permanent address keeps working.
# A tunnel that Cloudflare deleted (after a long internet drop) or that stopped answering is replaced by a new one.
# Start:  powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\errordownloads\pc\run.ps1"
# Stop:   press Ctrl+C in its window, or run pc\stop.ps1

$ErrorActionPreference = 'Continue'   # every step is checked by hand below
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$ProgressPreference = 'SilentlyContinue'   # no progress bars: faster web requests in Windows PowerShell 5.1

$UserDir   = $env:USERPROFILE
$Repo      = Join-Path $UserDir 'errordownloads'
$ServerPy  = Join-Path $Repo 'server.py'
$PubKey    = Join-Path $Repo 'phone\ed_pub.pem'     # the Worker's public key (same one the phone uses)
$EnvFile   = Join-Path $UserDir '.errordownloads.env'
$KeyFile   = Join-Path $UserDir '.ed_worker_key'
$TopicFile = Join-Path $UserDir '.ed_topic'
$WorkDir   = Join-Path $UserDir '.edwork'              # emptied by the server at every start: used for nothing else
$LogFile   = Join-Path $UserDir 'errordownloads-pc.log'
$ServerLog = Join-Path $UserDir '.ed_server.log'
$ServerErr = Join-Path $UserDir '.ed_server.err.log'
$TunnelLog = Join-Path $UserDir '.edtunnel.log'
$TunnelOut = Join-Path $UserDir '.edtunnel.out.log'
$RunFile   = $PSCommandPath
$LoadedText = [IO.File]::ReadAllText($RunFile)          # what is running now, to notice a newer file
$StepFile  = Join-Path $UserDir '.ed_pc_step'           # what the main loop is doing right now
$LinksFile = Join-Path $UserDir '.ed_pc_links'          # the links this PC had, so an old one of ours is recognised
$WorkerUrl = 'https://errordownloads.uhackederror.workers.dev'
$Api       = 'https://api.github.com/repos/errorcr69/errordownloads/contents'
$Curl      = Join-Path $env:SystemRoot 'System32\curl.exe'   # part of Windows 10 and 11
$Me        = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value

function Write-BackupLog($text) {
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $text
    Write-Host $line
    try { Add-Content -Path $LogFile -Value $line -Encoding UTF8 -ErrorAction Stop } catch { }
}

# Only this Windows user may read the file (like chmod 600 on the phone).
function Protect-File($path) {
    & icacls "$path" /inheritance:r /grant:r "*${Me}:(F)" 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

# Writes text into a new or existing file that is made private BEFORE anything is written to it.
function Write-PrivateFile($path, $text) {
    if (-not (Test-Path $path)) { New-Item -ItemType File -Path $path -Force | Out-Null }
    if (-not (Protect-File $path)) { throw "could not make $path private" }
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding($false)))
}

function Update-PathNow {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user    = [Environment]::GetEnvironmentVariable('Path', 'User')
    $links   = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links'
    $env:Path = (@($machine, $user, $links) | Where-Object { $_ }) -join ';'
}

# A real Python 3.12 or newer (full path to python.exe), or $null.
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

# First existing file from a list of commands/paths, or $null.
function Find-Tool($command, $paths) {
    $c = Get-Command $command -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { return $c.Source }
    foreach ($p in $paths) { if ($p -and (Test-Path $p)) { return $p } }
    return $null
}

# Reads a file another program is still writing to ('' if it cannot).
function Read-Shared($path) {
    try {
        $fs = [IO.File]::Open($path, 'Open', 'Read', 'ReadWrite')
        try { return (New-Object IO.StreamReader($fs)).ReadToEnd() } finally { $fs.Dispose() }
    } catch { return '' }
}

# Stops a program and everything it started.
function Stop-Tree($proc) {
    if (-not $proc -or $proc.HasExited) { return }
    try {
        $k = Start-Process -FilePath 'taskkill.exe' -ArgumentList "/T /F /PID $($proc.Id)" -WindowStyle Hidden -PassThru
        [void]$k.WaitForExit(15000)
    } catch { }
    try { if (-not $proc.WaitForExit(3000)) { $proc.Kill() } } catch { }
}

# Runs a program and gives back what it wrote. It never waits longer than $seconds: then the program is stopped and
# the result is $null. Nothing in the main loop may wait without such a limit: on weak Wi-Fi the web commands of
# Windows PowerShell and git can hang far too long, and meanwhile nobody repairs the tunnel or the website.
# $text is handed over on the program's input, so keys and tokens never show up in the list of programs.
function Invoke-Limited($exe, $arguments, $seconds, $text) {
    $script:LimitedCode = -1
    $p = New-Object Diagnostics.Process
    try {
        $i = $p.StartInfo
        $i.FileName = $exe; $i.Arguments = $arguments
        $i.UseShellExecute = $false; $i.CreateNoWindow = $true
        $i.RedirectStandardInput = $true; $i.RedirectStandardOutput = $true; $i.StandardOutputEncoding = [Text.Encoding]::UTF8
        # a Windows console set to UTF-8 would put an invisible mark in front of $text, and curl refuses that
        try { [Console]::InputEncoding = New-Object Text.UTF8Encoding($false) } catch { }
        $end = (Get-Date).AddSeconds($seconds)
        [void]$p.Start()
        $answer = $p.StandardOutput.ReadToEndAsync()
        if ($text) {
            $bytes = [Text.Encoding]::UTF8.GetBytes($text)
            $p.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length); $p.StandardInput.BaseStream.Flush()
        }
        $p.StandardInput.Close()
        if (-not $p.WaitForExit($seconds * 1000)) { Stop-Tree $p; return $null }
        if (-not $answer.Wait([int][Math]::Max(2000, ($end - (Get-Date)).TotalMilliseconds))) { return $null }
        $script:LimitedCode = $p.ExitCode
        return $answer.Result
    } catch { return $null } finally { $p.Dispose() }
}

# Asks a web address with curl.exe and returns .Code (the answer's number, 0 = no answer) and .Text.
# The certificates are checked like the web commands of Windows PowerShell do it (without asking for revoked ones).
function Invoke-Web($url, $seconds, $headers, $method, $body) {
    $q = { param($s) '"' + "$s".Replace('\', '\\').Replace('"', '\"').Replace("`r", '').Replace("`n", '\n') + '"' }
    $c = @("url = $(& $q $url)", "max-time = $seconds", 'silent', 'ssl-no-revoke', 'write-out = "\n%{http_code}"')
    if ($method) { $c += "request = $method" }
    if ($headers) { foreach ($k in $headers.Keys) { $c += "header = $(& $q "${k}: $($headers[$k])")" } }
    if ($body) { $c += "data-raw = $(& $q $body)" }
    $out = "$(Invoke-Limited $Curl '-q -K -' ($seconds + 5) (($c -join "`n") + "`n"))"
    $cut = $out.LastIndexOf("`n")
    $r = @{ Code = 0; Text = '' }
    # (an answer that broke off half way does not count)
    if ($script:LimitedCode -eq 0 -and $cut -ge 0 -and $out.Substring($cut + 1).Trim() -match '^\d{3}$') { $r.Code = [int]$Matches[0]; $r.Text = $out.Substring(0, $cut) }
    return $r
}

# What the main loop is doing right now, with the time. If it ever stands still, this file says where.
function Set-Step($name) {
    try { [IO.File]::WriteAllText($StepFile, ('{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $name)) } catch { }
}

# Programs left running by an earlier run (for example after the sign-in task was stopped).
function Stop-Leftovers {
    Get-CimInstance Win32_Process -Filter "Name LIKE 'python%' OR Name = 'cloudflared.exe'" -OperationTimeoutSec 60 -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and ($_.CommandLine.Contains($ServerPy) -or $_.CommandLine.Contains("--url http://127.0.0.1:$Port")) } |
        ForEach-Object { & taskkill /T /F /PID $_.ProcessId 2>$null | Out-Null }
}

# ---------- settings ----------
# Same file and keys as on the phone (KEY=value lines). Values stay in this script: the token is never
# passed on to the website or the tunnel.
$Settings = @{}
if (Test-Path $EnvFile) {
    Protect-File $EnvFile | Out-Null
    foreach ($line in [IO.File]::ReadAllLines($EnvFile)) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { $Settings[$Matches[1]] = $Matches[2].Trim() }
    }
}
$GhToken = $Settings['GH_TOKEN']
$Port = 7860
if ($Settings['PORT'] -match '^\d{2,5}$') { $Port = [int]$Settings['PORT'] }

# Only one copy at a time (the sign-in task and a manual start would fight over the same port).
$Mutex = New-Object System.Threading.Mutex($false, 'Local\ErrorDownloadsPcBackup')
try { $owned = $Mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $owned = $true }
if (-not $owned) { Write-Host 'The ErrorDownloads backup server is already running on this PC.'; exit 0 }

if ((Test-Path $LogFile) -and (Get-Item $LogFile).Length -gt 5MB) { Move-Item -Force $LogFile "$LogFile.old" }
Write-BackupLog '== ErrorDownloads backup server (PC) starting =='

Update-PathNow
if (-not (Test-Path $ServerPy)) { Write-BackupLog "The code is missing ($Repo). Run pc\setup.ps1 first."; exit 1 }
$Python = Find-Python
if (-not $Python) { Write-BackupLog 'Python 3.12 or newer is missing. Run pc\setup.ps1 first.'; exit 1 }
$Cloudflared = Find-Tool 'cloudflared' @("${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe", "$env:ProgramFiles\cloudflared\cloudflared.exe")
if (-not $Cloudflared) { Write-BackupLog 'cloudflared is missing. Run pc\setup.ps1 first.'; exit 1 }
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { Write-BackupLog 'Warning: FFmpeg is missing, so many downloads will fail. Run pc\setup.ps1.' }
# openssl comes with Git for Windows (not on the normal search path).
$GitExe = Find-Tool 'git' @("$env:ProgramFiles\Git\cmd\git.exe")
$GitRoot = $null
if ($GitExe) { $GitRoot = Split-Path (Split-Path $GitExe -Parent) -Parent }
$OpenSsl = Find-Tool 'openssl' @(
    $(if ($GitRoot) { Join-Path $GitRoot 'usr\bin\openssl.exe' }),
    $(if ($GitRoot) { Join-Path $GitRoot 'mingw64\bin\openssl.exe' }),
    "$env:ProgramFiles\Git\usr\bin\openssl.exe", "${env:ProgramFiles(x86)}\Git\usr\bin\openssl.exe",
    "$env:LOCALAPPDATA\Programs\Git\usr\bin\openssl.exe")
if (-not $OpenSsl) {
    Write-BackupLog 'ERROR: openssl.exe was not found (it comes with Git for Windows). Without it the Worker cannot trust this PC. Run pc\setup.ps1, then start again.'
    exit 1
}

# Pick up fixes automatically, like the phone does.
# Asks GitHub for new code, but never longer than $seconds: on weak Wi-Fi git can wait forever, and while it waits
# nothing else here runs (no new link, no restart of the website). Returns $true when GitHub answered.
function Invoke-Fetch($seconds) {
    $null = Invoke-Limited $GitExe "-C `"$Repo`" fetch -q origin main" $seconds
    return ($script:LimitedCode -eq 0)
}

# This script itself can be part of new code. Windows PowerShell read all of it at the start and keeps running that,
# so the new file has to be started (at the end of this file, or right here). Is there a newer, readable one?
function Test-NewScript {
    try {
        $text = [IO.File]::ReadAllText($RunFile)
        if ($text -ceq $LoadedText) { return $false }
        $errors = $null
        [void][Management.Automation.Language.Parser]::ParseInput($text, [ref]$null, [ref]$errors)
        if ($errors.Count -eq 0) { return $true }
        Write-BackupLog 'The new run.ps1 is broken: this one keeps running.'
        $script:LoadedText = $text                  # say it only once
    } catch { }
    return $false
}

if ($GitExe -and (Invoke-Fetch 45)) { & $GitExe -C "$Repo" merge -q --ff-only FETCH_HEAD 2>$null | Out-Null }
if (Test-NewScript) {
    Write-BackupLog 'This script was updated too: starting the new one.'
    & $RunFile
    exit $LASTEXITCODE
}
if ($GitExe) { Write-BackupLog "running version $(& $GitExe -C "$Repo" log -1 --format=%h 2>$null)" }

# The GitHub sign-in that Git for Windows already keeps for this Windows user. Asked without any window or
# prompt, so it also works in the hidden sign-in task. The answer stays in this script's memory only.
function Get-GitLogin {
    if (-not $GitExe) { return '' }
    $oldPrompt = $env:GIT_TERMINAL_PROMPT; $oldGcm = $env:GCM_INTERACTIVE
    $env:GIT_TERMINAL_PROMPT = '0'; $env:GCM_INTERACTIVE = 'never'
    $out = Invoke-Limited $GitExe '-c core.askPass= credential fill' 30 "protocol=https`nhost=github.com`n`n"
    $env:GIT_TERMINAL_PROMPT = $oldPrompt; $env:GCM_INTERACTIVE = $oldGcm
    foreach ($line in ("$out" -split "`r?`n")) { if ("$line" -match '^password=(.+)$') { return $Matches[1].Trim() } }
    return ''
}
# No token saved for this PC (or only an old "classic" one): use the git sign-in instead when there is one.
$GitLoginUsed = $false
if (-not $GhToken -or "$GhToken" -like 'ghp_*') {
    $login = Get-GitLogin
    if ($login) { $GhToken = $login; $GitLoginUsed = $true; Write-BackupLog "Using this PC's GitHub sign-in (from Git) to publish the backup link." }
    $login = $null
}
if (-not $GitLoginUsed -and "$GhToken" -like 'ghp_*') { Write-BackupLog 'Warning: the saved GitHub token is a "classic" token that can change all your projects. Run pc\setup.ps1 and make a fine-grained one for errordownloads only.' }

# ---------- the secret shared only with our Cloudflare Worker ----------
# Random, kept in a private file, and published only encrypted to the Worker's public key, so only the
# Worker can read it. The server trusts the visitor address the Worker passes on only with this key.
$WorkerKey = ''
if (Test-Path $KeyFile) { $WorkerKey = ([IO.File]::ReadAllText($KeyFile)).Trim() }
if ($WorkerKey -notmatch '^[0-9a-f]{32,128}$') {
    $bytes = New-Object byte[] 24
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes); $rng.Dispose()
    $WorkerKey = -join ($bytes | ForEach-Object { $_.ToString('x2') })
}
# Saved without a line break: openssl encrypts the file exactly as it is.
Write-PrivateFile $KeyFile $WorkerKey

function Get-EncryptedKey {
    $out = Join-Path $env:TEMP ('ed_enc_{0}.bin' -f [guid]::NewGuid().ToString('N'))
    try {
        & $OpenSsl pkeyutl -encrypt -pubin -inkey "$PubKey" -in "$KeyFile" -out "$out" `
            -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0 -and (Test-Path $out)) { return [Convert]::ToBase64String([IO.File]::ReadAllBytes($out)) }
        return ''
    } finally { Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue }
}

# The private alert topic the Worker hands out (saved by an earlier run), or the one in the settings file.
function Get-Topic {
    $t = ''
    if (Test-Path $TopicFile) { $t = ([IO.File]::ReadAllText($TopicFile)).Trim() }
    if (-not $t) { $t = "$($Settings['NTFY_TOPIC'])" }
    return ($t -replace '[^A-Za-z0-9_-]', '')
}

function Send-Alert($topic, $title, $message, $click) {
    if (-not $topic) { return }
    $h = @{ Title = $title }
    if ($click) { $h.Click = $click }
    $null = Invoke-Web "https://ntfy.sh/$topic" 15 $h 'POST' $message
}

# ---------- settings for the website (same as on the phone) ----------
$env:PORT = "$Port"
$env:WORK_DIR = $WorkDir
$env:WORKER_KEY = $WorkerKey
$env:BIND_HOST = '127.0.0.1'          # only the tunnel on this PC can reach the server; nothing on the home network
$env:PYTHONUTF8 = '1'                 # video titles in any language
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'
if (-not $env:COOKIES_FILE) { $env:COOKIES_FILE = Join-Path $UserDir '.ed_cookies.txt' }   # optional, private to this user
# More memory than the 512 MB cloud plan: run more jobs at once, stream videos from 10 min, fetch 8 pieces at once.
$speed = [ordered]@{ WORK_SLOTS = '3'; STREAM_SLOTS = '3'; LONG_MINUTES = '10'; FRAGMENTS = '8' }
$EnvBefore = @{}
foreach ($name in $speed.Keys) {
    $EnvBefore[$name] = [Environment]::GetEnvironmentVariable($name)
    $v = $Settings[$name]
    if (-not $v) { $v = [Environment]::GetEnvironmentVariable($name) }
    if (-not $v) { $v = $speed[$name] }
    Set-Item -Path "env:$name" -Value $v
}
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null

# Keep the PC from going to sleep while the backup runs (the screen may still turn off).
try {
    Add-Type -Namespace ED -Name Power -ErrorAction Stop -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'
} catch { }
try { [ED.Power]::SetThreadExecutionState([uint32]2147483649) | Out-Null } catch { }   # ES_CONTINUOUS | ES_SYSTEM_REQUIRED

# Keys the website itself needs, from the settings file: the AI chat (Cloudflare, Claude or Gemini) and Groq.
# They are given to the website only, never to the tunnel, and never written to a log. $null: could not be read.
$WebKeyNames = 'GEMINI_API_KEY', 'GEMINI_MODEL', 'ANTHROPIC_API_KEY', 'CLAUDE_MODEL', 'CHAT_DAILY_CAP', 'GROQ_API_KEY',
    'CLOUDFLARE_ACCOUNT_ID', 'CLOUDFLARE_AI_TOKEN'
function Read-WebKeys {
    $k = @{}
    if (-not (Test-Path $EnvFile)) { return $k }
    try { $lines = [IO.File]::ReadAllLines($EnvFile) } catch { return $null }       # being saved right now
    foreach ($line in $lines) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$' -and $WebKeyNames -ccontains $Matches[1]) {
            $name = $Matches[1]; $v = $Matches[2].Trim().Trim('"', "'").Trim()
            if ($v) { $k[$name] = $v } else { $k.Remove($name) }
        }
    }
    return $k
}
function Join-WebKeys($k) { return (@($WebKeyNames | ForEach-Object { "$_=$($k[$_])" }) -join "`n") }

# Was a key added, changed or taken out since the website started? (then it restarts, once nobody is using it)
function Test-NewKeys {
    if ($null -eq $script:WebKeysUsed) { return $false }
    $k = Read-WebKeys
    return ($null -ne $k -and (Join-WebKeys $k) -cne $script:WebKeysUsed)
}

function Start-Server {
    foreach ($f in @($ServerLog, $ServerErr)) { if (Test-Path $f) { Move-Item -Force $f "$f.prev" -ErrorAction SilentlyContinue } }
    $env:NTFY_TOPIC = Get-Topic
    $keys = Read-WebKeys; $before = @{}
    if ($null -eq $keys) { Start-Sleep -Seconds 2; $keys = Read-WebKeys }
    $script:WebKeysUsed = $(if ($null -eq $keys) { '?' } else { Join-WebKeys $keys })
    try {
        if ($keys) { foreach ($n in $keys.Keys) { $before[$n] = [Environment]::GetEnvironmentVariable($n); Set-Item -Path "env:$n" -Value $keys[$n] } }
        $p = Start-Process -FilePath $Python -ArgumentList "-u `"$ServerPy`"" -WorkingDirectory $Repo -WindowStyle Hidden `
            -RedirectStandardOutput $ServerLog -RedirectStandardError $ServerErr -PassThru
    } finally {
        foreach ($n in $before.Keys) { [Environment]::SetEnvironmentVariable($n, $before[$n]) }
    }
    Write-BackupLog "website started (log: $ServerLog)"
    # wait until it answers, so the Worker is never sent to a server that is still starting
    for ($i = 0; $i -lt 30; $i++) {
        if ((Invoke-Web "http://127.0.0.1:$Port/health" 3).Code -eq 200) { return $p }
        Start-Sleep -Seconds 1
        if ($p.HasExited) { break }
    }
    Write-BackupLog "Warning: the website is not answering yet (see $ServerErr)."
    return $p
}

function Start-Tunnel {
    foreach ($f in @($TunnelLog, $TunnelOut)) { Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue }
    return Start-Process -FilePath $Cloudflared -ArgumentList "tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:$Port" `
        -WindowStyle Hidden -RedirectStandardOutput $TunnelOut -RedirectStandardError $TunnelLog -PassThru
}

# The quick tunnel prints its random https://....trycloudflare.com address within a few seconds.
function Wait-TunnelUrl($proc) {
    for ($i = 0; $i -lt 90; $i++) {
        $text = (Read-Shared $TunnelLog) + (Read-Shared $TunnelOut)
        if ($text -match 'https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com') { return $Matches[0] }
        if ($proc.HasExited) { break }
        Start-Sleep -Seconds 1
    }
    return $null
}

# Does the website answer at this address? 'yes', 'no', or 'unknown' (for example while the internet is down).
# Asks 1.1.1.1 for the name: Windows remembers for a long time that a brand-new tunnel name did not exist yet.
function Test-Link($url) {
    if (-not (Test-Path $Curl)) { return 'unknown' }
    $a = '-q -s -m 20 --doh-url https://1.1.1.1/dns-query -o NUL -w %{http_code}'
    $code = "$(Invoke-Limited $Curl "$a $url/health" 30)".Trim()
    $exit = $LimitedCode
    if ($code -eq '200') { return 'yes' }
    if ($code -eq '530' -or $exit -eq 6) {          # Cloudflare: no such tunnel / the name does not exist
        # 6 also means "could not ask": only believe it when the internet works
        $net = "$(Invoke-Limited $Curl "$a https://www.cloudflare.com/cdn-cgi/trace" 30)".Trim()
        if ($net -eq '200') { return 'no' }
    }
    return 'unknown'                                # slow or busy: not a reason to change anything
}

# Writes one file on the tunnel branch. Returns '' when saved, or the reason (the answer's number).
# With $onlySha it replaces only exactly that version: if somebody else saved a newer one, nothing happens.
function Save-TunnelFile($name, $content, $onlySha) {
    $headers = @{ Authorization = "Bearer $GhToken"; Accept = 'application/vnd.github+json'; 'User-Agent' = 'errordownloads-pc'; 'X-GitHub-Api-Version' = '2022-11-28' }
    $why = 'no answer'
    for ($try = 1; $try -le 2; $try++) {
        # the current version's id (sha) is needed to replace the file; a missing file has none
        $sha = $onlySha
        if (-not $sha) { try { $sha = ((Invoke-Web "$Api/${name}?ref=tunnel" 20 $headers).Text | ConvertFrom-Json -ErrorAction Stop).sha } catch { } }
        $body = @{ message = ($name -replace '\.txt$', ''); branch = 'tunnel'; content = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($content)) }
        if ($sha) { $body.sha = $sha }
        $code = (Invoke-Web "$Api/$name" 30 ($headers + @{ 'Content-Type' = 'application/json' }) 'PUT' ($body | ConvertTo-Json -Compress)).Code
        if ($code -eq 200 -or $code -eq 201) { return '' }
        $why = $(if ($code) { "$code" } else { 'no answer' })
        if ($onlySha -and ($why -eq '409' -or $why -eq '422')) { return $why }
        Start-Sleep -Seconds 3
    }
    return $why
}

function Get-MyLinks {
    if (Test-Path $LinksFile) { try { return @([IO.File]::ReadAllLines($LinksFile) | Where-Object { $_ }) } catch { } }
    return @()
}

# Saves "link + encrypted key" to backup.txt on the tunnel branch, where the Worker reads it.
# Returns $true when saved with the encrypted key (then the Worker can answer /__topic for us).
# $script:LinkSaved tells the main loop whether it has to try again.
function Publish-Link($url) {
    $script:LinkSaved = $false
    Write-BackupLog "PUBLIC LINK (backup): $url"
    $mine = @(Get-MyLinks)
    if ($mine -notcontains $url) { try { [IO.File]::WriteAllLines($LinksFile, [string[]]@(@($mine + $url) | Select-Object -Last 20)) } catch { } }
    if (-not $GhToken) { Write-BackupLog 'No GitHub sign-in or token on this PC, so the Worker cannot find this backup. Run pc\setup.ps1.'; $script:LinkSaved = $true; return $false }
    $enc = Get-EncryptedKey
    if (-not $enc) { Write-BackupLog 'Warning: could not encrypt the Worker key with openssl.' }
    $why = Save-TunnelFile 'backup.txt' "$url`n$enc`n"
    if ($why -eq '') {
        $script:LinkSaved = $true
        Write-BackupLog "Saved. When the phone is offline, $WorkerUrl uses this PC."
        return [bool]$enc
    }
    if (-not $script:GitLoginUsed -and ($why -eq '401' -or $why -eq '403' -or $why -eq '404')) {
        # The saved token was refused (expired, or not allowed to write): try this PC's git sign-in once.
        $login = Get-GitLogin
        if ($login) {
            $script:GhToken = $login; $script:GitLoginUsed = $true; $login = $null
            Write-BackupLog "The saved token was refused (answer: $why). Trying this PC's GitHub sign-in (from Git) instead."
            return (Publish-Link $url)
        }
    }
    Write-BackupLog "Could not save the link to GitHub (answer: $why); trying again in a minute. If it keeps failing, check the GitHub sign-in or token: run pc\setup.ps1 again."
    return $false
}

# The main link (tunnel.txt, normally the phone's) is what the Worker tries first. An old link of this PC is
# replaced at once. The phone's link is replaced only after half an hour without any sign of life: after a short
# internet drop the phone comes back with the same link and would not publish it again.
function Update-MainLink($url) {
    if (-not $GhToken) { return }
    $headers = @{ Authorization = "Bearer $GhToken"; Accept = 'application/vnd.github+json'; 'User-Agent' = 'errordownloads-pc'; 'X-GitHub-Api-Version' = '2022-11-28' }
    try {
        $a = Invoke-Web "$Api/tunnel.txt?ref=tunnel" 20 $headers
        if ($a.Code -ne 200 -and $a.Code -ne 404) { return }        # GitHub did not answer: that says nothing about the link
        $r = $a.Text | ConvertFrom-Json -ErrorAction Stop
        if ($a.Code -eq 200 -and -not $r.sha) { return }
        $main = ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($r.content)) -split "`n")[0].Trim()
    } catch { return }
    if ($main -eq $url) { return }
    if ($main -and @(Get-MyLinks) -notcontains $main) {
        $test = $main.TrimEnd('/')
        if ($test -notmatch '^https://[A-Za-z0-9.-]+$') { return }      # not an address we can judge
        if ($script:MainDead -ne $main) { $script:MainDead = $main; $script:MainSince = $null }
        $answer = Test-Link $test
        if ($answer -eq 'yes') { $script:MainSince = $null }
        if ($answer -ne 'no') { return }
        if (-not $script:MainSince) { $script:MainSince = Get-Date }
        if (((Get-Date) - $script:MainSince).TotalMinutes -lt 30) { return }
    }
    $enc = Get-EncryptedKey
    if (-not $enc) { return }
    $why = Save-TunnelFile 'tunnel.txt' "$url`n$enc`n" $r.sha
    if ($why -eq '') { Write-BackupLog "The main link was dead, so $WorkerUrl now uses this PC." }
    else { Write-BackupLog "The main link is dead, but it could not be replaced (answer: $why). Trying again later." }
}

# Has this PC's tunnel died for good? Cloudflare deletes a free tunnel after a long internet drop; cloudflared then
# keeps asking for it forever and never stops by itself.
function Test-TunnelDead($url) {
    $text = Read-Shared $TunnelLog
    if ($text -match 'Tunnel not found') { return $true }
    # A new name needs a few minutes before everybody can find it.
    if (((Get-Date) - $script:TunnelSince).TotalMinutes -lt 8) { $script:LinkFails = 0; return $false }
    switch (Test-Link $url) {
        'yes' { $script:LinkFails = 0 }
        'unknown' { $script:LinkFails = 0 }         # no internet: cloudflared gets its chance first when it is back
        # cloudflared says itself that it has no connection, while the internet works again: three checks are enough
        'no'  { $script:LinkFails += $(if (Test-TunnelDown $text) { 2 } else { 1 }) }
    }
    return ($script:LinkFails -ge 5)
}

# The last thing cloudflared wrote about its connection: is it down? (after a Wi-Fi drop it can stay stuck for minutes)
function Test-TunnelDown($text) {
    $o = [StringComparison]::Ordinal
    $down = -1
    foreach ($s in @('Lost connection with the edge', 'Connection terminated', 'Unregistered tunnel connection', 'Unable to establish connection', 'Serve tunnel error', 'Retrying connection in')) {
        $down = [Math]::Max($down, "$text".LastIndexOf($s, $o))
    }
    return ($down -gt "$text".LastIndexOf('Registered tunnel connection', $o))
}

# Asks the Worker for the private alert topic (it answers only once it can read our key). If it changed,
# save it and restart the website so its alerts use it. Returns $true when done.
function Update-Topic {
    $t = (Invoke-Web "$WorkerUrl/__topic" 15 @{ 'X-ED-Key' = $WorkerKey }).Text.Trim()
    if ($t -notmatch '^ev-[0-9a-f]{24}$') { return $false }
    $old = ''
    if (Test-Path $TopicFile) { $old = ([IO.File]::ReadAllText($TopicFile)).Trim() }
    if ($t -ne $old) {
        try { Write-PrivateFile $TopicFile $t } catch { return $false }
        Stop-Tree $script:Server        # the main loop starts it again with the new topic
        Send-Alert $t 'ErrorDownloads backup (PC) is online' "Alerts now come here. $WorkerUrl" $null
    }
    return $true
}

# Is nobody using the website right now? (the numbers come from its own /health page)
function Test-Idle {
    $h = (Invoke-Web "http://127.0.0.1:$Port/health" 5).Text
    return ($h -match 'busy=0/0' -and $h -match 'active=0(\s|$)')
}

# New code on GitHub is taken by itself, like on the phone: checked every 10 minutes, looked at first (is it
# whole?), and put in place only while nobody is using the website. $UpdateBad keeps a broken version from being
# tried again. Returns $true when the website has to be restarted.
function Update-Code {
    if (-not $GitExe) { return $false }
    if (-not (Invoke-Fetch 45)) {                    # GitHub did not answer: again in 2 minutes
        if (-not $script:UpdateSilent) { $script:UpdateSilent = $true; Write-BackupLog 'GitHub does not answer: looking for new code again every 2 minutes.' }
        $script:UpdateSoon = $true; return $false
    }
    $script:UpdateSilent = $false
    $new = "$(& $GitExe -C "$Repo" rev-parse FETCH_HEAD 2>$null)".Trim()
    $now = "$(& $GitExe -C "$Repo" rev-parse HEAD 2>$null)".Trim()
    if ($new -notmatch '^[0-9a-f]{40}$' -or $new -eq $now -or $new -eq $script:UpdateBad) { return $false }
    & $GitExe -C "$Repo" merge-base --is-ancestor $now $new 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { $script:UpdateBad = $new; Write-BackupLog 'New code found, but this copy has its own changes: not updated.'; return $false }
    if (-not (Test-Idle)) { $script:UpdateSoon = $true; return $false }         # somebody is using it: again in 2 minutes
    # does it read as Python at all? (nothing of it is run here)
    & $Python -c "import ast,subprocess,sys; ast.parse(subprocess.run([sys.argv[1],'-C',sys.argv[2],'show',sys.argv[3]+':server.py'],capture_output=True,check=True).stdout)" $GitExe $Repo $new 2>$null | Out-Null
    $good = ($LASTEXITCODE -eq 0)
    if (-not $good) { $script:UpdateBad = $new; Write-BackupLog "New code found, but it is broken: staying on $($now.Substring(0, 7))."; return $false }
    & $GitExe -C "$Repo" merge -q --ff-only $new 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { $script:UpdateBad = $new; Write-BackupLog 'New code found, but it could not be put in place: not updated.'; return $false }
    $code = @(& $GitExe -C "$Repo" diff --name-only $now $new 2>$null) -notmatch '\.md$'
    if (-not $code -and $LASTEXITCODE -eq 0) { return $false }      # only texts for people changed
    Write-BackupLog "Updated to $($new.Substring(0, 7)); restarting the website."
    return $true
}

# ---------- main loop: start both, restart whichever stops ----------
$Server = $null; $Tunnel = $null; $url = $null
$LinkSaved = $true; $LinkFails = 0; $TunnelSince = Get-Date
$MainDead = ''; $MainSince = $null
$nextCheck = Get-Date; $nextMain = Get-Date
$topicTries = 0; $nextTopic = Get-Date; $nextRest = Get-Date
$WebKeysUsed = $null; $nextKeys = (Get-Date).AddSeconds(10)
$UpdateBad = ''; $UpdateSoon = $false; $UpdateSilent = $false; $Again = $false; $nextUpdate = (Get-Date).AddMinutes(10)
Stop-Leftovers
try {
    while ($true) {
        try {
            if (-not $Server -or $Server.HasExited) {
                if ($Server) { Write-BackupLog 'website stopped, restarting in 5s'; Start-Sleep -Seconds 5 }
                $Server = Start-Server
            }
            if (-not $Tunnel -or $Tunnel.HasExited) {
                if ($Tunnel) { Write-BackupLog 'tunnel stopped, restarting in 10s'; Start-Sleep -Seconds 10 }
                Set-Step 'starting the tunnel'
                $Tunnel = Start-Tunnel
                $url = Wait-TunnelUrl $Tunnel
                $LinkFails = 0; $TunnelSince = Get-Date
                $nextCheck = (Get-Date).AddMinutes(1); $nextMain = Get-Date
                if ($url) {
                    if (Publish-Link $url) { $topicTries = 16; $nextTopic = (Get-Date).AddSeconds(15) }
                    Send-Alert (Get-Topic) 'ErrorDownloads backup (PC) is online' $url $url
                } else {
                    Write-BackupLog "Tunnel did not start; retrying (see $TunnelLog)"
                    Stop-Tree $Tunnel
                }
            }
            if ((Get-Date) -ge $nextKeys) {
                $nextKeys = (Get-Date).AddSeconds(10)
                if ((Test-NewKeys) -and (Test-Idle)) {
                    Write-BackupLog 'The keys in the settings file changed: restarting the website with them.'
                    Stop-Tree $Server                        # the loop starts it again with the new keys
                }
            }
            if ($topicTries -gt 0 -and (Get-Date) -ge $nextTopic) {
                $topicTries--
                Set-Step 'asking for the alert channel'
                $nextTopic = (Get-Date).AddSeconds(15)
                if (Update-Topic) { $topicTries = 0 }
                elseif ($topicTries -eq 0 -and -not (Get-Topic)) {
                    # say it instead of dropping alerts silently
                    Write-BackupLog 'Warning: phone alerts are off on this PC (the website did not give the alert channel). Run pc\setup.ps1 and type the channel name from your ntfy app.'
                }
            }
            if ($url -and (Get-Date) -ge $nextCheck) {
                Set-Step 'checking the public link'
                $dead = Test-TunnelDead $url
                $nextCheck = (Get-Date).AddSeconds($(if ($LinkFails -gt 0) { 20 } else { 60 }))   # something is wrong: look again soon
                if ($dead) {
                    Write-BackupLog 'The public link died (Cloudflare removed the tunnel or it stopped answering). Making a new one.'
                    Stop-Tree $Tunnel               # the loop starts a new one and publishes its link
                    $url = $null
                } elseif (-not $LinkSaved) {
                    if (Publish-Link $url) { $topicTries = 16; $nextTopic = (Get-Date).AddSeconds(15) }
                }
            }
            if ($url -and (Get-Date) -ge $nextMain) {
                $nextMain = (Get-Date).AddMinutes(5)
                Set-Step 'checking the main link'
                Update-MainLink $url
            }
            if ((Get-Date) -ge $nextUpdate) {
                $UpdateSoon = $false
                Set-Step 'looking for new code'
                if (Update-Code) {
                    if (Test-NewScript) { $Again = $true; break }           # everything stops below, then the new script starts
                    Stop-Tree $Server                        # the loop starts it again with the new code
                }
                $nextUpdate = (Get-Date).AddMinutes($(if ($UpdateSoon) { 2 } else { 10 }))
            }
            if ((Get-Date) -ge $nextRest) { $nextRest = (Get-Date).AddMinutes(1); Set-Step 'resting' }
        } catch {
            Write-BackupLog "A step failed: $($_.Exception.Message)"
            Start-Sleep -Seconds 10
        }
        Start-Sleep -Seconds 2
    }
} finally {
    # Ctrl+C or closing: stop what we started, let the PC sleep normally again.
    Write-BackupLog 'Stopping the backup server...'
    Stop-Tree $Tunnel
    Stop-Tree $Server
    try { [ED.Power]::SetThreadExecutionState([uint32]2147483648) | Out-Null } catch { }
    try { $Mutex.ReleaseMutex() } catch { }
    Write-BackupLog 'Stopped.'
}
if ($Again) {
    foreach ($name in $EnvBefore.Keys) { [Environment]::SetEnvironmentVariable($name, $EnvBefore[$name]) }   # the new one may have other values
    Write-BackupLog 'This script was updated too: starting the new one.'
    & $RunFile
    exit $LASTEXITCODE
}
