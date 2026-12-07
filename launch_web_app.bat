@echo off
REM Double-click launcher for the Personal Browser AI Agent Web Chat Interface (Unified Single-Browser Flow).
REM Opens the Web UI inside the exact same Edge/Chrome instance (--remote-debugging-port + profiles/<browser>)
REM that the agent controls via CDP.
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Error: Virtual environment not found at .venv\Scripts\python.exe
    pause
    exit /b 1
)

echo Starting Personal Browser AI Agent Web Chat Interface (Unified Browser)...
".venv\Scripts\python.exe" web_server.py --host 127.0.0.1 --port 8000
pause
