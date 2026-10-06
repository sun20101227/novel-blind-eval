@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
where python >nul 2>nul
if not errorlevel 1 goto usepython
where py >nul 2>nul
if not errorlevel 1 goto usepy
echo Python 3 not found. Please install it from https://www.python.org/
goto end
:usepython
start "" http://localhost:8000/
python -B launcher.py
goto end
:usepy
start "" http://localhost:8000/
py -3 -B launcher.py
:end
pause
