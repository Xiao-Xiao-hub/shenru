@echo off
setlocal
chcp 65001 >nul
"%~dp0runtime\python\python.exe" -E -s -X utf8 "%~dp0launcher.py" start
if errorlevel 1 (
    if not "%SHENRU_NO_BROWSER%"=="1" pause
    exit /b 1
)
exit /b 0
