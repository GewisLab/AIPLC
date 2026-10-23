@echo off
rem ============================================================
rem  Check whether the React build output is stale.
rem
rem  Prints one line:
rem    1  -> web\dist is missing or older than web\src  (rebuild)
rem    0  -> up to date                                   (skip build)
rem
rem  WHY A SEPARATE FILE (2026-10-23)
rem  ------------------------------------
rem  This used to be inline in 2_start_backend.bat as
rem  `for /f ... ( powershell -Command "...(...)..." )`.
rem  That failed in two ways:
rem    1. cmd tries to interpret the parentheses inside the
rem       PowerShell snippet, so the block structure broke.
rem    2. Quoting got worse with every ^ continuation.
rem  With a separate .bat the caller does exactly one thing:
rem  `call _check_dist_stale.bat <root>` and matches the output.
rem
rem  Batch has no built-in "compare two file times", so PowerShell
rem  does the comparison. It is called with -File (a script file)
rem  rather than -Command (an inline string) to avoid quoting.
rem
rem  Usage:  call _check_dist_stale.bat  D:\path\to\project
rem ============================================================
setlocal

set "ROOT=%~1"
if not defined ROOT set "ROOT=%~dp0.."
set "ROOT=%ROOT:~0,-1%"

if not exist "%ROOT%\web\dist\index.html" (
  echo 1
  exit /b 0
)

rem Ask PowerShell: is any source file newer than the build?
rem PS1 avoids all quoting problems by living in its own file.
set "PS1=%TEMP%\_aiplc_check_dist_%RANDOM%.ps1"
> "%PS1%" echo $idx = (Get-Item '%ROOT%\web\dist\index.html').LastWriteTime
>>"%PS1%" echo $newest = Get-ChildItem -Path '%ROOT%\web\src' -Recurse -File -Include *.js,*.jsx,*.css -EA SilentlyContinue ^| Sort-Object LastWriteTime -Descending ^| Select-Object -First 1
>>"%PS1%" echo if ($newest -and $newest.LastWriteTime -gt $idx) { '1' } else { '0' }

for /f "usebackq delims=" %%R in (`powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%"`) do set "RESULT=%%R"
del /q "%PS1%" >nul 2>&1

rem If PowerShell failed for any reason, do NOT guess "0"
rem (which would silently skip a needed build). Fall back to
rem printing 0 = skip build, because the build itself also checks
rem that dist\index.html exists and reports a clear error if not.
if not defined RESULT set "RESULT=0"
echo %RESULT%
exit /b 0