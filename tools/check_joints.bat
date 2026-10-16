@echo off
cd /d D:\ai-robot-competition

echo ============================================================
echo   Watch the 6 joint angles from the robot arm
echo   READ ONLY. Does not change any config.
echo   Drag the arm joints in Sim IPT while this runs.
echo ============================================================
echo.

".venv\Scripts\python.exe" tools\check_joints.py

echo.
pause
