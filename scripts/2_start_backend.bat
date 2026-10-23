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
  echo Please run scripts\install_env.bat first.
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
rem   Only builds when dist\index.html is missing or older than the
rem   newest file under web\src, so repeated starts stay fast.
rem   (PowerShell does the timestamp compare - batch FOR /F over
rem   two file sets is unreliable: delayed expansion and the
rem   GTR string compare do not work the way it looks.)
rem ------------------------------------------------------------
set "NEEDBUILD="
if not exist "%ROOT%\web\dist\index.html" (
  set "NEEDBUILD=1"
) else (
  for /f %%R in ('powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$idx=Get-Item '%ROOT%\web\dist\index.html' -ErrorAction SilentlyContinue; ^
     if(-not $idx){exit 2}; ^
     $newest=Get-ChildItem -Path '%ROOT%\web\src' -Recurse -File -Include *.js,*.jsx,*.css -ErrorAction SilentlyContinue | ^
       Sort-Object LastWriteTime -Descending | Select-Object -First 1; ^
     if($newest -and $newest.LastWriteTime -gt $idx.LastWriteTime){exit 1}else{exit 0}"') do set "BUILDCHECK=%%R"
  rem BUILDCHECK: 1 = stale, 0 = fresh, 2 = dist missing
  if "!BUILDCHECK!"=="1" set "NEEDBUILD=1"
  if "!BUILDCHECK!"=="2" set "NEEDBUILD=1"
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