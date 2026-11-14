@echo off
rem Double-click to install or update the DeviceHub agent on this computer.
rem Asks for administrator rights, then runs install-agent.ps1, which asks for
rem the server URL and the agent token issued on the DeviceHub Settings page.

net session >/dev/null 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath %~f0 -Verb RunAs"
    exit /b
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-agent.ps1" %*
echo.
pause
