@echo off
setlocal EnableDelayedExpansion
cd /d D:\ai-robot-competition

if not exist "docs\logs" mkdir "docs\logs"
set STAMP=run
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set STAMP=%%t
set LOG=D:\ai-robot-competition\docs\logs\backend_!STAMP!.log

echo ============================================================
echo   Backend Server (FastAPI + Modbus)
echo   Log file: %LOG%
echo ============================================================
echo.
echo BEFORE YOU RUN:
echo   A Modbus slave must be RUNNING on port 502.
echo     - Option 1: double-click start_simulator.bat   (recommended)
echo     - Option 2: open Modbus Slave and connect TCP/IP port 502
echo.
echo After starting, open this page in your browser:
echo     http://127.0.0.1:8000
echo.
echo Press any key to start the backend ...
pause >nul

set PYEXE=D:\ai-robot-competition\.venv\Scripts\python.exe
if not exist "%PYEXE%" goto nopy

echo [1/1] Starting uvicorn ...
"%PYEXE%" -m uvicorn backend.app.api.server:app --host 127.0.0.1 --port 8000 --log-level info
goto end

:nopy
echo [ERROR] python not found: %PYEXE%
echo Please run install_env.bat first.

:end
echo.
echo Log file: %LOG%
pause
exit /b 0