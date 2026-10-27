@echo off
setlocal EnableDelayedExpansion
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."
set "ROOT=%CD%"

rem ============================================================
rem   STEP 2 of 2 - start the backend server and open the page
rem   Keep this black window OPEN.
rem ============================================================

set PYEXE=%ROOT%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] python not found.
  echo         Run scripts\install_env.bat first.
  echo.
  pause
  exit /b 1
)

rem ------------------------------------------------------------
rem   Check whether port 8000 is already taken.
rem
rem   WHY (2026-10-23): the symptom was "double-click the shortcut,
rem   window flashes and disappears". uvicorn fails to bind
rem   ([Errno 10048]) and exits immediately, then the script hits
rem   the trailing pause and closes - the operator never sees why.
rem   It is the single most confusing failure mode for a
rem   zero-knowledge operator: no error text on screen at all.
rem
rem   PowerShell is used because batch has no built-in port check,
rem   and netstat+findstr needs careful quoting that is easy to
rem   get wrong. This form has no nested quotes in the batch layer
rem   (the previous multi-line `for /f` + PowerShell version broke
rem   precisely because of quote/continuation nesting).
rem ------------------------------------------------------------
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:"127.0.0.1:8000 .*LISTENING"') do set "BUSY_PID=%%P"
rem NOTE: in echo text a closing paren must be escaped as ^) -^)
rem writing "1) xxx" makes cmd think the if-block ends there, so all
rem following echo lines become commands and the script dies with
rem "unexpected Use". Hit this on 2026-10-23.
if defined BUSY_PID (
  echo.
  echo [ERROR] Port 8000 is already in use ^(PID !BUSY_PID!^).
  echo         The backend is most likely already running.
  echo.
  echo         Either:
  echo           1^) Use it as is - just open the page:
  echo                http://127.0.0.1:8000
  echo           2^) Close the other window, then run this again.
  echo           3^) If unsure which process it is, stop it with:
  echo                taskkill /PID !BUSY_PID! /F
  echo.
  pause
  exit /b 1
)

echo ============================================================
echo   STEP 2 of 2: Backend Server
echo   This window must stay OPEN.
echo   The monitor page opens automatically in your browser.
echo ============================================================
echo.

rem ------------------------------------------------------------
rem   Build the React frontend if web\dist is missing or stale.
rem
rem   WHY THIS IS HERE (added 2026-10-23 with the single-file
rem   page removal): web\dist is a build artifact and is listed
rem   in .gitignore, so a freshly cloned repo has no dist. The
rem   old single-file page was the fallback that made "clone ->
rem   double-click AIPLC.bat" work with no Node.js.
rem   Now that the fallback is gone, the build MUST happen
rem   automatically or the page is a permanent 404.
rem
rem   Implementation note: this compares the mtime of
rem   dist\index.html against the newest file under web\src by
rem   asking PowerShell once and matching its output.
rem   A previous version ran a multi-line `for /f` + PowerShell
rem   with ^ continuation - that nesting of quotes, parentheses
rem   and line continuations inside cmd is fragile (the PowerShell
rem   snippet itself contained parentheses, which cmd tries to
rem   interpret). It was replaced with a script file so the batch
rem   layer only ever calls one file with no inline quoting.
rem ------------------------------------------------------------
set "NEEDBUILD="
if not exist "%ROOT%\web\dist\index.html" (
  set "NEEDBUILD=1"
) else (
  for /f "usebackq delims=" %%R in (`call "%ROOT%\scripts\_check_dist_stale.bat" "%ROOT%"`) do set "NEEDBUILD=%%R"
)

if defined NEEDBUILD (
  echo [BUILD] Frontend build required ^(web\dist missing or stale^).
  echo        Building now... ^(first run takes ~1 minute^)
  echo.
  pushd "%ROOT%\web"
  call npm install
  call npm run build
  set "BUILDRC=!ERRORLEVEL!"
  popd
  echo.
  if not exist "%ROOT%\web\dist\index.html" (
    echo [ERROR] Frontend build failed - the page would be blank.
    echo         Run these manually and read the error:
    echo           cd web
    echo           npm install
    echo           npm run build
    echo.
    pause
    exit /b 1
  )
  if not "!BUILDRC!"=="0" (
    echo [WARN] npm run build reported exit code !BUILDRC!.
    echo        web\dist\index.html exists, continuing anyway.
    echo.
  )
  echo [OK] Build finished.
  echo.
)

start "" http://127.0.0.1:8000

"%PYEXE%" -m uvicorn backend.app.api.server:app --host 127.0.0.1 --port 8000 --log-level warning

echo.
echo [STOPPED] Backend has stopped.
pause