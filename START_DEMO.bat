@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
rem After an update from the admin page the program exits with code 3; the loop below restarts it.
set NOVEL_BLIND_EVAL_SUPERVISED=1
set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY (where py >nul 2>nul && set "PY=py -3")
if not defined PY (
  echo Python 3 not found. Please install it from https://www.python.org/
  goto end
)
start "" http://localhost:8000/
:run
%PY% run.py --demo
if %errorlevel%==3 goto run
:end
pause
