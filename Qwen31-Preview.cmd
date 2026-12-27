@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" -X utf8 qwen31_preview.py
if errorlevel 1 pause
