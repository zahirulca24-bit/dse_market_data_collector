@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo =======================================
echo Starting DSE Market Data Collector...
echo =======================================

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [INFO] Created .env from .env.example.
    )
)

if exist ".env" (
    findstr /C:"YOUR_PROJECT.supabase.co" ".env" >nul 2>&1
    if !errorlevel!==0 (
        echo [WARNING] .env still has placeholder SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY.
        echo           Update .env with real Supabase keys for live market data.
        echo.
    )
)

rem --- Find Python executable (python or py -3) ---
set "PY_CMD="
where python >nul 2>&1
if !errorlevel!==0 (
    python -c "import sys" >nul 2>&1
    if !errorlevel!==0 set "PY_CMD=python"
)
if not defined PY_CMD (
    where py >nul 2>&1
    if !errorlevel!==0 (
        py -3 -c "import sys" >nul 2>&1
        if !errorlevel!==0 set "PY_CMD=py -3"
    )
)
if not defined PY_CMD (
    echo [ERROR] Python 3 not found in PATH. Please install Python 3.11+ and check "Add to PATH".
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment ^(.venv^)...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv.
        pause
        exit /b 1
    )
)

echo Checking Python dependencies...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install Python dependencies.
    pause
    exit /b 1
)

echo Starting DSE App on http://127.0.0.1:8000 ...
start "DSE_Backend" cmd /k "cd /d "%~dp0" && set PYTHONPATH=src&& .venv\Scripts\python.exe -m uvicorn dse_collector.web:app --host 127.0.0.1 --port 8000 --app-dir src --reload"

echo.
echo =======================================
echo App is running at: http://127.0.0.1:8000
echo Use stop.bat to stop the server.
echo =======================================
pause
