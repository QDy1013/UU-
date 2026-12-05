@echo off
chcp 65001 >nul
cd /d "%~dp0"

where pythonw >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10+ 并勾选加入 PATH。
    pause
    exit /b 1
)

python -c "import webview, psutil, requests" >nul 2>nul
if errorlevel 1 (
    echo 首次运行，正在通过国内镜像安装轻量依赖...
    python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
    if errorlevel 1 (
        echo 依赖安装失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

start "" pythonw "%~dp0app.py"
