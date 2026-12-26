@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONDONTWRITEBYTECODE=1
start "" http://127.0.0.1:7880
python review.py
pause
