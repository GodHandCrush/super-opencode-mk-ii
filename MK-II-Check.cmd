@echo off
setlocal
pushd "%~dp0" || exit /b 1
"venv\Scripts\python.exe" -B -X utf8 mk2_check.py
set "rc=%errorlevel%"
popd
pause
exit /b %rc%
