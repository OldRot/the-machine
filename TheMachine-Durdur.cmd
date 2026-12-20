@echo off
net stop TheMachine >nul 2>nul
taskkill /IM TheMachine.exe /F >nul 2>nul
echo TheMachine durduruldu (servis ve/veya exe).
