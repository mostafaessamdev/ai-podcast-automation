@echo off
chcp 65001 >nul
setlocal
if not exist .venv (echo شغّل setup.bat الأول & pause & exit /b 1)
call .venv\Scripts\activate.bat
python podcast.py %*
