@echo off
setlocal EnableDelayedExpansion
cd /d D:\ai-robot-competition

if not exist "docs\logs" mkdir "docs\logs"
set STAMP=run
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set STAMP=%%t
set LOG=D:\ai-robot-competition\docs\logs\modbus_setup_!STAMP!.log
echo [START] %date% %time%> "%LOG%"

echo ============================================================
echo   Modbus Poll / Slave - Install
echo   Log file: %LOG%
echo ============================================================
echo.

set POLL=D:\ai-robot-competition\tools\ModbusPollSetup64Bit.exe
set SLAVE=D:\ai-robot-competition\tools\ModbusSlaveSetup64Bit.exe

rem ---------- install Modbus Poll ----------
echo [1/2] Installing Modbus Poll ...
if exist "%POLL%" goto run_poll
echo     [SKIP] setup file missing: %POLL%
goto step_slave
:run_poll
start /wait "" "%POLL%" /S
echo     Poll installer returned, errorlevel=%errorlevel%
echo [1/2] Poll errorlevel=%errorlevel%>> "%LOG%"
goto step_slave

rem ---------- install Modbus Slave ----------
:step_slave
echo.
echo [2/2] Installing Modbus Slave ...
if exist "%SLAVE%" goto run_slave
echo     [SKIP] setup file missing: %SLAVE%
goto step_check
:run_slave
start /wait "" "%SLAVE%" /S
echo     Slave installer returned, errorlevel=%errorlevel%
echo [2/2] Slave errorlevel=%errorlevel%>> "%LOG%"

rem ---------- verify installed files ----------
:step_check
echo.
echo Checking installed files ...
set FOUND=0

rem --- Modbus Slave ---
if exist "%PROGRAMFILES%\Modbus Tools\Modbus Slave\mbslave.exe" goto slave_ok
if exist "%PROGRAMFILES%\Modbus Slave\mbslave.exe" goto slave_ok
if exist "C:\Program Files (x86)\Modbus Tools\Modbus Slave\mbslave.exe" goto slave_ok
echo     [MISSING] mbslave.exe not found
echo [MISSING] mbslave.exe>> "%LOG%"
goto find_poll

:slave_ok
echo     [OK] mbslave.exe found
echo [OK] mbslave.exe>> "%LOG%"
set FOUND=1

rem --- Modbus Poll ---
:find_poll
if exist "%PROGRAMFILES%\Modbus Tools\Modbus Poll\mbpoll.exe" goto poll_ok
if exist "%PROGRAMFILES%\Modbus Poll\mbpoll.exe" goto poll_ok
if exist "C:\Program Files (x86)\Modbus Tools\Modbus Poll\mbpoll.exe" goto poll_ok
echo     [MISSING] mbpoll.exe not found
echo [MISSING] mbpoll.exe>> "%LOG%"
goto show_result

:poll_ok
echo     [OK] mbpoll.exe found
echo [OK] mbpoll.exe>> "%LOG%"
set FOUND=1

rem ---------- result ----------
:show_result
echo.
echo ============================================================
if "%FOUND%"=="1" goto result_ok
echo   RESULT: [PARTIAL] some files not found
echo   If a window popped up asking something, just accept it.
echo   Otherwise double-click these yourself:
echo     %POLL%
echo     %SLAVE%
echo ============================================================
goto finish

:result_ok
echo   RESULT: [OK] Modbus tools installed
echo ============================================================
echo.
echo   Slave: C:\Program Files\Modbus Tools\Modbus Slave\mbslave.exe
echo   Poll : C:\Program Files\Modbus Tools\Modbus Poll\mbpoll.exe
echo.
echo   Next step: run D:\ai-robot-competition\test_modbus.bat

:finish
echo [END] %date% %time%>> "%LOG%"
echo.
pause
exit /b 0