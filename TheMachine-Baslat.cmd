@echo off
setlocal
set "ROOT=%~dp0"
set "THEMACHINE_TTS_DIR=%ROOT%.tts"
set "EXE=%ROOT%dist\TheMachine\TheMachine.exe"
if exist "%EXE%" (
  start "" "%EXE%"
  exit /b 0
)
where py >nul 2>nul
if %errorlevel%==0 (
  start "" /D "%ROOT%" py -3 "%ROOT%machine_app.py"
  exit /b 0
)
echo TheMachine bulunamadi.
pause
