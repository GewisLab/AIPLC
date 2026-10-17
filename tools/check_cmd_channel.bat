@echo off
setlocal
rem === locate project root (tools\ 的上一级) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

rem ============================================================
rem   CHECK COMMAND CHANNEL - can a read signal move the arm?
rem
rem   GOAL
rem     To run a full process sequence we must COMMAND the arm,
rem     not just read it. That needs a reverse channel:
rem       backend writes register -> Sim IPT reads -> arm moves
rem
rem   PREREQUISITE
rem     Create ONE signal in Sim IPT:
rem       address 00120, READ mode, bound to joint A1
rem
rem   THEN
rem     Run this script and watch the arm.
rem
rem   RESULT
rem     PASS = arm follows -> create the other 5 signals
rem     FAIL = screenshot the signal panel and send it to me
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   Command channel verification
echo   Watch the robot arm while this runs.
echo ============================================================
echo.
"%PYEXE%" tools\check_cmd_channel.py
echo.
echo ------------------------------------------------------------
echo   If PASS: create 5 more read signals at
echo       00122 / 00124 / 00126 / 00128 / 00130
echo       bound to A2 / A3 / A4 / A5 / A6
echo.
echo   If FAIL: take a screenshot of the signal panel
echo            (signal type + read/write mode fields) and send it.
echo ------------------------------------------------------------
echo.
if not exist "%ROOT%\docs\logs" mkdir "%ROOT%\docs\logs"
echo cmd_channel check done > "%ROOT%\docs\logs\check_cmd_channel.log"
pause