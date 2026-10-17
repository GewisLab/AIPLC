@echo off
setlocal
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

rem ============================================================
rem   START SLAVE ON PORT 1502 - for Sim IPT twin link
rem   Keep this black window OPEN while Sim IPT is connected.
rem
rem   WHY THIS SCRIPT EXISTS
rem   1_start_slave.bat starts port 502 (the default).
rem   But Sim IPT is configured to connect to 127.0.0.1:1502,
rem   so it times out unless a slave listens on 1502.
rem   Run THIS script first, then click Start in Sim IPT.
rem
rem   TWO PORTS CAN RUN AT THE SAME TIME:
rem     502  = default simulator (for the backend web page)
rem     1502 = this script (for Sim IPT)
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   Slave simulator on port 1502
echo   This window must stay OPEN.
echo ============================================================
echo.
echo   After this window shows "listening",
echo   go back to Sim IPT and click Start.
echo.
echo   Expected Sim IPT panel settings:
echo     IP 127.0.0.1 / Port 1502 / Slave ID 00001 / FC 03
echo     Start address 00000 / Quantity 6
echo.
"%PYEXE%" fallback\modbus_slave_simulator.py 1502
echo.
echo [STOPPED] Port 1502 slave has stopped.
echo.
echo If Sim IPT still shows timeout, check:
echo   1) this window still open
echo   2) Sim IPT Port field says 1502 (not 502)
echo   3) no other program already grabbed port 1502
pause