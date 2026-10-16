@echo off
cd /d D:\ai-robot-competition

echo ============================================================
echo   Find which port the twin software is listening on
echo   Only READS registers. Does not change any config.
echo ============================================================
echo.

".venv\Scripts\python.exe" tools\find_twin_slave.py

echo.
pause
