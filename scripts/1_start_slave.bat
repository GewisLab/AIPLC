@echo off
setlocal
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

rem ============================================================
rem   STEP 1of 2 - start the Modbus slave simulator
rem   Keep this black window OPEN.
rem
rem   PORT 502 (the default). For Sim IPT twin link on port
rem   1502, run 3_start_twin_slave.bat instead.
rem   Both ports can run at the same time.
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   STEP 1 of 2: Modbus Slave Simulator
echo   This window must stay OPEN.
echo ============================================================
echo.
"%PYEXE%" fallback\modbus_slave_simulator.py
echo.
echo [STOPPED] Simulator has stopped.
pause