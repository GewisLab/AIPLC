@echo off
setlocal EnableDelayedExpansion
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

if not exist "%ROOT%\docs\logs" mkdir "%ROOT%\docs\logs"
set STAMP=run
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set STAMP=%%t
set LOG=%ROOT%\docs\logs\test_modbus_!STAMP!.log

echo ============================================================
echo   Modbus Connection Self-Test
echo   Log file: %LOG%
echo ============================================================
echo.
echo BEFORE YOU RUN:
echo   1) Modbus Slave must be STARTED
echo      C:\Program Files\Modbus Tools\Modbus Slave\mbslave.exe
echo   2) In Slave setup use: Port 502, Slave ID 1, TCP/IP
echo.
echo Press any key to start the test ...
pause >nul

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" goto nopy

echo [1/1] Running test ...
"%PYEXE%" backend\tests\test_modbus_conn.py > "%LOG%" 2>&1
type "%LOG%"
echo.
echo Full log: %LOG%
pause
exit /b 0

:nopy
echo [ERROR] Virtual environment python not found:
echo   %PYEXE%
echo   Please run scripts\install_env.bat first.
pause
exit /b 1