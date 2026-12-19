@echo off
setlocal
title Second Moments Backend
cd /d "%~dp0"

set "PYTHON_EXE=%~dp0backend\.venv\Scripts\python.exe"
set "BACKEND_DIR=%~dp0backend"
set "DOCS_URL=http://127.0.0.1:8000/docs"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Python virtual environment not found:
    echo   %PYTHON_EXE%
    echo Create backend\.venv and install backend\requirements.txt first.
    echo.
    pause
    exit /b 1
)

if /i "%~1"=="--no-browser" goto :run_server
if "%BACKEND_LAUNCHER_NO_BROWSER%"=="1" goto :run_server

start "" powershell.exe -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process '%DOCS_URL%'"

:run_server
"%PYTHON_EXE%" "%BACKEND_DIR%\app\dev_sync.py"
if errorlevel 1 (
    echo [WARN] Could not detect the current LAN IP. Existing config.js will be used.
    echo.
)

echo Starting Second Moments backend...
echo API docs: %DOCS_URL%
echo Keep this window open. Press Ctrl+C to stop.
echo.

"%PYTHON_EXE%" -m uvicorn app.main:app --app-dir "%BACKEND_DIR%" --host 0.0.0.0 --port 8000
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo Backend exited with code %EXIT_CODE%.
    pause
)

endlocal & exit /b %EXIT_CODE%
