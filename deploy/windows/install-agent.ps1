#Requires -Version 5.1
<#
.SYNOPSIS
    Installs (or updates) the DeviceHub Windows agent so it starts at boot as SYSTEM.

.DESCRIPTION
    Easiest: double-click deploy\windows\install-agent.cmd. It asks for
    administrator rights and runs this script, which asks for the server URL
    and the agent token (issued on the DeviceHub Settings page) and checks both
    with the server before installing anything.

    Safe to run again: re-running updates the agent to the code currently
    checked out and keeps the existing settings.

    Layout:
        C:\ProgramData\DeviceHub\python\       uv-managed Python 3.13 (private to the agent)
        C:\ProgramData\DeviceHub\agent\.venv\   agent + dependencies pinned by uv.lock
        C:\ProgramData\DeviceHub\agent.env      server URL and token (SYSTEM/Administrators only)
        C:\ProgramData\DeviceHub\logs\          agent.log (rotated, 1 MB x 5)

    Scheduled task \DeviceHub\DeviceHub Agent:
        - runs as SYSTEM at startup, no user logon required
        - also re-triggered every 5 minutes; IgnoreNew makes this a no-op while
          the agent runs and a restart if it has died
        - runs on battery, no execution time limit

.PARAMETER ServerUrl
    e.g. https://kevin-pi.<tailnet>.ts.net. Asked for when not given and not
    already installed.

.PARAMETER FromEnvFile
    Take server URL, token and interval from agents\windows\.env in this repository
    (the file used for development), so an existing token can be reused.

.PARAMETER ResetToken
    Ask for a new token even if agent.env already has one.

.PARAMETER NoWindow
    Ask for the URL and token in the console instead of a setup window
    (for remote sessions without a desktop).

.EXAMPLE
    .\deploy\windows\install-agent.ps1 -FromEnvFile

.EXAMPLE
    .\deploy\windows\install-agent.ps1 -ServerUrl https://kevin-pi.example.ts.net
#>
[CmdletBinding()]
param(
    [string]$ServerUrl,
    [switch]$FromEnvFile,
    [switch]$ResetToken,
    [ValidateRange(5, 3600)][int]$IntervalSeconds = 15,
    [switch]$NoWindow
)

$ErrorActionPreference = 'Stop'

$PythonVersion = '3.13'
$TaskPath      = '\DeviceHub\'
$TaskName      = 'DeviceHub Agent'
$InstallRoot   = Join-Path $env:ProgramData 'DeviceHub'
$PythonDir     = Join-Path $InstallRoot 'python'
$AgentDir      = Join-Path $InstallRoot 'agent'
$VenvDir       = Join-Path $AgentDir '.venv'
$VenvPython    = Join-Path $VenvDir 'Scripts\python.exe'
$EnvFile       = Join-Path $InstallRoot 'agent.env'
$LogDir        = Join-Path $InstallRoot 'logs'
$LogFile       = Join-Path $LogDir 'agent.log'
$RepoRoot      = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$DevEnvFile    = Join-Path $RepoRoot 'agents\windows\.env'

# Well-known SIDs: names such as "Administrators" are localized on some Windows editions.
$SidSystem = '*S-1-5-18'
$SidAdmins = '*S-1-5-32-544'
$SidUsers  = '*S-1-5-32-545'

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }

function Invoke-Native {
    # Runs a native command and stops on a non-zero exit code.
    # uv prints progress on stderr; under $ErrorActionPreference = 'Stop', Windows
    # PowerShell can turn that into a terminating error, so relax it for the call
    # and rely on the exit code instead.
    param([Parameter(Mandatory)][string]$File, [string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $File @Arguments }
    finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -ne 0) { throw "$File $($Arguments -join ' ') failed (exit code $LASTEXITCODE)" }
}

function Read-DotEnv([string]$Path) {
    $values = @{}
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#') -or -not $trimmed.Contains('=')) { continue }
        $key, $value = $trimmed.Split('=', 2)
        $values[$key.Trim()] = $value.Trim().Trim('"').Trim("'")
    }
    return $values
}

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    # Windows PowerShell's Set-Content -Encoding utf8 writes a BOM, which would corrupt the first key.
    [System.IO.File]::WriteAllText($Path, $Content, (New-Object System.Text.UTF8Encoding($false)))
}

function Get-ServerProblem([string]$Url) {
    # $null when $Url is a reachable DeviceHub server, otherwise what is wrong.
    if ($Url -notmatch '^https?://[^\s/]+') { return 'Enter the full address, starting with https://' }
    try {
        # /health needs no login and tells us the URL points at DeviceHub.
        $reply = Invoke-RestMethod -Uri "$Url/health" -TimeoutSec 10 -UseBasicParsing
        if ($reply.status -eq 'ok') { return $null }
        return "$Url answered, but it does not look like a DeviceHub server."
    } catch {
        return "Cannot reach $Url ($($_.Exception.Message)). Is Tailscale connected on this computer?"
    }
}

function Resolve-Token([string]$Url, [string]$Token) {
    # Asks the server which device a token belongs to. Returns Device, or Problem.
    if (-not $Token) { return @{ Problem = 'Paste the agent token.' } }
    try {
        # Invoke-RestMethod in Windows PowerShell 5.1 reads JSON without a charset
        # as Latin-1, which garbles Chinese device names: decode as UTF-8 ourselves.
        $reply = Invoke-WebRequest -Uri "$Url/api/agent/whoami" -TimeoutSec 10 -UseBasicParsing `
            -Headers @{ Authorization = "Bearer $Token" }
        $device = [Text.Encoding]::UTF8.GetString($reply.RawContentStream.ToArray()) | ConvertFrom-Json
        return @{ Device = $device }
    } catch {
        $code = $null
        if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
        if ($code -eq 401) { return @{ Problem = 'The server does not accept this token (mistyped, or revoked on the Settings page).' } }
        if ($code -eq 403) { return @{ Problem = 'This token belongs to a device that is disabled on the Settings page.' } }
        return @{ Problem = "Could not check the token ($($_.Exception.Message))." }
    }
}

function Show-SetupWindow([string]$Url, [string]$Note) {
    # A small window with ordinary text boxes, so Ctrl+V and right-click paste
    # work (pasting into a console prompt often does not). Both values are
    # checked with the server before the window closes. Returns $null on cancel.
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    [Windows.Forms.Application]::EnableVisualStyles()

    $form = New-Object Windows.Forms.Form
    $form.Text = 'DeviceHub Agent setup'
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.TopMost = $true
    $form.Font = New-Object Drawing.Font('Segoe UI', 9.5)
    $form.ClientSize = New-Object Drawing.Size(500, 290)

    $intro = New-Object Windows.Forms.Label
    $intro.Text = 'Paste the server URL and the agent token shown on the DeviceHub Settings page.'
    if ($Note) { $intro.Text = $Note; $intro.ForeColor = [Drawing.Color]::DarkGoldenrod }
    $intro.SetBounds(20, 14, 460, 40)
    $form.Controls.Add($intro)

    $urlLabel = New-Object Windows.Forms.Label
    $urlLabel.Text = 'Server URL'
    $urlLabel.SetBounds(20, 60, 460, 20)
    $form.Controls.Add($urlLabel)
    $urlBox = New-Object Windows.Forms.TextBox
    $urlBox.SetBounds(20, 82, 460, 26)
    $urlBox.Text = $Url
    $form.Controls.Add($urlBox)

    $tokenLabel = New-Object Windows.Forms.Label
    $tokenLabel.Text = 'Agent token'
    $tokenLabel.SetBounds(20, 120, 460, 20)
    $form.Controls.Add($tokenLabel)
    $tokenBox = New-Object Windows.Forms.TextBox
    $tokenBox.SetBounds(20, 142, 460, 26)
    $tokenBox.UseSystemPasswordChar = $true
    $form.Controls.Add($tokenBox)

    $show = New-Object Windows.Forms.CheckBox
    $show.Text = 'Show token'
    $show.SetBounds(20, 172, 200, 22)
    $show.Add_CheckedChanged({ $tokenBox.UseSystemPasswordChar = -not $show.Checked })
    $form.Controls.Add($show)

    $status = New-Object Windows.Forms.Label
    $status.SetBounds(20, 198, 460, 40)
    $status.ForeColor = [Drawing.Color]::Firebrick
    $form.Controls.Add($status)

    $install = New-Object Windows.Forms.Button
    $install.Text = 'Check and install'
    $install.SetBounds(240, 246, 140, 30)
    $form.Controls.Add($install)
    $form.AcceptButton = $install

    $cancel = New-Object Windows.Forms.Button
    $cancel.Text = 'Cancel'
    $cancel.SetBounds(390, 246, 90, 30)
    $cancel.DialogResult = [Windows.Forms.DialogResult]::Cancel
    $form.Controls.Add($cancel)
    $form.CancelButton = $cancel

    $state = @{ Result = $null }
    $install.Add_Click({
        $status.ForeColor = [Drawing.Color]::DimGray
        $status.Text = 'Checking with the server...'
        $form.Cursor = [Windows.Forms.Cursors]::WaitCursor
        $form.Refresh()
        try {
            $u = $urlBox.Text.Trim().TrimEnd('/')
            $t = $tokenBox.Text.Trim()
            $problem = Get-ServerProblem $u
            $check = $null
            if (-not $problem) {
                $check = Resolve-Token $u $t
                $problem = $check.Problem
            }
            if ($problem) {
                $status.ForeColor = [Drawing.Color]::Firebrick
                $status.Text = $problem
                return
            }
            $state.Result = [pscustomobject]@{ Url = $u; Token = $t; Device = $check.Device }
            $form.DialogResult = [Windows.Forms.DialogResult]::OK
            $form.Close()
        } finally {
            $form.Cursor = [Windows.Forms.Cursors]::Default
        }
    })

    if ($Url) { $form.Add_Shown({ $tokenBox.Focus() }) } else { $form.Add_Shown({ $urlBox.Focus() }) }
    [void]$form.ShowDialog()
    $form.Dispose()
    return $state.Result
}

function Read-SetupFromConsole([string]$Url, [string]$Note) {
    # The same questions as the setup window, for -NoWindow.
    if ($Note) { Write-Host $Note -ForegroundColor Yellow }
    while ($true) {
        if (-not $Url) { $Url = (Read-Host 'DeviceHub server URL (e.g. https://pi5.example.ts.net)').Trim().TrimEnd('/') }
        $problem = Get-ServerProblem $Url
        if (-not $problem) { break }
        Write-Warning $problem
        $Url = $null
    }
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $secure = Read-Host -Prompt 'Agent token from the DeviceHub Settings page (input is hidden)' -AsSecureString
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
        $check = Resolve-Token $Url $token
        if ($check.Device) { return [pscustomobject]@{ Url = $Url; Token = $token; Device = $check.Device } }
        Write-Warning $check.Problem
    }
    throw 'Giving up after 3 tokens. Issue a new one on the DeviceHub Settings page.'
}

function Show-Message([string]$Text, [string]$Icon = 'Information') {
    # The result as a message box too, so it is seen even if the console is behind.
    if (-not $UseWindow) { return }
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show($Text, 'DeviceHub Agent setup', 'OK', $Icon)
}

# ------------------------------------------------------------------
# Preconditions
# ------------------------------------------------------------------

$identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an elevated PowerShell (Run as administrator).'
}
# A setup window when someone is at the desktop; console prompts otherwise.
$UseWindow = [Environment]::UserInteractive -and -not $NoWindow

# Windows PowerShell 5.1 may still default to TLS 1.0 for web requests.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) {
    $winget = (Get-Command winget -ErrorAction SilentlyContinue).Source
    if (-not $winget) { throw 'uv was not found on PATH. Install it from https://docs.astral.sh/uv/ and run this again.' }
    $question = 'uv (the Python tool the agent is installed with) is missing. Install it with winget now?'
    if ($UseWindow) {
        Add-Type -AssemblyName System.Windows.Forms
        $yes = [Windows.Forms.MessageBox]::Show($question, 'DeviceHub Agent setup', 'YesNo', 'Question') -eq 'Yes'
    } else {
        $answer = Read-Host "$question [Y/n]"
        $yes = -not $answer -or $answer -match '^[Yy]'
    }
    if (-not $yes) { throw 'uv is required. Install it from https://docs.astral.sh/uv/ and run this again.' }
    Invoke-Native $winget @('install', '--id', 'astral-sh.uv', '--exact', '--accept-source-agreements', '--accept-package-agreements')
    # winget updates PATH for new shells only; pick uv up from the usual places.
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    $uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
    if (-not $uv) { throw 'uv was installed but is not on PATH yet. Open a new window and run this again.' }
}

# ------------------------------------------------------------------
# Settings (resolved before touching anything, so a mistake aborts early)
# ------------------------------------------------------------------

$existing = @{}
if (Test-Path -LiteralPath $EnvFile) { $existing = Read-DotEnv $EnvFile }

$token = $existing['DEVICEHUB_AGENT_TOKEN']
$url = $existing['DEVICEHUB_AGENT_SERVER_URL']
$interval = $existing['DEVICEHUB_AGENT_INTERVAL_S']

if ($FromEnvFile) {
    if (-not (Test-Path -LiteralPath $DevEnvFile)) { throw "-FromEnvFile: $DevEnvFile does not exist." }
    $dev = Read-DotEnv $DevEnvFile
    $token = $dev['DEVICEHUB_AGENT_TOKEN']
    $url = $dev['DEVICEHUB_AGENT_SERVER_URL']
    if ($dev['DEVICEHUB_AGENT_INTERVAL_S']) { $interval = $dev['DEVICEHUB_AGENT_INTERVAL_S'] }
}
if ($ServerUrl) { $url = $ServerUrl }
if ($PSBoundParameters.ContainsKey('IntervalSeconds') -or -not $interval) { $interval = $IntervalSeconds }

# Check the URL and token with the server before changing anything on this
# computer. A re-install whose saved token still works asks for nothing.
if ($url) { $url = $url.TrimEnd('/') }
if ($ResetToken) { $token = $null }
$device = $null
$note = $null
if ($url -and $token) {
    Write-Host 'Checking the server URL and token already saved on this computer...'
    $problem = Get-ServerProblem $url
    if (-not $problem) {
        $check = Resolve-Token $url $token
        $device = $check.Device
        $problem = $check.Problem
    }
    if (-not $device) {
        # Say it is the saved token, so this is not mistaken for a problem with a token just pasted.
        $note = "The settings saved on this computer no longer work: $problem Paste the new token from the Settings page."
        $token = $null
    }
}
if (-not $device) {
    if ($UseWindow) { $setup = Show-SetupWindow $url $note }
    else { $setup = Read-SetupFromConsole $url $note }
    if (-not $setup) { throw 'Setup cancelled; nothing was changed.' }
    $url = $setup.Url
    $token = $setup.Token
    $device = $setup.Device
}
if ($url -notmatch '^https://') {
    Write-Warning "Server URL is not HTTPS ($url). That is only expected for local testing."
}
Write-Host "Token belongs to: $($device.device_name)" -ForegroundColor Green

# ------------------------------------------------------------------
# Stop a running agent so its files can be replaced
# ------------------------------------------------------------------

$task = Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    Write-Step 'Stopping the running agent'
    Stop-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -ErrorAction SilentlyContinue
}
Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($VenvDir, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

# ------------------------------------------------------------------
# Install directory, locked down before anything is written into it.
# ProgramData lets ordinary users create files in subfolders by default; a
# file dropped into site-packages (e.g. a .pth) would run as SYSTEM.
# ------------------------------------------------------------------

Write-Step "Preparing $InstallRoot"
New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
# Explicit ACL on the root only. Do not combine (OI)(CI) grants with /T: applied
# to existing files that leaves them with an empty access list (nobody can open them).
Invoke-Native icacls.exe @($InstallRoot, '/inheritance:r', '/grant:r',
    "${SidSystem}:(OI)(CI)F", "${SidAdmins}:(OI)(CI)F", "${SidUsers}:(OI)(CI)RX", '/Q')
New-Item -ItemType Directory -Force -Path $AgentDir, $LogDir | Out-Null
# Make everything already under the program folders inherit from the root again
# (also repairs installs made by earlier versions of this script). agent.env is
# left alone: it keeps its own SYSTEM/Administrators-only ACL.
foreach ($dir in @($PythonDir, $AgentDir, $LogDir)) {
    if (Test-Path -LiteralPath $dir) {
        Invoke-Native icacls.exe @($dir, '/reset', '/T', '/C', '/Q')
    }
}

# ------------------------------------------------------------------
# Python and the agent's virtual environment
# ------------------------------------------------------------------

Write-Step "Installing Python $PythonVersion into $PythonDir"
$env:UV_PYTHON_INSTALL_DIR = $PythonDir
# --no-bin: do not put python3.13.exe shims into the current user's ~\.local\bin.
Invoke-Native $uv @('python', 'install', $PythonVersion, '--no-bin')

Write-Step 'Creating the virtual environment'
Invoke-Native $uv @('venv', $VenvDir, '--python', $PythonVersion, '--managed-python', '--clear')

Write-Step 'Installing the agent (versions pinned by uv.lock)'
$requirements = Join-Path ([IO.Path]::GetTempPath()) "devicehub-agent-requirements-$PID.txt"
try {
    Push-Location $RepoRoot
    try {
        Invoke-Native $uv @('export', '--package', 'devicehub-agent', '--frozen', '--no-dev',
            '--no-hashes', '--no-emit-workspace', '--quiet', '--output-file', $requirements)
    } finally { Pop-Location }
    Invoke-Native $uv @('pip', 'install', '--python', $VenvPython, '--requirement', $requirements,
        (Join-Path $RepoRoot 'shared'), (Join-Path $RepoRoot 'agents\windows'))
} finally {
    Remove-Item -LiteralPath $requirements -ErrorAction SilentlyContinue
}
# No quotes inside the code: Windows PowerShell 5.1 strips embedded double quotes
# when passing arguments to native programs.
Invoke-Native $VenvPython @('-c', 'import devicehub_agent, devicehub_shared; print(devicehub_agent.__version__)')

# ------------------------------------------------------------------
# Settings file: readable by SYSTEM and Administrators only
# ------------------------------------------------------------------

Write-Step "Writing $EnvFile"
$content = @(
    '# DeviceHub agent settings, written by deploy/windows/install-agent.ps1.',
    '# Readable by SYSTEM and Administrators only. Re-run the installer to change them.',
    "DEVICEHUB_AGENT_SERVER_URL=$url",
    "DEVICEHUB_AGENT_TOKEN=$token",
    "DEVICEHUB_AGENT_INTERVAL_S=$interval",
    ''
) -join "`r`n"
Write-Utf8NoBom $EnvFile $content
Invoke-Native icacls.exe @($EnvFile, '/inheritance:r', '/grant:r', "${SidSystem}:F", "${SidAdmins}:F", '/Q')
$token = $null

# ------------------------------------------------------------------
# Scheduled task
# ------------------------------------------------------------------

Write-Step "Registering scheduled task $TaskPath$TaskName"
$action = New-ScheduledTaskAction -Execute $VenvPython -WorkingDirectory $AgentDir `
    -Argument "-m devicehub_agent --env-file `"$EnvFile`" --log-file `"$LogFile`""
$triggers = @(
    (New-ScheduledTaskTrigger -AtStartup),
    # Watchdog: Task Scheduler's own restart-on-failure does not fire when the
    # process exits with an error, so re-trigger periodically instead.
    (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5))
)
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -Action $action -Trigger $triggers `
    -Principal $principal -Settings $settings `
    -Description 'DeviceHub agent: reports heartbeat and metrics to the DeviceHub server.' -Force | Out-Null

Write-Step 'Starting the agent'
Start-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName
Start-Sleep -Seconds 20

$info = Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $TaskName
$state = (Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName).State
Write-Host ''
Write-Host "Task state : $state"
Write-Host ('Last result: 0x{0:X}' -f $info.LastTaskResult)
Write-Host "Log file   : $LogFile"
Write-Host ''
if (Test-Path -LiteralPath $LogFile) { Get-Content -LiteralPath $LogFile -Tail 10 }
if ($state -ne 'Running') {
    Write-Warning 'The agent is not running. Check the log above and the task history in Task Scheduler.'
    Show-Message "The agent was installed but is not running.`n`nLog: $LogFile" 'Warning'
    exit 1
}
Write-Host ''
Write-Host 'Done. The agent now starts at boot without anyone logging on.' -ForegroundColor Green
Write-Host 'Windows: make sure Tailscale has "Run unattended" enabled, or it will be offline until someone logs on.'
Show-Message ("The DeviceHub agent is installed and running for $($device.device_name).`n`n" +
    'It starts at boot without anyone logging on and shows up on the dashboard within a minute.')
