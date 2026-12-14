@echo off
setlocal
set "CODEX_HOME=%~dp0.codex_home_soprun"
call codex %*
exit /b %errorlevel%
