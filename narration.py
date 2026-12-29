"""Bounded, single-thread-per-worker Kokoro synthesis and content-addressed audio."""
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
import os
import uuid
from importlib.metadata import version

from local_audio import KOKORO, kokoro
from jobstate import key, atomic
from mycut import ROOT, digest, read, require
import moss_tts
import voicestudio

VITS=ROOT/"tools/vits-zh-ll"

# Fixed local signal chain for the low, measured male storytelling voice.
MYSTERY = ("asetrate=22080,aresample=24000,highpass=f=62,"
           "equalizer=f=145:t=q:w=1.1:g=2.3,equalizer=f=340:t=q:w=1:g=-1,"
           "equalizer=f=2800:t=q:w=1.2:g=1.4,"
           "acompressor=threshold=0.16:ratio=2:attack=18:release=150")


def fast_voice_ready():
    return all((VITS/f).is_file() for f in ("model.onnx","tokens.txt","lexicon.txt",
               "dict/jieba.dict.utf8","number.fst","new_heteronym.fst","phone.fst","date.fst"))


def fast_voice(opts):
    import sherpa_onnx as so
    path=lambda f:str(VITS/f)
    v=so.OfflineTtsVitsModelConfig(model=path("model.onnx"),lexicon=path("lexicon.txt"),
        tokens=path("tokens.txt"),dict_dir=path("dict"))
    config=so.OfflineTtsConfig(model=so.OfflineTtsModelConfig(vits=v,num_threads=1,provider="cpu"),
        rule_fsts=",".join(path(n+".fst") for n in ("phone","date","number","new_heteronym")))
    require(config.validate(),"VITS 语音文件不完整")
    engine=so.OfflineTts(config)
    def speak(text):
        audio=engine.generate(text,sid=opts["speaker"],speed=.81*opts["speed"])
        return audio.samples,audio.sample_rate
    return speak


def profile(opts):
    if opts.get("voice_engine")==voicestudio.TTS:
        return voicestudio.model_key(opts)
    if opts.get("voice_engine")==moss_tts.ENGINE:
        return moss_tts.profile(opts["speaker"])
    if opts.get("voice_engine")=="qwen_cloud":
        from qwen31_preview import FLASH, QWEN3
        if opts.get("language")=="en":
            return key("bailian-en-d13-1",FLASH,opts["speaker"],opts["instruct"])
        if opts["speaker"]=="musheng04":
            from qwen31_preview import DESIGN, MODEL, VOICES
            return key("bailian-zh-musheng04-1",MODEL,VOICES[DESIGN],opts["instruct"])
        return key("bailian-zh-1",QWEN3,opts["speaker"])
    if opts.get("voice_engine")=="qwen_cpu":
        from qwen_cpu import MODEL
        return key("qwen3-cpu-kv-v1", version("onnxruntime"), version("tokenizers"),
                   digest(MODEL/"hashes.json"), opts["language"], opts["speaker"],
                   opts["instruct"], opts["seed"])
    if opts.get("voice_engine")=="vits":
        files=[(p.relative_to(VITS).as_posix(),digest(p)) for p in sorted(VITS.rglob("*")) if p.is_file()]
        base=key("vits-ll-05-v1",version("sherpa-onnx"),opts["speaker"],opts["speed"],files)
        return key(base,MYSTERY) if opts.get("voice_preset")=="mystery" else base
    assets = [(p.relative_to(KOKORO).as_posix(), digest(p))
              for p in sorted(KOKORO.rglob("*")) if p.is_file()]
    require(assets, "请运行 setup.cmd audio 安装 Kokoro")
    if opts.get("translation_voice"):
        from female_translation import VERSION, voice_filter
        return key(VERSION,version("sherpa-onnx"),opts["language"],opts["speaker"],
                   opts["speed"],voice_filter(opts["translation_voice"]),assets)
    return key("kokoro-trim-1", version("sherpa-onnx"), opts["language"],
               opts["speaker"], opts["speed"], assets)


def cache_file(model, text):
    return ROOT/"jobs"/"_cache"/"tts"/model[:24]/(key(text)+".wav")


def valid(p):
    try:
        return p.stat().st_size > 2048 and digest(p) == read(p.with_suffix(".json"))["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def persist(p, samples):
    import soundfile as sf
    p.parent.mkdir(exist_ok=True, parents=True)
    tmp = p.with_name(uuid.uuid4().hex+".wav")
    sf.write(tmp, samples, 24000, subtype="PCM_16")
    checksum = digest(tmp)
    os.replace(tmp, p)
    atomic(p.with_suffix(".json"), {"sha256": checksum})


def init_engine(opts):
    global synth, voice_preset, translation_voice
    translation_voice = opts.get("translation_voice")
    voice_preset = opts.get("voice_preset")
    if opts.get("voice_engine")==voicestudio.TTS:
        synth = voicestudio.synthesizer(opts)
        return
    if opts.get("voice_engine")==moss_tts.ENGINE:
        # Local i5-9500 trials: two threads reduced both short and long synthesis time.
        synth = moss_tts.MossVoice(opts["speaker"], threads=2 if opts.get("moss_review") else 4)
        return
    if opts.get("voice_engine")=="qwen_cloud":
        from functools import partial
        from qwen31_preview import D13
        if opts["language"]=="en":
            synth = partial(cloud_voice,voice=D13,style=opts["instruct"])
        elif opts["speaker"]=="musheng04":
            from qwen31_preview import DESIGN
            synth = partial(cloud_voice,voice=DESIGN,style=opts["instruct"])
        else:
            synth = partial(cloud_voice,voice="徐大爷（男）",style="")
        return
    if opts.get("voice_engine")=="qwen_cpu":
        from qwen_cpu import QwenCPU
        synth = QwenCPU(opts["speaker"], opts["language"], opts["instruct"], opts["seed"])
        return
    synth = fast_voice(opts) if opts.get("voice_engine")=="vits" else kokoro(
        opts["language"], opts["speaker"], threads=1, speed=opts["speed"])


def cloud_voice(text, *, voice, style):
    import tempfile
    import soundfile as sf
    from pathlib import Path
    import qwen31_preview as preview
    credentials = preview.config.load()
    require(credentials,"请用 Qwen31-Preview.cmd 保存百炼配置后续跑")
    with tempfile.TemporaryDirectory(dir=ROOT/"jobs"/"_cache") as tmp:
        path,_ = preview.synth(*credentials,voice,text,style,Path(tmp))
        return sf.read(path,dtype="float32")


def speech_texts(chapter):
    for seg in chapter["segments"]:
        if "narration" in seg:
            yield seg["narration"]
        else:
            yield from (v for _,v in seg["lines"])


def generate(text, path):
    import numpy as np
    if valid(path):
        return
    samples, sr = synth(text)
    x = np.asarray(samples, dtype=np.float32)
    if sr==16000:
        x=np.interp(np.arange(round(len(x)*1.5))/1.5,np.arange(len(x)),x).astype('float32')
        sr=24000
        if len(x):
            x*=min(3.,.88/max(.01,float(abs(x).max())))
    active = np.flatnonzero(abs(x) > .002)
    require(sr == 24000 and active.size and np.isfinite(x).all(), "无效配音 " + text[:36])
    lead = 960 if translation_voice == "anime10" else 900
    x = x[max(0, active[0]-lead):active[-1]+1800]
    if translation_voice == "anime10":
        from female_translation import anime10
        x = anime10(x, text)
    if voice_preset == "mystery" or translation_voice:
        import subprocess
        from female_translation import voice_filter
        audio_filter=voice_filter(translation_voice) if translation_voice else MYSTERY
        raw = subprocess.check_output(["ffmpeg","-v","error","-f","f32le","-ar","24000",
            "-ac","1","-i","-","-af",audio_filter,"-f","f32le","-"],input=x.tobytes())
        x = np.frombuffer(raw,dtype="float32")
        require(x.size and np.isfinite(x).all(),"旁白音色处理失败")
        if translation_voice:
            x=x*min(.92/max(.001,float(abs(x).max())),.11/max(.001,float(np.sqrt(np.mean(x*x)))))
    persist(path, x)


class Queue:
    def __init__(self, journal, opts, chapters, workers):
        self.log = journal
        texts = dict.fromkeys(t for c in chapters for t in speech_texts(c) if opts["language"] != "original")
        self.model = profile(opts) if texts else None
        self.paths = {t: cache_file(self.model, t) for t in texts}
        self.review = opts.get("moss_review", False)
        if self.review:
            import moss_review
            self.reports = {}
            self.missing = []
            self.summary = dict(segments=len(texts), reused=0, repaired=0,
                                synthesis_s=0., recognition_s=0.)
            for text in texts:
                hit = moss_review.cached(self.model, text)
                if hit:
                    self.record(text, *hit, True)
                else:
                    self.missing.append(text)
            self.log.data["moss_review"] = self.summary
        else:
            self.missing = [t for t, p in self.paths.items() if not valid(p)]
        self.pool = None
        self.jobs = {}
        self.opts = opts
        self.workers = min(workers, len(self.missing))
        if opts.get("voice_engine")=="qwen_cloud":
            self.workers = min(3,self.workers)
            if self.missing:
                import qwen31_preview as preview
                require(preview.config.load(),"请用 Qwen31-Preview.cmd 保存百炼配置后续跑")
                (ROOT/"jobs"/"_cache").mkdir(exist_ok=True)
                if opts["language"]=="en":
                    self.log.log(f"D13 Brian · 百炼 Qwen 3.1 Flash · 发送 {len(self.missing)} 段英文配音稿与合成参数 · 按 Token 计费")
                else:
                    count=sum(preview.units(t) for t in self.missing)
                    label="04-暮声-惊恐 · Qwen 3.1 Plus" if opts["speaker"]=="musheng04" else "徐大爷"
                    self.log.log(f"{label} · 阿里云百炼 · 仅发送中文配音文稿与合成参数 · 预计 {count} 个计费字符")
        if opts.get("voice_engine")==voicestudio.TTS:
            self.log.log(f"VoiceStudio · 本机 OmniVoice GGUF · 待生成 {len(self.missing)}/{len(texts)} 段")
            if self.missing:
                voicestudio.check_tts(opts)
        if opts.get("voice_engine") in ("qwen_cpu",moss_tts.ENGINE,voicestudio.TTS):
            # Reuse one local model across paragraphs and keep memory bounded.
            self.workers = min(1, self.workers)
        if opts.get("voice_engine")==moss_tts.ENGINE and self.paths:
            label = moss_tts.SPEAKERS[opts["speaker"]]
            task = "待配音或回转写" if self.review else "待生成"
            self.log.log(f"MOSS-TTS-Nano ONNX · 本地 CPU · {label} · {len(self.missing)} 段{task}")

    def record(self, text, path, report, reused):
        self.paths[text] = path
        self.reports[text] = report
        self.summary["reused"] += int(reused)
        self.summary["repaired"] += int(report["repaired"])
        if not reused:
            for name in ("synthesis_s","recognition_s"):
                self.summary[name] = round(self.summary[name]+report[name], 3)
            if report["repaired"]:
                self.log.log("MOSS 拆句重配已复核 · " + text[:24])

    def checkpoint(self):
        if self.review:
            atomic(self.log.job/"moss-review.json", dict(summary=self.summary,
                   paragraphs=[self.reports[t] for t in self.paths if t in self.reports]))
            if len(self.reports) == len(self.paths):
                stats = self.summary
                self.log.log(f"MOSS 回转写通过 {len(self.paths)} 段 · 含拆句修复 {stats['repaired']} 段"
                             f" · 复用 {stats['reused']} 段 · 本次合成 {stats['synthesis_s']:.1f}s"
                             f" · 回转写 {stats['recognition_s']:.1f}s")

    def __enter__(self):
        self.checkpoint()
        if self.paths:
            self.log.begin("配音", len(self.paths))
            hits = len(self.paths)-len(self.missing)
            if hits:
                self.log.advance("配音", hits, hit=True)
        if self.missing:
            if self.review:
                from moss_review import verify
                self.pool = ProcessPoolExecutor(1)
                self.jobs = {t: self.pool.submit(verify, self.opts, self.model, t) for t in self.missing}
            else:
                self.pool = ProcessPoolExecutor(self.workers, initializer=init_engine, initargs=(self.opts,))
                self.jobs = {t: self.pool.submit(generate, t, self.paths[t]) for t in self.missing}
        return self

    def collect(self, chapter=None):
        need = set(speech_texts(chapter)) if chapter else set()
        while self.jobs:
            ready = [t for t, f in self.jobs.items() if f.done()]
            for text in ready:
                result = self.jobs.pop(text).result()
                if self.review:
                    self.record(text, *result)
            if ready:
                self.checkpoint()
                self.log.advance("配音", len(ready))
            if not need.intersection(self.jobs):
                break
            wait(self.jobs.values(), return_when=FIRST_COMPLETED)

    def __exit__(self, *args):
        if self.pool:
            self.pool.shutdown(cancel_futures=True)
