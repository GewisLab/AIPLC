@echo off
rem === locate project root (tools\ 的上一级) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

echo ============================================================
echo   Watch the 6 joint angles from the robot arm
echo   READ ONLY. Does not change any config.
echo   Drag the arm joints in Sim IPT while this runs.
echo ============================================================
echo.

"%ROOT%\.venv\Scripts\python.exe" tools\check_joints.py

echo.
pause