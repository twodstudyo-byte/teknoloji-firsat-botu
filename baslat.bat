@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist logs mkdir logs
echo Bot baslatiliyor...
python telegram_bot.py
pause
