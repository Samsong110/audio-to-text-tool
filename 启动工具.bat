@echo off
cd /d "%~dp0"
set PY=C:\Users\%USERNAME%\AppData\Local\Programs\Python\Python310\python.exe
if not exist "%PY%" (
    echo [ERROR] Python not found: %PY%
    pause
    exit /b 1
)
"%PY%" main.py
if errorlevel 1 (
    echo.
    echo [ERROR] Program exited. Please screenshot and report.
    pause
)