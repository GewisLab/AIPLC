@echo off
setlocal
cd /d D:\ai-robot-competition

rem ============================================================
rem   VERIFY TWIN LINK - position + speed + acceleration
rem
rem   PREREQUISITES:
rem     1) 3_start_twin_slave.bat is running (port 1502)
rem     2) Sim IPT has clicked Start
rem
rem   WHILE THIS RUNS:
rem     Drag the A1 / A2 sliders in Sim IPT and watch the numbers.
rem ============================================================

set PYEXE=D:\ai-robot-competition\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run install_env.bat first.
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
if not exist docs\logs mkdir docs\logs
echo twin_motion check done > docs\logs\check_twin_motion.log
echo.
echo Log saved to docs\logs\check_twin_motion.log
pause