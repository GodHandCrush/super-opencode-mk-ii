@echo off
setlocal
pushd "%~dp0" || exit /b 1
"venv\Scripts\python.exe" -B mk2_open.py
if errorlevel 1 pause
popd
