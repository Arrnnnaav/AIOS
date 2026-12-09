@echo off
rem Removes Orbyn for this Windows account. Your Brain and settings stay.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-Orbyn.ps1" -Uninstall
set RESULT=%errorlevel%
if not "%ORBYN_QUIET%"=="1" pause
exit /b %RESULT%
