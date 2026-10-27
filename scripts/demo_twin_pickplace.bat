rem ==============================================================================
rem  孪生搬运 —— 答辩现场一键演示
rem ==============================================================================
rem  流程：
rem    [1] 自检（脚本静态检查 + 探针本地自测 + 场景校验）
rem    [2] 启动孪生从站（1502，不抢答模式）
rem    [3] 打印 Sim IPT 的操作步骤（人工点两下）
rem
rem  设计原则（针对「零基础操作员」）：
rem    · 能自动做的全自动做
rem    · 必须人工点的，一次只给一步，写清楚点哪个
rem    · 每一步都留窗口不要关
rem ==============================================================================
@echo off
setlocal
cd /d "%~dp0.."

set PYEXE=%CD%\.venv\Scripts\python.exe
if not exist "%PYEXE%" (
  echo [ERROR] 找不到 Python 环境: %PYEXE%
  echo 请先运行 scripts\install_env.bat
  pause
  exit /b 1
)

echo ==============================================================================
echo   孪生搬运 · 答辩现场演示
echo ==============================================================================
echo.

rem ---------------------------------------------------------------- [1] 自检
echo [1/3] 自检...
echo.
echo   --- 脚本静态检查（拦「点了没反应」那类低级错误）---
"%PYEXE%" tools\check_sim_scripts.py
if errorlevel 1 (
  echo.
  echo [FAIL] 脚本静态检查没过 —— 上面列出的问题必须先修。
  echo        现场点启动也白搭。
  pause
  exit /b 1
)
echo.
echo   --- 探针本地自测（保证探针在 GUI 里能跑出结果）---
"%PYEXE%" backend\tests\test_probe_scripts.py
if errorlevel 1 (
  echo.
  echo [FAIL] 探针自测没过。
  pause
  exit /b 1
)
echo.
echo   --- 场景文件校验 ---
if exist "%PYEXE%" (
  "%PYEXE%" tools\verify_scene.py
)
echo.

rem ---------------------------------------------------------------- [2] 从站
echo [2/3] 启动孪生从站（端口 1502）...
echo.
echo   接下来会弹出一个黑窗口，那是从站，**必须一直开着**。
echo.
start "Twin Slave 1502" cmd /k ""%PYEXE%" fallback\modbus_slave_simulator.py 1502 --no-command-worker"
echo   已启动从站窗口，等它显示 "listening" ...
timeout /t 3 /nobreak >nul
echo.

rem ---------------------------------------------------------------- [3] 操作
echo ==============================================================================
echo   [3/3] 现在到 Sim IPT 里操作（只需点 3 下）
echo ==============================================================================
echo.
echo   第 1 步：Sim IPT 左下角 Modbus 面板，确认四项：
echo             IP      = 127.0.0.1
echo             Port    = 1502
echo             SlaveID = 00001
echo             Func    = 03
echo           然后点【开始】。
echo.
echo   第 2 步：Sim IPT 菜单【文件】->【打开】，粘贴这个路径（已复制到剪贴板）：
echo             D:\机器人大赛\Sim IPT\Sim IPT\PyCommand\aiplc_pickplace_single.py
echo.
echo   第 3 步：在打开的编辑器里点【启动】。
echo.
echo   ------------------------------------------------------------------
echo   机器人会依次：
echo     1. 移到工件上方   （基座系 -387, 1354, 250 mm）
echo     2. 下降到抓取位   （-387, 1354, 30 mm）
echo     3. 抓取工件       （挂到 Tool_1 = 法兰）
echo     4. 抬升 -> 移到工位（934, 0, 250 mm）
echo     5. 放下工件       （落到「工作台」）
echo     6. 回原点
echo   ------------------------------------------------------------------
echo.
echo   看日志：双击 scripts\open_pickplace_log.bat
echo   验证闭环：.venv\Scripts\python.exe scripts\verify_twin_closed_loop.py
echo.
echo.

rem 复制脚本路径到剪贴板
powershell -NoProfile -Command "Set-Clipboard -Value 'D:\机器人大赛\Sim IPT\Sim IPT\PyCommand\aiplc_pickplace_single.py'"

echo [OK] 路径已复制到剪贴板
echo.
pause
