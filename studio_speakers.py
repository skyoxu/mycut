"""Local speaker clustering for clear, alternating speech with pauses."""
import subprocess

import numpy as np

from mycut import ROOT, require

# The same CAMPPlus encoder used to condition the local CosyVoice 3 sidecar.
MODEL = (ROOT / "tools/voicestudio/.data/engines/cosyvoice/CosyVoice"
         / "pretrained_models/Fun-CosyVoice3-0.5B/campplus.onnx")


def features(samples):
    """16 kHz, 25 ms frames, 10 ms hop, 80 log Mel bands and utterance mean subtraction."""
    frames = np.lib.stride_tricks.sliding_window_view(samples, 400)[::160]
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= .97 * frames[:, :-1]
    frames[:, 0] *= .03
    power = abs(np.fft.rfft(frames * (np.hanning(400)**.85), 512))**2
    bins = np.log1p(np.fft.rfftfreq(512, 1/16000)/700)
    edges = np.linspace(np.log1p(20/700), bins[-1], 82)
    filters = np.maximum(0, 1-abs(bins[:, None]-edges[None, 1:-1])/(edges[1]-edges[0]))
    logmel = np.log(np.maximum(power @ filters, 1.2e-7))
    return (logmel - logmel.mean(axis=0)).astype("float32")[None]


def cluster(vectors, count):
    """Cosine clustering. Label by first utterance, never assume a gender or identity."""
    require(len(vectors) >= count, "有效语句不足，请按说话人手动划段")
    x = np.stack(vectors)
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    require(np.isfinite(norms).all() and norms.min() > 0, "无效声纹，请检查原人声")
    x = x/norms
    selected = [int(np.argmax(x @ x.mean(axis=0)))]
    for _ in range(1,count):
        selected.append(int(np.argmin((x @ x[selected].T).max(axis=1))))
    centers = x[selected]
    for _ in range(25):
        labels = (x @ centers.T).argmax(axis=1)
        require(len(set(labels)) == count, "未检测到足够的说话人")
        means = np.stack([x[labels == n].mean(axis=0) for n in range(count)])
        updated = means / np.maximum(1e-8, np.linalg.norm(means, axis=1, keepdims=True))
        if np.allclose(updated, centers):
            break
        centers = updated
    scores = np.sort(x @ centers.T, axis=1)
    require(np.max((centers @ centers.T)-np.eye(count)) < .70
            and np.min(scores[:, -1]-scores[:, -2]) >= .06,
            "声音相近或存在不确定的发言，请核对后改用分段音色")
    order = {}
    return [order.setdefault(int(label), len(order)) for label in labels]


def identify(path, count):
    from faster_whisper.vad import get_speech_timestamps
    import onnxruntime as ort
    require(MODEL.is_file(), "需要配套的本机 CosyVoice 3 CAMPPlus 声纹模型")
    pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1",
                                   "-ar", "16000", "-f", "f32le", "-"])
    audio = np.frombuffer(pcm, dtype="<f4")
    spans = get_speech_timestamps(audio, min_silence_duration_ms=320, min_speech_duration_ms=140,
                                  speech_pad_ms=65, max_speech_duration_s=12)
    require(all(s["end"]-s["start"] >= 8000 for s in spans), "有过短发言，需手动复核说话人")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    model = ort.InferenceSession(str(MODEL), opts, providers=["CPUExecutionProvider"])
    name = model.get_inputs()[0].name
    vectors = []
    for span in spans:
        data = audio[span["start"]:span["end"]]
        vectors.append(model.run(None, {name:features(data)})[0].ravel())
    return [dict(start=s["start"]/16000, end=s["end"]/16000, speaker_id=f"speaker_{i}")
            for s,i in zip(spans,cluster(vectors, count))]
