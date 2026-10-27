@echo off
rem ============================================================
rem   重建桌面快捷方式（2026-10-23 新增）
rem
rem  为什么需要：原来的三个快捷方式
rem   1_start_slave / 2_start_backend / 3_start_twin_slave
rem   在桌面上已被删除，而 AIPLC.bat 一个文件其实就能起全套
rem   （502 从站 + 1502 从站 + 后端 + 打开页面），
rem   所以最简做法是**只给 AIPLC.bat 做一个快捷方式** --
rem   答辩现场只需要点一个。
rem
rem   用法：右键本文件 ->「以管理员身份运行」（其实不需要管理员，
rem        但右键菜单里更容易找到），或直接双击。
rem ============================================================
setlocal
set "ROOT=%~dp0"
set "DESKTOP=%USERPROFILE%\Desktop"

if not exist "%DESKTOP%" (
  echo [ERROR] 找不到桌面目录: %DESKTOP%
  pause
  exit /b 1
)

rem ---- 用 PowerShell 创建快捷方式（COM 接口在纯 bat 里不好调）----
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%DESKTOP%\AIPLC 监控平台.lnk');" ^
  "$s.TargetPath='%ROOT%AIPLC.bat';" ^
  "$s.WorkingDirectory='%ROOT%';" ^
  "$s.Description='启动 AIPLC 监控平台（从站 + 后端 + 自动打开页面）';" ^
  "$s.Save()"

if not exist "%DESKTOP%\AIPLC 监控平台.lnk" (
  echo [ERROR] 快捷方式创建失败。
  echo         你可以直接把项目根目录的 AIPLC.bat 拖到桌面。
  pause
  exit /b 1
)

echo.
echo [OK] 已在桌面创建快捷方式：AIPLC 监控平台.lnk
echo.
echo     双击它即可启动：502 从站 + 1502 从站 + 后端 + 自动打开页面。
echo     **只需点这一个**，不用再找其它脚本。
echo.
echo     重复双击不会重复起进程（脚本里有端口检查）。
echo.
pause