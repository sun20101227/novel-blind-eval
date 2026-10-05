@echo off
rem Windows 一键启动盲评服务器。用法：双击，或 start_eval.bat --port 8765 --token 口令
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
where python >nul 2>nul || (echo 没找到 python，请先安装 Python 3.10+ & pause & exit /b 1)
python nbe.py serve %*
pause
