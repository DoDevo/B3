@echo off
REM B3 installer for Windows cmd users.
REM Runs the PowerShell installer and forwards any arguments, e.g.:
REM   install.bat -SkipSetup
REM   install.bat -Uninstall
REM With no arguments (double-clicked) it pauses so you can read the result;
REM with arguments it never pauses, so it is safe for scripts and CI.
setlocal
cd /d "%~dp0"
powershell -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "B3_EXIT=%ERRORLEVEL%"
if not "%B3_EXIT%"=="0" (
  echo.
  echo B3 installation did not finish. See the messages above.
  if "%~1"=="" pause
  exit /b %B3_EXIT%
)
echo Open a new terminal and type B3.
if "%~1"=="" pause
exit /b 0
