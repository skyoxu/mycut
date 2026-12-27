"""Local MOSS-TTS-Nano ONNX narration for MyCut."""
from importlib.metadata import version
from importlib.util import find_spec
import subprocess
import sys

from jobstate import key
from mycut import ROOT, digest, read, require


INSTALL = ROOT / "tools" / "moss-tts-nano"
ASSETS = ROOT / "moss_assets.json"
REFERENCE = ROOT / "voices" / "zh-male-musheng04.wav"
ENGINE = "moss"
EN_ZH_DEFAULT = "moss_musheng"
DEFAULT_SPEAKER = "musheng04"
SPEAKERS = {
    DEFAULT_SPEAKER: "04 暮声·惊恐",
    "Weiguo": "Weiguo（说书）",
    "Junhao": "Junhao",
}
FRAMES = 270


def asset_paths():
    for directory, group in read(ASSETS).items():
        for name in group["files"]:
            yield INSTALL / directory / name


def dependencies_ready():
    return all((INSTALL / "deps" / lib / "__init__.py").is_file()
               for lib in ("torch", "torchaudio", "sentencepiece"))


def ready():
    return dependencies_ready() and find_spec("onnxruntime") is not None and all(
        path.is_file() for path in asset_paths()
    )


def profile(speaker):
    hashes = [digest(path) for path in asset_paths()]
    deps = INSTALL / "deps"
    dependencies = sorted(path.name for path in deps.glob("*.dist-info"))
    reference = digest(REFERENCE) if speaker == DEFAULT_SPEAKER else None
    return key("moss-nano-cpu-v1", version("onnxruntime"), hashes, dependencies, speaker, reference)


class MossVoice:
    def __init__(self, speaker, *, threads=4):
        require(ready(), "缺少本地 MOSS-TTS-Nano ONNX，请运行 setup.cmd moss")
        require(speaker in SPEAKERS, "MOSS 音色可选 musheng04、Weiguo 或 Junhao")
        reference = REFERENCE if speaker == DEFAULT_SPEAKER else None
        if reference:
            require(reference.is_file(), "缺少本地暮声参考录音 voices/zh-male-musheng04.wav")
        # Only the narration worker loads the pinned runtime and its isolated dependencies.
        sys.path[:0] = [str(INSTALL / "runtime"), str(INSTALL / "deps")]
        from onnx_tts_runtime import OnnxTtsRuntime

        self.speaker = speaker
        self.model = OnnxTtsRuntime(
            model_dir=INSTALL / "models", thread_count=threads, max_new_frames=FRAMES,
            execution_provider="cpu", output_dir=INSTALL,
        )
        self.prompt = self.model.resolve_prompt_audio_codes(
            voice=None if reference else speaker, prompt_audio_path=reference,
        )
        self.rate = int(self.model.codec_meta["codec_config"]["sample_rate"])

    def __call__(self, text):
        import numpy as np

        prepared = self.model.prepare_synthesis_text(
            text=text, voice=self.speaker, enable_wetext=False, enable_normalize_tts_text=True,
        )["text"]
        chunks = self.model.split_voice_clone_text(prepared, max_tokens=75)
        require(chunks, "MOSS 台词为空")
        parts = []
        for index, chunk in enumerate(chunks, 1):
            for seed in (771, 1937, 3452):
                self.model.rng = np.random.default_rng(seed + index)
                result = self.model.synthesize_single_chunk(
                    text=chunk, prompt_audio_codes=self.prompt, streaming=False,
                )
                wave = np.asarray(result["waveform"], dtype=np.float32)
                if (0 < len(result["generated_frames"]) < FRAMES and wave.size
                        and np.isfinite(wave).all() and np.max(np.abs(wave)) > .005):
                    break
            else:
                raise ValueError("MOSS 台词未正常结束或无有效人声，请在句间拆分：" + chunk[:36])
            parts.append(wave.mean(axis=1))
            if index < len(chunks):
                pause = self.model.estimate_voice_clone_inter_chunk_pause_seconds(chunk)
                parts.append(np.zeros(round(self.rate * pause), dtype=np.float32))
        mono = np.concatenate(parts)
        raw = subprocess.check_output(
            ["ffmpeg", "-nostdin", "-v", "error", "-f", "f32le", "-ac", "1", "-ar", str(self.rate),
             "-i", "-", "-ar", "24000", "-f", "f32le", "-"],
            input=mono.astype("<f4", copy=False).tobytes(),
        )
        return np.frombuffer(raw, dtype="<f4"), 24000
