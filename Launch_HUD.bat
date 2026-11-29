@echo off
setlocal
cd /d "%~dp0"

:: Set execution environment
set "PYTHONPATH=%~dp0"
set "TARGET_INTERPRETER=pythonw.exe"

:: Locate windowless interpreter
where %TARGET_INTERPRETER% >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    set "TARGET_INTERPRETER=python.exe"
)

:: Launch detached process with zero command window retention
start "" "%TARGET_INTERPRETER%" ui\snappable_iron_hud.py
endlocal
exit
