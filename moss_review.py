"""Offline paragraph verification for English to Chinese MOSS narration."""
from difflib import SequenceMatcher
from importlib.metadata import version
import re
import time
import unicodedata

from jobstate import atomic, key
from mycut import digest, read, require
import narration

REVISION = "zh-check-2"
_recognizer = None
_loaded_voice = None


def number(match):
    token = match.group().replace("两","二").replace("〇","零")
    digits = "零一二三四五六七八九"
    if all(c in digits for c in token):
        return "".join(str(digits.index(c)) for c in token)
    total = group = digit = 0
    for c in token:
        if c in digits:
            digit = digits.index(c)
        elif c in "十百千":
            group += (digit or 1) * {"十":10,"百":100,"千":1000}[c]
            digit = 0
        else:
            total += (group+digit) * (10000 if c=="万" else 100000000)
            group = digit = 0
    return str(total+group+digit)


def normalized(text):
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[零〇一二两三四五六七八九十百千万亿]+", number, text)
    return "".join(c for c in text if c.isalnum())


def compare(text, transcript):
    expected, actual = normalized(text), normalized(transcript)
    match = SequenceMatcher(None, expected, actual, autojunk=False)
    gaps = []
    for op, a, b, x, y in match.get_opcodes():
        if op == "equal":
            continue
        left, right = expected[a:b], actual[x:y]
        if (b-a >= 9 or y-x >= 10 or
                (b-a >= 6 and y-x <= 1 and (a == 0 or b == len(expected))) or
                (b-a >= 5 and x == y and b-a >= len(expected)*.35)):
            gaps.append([left, right])
    score = round(match.ratio(), 3)
    ok = bool(actual) and not gaps and (score >= .55 or (len(expected) < 8 and score > 0))
    return dict(ok=ok, score=score, gaps=gaps, transcript=transcript)


def split(text):
    """Prefer whole sentences, then clauses. Never change spoken text."""
    cuts = [m.end() for m in re.finditer(r'[。！？；!?…]+[”」』"]*', text)]
    if not any(5 <= n <= len(text)-5 for n in cuts):
        cuts = [m.end() for m in re.finditer(r'[，、：,;:]', text)]
    cuts = [n for n in cuts if 4 <= n <= len(text)-4]
    if not cuts:
        return []
    mid = min(cuts, key=lambda n: abs(len(text)-2*n))
    return [text[:mid], text[mid:]]


def recognize(path, beam):
    global _recognizer
    if _recognizer is None:
        from faster_whisper import WhisperModel
        try:
            _recognizer = WhisperModel("small", local_files_only=True, device="cpu",
                                       compute_type="int8", cpu_threads=3)
        except (OSError, ValueError) as exc:
            raise ValueError("MOSS 回转写需要本地多语 Whisper small，未能加载") from exc
    result, _ = _recognizer.transcribe(str(path), language="zh", beam_size=beam,
        temperature=0, condition_on_previous_text=False, repetition_penalty=1.05,
        initial_prompt="以下是简体中文有声书。" if beam == 1 else None)
    return "".join(s.text for s in result)


def location(model, text):
    raw = narration.cache_file(model, text)
    return raw.parent/"checked"/key(REVISION, version("faster-whisper"), model, text)


def cached(model, text):
    base = location(model, text)
    try:
        report = read(base.with_suffix(".json"))
        path = base.with_suffix(".wav") if report["repaired"] else narration.cache_file(model, text)
        if (report["text"] == text and report["ok"] is True and report["id"] == base.name
                and narration.valid(path) and digest(path) == report["sha256"]):
            return path, report
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def verify(opts, model, text, depth=0):
    """One worker owns both local models. Child checks survive interrupted retries."""
    global _loaded_voice
    hit = cached(model, text)
    if hit:
        return hit[0], hit[1], True
    raw = narration.cache_file(model, text)
    base = location(model, text)
    base.parent.mkdir(parents=True, exist_ok=True)
    report = dict(id=base.name, text=text, ok=False, repaired=False, children=[],
                  synthesis_s=0., recognition_s=0.)
    failure = None
    if not narration.valid(raw):
        start = time.monotonic()
        if _loaded_voice != model:
            narration.init_engine(opts)
            _loaded_voice = model
        try:
            narration.generate(text, raw)
        except ValueError as exc:
            if not str(exc).startswith(("MOSS 台词未正常结束", "无效配音")):
                raise
            failure = str(exc)
        report["synthesis_s"] = round(time.monotonic()-start, 3)
    if failure:
        check = dict(ok=False, error=failure)
    else:
        start = time.monotonic()
        check = compare(text, recognize(raw, 1))
        # A second decoding pass cannot recover a long sentence from a tiny clip.
        import soundfile as sf
        if not check["ok"] and len(normalized(text)) <= sf.info(raw).duration * 9:
            second = compare(text, recognize(raw, 3))
            if second["ok"] or second["score"] > check["score"]:
                check = second
        report["recognition_s"] = round(time.monotonic()-start, 3)
    report["check"] = check
    path = raw
    if not check["ok"]:
        parts = split(text) if depth < 3 else []
        atomic(base.with_suffix(".failed.json"), report)
        require(parts, f"MOSS 回转写仍有异常，请核对「{text[:36]}」及 {base}.failed.json")
        import numpy as np
        import soundfile as sf
        samples = []
        for part in parts:
            clip, child, reused = verify(opts, model, part, depth+1)
            data, rate = sf.read(clip, dtype="float32")
            require(rate == 24000 and data.ndim == 1, "MOSS 重配采样率或声道不符")
            samples.append(data)
            report["children"].append(child)
            if not reused:
                for name in ("synthesis_s","recognition_s"):
                    report[name] += child[name]
        path = base.with_suffix(".wav")
        narration.persist(path, np.concatenate([samples[0], np.zeros(3600, "float32"), samples[1]]))
        report["repaired"] = True
    report.update(ok=True, sha256=digest(path))
    atomic(base.with_suffix(".json"), report)
    return path, report, False
