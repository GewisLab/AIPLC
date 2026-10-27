@echo off
setlocal
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."

rem ============================================================
rem   TWIN LINK LIVE MONITOR
rem
rem   Keep this window open while you work in Sim IPT.
rem   It shows, in real time:
rem     - whether Sim IPT is pushing joint angles (HR 0~11)
rem     - whether the slave stayed out of the command channel
rem       (HR 210 == 0, so the feedback code can only come
rem        from the Sim IPT side)
rem     - whether the pick-and-place script has started and
rem       how far it got
rem
rem   Steps to do in Sim IPT (watch this window while doing them):
rem     1) open scene  CAMData\Layout\²úÏß´î½¨2.hemz
rem     2) Modbus panel 127.0.0.1 / 1502 / Slave 00001 / FC 03
rem     3) click the [Start] button at bottom-left
rem     4) built-in script editor: open
rem        PyCommand\aiplc_pickplace.py and press Run
rem
rem   Press Ctrl+C to quit the monitor.
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo Please run scripts\install_env.bat first.
  pause
  exit /b 1
)

"%PYEXE%" scripts\twin_watch.py
echo.
echo [INFO] Monitor stopped.
pause
exit /b 0
