#Requires -Version 5.1
<#
.SYNOPSIS
    Installs (or updates) the DeviceHub Windows agent so it starts at boot as SYSTEM.

.DESCRIPTION
    Run from an elevated PowerShell. Safe to run again: re-running updates the
    agent to the code currently checked out and keeps the existing settings.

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
    e.g. https://kevin-pi.<tailnet>.ts.net. Required on first install unless -FromEnvFile is used.

.PARAMETER FromEnvFile
    Take server URL, token and interval from agents\windows\.env in this repository
    (the file used for development), so an existing token can be reused.

.PARAMETER ResetToken
    Prompt for a new token even if agent.env already has one.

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
    [ValidateRange(5, 3600)][int]$IntervalSeconds = 15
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

function Read-Token {
    $secure = Read-Host -Prompt 'Paste the agent token (input is hidden)' -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

# ------------------------------------------------------------------
# Preconditions
# ------------------------------------------------------------------

$identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an elevated PowerShell (Run as administrator).'
}
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { throw 'uv was not found on PATH. Install it from https://docs.astral.sh/uv/.' }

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

if (-not $url) { throw 'No server URL. Pass -ServerUrl https://kevin-pi.<tailnet>.ts.net (or -FromEnvFile).' }
$url = $url.TrimEnd('/')
if ($url -notmatch '^https://') {
    Write-Warning "Server URL is not HTTPS ($url). That is only expected for local testing."
}
if ($ResetToken -or -not $token) { $token = Read-Token }
if (-not $token) { throw 'No token given.' }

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
    exit 1
}
Write-Host ''
Write-Host 'Done. The agent now starts at boot without anyone logging on.' -ForegroundColor Green
Write-Host 'Windows: make sure Tailscale has "Run unattended" enabled, or it will be offline until someone logs on.'
