@echo off
rem Control the Antigravity Telegram bridge daemon from cmd or an agent.
rem Usage: agy-telegram-bridge.cmd ^<start^|stop^|status^|logs^|setup^> [lines]
setlocal
set "ACTION=%~1"
if "%ACTION%"=="" set "ACTION=status"
set "LINES=%~2"
if "%LINES%"=="" set "LINES=50"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0agy-telegram-bridge.ps1" -Action "%ACTION%" -Lines "%LINES%"
exit /b %ERRORLEVEL%
