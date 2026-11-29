@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 找一个可用的 Python
set "PY="
python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
    py -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=py"
)
if not defined PY (
    echo [ERROR] 没有找到 Python。
    echo         请从 python.org 安装，安装时勾选 "Add Python to PATH"。
    pause
    exit /b 1
)

if not exist "tools\gen_demo_data.py" (
    echo [ERROR] 找不到 tools\gen_demo_data.py
    pause
    exit /b 1
)

"%PY%" "tools\gen_demo_data.py"
if errorlevel 1 (
    echo [ERROR] 生成演示数据失败，请把上面的报错发给队长。
    pause
    exit /b 1
)

echo.
echo   现在双击 run.bat，然后：
echo     选 2 回车   -^> 本月总账 + 红色超支告警
echo     选 2 交通   -^> 只看交通一类
echo     选 4        -^> 消费分类饼图
echo.
pause
