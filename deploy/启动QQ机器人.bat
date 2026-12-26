@echo off
chcp 65001 >nul
REM 双击此文件即可启动 QQ 机器人。
REM NapCat、RSSHub 等配套服务会由 NoneBot 的 launcher 插件自动启动。

REM 从这个脚本所在目录进入 qqbot1，而不是依赖当前命令行在哪个目录。
cd /d "%~dp0qqbot1" || (
    echo 未找到与此脚本同级的 qqbot1 目录。
    pause
    exit /b 1
)

REM 先确认虚拟环境入口存在，避免误用系统里其它 Python 环境的 nb 命令。
if not exist ".venv\Scripts\nb.exe" (
    echo 找不到 qqbot1\.venv\Scripts\nb.exe。
    echo 请先完成 Python 依赖安装，或联系维护者检查迁移环境。
    pause
    exit /b 1
)

echo 正在启动 QQ 机器人，请不要关闭此窗口...
REM run 会在当前窗口持续运行；停止机器人后才会继续执行末尾的 pause。
REM 必须先进入 qqbot1，配置与相对数据路径才以项目目录为基准。
REM 入口固定使用项目虚拟环境，避免 PATH 中另一套 nb/Python 造成依赖或配置错位。
".venv\Scripts\nb.exe" run

echo.
echo 机器人已停止。
pause
