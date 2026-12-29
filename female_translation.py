"""MyCut local female narration for Japanese and English sources."""

import os
import subprocess
import tempfile
from pathlib import Path

from mycut import ROOT, digest, require

VERSION = "zh-female-translation-v1"
# The same presets and input rates as the local auditions. Pitch and rate
# move together, preserving a light, quick delivery in short reaction shots.
VOICES = {
    "anime10": (39, 24000, "10 元气女主"),
    "clear": (54, 25800, "01 清亮解说"),
    "lively": (52, 28600, "02 轻快俏皮"),
    "steady": (55, 25000, "03 平稳叙述"),
}
DEFAULT = "anime10"
GUIDE = (
    "中文女声译配只处理日语或英语原声。听开头和中段，以实际旁白为准，不能依据文件语言标签、片名或翻译字幕猜测。"
    "原声日语填 source_language=ja，英语填 en。填 language=zh、voice_gender=female、voice_engine=auto，"
    "按语义分段填写中文 lines，校对专名和双人问答。日英译中默认使用原版 10 元气女主，省略 speaker。"
    "新任务原版10默认C版轻键盘配乐，旁白段用 music，保留原配乐时显式设 anime10_mix=source，静音用 mute，原声转场用 original。"
    "字幕随中文配音烧录，若源片已有硬字幕，检查单行和双行的边界后用 replace_caption_px 或 caption_box 覆盖。"
    "有 companion_image 时逐处翻译同名图片文字，用 mycut.cmd cover 生成任务目录的 cover.zh.png，"
    "保留原始尺寸、构图、文字位置、字重、渐变、描边和阴影，逐处复核。不得把原图直接当译图交付。"
)


def anime10(samples, text):
    import numpy as np
    import parselmouth as pm
    from parselmouth.praat import call
    sound = pm.Sound(samples, 24000)
    hz = sound.to_pitch(.01, 120, 580).selected_array["frequency"]
    voiced = hz[hz > 0]
    if not voiced.size:
        return samples
    accent = 1.06 if text.endswith(("！", "!")) else 1.04 if text.endswith(("？", "?")) else 1.
    target = float(np.clip(np.median(voiced) * 1.045 * accent, 222, 380))
    result = call(sound, "Change gender", 115, 590, 1.086, target, 1.12, 1/1.16)
    return result.values[0].astype("float32")


def voice_filter(name):
    if name == "anime10":
        return ("asetrate=24000,highpass=f=125,equalizer=f=2700:t=q:w=1:g=1.8,"
                "acompressor=threshold=.11:ratio=2:attack=4:release=75,"
                "loudnorm=I=-17:TP=-1.8:LRA=7,aresample=24000")
    rate = VOICES[name][1]
    return (
        f"asetrate={rate},aresample=24000,highpass=f=140,"
        "equalizer=f=1800:t=q:w=1.3:g=1.6,"
        "acompressor=threshold=0.1:ratio=2.2:attack=8:release=80:makeup=1.2"
    )


def detect(src, duration_ms):
    """Use speech from several places, independent of container language tags."""
    import numpy as np
    from faster_whisper import WhisperModel

    length = duration_ms / 1000
    samples = []
    for pos in [0] if length <= 30 else [0.03, 0.38, 0.72]:
        samples.append(
            np.frombuffer(
                subprocess.check_output(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-nostdin",
                        "-ss",
                        str(length * pos),
                        "-i",
                        str(src),
                        "-t",
                        "30" if length <= 30 else "10",
                        "-map",
                        "0:a:0",
                        "-vn",
                        "-ar",
                        "16000",
                        "-ac",
                        "1",
                        "-f",
                        "f32le",
                        "-",
                    ]
                ),
                dtype="<f4",
            )
        )
    model = WhisperModel(
        "small", device="cpu", compute_type="int8", cpu_threads=3, local_files_only=True
    )
    lang, confidence, _ = model.detect_language(audio=np.concatenate(samples))
    return {"language": lang, "confidence": round(float(confidence), 4)}


def companion(src):
    path = Path(src)
    for suffix in (".jpg", ".jpeg", ".png", ".webp"):
        candidate = path.with_suffix(suffix)
        if candidate.is_file():
            return {"source": str(candidate), "sha256": digest(candidate)}
    return None


def render_cover(args):
    """Only compile the project renderer. Source text and layout are data."""
    source, layout, output = (
        p.resolve() for p in (args.image, args.layout, args.output)
    )
    require(source.is_file() and layout.is_file(), "缺少封面图片或排版文件")
    require(
        output.suffix.lower() == ".png" and not output.exists(),
        "请使用新的 PNG 输出路径",
    )
    compiler = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    )
    require(compiler.is_file(), "缺少本机 .NET Framework C# 编译器")
    rows = []
    for line in layout.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        fields = line.split(maxsplit=5)
        require(
            len(fields) == 6
            and fields[0]
            in (
                "mask",
                "yellow",
                "white",
                "red",
                "inverse",
                "notice",
                "serif",
                "serifRed",
            ),
            "检查封面文字样式和坐标",
        )
        x, y, w, h = map(int, fields[1:5])
        require(
            max(abs(x), abs(y), w, h) <= 20000 and min(w, h) > 0, "检查封面排版尺寸"
        )
        if fields[0] == "mask":
            require(0 <= int(fields[5]) <= min(w, h) // 2, "检查文字修复范围的圆角")
        rows.append(" ".join(fields))
    require(any(not line.startswith("mask ") for line in rows), "封面没有中文排版内容")
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        folder = Path(tmp)
        plan = folder / "layout.txt"
        plan.write_text("\n".join(rows), encoding="utf8")
        subprocess.run(
            [
                compiler,
                "/nologo",
                "/optimize+",
                "/out:cover.exe",
                ROOT / "cover_text.cs",
            ],
            cwd=folder,
            check=True,
        )
        result = folder / "localized.png"
        subprocess.run(
            [folder / "cover.exe", source, plan, result], cwd=folder, check=True
        )
        result.rename(output)
    print("中文封面", output)


def translated_cover(job, info, edit):
    from PIL import Image

    image = info.get("companion_image")
    if not (
        image
        and edit.get("language") == "zh"
        and edit.get("voice_gender") == "female"
        and (info.get("language") or edit.get("source_language")) in ("en", "ja")
    ):
        return None
    src = Path(image["source"])
    path = job / "cover.zh.png"
    require(
        src.is_file() and digest(src) == image["sha256"],
        "同名原图已变更，请核对后重新准备任务",
    )
    require(path.is_file(), "请先在任务目录制作同名图片的中文版 cover.zh.png")
    with Image.open(src) as original, Image.open(path) as localized:
        require(
            localized.format == "PNG" and localized.size == original.size,
            "中文版封面须为原尺寸 PNG",
        )
        require(
            localized.convert("RGB").tobytes() != original.convert("RGB").tobytes(),
            "封面仍为原图，请逐处翻译并复核文字",
        )
    return path
