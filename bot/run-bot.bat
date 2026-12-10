@echo off
setlocal
rem 静默启动（pythonw，无黑框）+ 守护重启。
rem 注意：不要用 DSH 的后台任务启动它，那会阻塞 DSH 自己的重启。

cd /d "%~dp0"

rem 可选 conda（不再写死路径）：设 BOT_CONDA_ROOT + BOT_CONDA_ENV 才激活，例如
rem   set BOT_CONDA_ROOT=D:\anaconda3
rem   set BOT_CONDA_ENV=ChatClone-BotPy
if defined BOT_CONDA_ROOT if defined BOT_CONDA_ENV (
  call "%BOT_CONDA_ROOT%\Scripts\activate.bat" "%BOT_CONDA_ROOT%" >nul 2>&1
  call conda activate %BOT_CONDA_ENV% >nul 2>&1
)

rem 解释器探测顺序：BOT_PYTHONW 覆盖 -> 安装器同级 venv -> conda 环境根 -> PATH 上的 pythonw。
rem 旧写法 if exist "pythonw.exe" 查的是 bot 目录，永远 false，导致总走 python 弹黑框。
set "PYW="
set "PY="
if defined BOT_PYTHONW if exist "%BOT_PYTHONW%" set "PYW=%BOT_PYTHONW%"
if not defined PYW if exist "%~dp0..\venv\Scripts\pythonw.exe" set "PYW=%~dp0..\venv\Scripts\pythonw.exe"
if not defined PYW if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\pythonw.exe" set "PYW=%CONDA_PREFIX%\pythonw.exe"
if not defined PYW for /f "delims=" %%I in ('where pythonw.exe 2^>nul') do if not defined PYW set "PYW=%%I"
if defined PYW (
  start "" "%PYW%" -u main.py --supervise
  goto :started
)

rem 没有 pythonw 才退回 python（会有控制台窗口）
if defined BOT_PYTHON if exist "%BOT_PYTHON%" set "PY=%BOT_PYTHON%"
if not defined PY for /f "delims=" %%I in ('where python.exe 2^>nul') do if not defined PY set "PY=%%I"
if not defined PY (
  echo [FAIL] pythonw.exe / python.exe not found. Set BOT_PYTHONW or add Python to PATH.
  pause
  exit /b 1
)
start "" "%PY%" -u main.py --supervise

:started
echo [ok] started in background. Settings: DSH sidebar -^> QQ bot
timeout /t 2 >nul
exit /b 0
