@echo off
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."

rem ============================================================
rem   STOP ALL SLAVE SIMULATOR INSTANCES
rem
rem   WHY THIS SCRIPT EXISTS
rem   On 2026-10-23 we found EIGHT modbus_slave_simulator.py
rem   processes running at once (4 on port 502, 4 on port 1502).
rem   Every instance runs its own command_worker, so whoever
rem   grabs the Coil5 rising edge first writes HR204 -- which
rem   makes the command feedback un-attributable.
rem
rem   stop_all.bat kills by PORT, which cannot tell the 502
rem   instance from the 1502 one, and may kill unrelated
rem   processes. This script matches the COMMAND LINE instead,
rem   so it only kills our own simulator.
rem
rem   NOTE: comments here must stay English-only.
rem   Chinese text inside a .bat file makes cmd try to
rem   execute it as a command on this machine.
rem ============================================================

echo ============================================================
echo   STOPPING ALL SLAVE SIMULATOR INSTANCES
echo ============================================================
echo.

rem Match by command line (contains modbus_slave_simulator.py),
rem not by port. Report what is killed so the operator can verify.
rem
rem Port extraction note: the port argument is NOT always at the end
rem (it may be followed by --no-command-worker), so the regex must not
rem anchor on $. It also may be absent, meaning the default port 502.
powershell -NoProfile -Command "$procs = Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*modbus_slave_simulator.py*' }; if ($procs) { foreach ($p in $procs) { $m = [regex]::Match($p.CommandLine, 'modbus_slave_simulator\.py\"?\s+(\d{2,5})'); $port = if ($m.Success) { $m.Groups[1].Value } else { '502(default)' }; Write-Host ('    stopping pid=' + $p.ProcessId + '  port=' + $port); Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue } } else { Write-Host '    (none running)' }"

echo.
echo [DONE] All slave simulator instances stopped.
echo.
echo Now run scripts\1_start_slave.bat (port 502) and
echo scripts\3_start_twin_slave.bat (port 1502) -- ONE each.
echo.
pause
exit /b 0
