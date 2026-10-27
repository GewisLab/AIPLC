rem ==============================================================================
rem  孪生搬运 —— Sim IPT 里的操作指引
rem ==============================================================================
rem  ★ 首选方案：**不用粘贴**
rem    探针4 已经用【文件】->【打开】-> 选 .py ->【启动】跑成功了。
rem    搬运脚本同理 —— 脚本文件已经在 PyCommand 目录里。
rem
rem  备选方案：若【打开】加载失败，改用下面的「粘贴到剪贴板」方式。
rem ==============================================================================
setlocal
cd /d "%~dp0.."

set "PYCMD=D:\机器人大赛\Sim IPT\Sim IPT\PyCommand"
set "LITE=%PYCMD%\aiplc_pickplace_lite.py"
set "PROBE=%PYCMD%\probe_scene.py"
set "SINGLE=%PYCMD%\aiplc_pickplace_single.py"

echo ==============================================================================
echo  Sim IPT 操作指引
echo ==============================================================================
echo.
echo  --------------------------------------------------
echo   A) 先体检产线（可选，建议先做）
echo  --------------------------------------------------
echo    1. 菜单【文件】 -> 【打开】
echo    2. 粘贴路径（已复制到剪贴板）：
echo         %PROBE%
echo    3. 点【启动】
echo    4. 跑完告诉我一声，我读 D:\机器人大赛\probe_scene.txt
echo.
echo  --------------------------------------------------
echo   B) 跑搬运脚本
echo  --------------------------------------------------
echo    1. Sim IPT 左下角 Modbus 面板填：
echo         IP=127.0.0.1  Port=1502  SlaveID=00001  Func=03
echo       然后点【开始】
echo    2. 菜单【文件】 -> 【打开】
echo    3. 粘贴路径（已复制到剪贴板）：
echo         %LITE%
echo    4. 点【启动】
echo.
echo    机器人会依次：
echo      移到工件上方 -> 下降到抓取位 -> 抓取 -> 抬升
echo      -> 移到工位上方 -> 下降到放置位 -> 放下 -> 回原点
echo.
echo  --------------------------------------------------
echo   看日志：scripts\open_pickplace_log.bat
echo   验证闭环：.venv\Scripts\python.exe scripts\verify_twin_closed_loop.py
echo  --------------------------------------------------
echo.
echo  ---------------------------------------------------------------
echo   备选：若【打开】方式加载失败，用这个粘贴方案
echo  ---------------------------------------------------------------
echo     1) 菜单【文件】 -> 【脚本编辑器】（或内置编辑区）
echo     2) Ctrl+A 全选删除旧内容
echo     3) 双击本窗口的 [复制完整版] 按钮（见下）
echo     4) Ctrl+V 粘贴 -> 点【运行】
echo.

rem ---------------------------------------------------------------- 复制完整版
echo   [1] 复制完整版（1195 行，含详尽注释）到剪贴板...
powershell -NoProfile -Command ^
  "$t = [System.IO.File]::ReadAllText('%SINGLE%', [System.Text.Encoding]::UTF8); " ^
  "Set-Clipboard -Value $t; " ^
  "Write-Host ('    已复制 ' + $t.Length + ' 个字符')"

echo.
echo   [2] 复制精简版（685 行）到剪贴板...
powershell -NoProfile -Command ^
  "$t = [System.IO.File]::ReadAllText('%LITE%', [System.Text.Encoding]::UTF8); " ^
  "Set-Clipboard -Value $t; " ^
  "Write-Host ('    已复制 ' + $t.Length + ' 个字符')"

echo.
echo   提示：脚本路径也已复制，可用【文件】->【打开】直接加载（推荐）。
echo.
pause
