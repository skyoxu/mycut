"""Download and verify project-local CPU models."""
import json
from pathlib import Path
import tarfile
import tempfile
import requests
from mycut import digest
from local_audio import KOKORO, UVR


def fetch(group, path, expected, url=None):
    if path.exists():
        if digest(path) != expected:
            raise ValueError(f"Unexpected checksum, retained existing file: {path}")
        return
    url = url or f"https://github.com/k2-fsa/sherpa-onnx/releases/download/{group}/{path.name}"
    print("Downloading", path.name, flush=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        part = Path(tmp)/path.name
        with requests.get(url, stream=True, timeout=(15,120)) as r, part.open("xb") as stream:
            r.raise_for_status()
            for chunk in r.iter_content(1024*1024):
                stream.write(chunk)
        if digest(part) != expected:
            raise ValueError("Unexpected checksum for " + path.name)
        part.rename(path)


def install_fast_models():
    root=Path(__file__).resolve().parent
    for directory,model in json.loads((root/"models05.json").read_text(encoding="utf8")).items():
        url=f"https://huggingface.co/{model['repo']}/resolve/{model['revision']}/"
        for name,checksum in model["files"].items():
            path=root/"tools"/directory/name
            path.parent.mkdir(parents=True,exist_ok=True)
            fetch(None,path,checksum,url+name)


if __name__ == "__main__":
    UVR.parent.mkdir(exist_ok=True)
    from music import MODEL, MODEL_HASH
    url = "https://huggingface.co/mydubber-org/yamnet-onnx/resolve/fc1697c7001385c7aead5a7411cf0474a4812a5d/"
    fetch(None, MODEL, MODEL_HASH, url+"yamnet.onnx")
    fetch(None, MODEL.with_suffix(".LICENSE"), "4f10acc209addacfad28293315c74c4cd648f771ee1263a748f1781d1e0265e4",url+"LICENSE")
    fetch("source-separation-models", UVR,
          "9d78f8566fa8198065214ab628be1de966a500c57786695aa4b13e2b27a7727d")
    archive = KOKORO.with_name(KOKORO.name + ".tar.bz2")
    fetch("tts-models", archive,
          "259c9c8bc906d6078e4e0570421885dabb68b539c2f970fcbb890a58eeaf3e9c")
    if not KOKORO.exists():
        with tempfile.TemporaryDirectory(dir=archive.parent) as temp:
            with tarfile.open(archive) as f:
                f.extractall(temp, filter="data")
            (Path(temp)/KOKORO.name).rename(KOKORO)
    if not (KOKORO/"espeak-ng-data").is_dir():
        raise ValueError("Missing eSpeak phoneme data")
    install_fast_models()
    for name in ("model.int8.onnx","voices.bin","tokens.txt","lexicon-gb-en.txt","lexicon-zh.txt",
                 "date-zh.fst","number-zh.fst","phone-zh.fst"):
        if not (KOKORO/name).is_file():
            raise ValueError("Missing Kokoro asset: " + name)
    print("CPU audio models available")
