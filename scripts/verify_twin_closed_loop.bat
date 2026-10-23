@echo off
setlocal
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."

rem ============================================================
rem   VERIFY TWIN CLOSED LOOP
rem
rem   Proves the full chain:
rem     platform -> Modbus -> Sim IPT -> robot moves -> joint angles come back
rem
rem   Three hard criteria must all pass:
rem     1 ATTRIBUTION  HR210 (slave command counter) unchanged before/after
rem                    => the self-built slave did NOT take part
rem                    => the feedback code can only come from Sim IPT
rem     2 FEEDBACK     HR204 feedback code == command code
rem     3 PHYSICAL     HR0~11 joint angles actually changed
rem                    => observed by the platform side, nobody can fake it
rem
rem   Prerequisite: scripts\3b_start_twin_slave_nocmd.bat is running,
rem   and the Sim IPT script is running inside Sim IPT.
rem
rem   Usage: double-click this file (uses command code 4001).
rem          Or run: scripts\verify_twin_closed_loop.bat 4002
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

set CODE=%1
if "%CODE%"=="" set CODE=4001

echo ============================================================
echo   TWIN CLOSED LOOP VERIFICATION  (command code %CODE%)
echo ============================================================
echo.

"%PYEXE%" scripts\verify_twin_closed_loop.py %CODE%
set RC=%ERRORLEVEL%

echo.
if "%RC%"=="0" (
  echo [PASS] Twin closed loop holds -- all three criteria met.
) else (
  echo [FAIL] Some criteria did not pass -- see the analysis above.
  echo        If joint angles read as all zero, Sim IPT is not connected
  echo        to port 1502 yet. Run scripts\check_twin_ready.bat first.
)
echo.
pause
exit /b %RC%
