@echo off
setlocal EnableDelayedExpansion
title Jarvis Setup

echo ============================================================
echo   JARVIS - Local AI Assistant Setup
echo   RTX 5060 (8GB VRAM) Optimised Build
echo ============================================================
echo.

:: ── Check Python ────────────────────────────────────────────────────────────
echo [1/7] Checking Python...
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: Python not found. Install Python 3.11+ from python.org
    pause
    exit /b 1
)

for /f "tokens=2" %%v in ('python --version 2^>^&1') do set PYVER=%%v
echo       Python %PYVER% found

:: Check version >= 3.11
python -c "import sys; exit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: Python 3.11+ required (found %PYVER%)
    pause
    exit /b 1
)

:: ── Check Node.js ────────────────────────────────────────────────────────────
echo [2/7] Checking Node.js...
node --version >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: Node.js not found. Install from nodejs.org
    pause
    exit /b 1
)
for /f %%v in ('node --version') do echo       Node.js %%v found

npm --version >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: npm not found
    pause
    exit /b 1
)

:: ── Check Ollama ─────────────────────────────────────────────────────────────
echo [3/7] Checking Ollama...
ollama --version >nul 2>&1
if %errorlevel% neq 0 (
    echo WARNING: Ollama not found in PATH.
    echo          Install from https://ollama.ai and ensure it is running.
    echo          Continuing setup - you can install Ollama later.
) else (
    for /f %%v in ('ollama --version 2^>^&1') do echo       Ollama %%v found

    :: Check Ollama service is running
    curl -s http://localhost:11434/api/tags >nul 2>&1
    if %errorlevel% equ 0 (
        echo       Ollama service is running
    ) else (
        echo       Starting Ollama service...
        start /B ollama serve
        timeout /t 3 /nobreak >nul
    )
)

:: ── Install Python dependencies ───────────────────────────────────────────────
echo [4/7] Installing Python dependencies...
echo       This may take several minutes...

cd /d "%~dp0"
pip install -r requirements.txt --quiet
if %errorlevel% neq 0 (
    echo WARNING: Some Python packages failed to install.
    echo          Attempting individual installs...
    pip install ollama faster-whisper pywinauto chromadb
    pip install pyautogui sounddevice soundcard psutil GPUtil
    pip install keyboard websockets pyyaml python-pptx pywin32
    pip install googlesearch-python arxiv mss Pillow numpy
    pip install aiofiles aiohttp structlog
)
echo       Python dependencies installed

:: ── Pull Ollama model ─────────────────────────────────────────────────────────
echo [5/7] Pulling Gemma 4 e2b model...
ollama --version >nul 2>&1
if %errorlevel% equ 0 (
    curl -s http://localhost:11434/api/tags >nul 2>&1
    if %errorlevel% equ 0 (
        echo       Pulling gemma4:e2b (this may take 10-30 minutes)...
        ollama pull gemma4:e2b
        if %errorlevel% equ 0 (
            echo       gemma4:e2b pulled successfully
        ) else (
            echo WARNING: Model pull failed. Run manually: ollama pull gemma4:e2b
        )
    ) else (
        echo WARNING: Ollama not running - skipping model pull
        echo          Run: ollama pull gemma4:e2b
    )
) else (
    echo       Skipping model pull (Ollama not installed)
)

:: ── Install Node dependencies ──────────────────────────────────────────────────
echo [6/7] Installing overlay dependencies...
cd /d "%~dp0overlay"
npm install --silent
if %errorlevel% neq 0 (
    echo WARNING: npm install failed
    echo          Try: cd overlay ^&^& npm install
) else (
    echo       Overlay dependencies installed
)
cd /d "%~dp0"

:: ── Create directories ────────────────────────────────────────────────────────
echo [7/7] Creating directories...
mkdir backend\logs\audit 2>nul
mkdir backend\logs\security 2>nul
mkdir backend\chroma_data 2>nul

:: Create default notes directory
set NOTES_DIR=%USERPROFILE%\Documents\Jarvis Notes
mkdir "%NOTES_DIR%" 2>nul

echo ============================================================
echo.
echo   SETUP COMPLETE!
echo.
echo   To start Jarvis:
echo     cd jarvis\backend
echo     python main.py
echo.
echo   Or from project root:
echo     python jarvis\backend\main.py
echo.
echo   Hotkeys:
echo     Alt+J  - Toggle overlay visibility
echo     Alt+H  - Trigger highlight query
echo     Alt+V  - Toggle vision on/off
echo     Alt+P  - Pause/resume
echo     Alt+G  - Toggle game mode
echo     Alt+N  - Save screen to notes
echo.
echo   Notes saved to: %NOTES_DIR%
echo   Config: jarvis\backend\config\settings.yaml
echo   Logs:   jarvis\backend\logs\
echo.
echo   Prerequisites reminder:
echo     - Ollama must be running (ollama serve)
echo     - Model pulled (ollama pull gemma4:e2b)
echo     - CUDA drivers installed for RTX 5060
echo ============================================================
pause
