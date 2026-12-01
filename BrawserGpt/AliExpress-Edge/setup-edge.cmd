@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-edge.ps1" %*
exit /b %errorlevel%
