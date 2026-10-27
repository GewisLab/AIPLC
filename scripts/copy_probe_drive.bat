rem ==============================================================================
rem  驱动链诊断探针 —— 操作指引
rem ==============================================================================
rem  用途：单独验证「机器人到底能不能动」
rem        —— 之前所有问题都卡在通信链路，MoveTcpTarget 一次都没执行到。
rem        —— 本探针完全不碰 Modbus，只验：仿真能否开 / 能否驱动 / 关节变没变。
rem
rem  ⚠️ 本探针会让机器人**动一下**（Z 往下 60mm，幅度很小、可逆）
rem ==============================================================================
setlocal

set "PYCMD=D:\机器人大赛\Sim IPT\Sim IPT\PyCommand"
set "PROBE=%PYCMD%\probe_drive.py"

echo ==============================================================================
echo  驱动链诊断 —— 三步
echo ==============================================================================
echo.
echo  [1] Sim IPT 里点【文件】菜单 -> 【打开】
echo.
echo  [2] 在「打开」对话框里粘贴这个路径（已复制到剪贴板）：
echo        %PROBE%
echo.
echo  [3] 在打开的编辑器里点【启动】
echo.
echo  ⚠️ 本探针会让机器人动一下（Z 往下 60mm，幅度很小）。
echo     建议先在 Sim IPT 界面点【开始/运行】让仿真跑起来，
echo     但探针也会自己尝试开启，两种情况都能测。
echo.
echo  它会回答三个问题：
echo    Q1  仿真能不能开？（之前日志显示 IsSimulating=False HasStoped=True）
echo    Q2  MoveTcpTarget 能不能驱动机器人？
echo    Q3  驱动后关节角变没变？（这才是物理闭环判据）
echo.
echo  跑完告诉我一声 —— 我读这个文件：
echo        D:\机器人大赛\probe_drive.txt
echo.

powershell -NoProfile -Command "Set-Clipboard -Value '%PROBE%'"
echo  （路径已复制到剪贴板）
echo.
pause
