@echo off
setlocal
cd /d D:\ai-robot-competition

rem ============================================================
rem   STEP 2 of 2 - start the backend server and open the page
rem   Keep this black window OPEN.
rem ============================================================

set PYEXE=D:\ai-robot-competition\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   STEP 2 of 2: Backend Server
echo   This window must stay OPEN.
echo   The monitor page opens automatically in your browser.
echo ============================================================
echo.

start "" http://127.0.0.1:8000

"%PYEXE%" -m uvicorn backend.app.api.server:app --host 127.0.0.1 --port 8000 --log-level warning

echo.
echo [STOPPED] Backend has stopped.
pause