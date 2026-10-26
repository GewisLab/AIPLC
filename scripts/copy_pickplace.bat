rem ==============================================================================
rem  一键把搬运脚本复制到剪贴板（免手工打开文件、全选、复制）
rem ==============================================================================
rem  用途：Sim IPT 内置脚本编辑器里要粘贴一整段代码。
rem        手工「打开记事本 → Ctrl+A → Ctrl+C」容易漏选、也容易选到
rem        换行符或中文引号，直接从本脚本复制最稳。
rem
rem  用法：双击本文件 → 到 Sim IPT 的脚本编辑器里 Ctrl+V → 运行
rem
rem  粘贴用的脚本是 docs\twin_scripts\aiplc_pickplace_single.py
rem  （单文件自包含版：Modbus 客户端已内联，不依赖任何外部模块）
rem ==============================================================================
setlocal

set "REPO=%~dp0.."
set "SRC=%REPO%\docs\twin_scripts\aiplc_pickplace_single.py"

if not exist "%SRC%" (
    echo [错误] 找不到脚本文件：
    echo        %SRC%
    echo.
    pause
    exit /b 1
)

rem 用 PowerShell 读入并写入剪贴板。
rem -Raw 保留原始换行，避免逐行拼接把 CRLF 变成 LF。
rem ⚠️ 编码必须显式指定 UTF8 —— 脚本里有中文注释，
rem    用默认编码读会乱码，粘进 Sim IPT 就是一堆问号。
powershell -NoProfile -Command ^
  "$t = [System.IO.File]::ReadAllText('%SRC%', [System.Text.Encoding]::UTF8); " ^
  "Set-Clipboard -Value $t; " ^
  "Write-Host ('已复制 {0} 个字符到剪贴板' -f $t.Length)"

if errorlevel 1 (
    echo.
    echo [错误] 写入剪贴板失败。
    echo        请改用记事本打开下面这个文件，手工全选复制：
    echo        %SRC%
    echo.
    pause
    exit /b 1
)

echo.
echo 现在到 Sim IPT：菜单 文件 -> 脚本编辑器，Ctrl+V 粘贴，然后点【运行】。
echo.
echo 提示：粘贴前先把编辑器里的旧内容全选删除（Ctrl+A 再 Delete），
echo       否则会和旧代码混在一起。
echo.
pause
