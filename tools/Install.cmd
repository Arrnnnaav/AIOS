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
if exist "voice\hub" (
  echo Copying the speech model...
  robocopy "%~dp0voice\hub" "%USERPROFILE%\.cache\huggingface\hub" /E /XO /NJH /NJS /NDL /NFL /NP
  if errorlevel 8 echo The speech model could not be copied; Orbyn downloads it on first use.
)
if exist "voice\kws" (
  robocopy "%~dp0voice\kws" "%LOCALAPPDATA%\GhostCursor\kws" /E /XO /NJH /NJS /NDL /NFL /NP
  if errorlevel 8 echo The wake-word model could not be copied; Orbyn listens without it.
)
if exist "models\blobs" (
  echo Copying the local model, about 2.5 GB. This takes a few minutes...
  robocopy "%~dp0models" "%USERPROFILE%\.ollama\models" /E /XO /NJH /NJS /NDL /NFL /NP
  if errorlevel 8 (
    echo The local model could not be copied.
    pause
    exit /b 1
  )
)
if exist "OllamaSetup.exe" if not exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
  echo Installing Ollama, which runs the local model. This takes a few minutes...
  "%~dp0OllamaSetup.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
  if errorlevel 1 echo Ollama was not installed. Double-click OllamaSetup.exe in this folder.
)
echo.
echo Done. Orbyn is in the Start menu and on the desktop.
if not "%ORBYN_QUIET%"=="1" start "" "%LOCALAPPDATA%\Programs\Orbyn\Orbyn.exe"
if not "%ORBYN_QUIET%"=="1" pause
exit /b 0
