@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\scripts\run-library.ps1" console --gerber %*
exit /b %errorlevel%
