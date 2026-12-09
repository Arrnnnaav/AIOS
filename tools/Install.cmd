@echo off
rem Installs Orbyn for this Windows account. No administrator rights needed.
setlocal
cd /d "%~dp0"
if not exist "Orbyn\Orbyn.exe" (
  echo Unzip the whole folder first, then run Install.cmd from inside it.
  pause
  exit /b 1
)
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-Orbyn.ps1" -SourceDir "%~dp0Orbyn"
if errorlevel 1 (
  echo.
  echo Orbyn was not installed. The reason is above.
  pause
  exit /b 1
)
if exist "models\blobs" (
  echo Copying the local model...
  robocopy "%~dp0models" "%USERPROFILE%\.ollama\models" /E /XO /NJH /NJS /NDL /NP
  if errorlevel 8 (
    echo The local model could not be copied.
    pause
    exit /b 1
  )
  if exist "OllamaSetup.exe" echo Now run OllamaSetup.exe in this folder.
)
echo.
echo Done. Open Orbyn from the Start menu or the desktop.
if not "%ORBYN_QUIET%"=="1" pause
exit /b 0
