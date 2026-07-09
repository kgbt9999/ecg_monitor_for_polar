@echo off
REM ECG Monitor Polar H10 - Launcher script for Windows 11

setlocal enabledelayedexpansion
color 0B
cls

echo.
echo ============================================================
echo      ECG MONITOR POLAR H10 - Starting application
echo ============================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python is not installed or not in PATH
    echo.
    echo Solution:
    echo 1. Download Python 3.10+ from https://www.python.org/downloads/
    echo 2. During installation check "Add Python to PATH"
    echo 3. Restart your computer
    echo.
    pause
    exit /b 1
)

echo OK: Python found
python --version

pip --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: pip not installed
    pause
    exit /b 1
)

echo OK: pip found
echo.
echo Checking required files...

if not exist "ecg_monitor_windows.py" (
    echo ERROR: ecg_monitor_windows.py not found
    pause
    exit /b 1
)
echo OK: ecg_monitor_windows.py

if not exist "polar_h10_parser.py" (
    echo ERROR: polar_h10_parser.py not found
    pause
    exit /b 1
)
echo OK: polar_h10_parser.py

if not exist "ecg_analysis.py" (
    echo ERROR: ecg_analysis.py not found
    pause
    exit /b 1
)
echo OK: ecg_analysis.py

echo.
echo Installing dependencies...

pip install -r requirements.txt >nul 2>&1
if errorlevel 1 (
    echo ERROR during dependency installation
    echo Trying verbose install...
    pip install -r requirements.txt
    if errorlevel 1 (
        echo ERROR: Could not install dependencies
        pause
        exit /b 1
    )
)

echo OK: All dependencies installed

echo.
echo Preparing data storage...

if not exist "%USERPROFILE%\Documents\ECG_Monitor" (
    mkdir "%USERPROFILE%\Documents\ECG_Monitor"
    echo OK: Folder created: Documents\ECG_Monitor
) else (
    echo OK: Folder already exists
)

echo.
echo Starting application...
echo.

python ecg_monitor_windows.py

echo.
echo Application closed
pause
