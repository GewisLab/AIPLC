@echo off
setlocal
cd /d D:\ai-robot-competition

rem ============================================================
rem   STEP 1of 2 - start the Modbus slave simulator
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
echo   STEP 1 of 2: Modbus Slave Simulator
echo   This window must stay OPEN.
echo ============================================================
echo.
"%PYEXE%" fallback\modbus_slave_simulator.py
echo.
echo [STOPPED] Simulator has stopped.
pause