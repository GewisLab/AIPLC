@echo off
setlocal
rem === locate project root (tools\ 的上一级) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

rem ============================================================
rem   SWITCH TO TWIN PROFILE - port 1502
rem
rem   WHY THIS EXISTS
rem   The web page showed joint position and speed as 0.00.
rem   Root cause: the backend had port 502 active, but the twin
rem   data lives on port 1502. Not a sync problem - wrong slave.
rem
rem   This script enables the twin profile and makes it active.
rem
rem   IMPORTANT ORDER
rem     The backend reads profiles into memory at startup.
rem     So run this ONCE, then RESTART the backend.
rem     After restart, switch freely using the page buttons.
rem
rem   PREREQUISITES
rem     scripts\3_start_twin_slave.bat running
rem     Sim IPT clicked Start
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   Switch to twin profile (port 1502)
echo ============================================================
echo.
"%PYEXE%" tools\switch_to_twin.py
echo.
echo ============================================================
echo   NEXT STEPS
echo.
echo   1) Close the scripts\2_start_backend.bat black window
echo   2) Double-click scripts\2_start_backend.bat again
echo      (this step is REQUIRED - the backend caches the
echo       active profile in memory at startup)
echo   3) Refresh the browser page
echo   4) Drag robot joints in Sim IPT and watch the numbers
echo.
echo   If still 0.00, check:
echo     - scripts\3_start_twin_slave.bat window still open
echo     - Sim IPT has clicked Start
echo ============================================================
echo.
if not exist "%ROOT%\docs\logs" mkdir "%ROOT%\docs\logs"
echo switch_to_twin done > "%ROOT%\docs\logs\switch_to_twin.log"
pause