@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv || exit /b 1
)
set "PATH=%CD%\.venv\Scripts;%PATH%"
rem Faster-Whisper 1.2.1 passes metadata_errors to av.open, which fails with PyAV 19.1.
python -m pip install "yt-dlp[default]" "faster-whisper==1.2.1" "av==16.1.0" static-ffmpeg requests numpy pillow "soundfile==0.14.0" || exit /b 1
python -c "import static_ffmpeg;static_ffmpeg.add_paths();import subprocess;subprocess.run(['ffmpeg','-version'],check=True);subprocess.run(['ffprobe','-version'],check=True)" || exit /b 1
if /i "%~1"=="audio" (
  rem Retain built-in eSpeak fallback for words outside the English lexicon.
  python -m pip install "sherpa-onnx==1.13.8" "soundfile==0.14.0" "praat-parselmouth==0.4.7" onnxruntime || exit /b 1
  python setup_audio.py || exit /b 1
)
if /i "%~1"=="qwen" python -m pip install qwen-tts soundfile || exit /b 1
if /i "%~1"=="cosy08" (
  python -m pip install "onnx==1.22.0" "onnxruntime==1.32.0" || exit /b 1
  python setup_cosy08.py || exit /b 1
)
if /i "%~1"=="moss" (
  python -m pip install onnxruntime || exit /b 1
  python setup_moss.py || exit /b 1
)
python -m pip check || exit /b 1
call mycut.cmd doctor
