@echo off
chcp 65001 > nul
setlocal

REM ============================================================
REM  一键：下发搬运命令 + 拉高触发位（双击这个，然后在 Sim IPT 点【启动】）
REM
REM  ★ 为什么需要这一步：
REM    孪生脚本是**单次执行**模式 —— 跑完就把 Coil5 复位。
REM    所以每次演示前，触发位必须**重新拉高**，
REM    否则脚本会读到「有命令码但没触发」⇒ 直接退出 ⇒ 看起来「没反应」。
REM
REM  ★ 顺序很重要：**先拉触发位，再写命令码**。
REM    反过来的话中间有个窗口期，脚本可能读到「有命令无触发」。
REM ============================================================

set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo.
echo   正在下发搬运命令并拉高触发位...
echo.

"%PY%" "%~dp0run_pickplace.py" --arm-only

echo.
echo   ============================================================
echo    命令已就位：HR200=4001  Coil5=True
echo.
echo    现在到 Sim IPT 点【启动】跑 aiplc_pickplace_v11lite.py
echo    （机器人会分 12 帧走过去，看得见）
echo   ============================================================
echo.

pause
