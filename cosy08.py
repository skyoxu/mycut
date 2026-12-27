"""Offline CosyVoice 3 08. All model inputs come from audio, never from captions."""

import subprocess
import time

import numpy as np
import soundfile as sf
from numpy.lib.stride_tricks import sliding_window_view as windows

import female07
from jobstate import key
from mycut import ROOT, digest, require
from setup_cosy08 import DEST, FILES

ENGINE = "cosy08"
FILTERS = ROOT / "cosy08_filters.npz"
FILTER_HASH = "52c47cb3bdeeb6f5d55fd4df336a2234653ff2102daef22ce5917147d23f6d42"
STAGE = "CosyVoice 3 · 08 高质量换声"


def ready():
    from importlib.util import find_spec

    return bool(
        find_spec("onnxruntime")
        and FILTERS.is_file()
        and female07.REFERENCE.is_file()
        and all((DEST / f).is_file() for f in FILES)
    )


def resample(x, src, dst):
    if src == dst:
        return x
    data = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "f32le",
            "-ar",
            str(src),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-ar",
            str(dst),
            "-f",
            "f32le",
            "pipe:1",
        ],
        input=np.asarray(x, dtype="<f4").tobytes(),
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    return np.frombuffer(data, dtype="<f4")


class Converter:
    def __init__(self):
        import onnxruntime as rt

        require(
            digest(FILTERS) == FILTER_HASH,
            "08 声学滤波器校验失败，请恢复 cosy08_filters.npz",
        )
        for name, expected in FILES.items():
            require(
                digest(DEST / name) == expected,
                f"08 模型校验失败 {name}，请检查 setup.cmd cosy08",
            )
        rt.set_seed(1986)

        def sess(name):
            opt = rt.SessionOptions()
            opt.intra_op_num_threads = 4
            opt.inter_op_num_threads = 1
            opt.add_session_config_entry("session.intra_op.allow_spinning", "0")
            opt.add_session_config_entry("session.inter_op.allow_spinning", "0")
            return rt.InferenceSession(
                str(DEST / name), sess_options=opt, providers=["CPUExecutionProvider"]
            )

        with np.load(FILTERS, allow_pickle=False) as bank:
            self.banks = dict(bank)
        self.speech = sess("speech_tokenizer_v3.onnx")
        self.flow = sess("flow_08.onnx")
        self.hift = sess("hift.onnx")
        target, sr = sf.read(female07.REFERENCE, dtype="float32")
        require(
            sr == 24000 and target.ndim == 1 and 24000 <= len(target) <= 720000,
            "需要 24 kHz 单声道 07 参考录音",
        )
        ref16 = self._resample(target)
        self.prompt = {
            "prompt_token": self._token(ref16).astype("int32"),
            "prompt_feat": self._mel(target),
            "embedding": self._spk(ref16, sess("campplus.onnx")),
        }

    def _resample(self, x):
        w = int(self.banks["width"])
        sl = windows(np.pad(x, (w, w + 3)), 2 * w + 3)[::3]
        return (sl @ self.banks["resample"].T).ravel()[: (2 * len(x) + 2) // 3]

    def _token(self, x):
        frames = windows(np.pad(x, 200, mode="reflect"), 400)[::160][:-1]
        mags = abs(np.fft.rfft(frames * self.banks["whann"], axis=-1)) ** 2
        ms = np.log10(
            np.maximum(self.banks["whisper"] @ mags.astype("float32").T, 1e-10)
        )
        log = ((np.maximum(ms, ms.max() - 8.0) + 4.0) / 4.0)[None]
        names = [z.name for z in self.speech.get_inputs()]
        return self.speech.run(
            None,
            {
                names[0]: log.astype("float32"),
                names[1]: np.array([log.shape[-1]], "int32"),
            },
        )[0].reshape(1, -1)

    def _spk(self, x, speaker):
        frames = windows(x, 400)[::160]
        frames = frames - frames.mean(1, keepdims=True)
        frames = (
            frames - 0.97 * np.pad(frames, ((0, 0), (1, 0)), mode="edge")[:, :-1]
        ) * self.banks["kpow"]
        pow2 = abs(np.fft.rfft(frames, n=512, axis=-1)) ** 2
        fb = np.log(
            np.maximum(
                pow2[:, :256].astype("float32") @ self.banks["kaldi"].T,
                np.finfo(np.float32).eps,
            )
        )
        fb -= fb.mean(axis=0)
        return speaker.run(None, {speaker.get_inputs()[0].name: fb[None]})[0].reshape(
            1, -1
        )

    def _mel(self, x):
        frames = windows(np.pad(x, 720, mode="reflect"), 1920)[::480]
        mags = np.sqrt(
            abs(np.fft.rfft(frames * self.banks["mhann"], axis=-1)) ** 2 + 1e-9
        )
        return np.log(np.maximum(mags.astype("float32") @ self.banks["mel"].T, 1e-5))[
            None
        ]

    def infer(self, x):
        token = self._token(self._resample(x)).astype("int64")
        mel = self.flow.run(None, dict(self.prompt, token=token))[0]
        y = self.hift.run(None, {"speech_feat": mel})[0].reshape(-1)
        require(
            np.isfinite(y).all() and abs(len(x) - len(y)) <= 2400,
            "08 输出长度或波形异常",
        )
        return y


def convert_track(job, vocal, chapters, log):
    from studio_conversion import ranges, read_part, write_track

    require(
        ready(),
        "缺少 08 模型或 07 参考音色，请运行 setup.cmd cosy08 并检查 voices/zh-female-07.flac",
    )
    import onnxruntime as rt

    spans = [[*s["audio_span"], "07"] for c in chapters for s in c["segments"]]
    rows = ranges(spans, [])
    ref = digest(female07.REFERENCE)
    cache = key("cosy08-u8-v1", digest(vocal), FILES, FILTER_HASH, ref, rt.__version__)
    base = job / "cosy08" / cache[:24]
    model = None
    timing = {"load_s": 0.0, "inference_s": 0.0}

    def render(src, a, b, voice):
        nonlocal model
        x = read_part(src, a, b)
        target = (b - a) * 48
        if np.max(np.abs(x)) < 0.0001:
            return np.zeros(target, dtype="float32")
        if model is None:
            start = time.monotonic()
            log.log("加载本地 CosyVoice 3 ONNX INT8 4 步 · 07 参考音色")
            model = Converter()
            timing["load_s"] = round(time.monotonic() - start, 3)
        start = time.monotonic()
        x = resample(x, src.samplerate, 24000)
        if len(x) < 19200:
            x = np.pad(x, (0, 19200 - len(x)))
        y = resample(model.infer(x), 24000, 48000)
        timing["inference_s"] += time.monotonic() - start
        y = np.pad(y[:target], (0, max(0, target - len(y))))
        peak = float(np.max(np.abs(y)))
        return y / max(1.0, peak / 0.98)

    folder = base / key(rows)[:24]
    stats = {
        "engine": ENGINE,
        "steps": 4,
        "reference": "07",
        "reference_sha256": ref,
        "precision": "U8/U8",
        "speakers": 1,
    }
    result = write_track(base, folder, vocal, rows, render, log, STAGE, "cosy08", stats)
    timing["inference_s"] = round(timing["inference_s"], 3)
    log.data["cosy08_timing"] = timing
    return result
