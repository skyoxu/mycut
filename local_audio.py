"""CPU speech synthesis and music separation using project-local ONNX models."""
from pathlib import Path
import tempfile
from mycut import ROOT, ff, require, write


UVR = ROOT / "tools" / "UVR_MDXNET_9482.onnx"
KOKORO = ROOT / "tools" / "kokoro-int8-multi-lang-v1_1"
DEFAULT_SPEAKER = {"zh": 58, "en": 2}


def kokoro(lang, speaker, threads=4, speed=1.0):
    import sherpa_onnx as so
    require((KOKORO / "model.int8.onnx").is_file(), "Run setup.cmd audio first")
    sid = int(speaker) if speaker is not None else DEFAULT_SPEAKER[lang]
    require(0 <= sid <= 102, "Kokoro speaker ID must be 0..102")
    def paths(*names):
        return ",".join(str(KOKORO / name) for name in names)
    model = so.OfflineTtsKokoroModelConfig(
        model=paths("model.int8.onnx"), voices=paths("voices.bin"), tokens=paths("tokens.txt"),
        # The US eSpeak backend emits ɚ, absent from this bilingual model's token table.
        lang="en", data_dir=paths("espeak-ng-data"),
        lexicon=paths("lexicon-gb-en.txt", "lexicon-zh.txt"))
    config = so.OfflineTtsConfig(
        model=so.OfflineTtsModelConfig(kokoro=model, num_threads=threads, provider="cpu"),
        rule_fsts=paths("phone-zh.fst", "date-zh.fst", "number-zh.fst") if lang == "zh" else "")
    require(config.validate(), "Invalid Kokoro model files")
    engine = so.OfflineTts(config)

    def generate(text):
        audio = engine.generate(" ".join(text.split()), sid=sid, speed=speed)
        require(len(audio.samples), "No speech generated for subtitle")
        return audio.samples, audio.sample_rate
    return generate


def separate(movie, out):
    import numpy as np
    import sherpa_onnx as so
    import soundfile as sf
    require(UVR.is_file(), "Run setup.cmd audio first")
    config = so.OfflineSourceSeparationConfig(model=so.OfflineSourceSeparationModelConfig(
        uvr=so.OfflineSourceSeparationUvrModelConfig(model=str(UVR)), num_threads=4, provider="cpu"))
    require(config.validate(), "Invalid UVR config")
    engine = so.OfflineSourceSeparation(config)
    rate = 44100
    # Extra context on both sides avoids feeding abrupt block boundaries into UVR.
    block, margin = 30*rate, 2*rate
    with tempfile.TemporaryDirectory(dir=out) as temp:
        mix = Path(temp) / "mix.wav"
        ff("-i", movie, "-map", "0:a:0", "-ac", 2, "-ar", rate, "-rf64", "auto", mix)
        with (sf.SoundFile(mix) as stream,
              sf.SoundFile(out/"vocals.wav", "w", rate, 2, format="WAVEX") as vocal,
              sf.SoundFile(out/"instrumental.wav", "w", rate, 2, format="WAVEX") as bg):
            total = len(stream)
            require(total > 0, "Empty input audio")
            for start in range(0, total, block):
                left = max(0, start - margin)
                end = min(total, start + block)
                stream.seek(left)
                data = stream.read(end + margin - left, dtype="float32")
                result = engine.process(sample_rate=rate, samples=np.ascontiguousarray(data.T))
                require(result.sample_rate == rate and len(result.stems) == 2, "Unexpected UVR output")
                for stem, target in zip(result.stems, (vocal, bg)):
                    chunk = stem.data.T[start-left:end-left]
                    require(len(chunk) == end-start and np.isfinite(chunk).all(), "Invalid stem samples")
                    target.write(chunk)
                print(f"UVR {end / rate:.1f}/{total / rate:.1f} s", flush=True)
    write(out/"report.json", {"source": str(movie), "model": UVR.name,
                              "sample_rate": rate, "frames": total, "channels": 2})
