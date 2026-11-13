#Requires -Version 5.1
<#
.SYNOPSIS
    Removes the DeviceHub Windows agent installed by install-agent.ps1.

.PARAMETER KeepLogs
    Keep C:\ProgramData\DeviceHub\logs. The settings file (with the token) is always removed.
#>
[CmdletBinding()]
param([switch]$KeepLogs)

$ErrorActionPreference = 'Stop'

$TaskPath    = '\DeviceHub\'
$TaskName    = 'DeviceHub Agent'
$InstallRoot = Join-Path $env:ProgramData 'DeviceHub'
$VenvDir     = Join-Path $InstallRoot 'agent\.venv'

$identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an elevated PowerShell (Run as administrator).'
}

if (Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task $TaskPath$TaskName"
}

Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($VenvDir, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

if (Test-Path -LiteralPath $InstallRoot) {
    Get-ChildItem -LiteralPath $InstallRoot -Force |
        Where-Object { -not ($KeepLogs -and $_.Name -eq 'logs') } |
        Remove-Item -Recurse -Force
    if (-not $KeepLogs) { Remove-Item -LiteralPath $InstallRoot -Recurse -Force }
    Write-Host "Removed $InstallRoot$(if ($KeepLogs) { ' (logs kept)' })"
}

Write-Host 'The device and its token still exist on the server. To revoke the token, on the Pi run:'
Write-Host '  devicehub-admin list                     (find the token prefix)'
Write-Host '  devicehub-admin revoke-token <prefix>'
