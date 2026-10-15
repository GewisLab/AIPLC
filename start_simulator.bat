@echo off
setlocal EnableDelayedExpansion
cd /d D:\ai-robot-competition

if not exist "docs\logs" mkdir "docs\logs"
set STAMP=run
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set STAMP=%%t
set LOG=D:\ai-robot-competition\docs\logs\simulator_!STAMP!.log

echo ============================================================
echo   Local Modbus Slave Simulator (pymodbus, all function codes)
echo   Log file: %LOG%
echo ============================================================
echo.
echo Supports FC01/02/03/04/05/06/15/16 - no limitations of the trial version.
echo Address: Coil 0/1/2  HR 0-1 temp  HR 2-3 volt  HR 4-5 current
echo.
echo IMPORTANT: close Modbus Slave first, otherwise port 502 is taken!
echo.
echo Press any key to start the simulator ...
pause >nul

set PYEXE=D:\ai-robot-competition\.venv\Scripts\python.exe
if not exist "%PYEXE%" goto nopy

"%PYEXE%" fallback\modbus_slave_simulator.py > "%LOG%" 2>&1
type "%LOG%"
echo.
echo Log file: %LOG%
pause
exit /b 0

:nopy
echo [ERROR] python not found: %PYEXE%
echo Please run install_env.bat first.
pause
exit /b 1