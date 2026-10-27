rem ==============================================================================
rem  孪生搬运 —— 一键闭环演示
rem ==============================================================================
rem  这个脚本把整条链路串起来，每一步都告诉你该看什么：
rem    1. 检查从站与命令通道状态
rem    2. 下发搬运命令（HR200=4001 + Coil5=1）
rem    3. 提示你在 Sim IPT 点【启动】
rem    4. 等待反馈码 + 关节角变化，给出闭环判定
rem
rem  用法：双击本文件 → 按提示操作
rem ==============================================================================
setlocal
cd /d "%~dp0.."

set "PYEXE=%CD%\.venv\Scripts\python.exe"

if not exist "%PYEXE%" (
  echo [ERROR] 找不到 Python 环境: %PYEXE%
  echo 请先运行 scripts\install_env.bat
  pause
  exit /b 1
)

echo ==============================================================================
echo   孪生搬运 · 一键闭环演示
echo ==============================================================================
echo.

echo [1/4] 检查通道状态...
echo.
"%PYEXE%" scripts\check_cmd_channel.py
echo.

echo [2/4] 下发搬运命令...
echo.
"%PYEXE%" scripts\send_pick_cmd.py
echo.

echo ==============================================================================
echo   [3/4] 现在到 Sim IPT 点【启动】
echo ==============================================================================
echo.
echo   用哪个文件：aiplc_pickplace_v5.py
echo   路径：D:\机器人大赛\Sim IPT\Sim IPT\PyCommand\aiplc_pickplace_v5.py
echo.
echo   点完【启动】后回到这个黑窗口，等它打印结果。
echo.
echo   提示：Sim IPT 的 Modbus 面板要处于「已点【开始】」状态，
echo         否则六关节数据不会推给后端（会看到关节角变化 = 0）。
echo.
pause
