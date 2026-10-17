@echo off
rem === locate project root (tools\ 的上一级) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

echo ============================================================
echo   Find which port the twin software is listening on
echo   Only READS registers. Does not change any config.
echo ============================================================
echo.

"%ROOT%\.venv\Scripts\python.exe" tools\find_twin_slave.py

echo.
pause