rem ==============================================================================
rem  孪生搬运脚本日志查看器
rem ==============================================================================
rem  日志路径：D:\机器人大赛\pickplace_log.txt
rem  它是**脚本运行时才生成**的；文件不存在时会自动创建。
rem
rem  用法：
rem    双击本文件              -> 打印一次日志（自动选编码，不乱码）
rem    open_pickplace_log.bat --watch
rem                             -> 实时刷新（脚本跑的时候能看到它写到哪一步）
rem
rem  也可以按住 Shift 右键 ->「在此处打开 PowerShell」，然后跑：
rem    .venv\Scripts\python.exe scripts\open_pickplace_log.py --watch
rem ==============================================================================
setlocal

set "REPO=%~dp0.."
set "PY=%REPO%\.venv\Scripts\python.exe"

if not exist "%PY%" set "PY=python"

if /i "%~1"=="--watch" goto :watch

"%PY%" "%~dp0open_pickplace_log.py"
echo.
pause
exit /b 0

:watch
"%PY%" "%~dp0open_pickplace_log.py" --watch
exit /b 0
