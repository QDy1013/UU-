@echo off
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo [Error] Python 3.10+ not found in PATH.
    pause
    exit /b 1
)

python -c "import webview, psutil, requests" >nul 2>nul
if errorlevel 1 (
    echo Installing lightweight dependencies from TUNA mirror...
    python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
    if errorlevel 1 (
        echo Failed to install dependencies.
        pause
        exit /b 1
    )
)

start "" pythonw "%~dp0app.py"
