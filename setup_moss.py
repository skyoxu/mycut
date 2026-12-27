"""Install and verify the pinned MOSS runtime and models for MyCut."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from moss_tts import ASSETS, INSTALL, REFERENCE, dependencies_ready, ready
from mycut import read, require
from setup_audio import fetch


def install():
    for directory, group in read(ASSETS).items():
        for name, checksum in group["files"].items():
            path = INSTALL / directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            fetch(None, path, checksum, group["url"] + name)
    if not dependencies_ready():
        with tempfile.TemporaryDirectory(dir=INSTALL) as temp:
            deps = Path(temp) / "deps"
            subprocess.run([
                sys.executable, "-m", "pip", "install", "--target", str(deps),
                "--extra-index-url", "https://download.pytorch.org/whl/cpu",
                "torch==2.7.0+cpu", "torchaudio==2.7.0+cpu", "sentencepiece==0.2.3",
            ], check=True)
            require(not (INSTALL / "deps").exists(), "MOSS 依赖目录已存在且不完整，请另行备份后重新安装")
            os.rename(deps, INSTALL / "deps")
    require(ready(), "MOSS ONNX 安装未完成")
    print("MOSS-TTS-Nano ONNX CPU available")
    if not REFERENCE.is_file():
        print("Local Musheng reference missing:", REFERENCE)


if __name__ == "__main__":
    install()
