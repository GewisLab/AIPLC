@echo off
setlocal
rem === locate project root (tools\ 的上一级) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

rem ============================================================
rem   CHECK ADDRESS SYNC - AGENTS.md vs config.py
rem
rem   WHY
rem     The address table exists in TWO places: AGENTS.md and
rem     config.py docstring. They drifted apart (H5), which
rem     made anyone following the docs read all zeros.
rem
rem   RUN THIS
rem     After changing any address in config.py
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   Address table sync check
echo ============================================================
echo.
"%PYEXE%" tools\check_addr_sync.py
echo.
echo ------------------------------------------------------------
echo   If it FAILS: the docs and code disagree.
echo   Fix BOTH: AGENTS.md table AND config.py docstring.
echo ------------------------------------------------------------
echo.
if not exist "%ROOT%\docs\logs" mkdir "%ROOT%\docs\logs"
echo addr_sync check done > "%ROOT%\docs\logs\check_addr_sync.log"
pause