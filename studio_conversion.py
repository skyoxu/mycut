"""CosyVoice direct conversion on MyCut's original audio clock."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import numpy as np
import soundfile as sf

from jobstate import atomic, intact, key, seal
from mycut import digest, read, require
from voicestudio import Client, wav_bytes

RATE = 48000
STAGE = "VoiceStudio 直接换声"


def speaker_turns(words, profiles, duration):
    """Map speakers in order of first appearance. Divide pauses at their midpoint."""
    turns, seen = [], set()
    last = 0
    for word in words:
        label = word.get("speaker_id") or ""
        match = re.fullmatch(r"speaker_(\d+)", label)
        require(match and int(match[1]) < len(profiles), "分人结果缺失或出现额外说话人，请手动核对分段")
        voice = profiles[int(match[1])]
        a, b = (round(word[k]*1000) for k in ("start", "end"))
        require(0 <= a <= b <= duration + 100 and b >= last, "分人时间异常，请手动核对")
        if not turns:
            turns.append([0, duration, voice])
        elif turns[-1][2] != voice:
            require(a >= last-40, "多人同时说话，无法可靠拆分，请手动划分音色")
            cut = (a+last)//2
            require(turns[-1][0] < cut < duration, "说话人切换时间异常")
            turns[-1][1] = cut
            turns.append([cut, duration, voice])
        last = b
        seen.add(voice)
    require(seen == set(profiles), "识别到的说话人数与指定音色数不同，请核对后重试")
    return turns


def ranges(segments, turns):
    """Intersect the retained speech with the speaker timeline and merge adjacent equal voices."""
    rows = []
    for a, b, voice in segments:
        for start, end, chosen in turns or [(a, b, voice)]:
            left, right = max(a, start), min(b, end)
            if left >= right:
                continue
            if rows and rows[-1][1:] == [left, chosen]:
                rows[-1][1] = right
            else:
                rows.append([left, right, chosen])
    require(sum(b-a for a,b,_ in segments) == sum(b-a for a,b,_ in rows),
            "分人区间未覆盖全部保留原声")
    return rows


def read_part(src, a, b):
    start, end = (round(t*src.samplerate/1000) for t in (a, b))
    src.seek(min(start, len(src)))
    return src.read(end-start, fill_value=0, always_2d=True, dtype="float32").mean(axis=1)


def blocks(src, rows):
    # A cold 9 s CPU conversion can take over six minutes. Bound retries and
    # leave a second for the final utterance instead of sending a tiny tail.
    for a, b, voice in rows:
        while b-a > 16000:
            x = read_part(src, a+11000, a+15000)
            energy = [np.mean(abs(frame)) for frame in np.array_split(x, 200)]
            cut = a+11010+int(np.argmin(energy))*20
            yield a, cut, voice
            a = cut
        yield a, b, voice


def render_block(client, src, a, b, voice, lang):
    x = read_part(src, a, b)
    target = (b-a)*48
    if np.max(abs(x)) < .0001:
        return np.zeros(target, dtype="float32")
    # A very short retained interjection can be shorter than the speech tokenizer's window.
    pad = max(0, 800-(b-a))
    data = wav_bytes(np.pad(x, (0, round(pad*src.samplerate/1000))), src.samplerate)
    y = client.convert(data, voice, lang)
    expected = target+pad*48
    require(abs(len(y)-expected) <= max(4800, expected*.03),
            f"VoiceStudio 换声时长异常，请复核原声 {a}–{b} 毫秒")
    # Keep the next cue on its absolute timestamp. Only correct residual codec padding.
    return np.pad(y[:target], (0, max(0, target-len(y))))


def convert_track(job, vocal, chapters, opts, log):
    client = Client()
    lang = opts["language"]
    spans = [[*s["audio_span"], s["vs_profile"]] for c in chapters for s in c["segments"]]
    group = opts.get("vs_speakers")
    splitter = opts.get("vs_splitter")
    if splitter == "campplus":
        from studio_speakers import identify, MODEL
        require(MODEL.is_file(), "需要配套的本机 CosyVoice 3 CAMPPlus 声纹模型")
        splitter = key("campplus-1", digest(MODEL))
    profiles = group or sorted({p for _,_,p in spans})
    signature = key("cosyvoice3-v1", digest(vocal), lang, client.port, client.revision)
    base = job/"voicestudio"/signature[:24]
    folder = base/key(group, splitter, spans)[:24]
    if intact(folder):
        return cached_track(folder,log,STAGE,"studio_conversion")
    client.ready("cosyvoice", profiles)
    turns = []
    if group:
        log.begin("区分说话人")
        diar = base/("speakers-"+key(group, splitter)[:16])
        diar.mkdir(parents=True, exist_ok=True)
        path = diar/"turns.json"
        hit = intact(diar)
        if not hit:
            if opts.get("vs_splitter") == "campplus":
                words = identify(vocal, len(group))
            else:
                data = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(vocal), "-ac", "1",
                                                 "-ar", "16000", "-f", "wav", "-"])
                words = client.speakers(data, len(group), lang)
            turns = speaker_turns(words, group, max(spans[-1][1], round(sf.info(vocal).duration*1000)))
            atomic(path, turns)
            seal(diar, [path])
        turns = read(path)
        log.advance("区分说话人", hit=hit)
    rows = ranges(spans, turns)

    def render(src, a, b, voice):
        return render_block(client, src, a, b, voice, lang)

    stats = dict(engine="cosyvoice", speakers=len(profiles), automatic=bool(group), splitter=opts.get("vs_splitter"))
    return write_track(base, folder, vocal, rows, render, log, STAGE, "studio_conversion", stats)


def cached_track(folder, log, stage, report_key):
    log.data[report_key] = read(folder/"conversion.json")
    log.begin(stage)
    log.advance(stage, hit=True)
    return folder/"voice.wav"


def write_track(base, folder, vocal, rows, render, log, stage, report_key, stats):
    """Share checkpoints and absolute sample placement between local and studio VC."""
    folder.mkdir(parents=True, exist_ok=True)
    out = folder/"voice.wav"
    report = folder/"conversion.json"
    if intact(folder):
        return cached_track(folder, log, stage, report_key)
    started = time.monotonic()
    with sf.SoundFile(vocal) as src, tempfile.TemporaryDirectory(dir=folder) as tmp:
        parts = list(blocks(src, rows))
        log.begin(stage, len(parts))
        peak = 0.
        with sf.SoundFile(Path(tmp)/"voice.wav", "w", RATE, 1, subtype="PCM_24") as track:
            for a, b, voice in parts:
                dest = base/"blocks"/key(a, b, voice)[:24]
                dest.mkdir(exist_ok=True, parents=True)
                sample = dest/"block.wav"
                hit = intact(dest)
                if not hit:
                    y = render(src, a, b, voice)
                    sf.write(Path(tmp)/"block.wav", y, RATE, subtype="PCM_24")
                    os.replace(Path(tmp)/"block.wav", sample)
                    seal(dest, [sample])
                y, rate = sf.read(sample, dtype="float32")
                require(rate == RATE and len(y) == (b-a)*48, "换声缓存长度错误")
                while track.tell() < a*48:
                    track.write(np.zeros(min(RATE*10, a*48-track.tell()), dtype="float32"))
                track.write(y)
                peak = max(peak, float(np.max(abs(y))))
                log.advance(stage, hit=hit)
        require(peak > .002, "保留区间未检测到换声人声")
        os.replace(Path(tmp)/"voice.wav", out)
    stats.update(keep_delivery=True, sample_rate=RATE, blocks=len(parts), spans=rows,
                 elapsed_s=round(time.monotonic()-started, 3))
    atomic(report, stats)
    seal(folder, [out, report])
    log.data[report_key] = stats
    return out
