@echo off
setlocal
pushd "%~dp0" || exit /b 1
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File ".\start_suprun.ps1"
set "rc=%errorlevel%"
popd
pause
exit /b %rc%
