@echo off
rem Double-click to install or update the DeviceHub agent on this computer.
rem Asks for administrator rights, then runs install-agent.ps1, which opens a
rem setup window for the server URL and the agent token (Settings page).

set "SELF=%~f0"
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%SELF:'=''%' -Verb RunAs"
    exit /b
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-agent.ps1" %*
echo.
pause
