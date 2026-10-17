@echo off
chcp 65001 >nul
rem === locate project root (this script lives in scripts\, parent is project root) ===
cd /d "%~dp0.."
set "ROOT=%CD%"
if not exist "%ROOT%\docs\logs" mkdir "%ROOT%\docs\logs"
for /f "tokens=2 delims==" %%t in ('wmic os get LocalDateTime /value ^| find "="') do set LDT=%%t
set STAMP=!LDT:~0,8!_!LDT:~8,6!
set STAMP=!STAMP:.=!
set LOG=%ROOT%\docs\logs\push_!STAMP!.log

git add -A >> "%LOG%" 2>&1
git commit -m "【%date%】补推" >> "%LOG%" 2>&1
git push >> "%LOG%" 2>&1
if %errorlevel%==0 (
  echo 推送成功，日志: %LOG%
) else (
  echo 推送失败，请把日志内容发给我。日志: %LOG%
)
pause