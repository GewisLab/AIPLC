@echo off
setlocal EnableDelayedExpansion
cd /d D:\ai-robot-competition

if not exist "docs\logs" mkdir "docs\logs"
set STAMP=run
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set STAMP=%%t
set LOG=D:\ai-robot-competition\docs\logs\test_ai_!STAMP!.log

echo ============================================================
echo   GLM-4 AI Connection Test
echo   Log: %LOG%
echo ============================================================
echo.

set PYEXE=D:\ai-robot-competition\.venv\Scripts\python.exe
if not exist "%PYEXE%" goto nopy

"%PYEXE%" backend\tests\test_ai_conn.py > "%LOG%" 2>&1
type "%LOG%"
echo.
echo Log file: %LOG%
pause
exit /b 0

:nopy
echo [ERROR] python not found.
echo Please run install_env.bat first.
pause
exit /b 1