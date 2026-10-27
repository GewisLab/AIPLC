@echo off
setlocal
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."

rem ============================================================
rem   CHECK TWIN LINK READINESS
rem
rem   One-shot readiness check for the Sim IPT twin link.
rem   It only READS state -- it never modifies anything.
rem
rem   What it checks (8 items):
rem     1. slave simulator instance uniqueness on 502 / 1502
rem     2. 1502 reachable
rem     3. HR210 slave command counter readable
rem     4. six joint angles coming back from Sim IPT (HR 0~11)
rem     5. scene file in place
rem     6. scene copied into Sim IPT Layout folder
rem     7. pick-and-place script deployed to PyCommand
rem     8. pick-and-place script has actually run
rem
rem   Each FAIL item prints what to do about it.
rem
rem   Run scripts\3b_start_twin_slave_nocmd.bat first.
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   TWIN LINK READINESS CHECK
echo ============================================================
echo.

"%PYEXE%" scripts\check_twin_ready.py
set RC=%ERRORLEVEL%

echo.
if "%RC%"=="0" (
  echo [OK] All checks passed.
  echo      Next: do the Sim IPT steps in docs\²Ù×÷ÊÖ²á.md 5.1.Ò»,
  echo      then run scripts\verify_twin_closed_loop.bat
) else (
  echo [NOT READY] Some checks failed -- see the hints above.
)
echo.
pause
exit /b %RC%
