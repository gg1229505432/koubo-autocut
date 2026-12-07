@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PY="
if exist "%~dp0python\python.exe" set PY="%~dp0python\python.exe"
if not defined PY py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY goto nopy
%PY% "%~dp0launch.py" %*
if errorlevel 1 pause
exit /b
:nopy
echo.
echo 没找到 Python。两种办法任选一种：
echo   1. 下载自带 Python 的懒人包（推荐）：https://github.com/gg1229505432/koubo-autocut/releases
echo   2. 自己安装 Python：打开 https://www.python.org/downloads/ 下载安装，
echo      安装时勾选 "Add python.exe to PATH"，装完重新双击这个文件。
echo.
pause
exit /b 1
