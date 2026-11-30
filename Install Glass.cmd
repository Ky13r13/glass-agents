@echo off
setlocal
where py >nul 2>&1
if errorlevel 1 (
    echo Install Python Install Manager from python.org, then open Install Glass again.
    pause
    exit /b 1
)
py -3.13 -c "import sys" >nul 2>&1
if errorlevel 1 (
    py install 3.13
    if errorlevel 1 goto failed
)
py -3.13 "%~dp0scripts\install_windows.py"
if errorlevel 1 goto failed
pause
exit /b 0

:failed
echo Glass installation failed. Review the error above.
pause
exit /b 1
