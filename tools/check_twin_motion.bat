@echo off
setlocal
rem === locate project root (tools\ 的上一级) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

rem ============================================================
rem   VERIFY TWIN LINK - position + speed + acceleration
rem
rem   PREREQUISITES:
rem     1) scripts\3_start_twin_slave.bat is running (port 1502)
rem     2) Sim IPT has clicked Start
rem
rem   WHILE THIS RUNS:
rem     Drag the A1 / A2 sliders in Sim IPT and watch the numbers.
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   Twin link verification - position / speed / acceleration
echo   Runs for 60 seconds.
echo   Drag the robot joints in Sim IPT while this runs.
echo ============================================================
echo.
"%PYEXE%" tools\check_twin_motion.py
echo.
if not exist "%ROOT%\docs\logs" mkdir "%ROOT%\docs\logs"
echo twin_motion check done > "%ROOT%\docs\logs\check_twin_motion.log"
echo.
echo Log saved to docs\logs\check_twin_motion.log
pause