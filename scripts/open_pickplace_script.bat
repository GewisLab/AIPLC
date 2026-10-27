@echo off
setlocal
cd /d "%~dp0.."

rem ==============================================================================
rem  把 PyCommand 目录直接打开 —— 省掉在「打开」对话框里找路径的麻烦
rem ==============================================================================

set "PYCMD=D:\机器人大赛\Sim IPT\Sim IPT\PyCommand"

echo ==============================================================================
echo  已打开脚本所在目录：
echo    %PYCMD%
echo ==============================================================================
echo.
echo  在 Sim IPT 里：
echo    1) 菜单【文件】 -> 【打开】
echo    2) 在对话框的「文件名」框里直接粘贴这个路径：
echo.
echo         %PYCMD%\aiplc_pickplace_single.py
echo.
echo    3) 点【打开】 -> 编辑器出现后点【启动】
echo.
echo  ------------------------------------------------------------------
echo  不需要把代码粘贴到任何地方。
echo  探针4 就是这么跑成功的（打开 .py 文件 -> 启动）。
echo  ------------------------------------------------------------------
echo.

rem 复制路径到剪贴板
powershell -NoProfile -Command "Set-Clipboard -Value '%PYCMD%\aiplc_pickplace_single.py'"

rem 直接打开资源管理器定位到该目录，方便用鼠标双击选中
start "" explorer /select,"%PYCMD%\aiplc_pickplace_single.py"

echo  （路径已复制到剪贴板，资源管理器也已打开到该文件）
echo.
pause
