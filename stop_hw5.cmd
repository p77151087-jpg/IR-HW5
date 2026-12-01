@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop_hw5.ps1"
if errorlevel 1 pause
