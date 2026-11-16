#Requires -Version 5.1
<#
.SYNOPSIS
    Builds DeviceHub-Agent-Setup-<version>.exe.

.DESCRIPTION
    1. PyInstaller: the agent and Python   -> build\dist\devicehub-agent\
    2. dotnet:      the WPF setup app      -> build\setup-bare\DeviceHubSetup.exe
                    (copied into the engine so it serves as the uninstall screen)
    3. Inno Setup:  the file engine        -> build\engine\DeviceHubAgentEngine.exe
    4. dotnet:      the setup app again, with the engine embedded
                                           -> build\out\DeviceHub-Agent-Setup-<version>.exe

    Needs uv, the .NET 8 SDK and Inno Setup 6 (winget install JRSoftware.InnoSetup).
    The version comes from VERSION in the repository root.

.PARAMETER Upload
    Also copy the result to the Pi (scp over Tailscale) so the dashboard offers it.
    e.g. -Upload kevin@pi5  (copies to ~/devicehub/server/data/downloads/).
#>
[CmdletBinding()]
param([string]$Upload)

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Build = Join-Path $Repo 'build'

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }

function Invoke-Native([string]$File, [string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $File @Arguments }
    finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -ne 0) { throw "$File failed (exit code $LASTEXITCODE)" }
}

$Version = (Get-Content (Join-Path $Repo 'VERSION') -Raw).Trim()
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "VERSION does not hold X.Y.Z: '$Version'" }
Write-Host "DeviceHub Agent $Version"

$iscc = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 not found. winget install JRSoftware.InnoSetup' }

Push-Location $Repo
try {
    Write-Step 'Packaging the agent (PyInstaller)'
    Invoke-Native uv @('run', '--package', 'devicehub-agent', '--with', 'pyinstaller==6.16.0',
        'pyinstaller', '--noconfirm', '--clean', '--onedir', '--console', '--name', 'devicehub-agent',
        '--icon', (Join-Path $Repo 'deploy\windows\setup\DeviceHub.ico'),
        '--distpath', "$Build\dist", '--workpath', "$Build\work", '--specpath', $Build,
        'agents\windows\packaging\agent_entry.py')

    Write-Step 'Preparing fonts (Inter, Noto Sans TC subset, JetBrains Mono)'
    Invoke-Native uv @('run', '--no-project', '--with', 'fonttools==4.68.0', '--with', 'brotli==1.2.1',
        'python', 'deploy\windows\setup\make_fonts.py', "$Build\fonts", "$Build\fonts-src")

    $project = Join-Path $Repo 'deploy\windows\setup\DeviceHubSetup.csproj'

    Write-Step 'Building the setup app (without engine)'
    Invoke-Native dotnet @('build', $project, '-c', 'Release', "-p:Version=$Version",
        '-p:EngineExe=none', '-o', "$Build\setup-bare", '--nologo', '-v', 'quiet')

    Write-Step 'Building the file engine (Inno Setup)'
    Invoke-Native $iscc @('/Q', "/DAppVersion=$Version", "/DAgentDir=$Build\dist\devicehub-agent",
        "/DSetupExe=$Build\setup-bare\DeviceHubSetup.exe", "/DOutputDir=$Build\engine",
        "/DIconFile=$Repo\deploy\windows\setup\DeviceHub.ico",
        (Join-Path $Repo 'deploy\windows\installer\engine.iss'))

    Write-Step 'Building the setup app (with engine)'
    Invoke-Native dotnet @('build', $project, '-c', 'Release', "-p:Version=$Version",
        "-p:EngineExe=$Build\engine\DeviceHubAgentEngine.exe", '-o', "$Build\setup", '--nologo', '-v', 'quiet')

    $out = Join-Path $Build 'out'
    New-Item -ItemType Directory -Force -Path $out | Out-Null
    $target = Join-Path $out "DeviceHub-Agent-Setup-$Version.exe"
    Copy-Item (Join-Path $Build 'setup\DeviceHubSetup.exe') $target -Force
    $size = [math]::Round((Get-Item $target).Length / 1MB, 1)
    Write-Host ''
    Write-Host "Built $target ($size MB)" -ForegroundColor Green

    if ($Upload) {
        Write-Step "Uploading to $Upload"
        Invoke-Native ssh @($Upload, 'mkdir -p ~/devicehub/server/data/downloads')
        # Copy under a name the server ignores, then rename: a half-uploaded file
        # is never offered as the newest installer. The name is only digits,
        # dots and dashes, so single quotes keep it one word for the remote shell.
        $name = Split-Path $target -Leaf
        Invoke-Native scp @($target, "${Upload}:~/devicehub/server/data/downloads/$name.part")
        Invoke-Native ssh @($Upload, "cd ~/devicehub/server/data/downloads && mv -f '$name.part' '$name'")
    }
} finally {
    Pop-Location
}
