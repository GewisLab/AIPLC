@echo off
chcp 437 > nul
cd /d D:\ai-robot-competition
echo ============================================================
echo   Check Motion - speed and acceleration solver
echo ============================================================
echo.
echo   Mode 1: offline self test (no device needed)
echo   Mode 2: live watch (--live)
echo.
echo   Run: .venv\Scripts\python.exe tools\check_motion.py
echo.
".venv\Scripts\python.exe" tools\check_motion.py
echo.
echo ============================================================
echo   Done. Log saved to docs\logs\
echo ============================================================
if not exist docs\logs mkdir docs\logs
for /f "tokens=2 delims==" %%i in ('wmic os get LocalDateTime /value ^| find "="') do set LTIME=%%i
echo check_motion %LTIME% done > docs\logs\check_motion.log
pause