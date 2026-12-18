@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

rem Keep this file ASCII-only: cmd.exe may parse UTF-8 differently under code page 936.
rem Create a virtual environment on first run.
if not exist ".venv\Scripts\python.exe" (
    echo [live-translate] Creating Python virtual environment...
    py -3 -m venv .venv >nul 2>nul
    if not exist ".venv\Scripts\python.exe" python -m venv .venv
    if not exist ".venv\Scripts\python.exe" (
        echo.
        echo Failed to create the virtual environment.
        echo Install Python 3.10+ and enable "Add Python to PATH", then try again.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" -c "import soundcard, faster_whisper, webrtcvad, openai, dotenv, sherpa_onnx" >nul 2>nul
if errorlevel 1 (
    echo [live-translate] Installing dependencies. The first run may take a few minutes...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo Dependency installation failed. Check your network connection and try again.
        pause
        exit /b 1
    )
)

if not exist ".env" (
    copy /Y ".env.example" ".env" >nul
    echo.
    echo Created .env from .env.example.
    echo Recognition only is the default. To enable translation, set DEEPSEEK_API_KEY in .env and run with --translate.
)

".venv\Scripts\python.exe" main.py %*
if errorlevel 1 pause
endlocal
