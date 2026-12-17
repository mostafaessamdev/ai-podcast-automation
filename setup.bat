@echo off
chcp 65001 >nul
setlocal
echo === AI Podcast Studio - setup ===
where python >nul 2>nul || (echo [X] Python مش موجود. نزّله من python.org وفعّل Add to PATH & pause & exit /b 1)
if not exist .venv (python -m venv .venv)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || (echo [X] فشل تنصيب المكتبات & pause & exit /b 1)
if not exist assets\fonts\Cairo-Variable.ttf python tools\fetch_font.py
echo.
python tools\doctor.py
echo.
echo خلص. شغّل: run.bat "الموضوع"
pause
