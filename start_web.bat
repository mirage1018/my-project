@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" web_app.py %*
) else (
    python web_app.py %*
)

if errorlevel 1 (
    echo.
    echo Failed to start. See the error above.
    pause
)

endlocal
