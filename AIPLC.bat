@echo off
setlocal
rem ============================================================
rem   AIPLC 桌面端启动器 —— 唯一的双击入口
rem
rem   用法：双击本文件即可，无需先跑其它脚本。
rem
rem   启动顺序（与孪生软件对接的既有约定一致）：
rem     1. 在 502 端口启动 Modbus 从站（后端默认连接的目标）
rem     2. 在 1502 端口启动 Modbus 从站（Sim IPT 连这个端口）
rem     3. 启动后端服务（127.0.0.1:8000）并自动打开监控页面
rem
rem   为什么起两个从站：
rem     502  = 后端默认激活的设备档案（PLC 控制单元 / 工业机器人 /
rem             传感器单元，三台同端口不同从站号）
rem     1502 = Sim IPT 孪生联调
rem     两个端口互不干扰、可同时在线，页面上可一键切换。
rem     少起 502 那个，后端启动时会连不上默认设备。
rem ============================================================
cd /d "%~dp0"
set "ROOT=%CD%"

if not exist "%ROOT%\.venv\Scripts\python.exe" (
  echo [ERROR] 未找到虚拟环境。
  echo         请先双击 scripts\install_env.bat 安装依赖，再运行本文件。
  echo.
  pause
  exit /b 1
)

echo ============================================================
echo   AIPLC 桌面端启动中
echo   项目目录: %ROOT%
echo ============================================================
echo.

rem ---- 启动 502 从站（后端默认连接目标）----
echo [1/3] 启动 Modbus 从站（端口 502，后端默认设备）...
start "AIPLC-Slave-502" /min "%ROOT%\.venv\Scripts\python.exe" "%ROOT%\fallback\modbus_slave_simulator.py" 502

rem ---- 启动 1502 从站（Sim IPT 孪生联调）----
echo [2/3] 启动 Modbus 从站（端口 1502，供 Sim IPT 连接）...
start "AIPLC-Slave-1502" /min "%ROOT%\.venv\Scripts\python.exe" "%ROOT%\fallback\modbus_slave_simulator.py" 1502

rem ---- 给从站一点监听时间，避免后端先连导致首次采集失败 ----
timeout /t 3 /nobreak >nul

rem ---- 启动后端并打开页面 ----
echo [3/3] 启动后端服务（127.0.0.1:8000）...
echo.
echo   监控页面将在浏览器自动打开。
echo   **关闭本窗口即停止后端**；两个从站窗口可单独关闭。
echo.

start "" http://127.0.0.1:8000

"%ROOT%\.venv\Scripts\python.exe" -m uvicorn backend.app.api.server:app --host 127.0.0.1 --port 8000 --log-level warning

echo.
echo [STOPPED] 后端已停止。
pause
