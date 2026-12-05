@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 双击 run.py 打开的是编辑器而不是运行时，改为双击本文件
where py >nul 2>nul
if %errorlevel%==0 (py -3 run.py) else (python run.py)
if errorlevel 1 pause
