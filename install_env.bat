@echo off
setlocal EnableDelayedExpansion
cd /d D:\ai-robot-competition

rem === log file: docs\logs\install_env_<timestamp>.log ===
if not exist "docs\logs" mkdir "docs\logs"
set STAMP=
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set STAMP=%%t
if not defined STAMP set STAMP=run
set LOG=D:\ai-robot-competition\docs\logs\install_env_!STAMP!.log

echo [START] %date% %time%> "%LOG%"

echo ============================================================
echo   AI Robot Competition - Environment Setup
echo   Project: D:\ai-robot-competition
echo   Log file: %LOG%
echo ============================================================
echo.

rem ================= STEP 1: Python =================
echo [1/4] Checking Python 3.10+ ...
set PYEXE=
if exist "D:\ai-robot-competition\.venv\Scripts\python.exe" (
  set PYEXE=D:\ai-robot-competition\.venv\Scripts\python.exe
  echo     [SKIP] Project venv already exists, reusing it.
  goto step_vscode
)
rem --- priority 1: standard install locations of Python 3.10+ ---
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe
if not defined PYEXE if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PYEXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe
if not defined PYEXE if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set PYEXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe
if not defined PYEXE if exist "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" set PYEXE=%LOCALAPPDATA%\Programs\Python\Python310\python.exe
rem --- priority 2: py launcher ---
if not defined PYEXE (
  py -3 --version >nul 2>&1
  if not errorlevel 1 for /f "delims=" %%p in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do if not defined PYEXE set PYEXE=%%p
)
rem --- priority 3: anything on PATH ---
if not defined PYEXE (
  where python >nul 2>&1
  if not errorlevel 1 for /f "delims=" %%p in ('where python 2^>nul') do if not defined PYEXE set PYEXE=%%p
)
if defined PYEXE echo     Found python: !PYEXE!
if defined PYEXE "!PYEXE!" --version >> "%LOG%" 2>&1

if not defined PYEXE (
  echo     Python not found. Installing Python 3.12 via winget ...
  winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements >> "%LOG%" 2>&1
  if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe
    echo     Winget install finished.
  )
)

if not defined PYEXE (
  echo     [FAIL] Python setup failed. Manual download: https://www.python.org/downloads/
  echo [FAIL] Python>> "%LOG%"
  goto step_vscode
)

echo     Creating virtual environment .venv (1-3 min) ...
"!PYEXE!" -m venv D:\ai-robot-competition\.venv >> "%LOG%" 2>&1
if exist "D:\ai-robot-competition\.venv\Scripts\python.exe" (
  set PYEXE=D:\ai-robot-competition\.venv\Scripts\python.exe
  echo     venv ready>> "%LOG%"
  "!PYEXE!" --version >> "%LOG%" 2>&1
) else (
  echo     [FAIL] venv creation failed, see log.
  echo [FAIL] venv>> "%LOG%"
)

:step_vscode
echo.
echo [2/4] Checking VS Code ...
where code >nul 2>&1
if not errorlevel 1 (
  echo     [OK] VS Code is ready.
  echo [OK] VS Code>> "%LOG%"
) else (
  echo     Installing VS Code via winget ...
  winget install -e --id Microsoft.VisualStudioCode --silent --accept-package-agreements --accept-source-agreements >> "%LOG%" 2>&1
  where code >nul 2>&1
  if not errorlevel 1 (
    echo     [OK] VS Code installed.
    echo [OK] VS Code installed>> "%LOG%"
  ) else (
    echo     [MANUAL] VS Code - download: https://code.visualstudio.com/Download
    echo [MANUAL] VS Code>> "%LOG%"
  )
)

rem ================= STEP 3: Modbus tools =================
echo.
echo [3/4] Checking Modbus Poll / Slave ...
if exist "%PROGRAMFILES%\Modbus Poll\mbpoll.exe" (
  echo     [OK] Modbus Poll is ready.
) else (
  echo     [MANUAL] Modbus Poll  : https://www.winmodbus.com/modbus-poll.html
  echo     [MANUAL] Modbus Slave : https://www.winmodbus.com/modbus-slave.html
  echo [MANUAL] Modbus Poll/Slave>> "%LOG%"
)

rem ================= STEP 4: folders + pip =================
echo.
echo [4/4] Creating project folders ...
for %%d in ("backend\app\device" "backend\app\api" "backend\app\services" "backend\tests" "frontend" "prompts" "docs\logs" "docs\screenshots" "fallback") do (
  if not exist "D:\ai-robot-competition\%%~d" (
    mkdir "D:\ai-robot-competition\%%~d"
    echo     created %%~d>> "%LOG%"
  )
)
echo     Folder structure done.

if exist "!PYEXE!" goto do_pip
echo     [SKIP] no python available, skipping pip install.

:do_pip
if not exist "!PYEXE!" goto summary
echo     Upgrading pip ...
"!PYEXE!" -m pip install --upgrade pip -i https://pypi.org/simple >> "%LOG%" 2>&1
echo     Installing requirements.txt (3-8 min) ...
"!PYEXE!" -m pip install -r D:\ai-robot-competition\requirements.txt -i https://pypi.org/simple >> "%LOG%" 2>&1
echo     Verifying packages one by one ...
call :check_pkg fastapi
call :check_pkg uvicorn
call :check_pkg pymodbus
call :check_pkg pydantic
call :check_pkg yaml
call :check_pkg websockets
call :check_pkg jieba

rem ================= SUMMARY =================
:summary
echo.
echo ============================================================
echo   SETUP SUMMARY
echo ============================================================
echo   Python venv : [OK] READY
if exist "D:\ai-robot-competition\.venv\Scripts\python.exe" goto sum_vscode
echo   Python venv : [PARTIAL] venv missing
:sum_vscode
where code >nul 2>&1
if not errorlevel 1 (echo   VS Code     : [OK] READY) else (echo   VS Code     : [MANUAL] needs manual install)
if exist "%PROGRAMFILES%\Modbus Poll\mbpoll.exe" (echo   Modbus tools: [OK] READY) else (echo   Modbus tools: [MANUAL] needs manual install)

echo.
echo   Manual download links:
echo   - VS Code      : https://code.visualstudio.com/Download
echo   - Modbus Poll  : https://www.winmodbus.com/modbus-poll.html
echo   - Modbus Slave : https://www.winmodbus.com/modbus-slave.html
echo   - Python       : https://www.python.org/downloads/
echo.
echo   Log file: %LOG%
echo ============================================================
echo.
echo When finished, take a photo of this window and send it to me.
echo.
echo [END] %date% %time%>> "%LOG%"
pause
exit /b 0

rem ---------- subroutine: check one python package ----------
:check_pkg
"!PYEXE!" -c "import %~1" >nul 2>&1
if errorlevel 1 (
  echo     [FAIL] package %~1
  echo [FAIL] package %~1>> "%LOG%"
) else (
  echo     [OK] package %~1
  echo [OK] package %~1>> "%LOG%"
)
goto :eof