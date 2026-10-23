@echo off
setlocal
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."

rem ============================================================
rem   START SLAVE ON PORT 1502 - TWIN MODE (does NOT accept commands)
rem   Keep this black window OPEN while Sim IPT is connected.
rem
rem   WHY A SEPARATE SCRIPT
rem   1_start_slave.bat starts port 502 (the default).
rem   But Sim IPT is configured to connect to 127.0.0.1:1502,
rem   so it times out unless a slave listens on 1502.
rem   Run THIS script first, then click Start in Sim IPT.
rem
rem   TWO PORTS CAN RUN AT THE SAME TIME:
rem     502  = default simulator (for the backend web page)
rem     1502 = this script (for Sim IPT)
rem
rem   WHAT --no-command-worker DOES
rem   The normal simulator has a command worker that watches
rem   Coil 5 and writes the feedback code back. If the Sim IPT
rem   script also listens on that coil, the two of them race
rem   and the feedback code becomes un-attributable.
rem
rem   With this flag the slave keeps the sensor/joint data but
rem   does NOT touch the command channel, so any feedback code
rem   the platform reads must come from the Sim IPT side.
rem
rem   The slave still writes its accepted-command count to
rem   HR 210 -- it stays 0 here, and that is exactly the proof
rem   the verification script looks for.
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   Slave simulator on port 1502 (TWIN MODE)
echo   Command channel is reserved for Sim IPT.
echo   This window must stay OPEN.
echo ============================================================
echo.
echo   After this window shows "listening",
echo   go back to Sim IPT and click Start.
echo.
echo   Expected Sim IPT panel settings:
echo     IP 127.0.0.1 / Port 1502 / Slave ID 00001 / FC 03
echo     Start address 00000 / Quantity 12
echo.
echo   Then run:
echo     .venv\Scripts\python.exe scripts\verify_twin_closed_loop.py
echo.

"%PYEXE%" fallback\modbus_slave_simulator.py 1502 --no-command-worker
echo.
echo [INFO] Slave stopped.
pause
exit /b 0
