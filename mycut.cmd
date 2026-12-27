@echo off
setlocal
set "PYTHONUTF8=1"
set "PATH=%~dp0.venv\Scripts;%PATH%"
set "PATH=%~dp0tools;%PATH%;%~dp0.venv\Lib\site-packages\static_ffmpeg\bin\win32"
if /i "%~1"=="start" (
  pushd "%~dp0"
  codex -m gpt-6.2-sol -c "model_reasoning_effort='high'"
  popd
  exit /b
)
if /i "%~1"=="test" (
  python -X utf8 -m unittest discover -s "%~dp0." -p "test_*.py" -v
  exit /b
)
python -X utf8 "%~dp0mycut.py" %*
