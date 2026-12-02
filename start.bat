@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [CatOS-Lite] Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [CatOS-Lite] Python 3.11+ is required.
        pause
        exit /b 1
    )
    .venv\Scripts\python.exe -m pip install --upgrade pip
    .venv\Scripts\python.exe -m pip install -r requirements.txt
)

if not exist "frontend\dist\index.html" (
    echo [CatOS-Lite] Installing and building standalone 5-page frontend...
    if not exist "frontend\node_modules" (
        call npm --prefix frontend install
    )
    call npm --prefix frontend run build
    if errorlevel 1 (
        echo [CatOS-Lite] Frontend build failed.
        pause
        exit /b 1
    )
)

echo [CatOS-Lite] Starting local terminal on http://127.0.0.1:8780 ...
start "" http://127.0.0.1:8780
.venv\Scripts\python.exe -m catos_lite serve --host 127.0.0.1 --port 8780
endlocal
