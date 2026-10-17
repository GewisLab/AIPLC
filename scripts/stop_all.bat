@echo off
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."

rem ============================================================
rem   STOP EVERYTHING
rem   Shuts down the slave simulator and the backend server.
rem
rem   Easier alternative: just click each black window and
rem   press Ctrl+C, then any key. This script does it for you.
rem
rem   NOTE: comments here must stay English-only.
rem   Chinese text inside a .bat file makes cmd try to
rem   execute it as a command on this machine.
rem ============================================================

echo ============================================================
echo   STOPPING ALL SERVICES
echo ============================================================
echo.

rem One PowerShell line finds whatever listens on port 502/8000
rem and stops it. Pure cmd (for + call + nested brackets) is too
rem error-prone here; a PowerShell pipeline is much more reliable.
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 502,8000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ('    stopping port ' + $_.LocalPort + '  pid=' + $_.OwningProcess); Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"

echo.
echo [DONE] All services stopped.
echo.
pause
exit /b 0