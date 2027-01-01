@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if not errorlevel 1 (
  py -3 -B app.py %*
  goto :done
)

where python >nul 2>nul
if not errorlevel 1 (
  python -B app.py %*
  goto :done
)

echo.
echo Python 3.9 or newer is required.
echo Download: https://www.python.org/downloads/
echo During installation, check "Add python.exe to PATH".
echo After installing, double-click start.bat again.
echo.
pause
exit /b 1

:done
if errorlevel 1 pause
endlocal
