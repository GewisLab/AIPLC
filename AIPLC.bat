@echo off
rem   EnableDelayedExpansion is required: the port-check lines are inside
rem   if-blocks, where %VAR% is expanded BEFORE the block runs (so it would
rem   always be empty). !VAR! is expanded at execution time.
rem   2026-10-28: without it the screen showed a literal !PORT_BUSY!.
setlocal EnableDelayedExpansion
rem ============================================================
rem   AIPLC 桌面端启动器 —— 唯一的双击入口
rem
rem   用法：双击本文件即可，无需先跑其它脚本。
rem
rem   启动顺序（与孪生软件对接的既有约定一致）：
rem     1. 自检（脚本静态检查 + 探针自测 + 场景校验）
rem     2. 在 502 端口启动 Modbus 从站（后端默认连接的目标）
rem     3. 在 1502 端口启动 Modbus 从站（Sim IPT 连这个端口）
rem        ★ 已预置命令码 HR200=4001 -> Sim IPT 里点【启动】就能动
rem     4. 启动后端服务（127.0.0.1:8000）并自动打开监控页面
rem
rem   ★ 这是全项目**唯一的启动入口**（2026-10-28 精简）：
rem     原来还有 1_start_slave / 2_start_backend / 3_start_twin_slave /
rem     3b_start_twin_slave_nocmd / demo_twin_pickplace / demo_closed_loop
rem     等多个入口，功能重叠、用途不明 -> 全部并入本文件，避免操作员点错。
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

rem ------------------------------------------------------------
rem   端口占用预检（2026-10-23 新增）
rem
rem   为什么加这个：原先这个脚本无条件 start 从站 + 跑 uvicorn，
rem   重复双击就会：
rem     · 502/1502 越堆越多（实测各出现 2 个进程抢同一个端口）
rem     · uvicorn 绑定 8000 失败 [Errno 10048] 立即退出
rem     · 窗口一闪就没，屏幕上什么都不留
rem   零基础操作员完全看不出是哪一步坏了。
rem
rem   判定方式用 netstat + findstr（不引外部脚本：
rem   batch 没有内建的端口检查，而那条路引号/括号嵌套极易出错）。
rem ------------------------------------------------------------

rem 若 8000 已在监听 -> 后端大概已经在跑，直接提示后退出，不重复启动
rem !? 模式必须写成 "127.0.0.1:8000 " （冒号后紧跟空格）——
rem    写成 ":8000" 会误匹配 80001/80028 这类同前缀端口。
set "PORT_BUSY="
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:"127.0.0.1:8000 .*LISTENING"') do set "PORT_BUSY=%%P"
if defined PORT_BUSY (
  echo.
  echo [INFO] 后端似乎已经在运行 ^(PID !PORT_BUSY!^)，直接打开页面即可：
  echo         http://127.0.0.1:8000
  echo.
  echo         本次不再重复启动从站与后端。
  echo         若要重启，请先关掉那个窗口，或执行：
  echo             taskkill /PID !PORT_BUSY! /F
  echo.
  pause
  exit /b 0
)

rem ------------------------------------------------------------
rem   STEP 1 of 4: SELF-CHECK (2026-10-28)
rem
rem   WHY THIS IS HERE
rem   Merged in from the old scripts\demo_twin_pickplace.bat so that a
rem   single entry point (AIPLC.bat) covers the whole demo flow.
rem   These three checks catch the classic "clicked Start, nothing
rem   happened" failures BEFORE the demo instead of during it:
rem     1) static check of the Sim IPT scripts (syntax / dead loop /
rem        top-level import clr / missing main)
rem     2) local self-test of the probe scripts
rem     3) scene file validation (layout + signal bindings)
rem
rem   A failed check prints what is wrong and stops here.
rem ------------------------------------------------------------
echo [1/4] Self-check...
echo.
echo   --- Sim IPT script static check ---
"%ROOT%\.venv\Scripts\python.exe" "%ROOT%\tools\check_sim_scripts.py"
if errorlevel 1 (
  echo.
  echo [FAIL] Script static check failed. Fix the problems above first,
  echo        otherwise clicking Start in Sim IPT will do nothing.
  pause
  exit /b 1
)
echo.
echo   --- Probe script local self-test ---
"%ROOT%\.venv\Scripts\python.exe" "%ROOT%\backend\tests\test_probe_scripts.py"
if errorlevel 1 (
  echo.
  echo [FAIL] Probe self-test failed.
  pause
  exit /b 1
)
echo.
echo   --- Scene file validation ---
"%ROOT%\.venv\Scripts\python.exe" "%ROOT%\tools\verify_scene.py"
if errorlevel 1 (
  echo.
  echo [FAIL] Scene validation failed.
  pause
  exit /b 1
)
echo.

rem ---- 启动 502 从站（后端默认连接目标）----
rem 已在跑就不重复起 —— 否则会多个进程抢同一个端口
set "SLAVE502="
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:"127.0.0.1:502 .*LISTENING"') do set "SLAVE502=%%P"
if defined SLAVE502 (
  echo [2/4] 502 从站已在运行 ^(PID !SLAVE502!^)，跳过。
) else (
  echo [2/4] 启动 Modbus 从站（端口 502，后端默认设备）...
  start "AIPLC-Slave-502" /min "%ROOT%\.venv\Scripts\python.exe" "%ROOT%\fallback\modbus_slave_simulator.py" 502
)

rem ---- 启动 1502 从站（Sim IPT 孪生联调）----
set "SLAVE1502="
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:"127.0.0.1:1502 .*LISTENING"') do set "SLAVE1502=%%P"
if defined SLAVE1502 (
  echo [3/4] 1502 从站已在运行 ^(PID !SLAVE1502!^)，跳过。
  echo        补发命令码 HR200=4001（老进程没带 --preload-cmd 时必须补）...
  "%ROOT%\.venv\Scripts\python.exe" "%ROOT%\scripts\run_pickplace.py" --arm-only
  echo        补发命令码 HR200=4001（老进程没带 --preload-cmd 时必须补）...
  "%ROOT%\.venv\Scripts\python.exe" "%ROOT%\scripts\run_pickplace.py" --arm-only
) else (
  echo [3/4] 启动 Modbus 从站（端口 1502，供 Sim IPT 连接）...
  echo        已预置命令码 HR200=4001 ，然后  Sim IPT 里点【启动】即可直接看到机械臂搬运。
  start "AIPLC-Slave-1502" /min "%ROOT%\.venv\Scripts\python.exe" "%ROOT%\fallback\modbus_slave_simulator.py" 1502 --no-command-worker --preload-cmd 4001
)

rem ---- 给从站一点监听时间，避免后端先连导致首次采集失败 ----
timeout /t 3 /nobreak >nul

rem ---- 启动后端并打开页面 ----
echo [4/4] 启动后端服务（127.0.0.1:8000）...
echo.

rem ------------------------------------------------------------
rem   前端构建兜底（2026-10-23 新增）
rem
rem   web\dist 是构建产物且在 .gitignore 里，单文件版已删除，
rem   所以没有它页面就是空白。本脚本不经过 AIPLC.bat，
rem   那边的自动构建兜不到这里 —— 需要自己调一次。
rem ------------------------------------------------------------
call "%ROOT%\scripts\_check_dist_stale.bat" "%ROOT%" > "%TEMP%\_aiplc_need_build.txt" 2>nul
set "NEEDBUILD="
for /f "usebackq delims=" %%R in ("%TEMP%\_aiplc_need_build.txt") do set "NEEDBUILD=%%R"
del /q "%TEMP%\_aiplc_need_build.txt" >nul 2>&1

if not exist "%ROOT%\web\dist\index.html" set "NEEDBUILD=1"

if "%NEEDBUILD%"=="1" (
  echo [BUILD] 前端未构建或已过期，正在构建（首次约需1 分钟）...
  pushd "%ROOT%\web"
  call npm install
  call npm run build
  popd
  if not exist "%ROOT%\web\dist\index.html" (
    echo.
    echo [ERROR] 前端构建失败，页面会是空白。
    echo         请手动执行并查看报错：
    echo             cd web
    echo             npm install
    echo             npm run build
    echo.
    pause
    exit /b 1
  )
  echo [OK] 构建完成。
  echo.
)

echo   监控页面将在浏览器自动打开。
echo   **关闭本窗口即停止后端**；两个从站窗口可单独关闭。
echo.
echo   ------------------------------------------------------------
echo   Sim IPT 端只需 3 步：
echo     1. 打开产线场景
echo     2. 双击 ScriptAction 节点，选【文件】菜单，再选【打开】
echo        打开 aiplc_pickplace_v19lite.py
echo     3. 点【启动】—— 机械臂会分 6 步走过去抓放物料
echo   ------------------------------------------------------------
echo.
echo   验证闭环（可选，另开命令行）：
echo     .venv\Scripts\python.exe scripts\verify_twin_closed_loop.py
echo.

start "" http://127.0.0.1:8000

"%ROOT%\.venv\Scripts\python.exe" -m uvicorn backend.app.api.server:app --host 127.0.0.1 --port 8000 --log-level warning

echo.
echo [STOPPED] 后端已停止。
pause
