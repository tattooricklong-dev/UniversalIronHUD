@echo off
setlocal
cd /d "%~dp0\.."

:: Enforce execution via pythonw.exe to suppress black CMD wrapper windows
set "PYTHON_EXE=pythonw.exe"

where %PYTHON_EXE% >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo [!] pythonw.exe not discovered in PATH. Falling back to default system interpreter.
    set "PYTHON_EXE=python.exe"
)

start "" "%PYTHON_EXE%" -m ui.snappable_iron_hud
endlocal
exit
