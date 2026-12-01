@echo off
setlocal
set "ALI_NODE=node"
if exist "%~dp0runtime\node.exe" set "ALI_NODE=%~dp0runtime\node.exe"
"%ALI_NODE%" "%~dp0server.mjs" --start %*
exit /b %errorlevel%
