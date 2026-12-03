@echo off
rem Double-click to rebuild and publish Lossless Press.
rem Runs rebuild.ps1 for this one time only; it does not change your PowerShell settings.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0rebuild.ps1"
echo.
pause
