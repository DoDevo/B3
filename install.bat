@echo off
REM B3 installer for Windows cmd users.
REM This simply runs the PowerShell installer (install.ps1).
setlocal
cd /d "%~dp0"
powershell -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if errorlevel 1 (
  echo.
  echo B3 installation did not finish. See the messages above.
  pause
  exit /b 1
)
echo Open a new terminal and type B3.
pause
