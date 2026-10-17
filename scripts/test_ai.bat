@echo off
setlocal EnableDelayedExpansion
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

if not exist "%ROOT%\docs\logs" mkdir "%ROOT%\docs\logs"
set STAMP=run
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set STAMP=%%t
set LOG=%ROOT%\docs\logs\test_ai_!STAMP!.log

echo ============================================================
echo   GLM-4 AI Connection Test
echo   Log: %LOG%
echo ============================================================
echo.

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" goto nopy

"%PYEXE%" backend\tests\test_ai_conn.py > "%LOG%" 2>&1
type "%LOG%"
echo.
echo Log file: %LOG%
pause
exit /b 0

:nopy
echo [ERROR] python not found.
echo Please run scripts\install_env.bat first.
pause
exit /b 1