"""Windows video editing tools for an interactive Codex session. All times are ms."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import adverts

ROOT = Path(__file__).resolve().parent


def run(*args, cwd=None, capture_stderr=False):
    try:
        result = subprocess.run([str(x) for x in args], cwd=cwd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE if capture_stderr else None,
                                check=True, encoding="utf-8", errors="replace")
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, file=sys.stderr, end="")
        raise
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")
    return result.stdout.strip()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def configure_tools():
    def prefer(path):
        # Preparing several jobs in the same process must not grow Windows PATH.
        items = [item for item in os.environ["PATH"].split(os.pathsep)
                 if os.path.normcase(item) != os.path.normcase(str(path))]
        os.environ["PATH"] = os.pathsep.join([str(path), *items])

    tools = ROOT / "tools"
    if tools.is_dir():
        prefer(tools)
    if not shutil.which("ffmpeg") and importlib.util.find_spec("static_ffmpeg"):
        import static_ffmpeg
        static_ffmpeg.add_paths()
    # Avoid starting the Python shim for every FFmpeg and FFprobe process.
    binary = ROOT / ".venv/Lib/site-packages/static_ffmpeg/bin/win32"
    if not (tools/"ffmpeg.exe").exists() and (binary/"ffmpeg.exe").exists() and (binary/"ffprobe.exe").exists():
        prefer(binary)


def windows_tool(cache):
    fw = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    meta = Path(os.environ["SystemRoot"]) / "System32/WinMetadata"
    exe = cache / "WindowsCut.exe"
    dlls = ["Runtime", "Runtime.WindowsRuntime", "Runtime.InteropServices.WindowsRuntime",
            "Threading.Tasks", "Runtime.InteropServices"]
    refs = [fw / ("System." + x + ".dll") for x in dlls] + list(meta.glob("Windows.*.winmd"))
    run(fw/"csc.exe", "/nologo", "/out:"+str(exe), *["/r:"+str(x) for x in refs], ROOT/"WindowsCut.cs")
    return exe


class Media:
    def __init__(self, cache, native=False):
        self.cache = cache
        self.copies = {}
        self.win = windows_tool(cache) if native or not (shutil.which("ffmpeg") and shutil.which("ffprobe")) else None

    def stage(self, path):
        # StorageFile may only see the app's temp folder in a managed session.
        path = Path(path).resolve()
        if path.parent == self.cache:
            return path
        if path not in self.copies:
            self.copies[path] = shutil.copyfile(path, self.cache / ("in%d%s" % (len(self.copies), path.suffix)))
        return self.copies[path]

    def length(self, path):
        if self.win:
            sec = run(self.win, self.stage(path))
        else:
            sec = run("ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",path)
        return round(float(sec)*1000)

    def export(self, src, spans, out):
        require(not out.exists(), "Output exists: "+str(out))
        if self.win:
            table = self.cache / "cuts.txt"
            table.write_text("".join(f"{a/1000} {b/1000}\n" for a,b in spans), encoding="ascii")
            tmp = self.cache / out.name
            run(self.win, self.stage(src), tmp, table)
            length = self.length(tmp)
            shutil.copyfile(tmp, out)
        else:
            audio = run("ffprobe","-v","error","-select_streams","a:0","-show_entries","stream=index","-of","csv=p=0",src)
            with tempfile.TemporaryDirectory(dir=out.parent) as folder:
                folder = Path(folder)
                lines = []
                for i,(a,b) in enumerate(spans):
                    name = f"{i:05}.mp4"
                    dur = (b-a)/1000
                    af = ["-map","0:a:0","-af",f"afade=t=in:d=0.012,afade=t=out:st={max(0,dur-0.012)}:d=0.012",
                          "-c:a","aac","-b:a","192k"] if audio else ["-an"]
                    ff("-ss",a/1000,"-i",src,"-t",dur,"-map","0:v:0","-c:v","libx264",
                       "-preset","veryfast","-crf","18",*af,folder/name)
                    lines.append("file '"+name+"'")
                (folder/"list.txt").write_text("\n".join(lines),encoding="ascii")
                ff("-f","concat","-safe","1","-i",folder/"list.txt","-c","copy","-movflags","+faststart",out)
            length = self.length(out)
        expected = sum(b-a for a,b in spans)
        require(abs(length-expected) <= 150 + 40*len(spans), f"Duration mismatch: {length} vs {expected} ms")
        return length


def ff(*args):
    run("ffmpeg","-nostdin","-v","error","-n",*args)


def stamp(ms):
    s,ms = divmod(ms,1000)
    m,s = divmod(s,60)
    h,m = divmod(m,60)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def parse_srt(path):
    rows = []
    for block in re.split(r"\n\s*\n", Path(path).read_text(encoding="utf-8-sig").strip()):
        lines = block.strip().splitlines()
        require(len(lines)>=3 and lines[0].strip().isdigit(), "Invalid SRT block: "+block[:45])
        m = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d)[,.](\d{3})\s*-->\s*(\d+):([0-5]\d):([0-5]\d)[,.](\d{3})",lines[1].strip())
        require(m, "Invalid timestamp: "+lines[1])
        nums = list(map(int,m.groups()))
        a,b = [((h*60+mi)*60+s)*1000+ms for h,mi,s,ms in (nums[:4],nums[4:])]
        require(0<=a<b and (not rows or a>=rows[-1][0]), "Invalid cue order")
        rows.append([a,b,"\n".join(lines[2:])])
    return rows


def remap(rows,spans):
    out,offset = [],0
    for start,end in spans:
        for a,b,text in rows:
            if a<end and b>start:
                out.append([max(a,start)-start+offset,min(b,end)-start+offset,text])
        offset += end-start
    return out


def save_srt(path, rows):
    path.write_text("".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{t}\n\n" for i,(a,b,t) in enumerate(rows,1)), encoding="utf-8")


def transcript(src, model, lang, job):
    from faster_whisper import WhisperModel
    asr = WhisperModel(model, device="cpu", compute_type="int8")
    segments,_ = asr.transcribe(str(src), language=lang, word_timestamps=True, vad_filter=True)
    words,rows = [],[]
    for s in segments:
        if s.text.strip() and s.end>s.start:
            rows.append([round(1000*s.start),round(1000*s.end),s.text.strip()])
            words.extend([round(1000*w.start),round(1000*w.end),w.word] for w in s.words or [])
    require(rows, "No speech found")
    write(job/"words.json",words)
    return rows


def digest(src):
    with src.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def prepare(a,media):
    import platforms
    job=a.job.resolve()
    platform,source=platforms.parse_source(a.source)
    online=platform!="local"
    if not online:
        src=Path(a.source).resolve(strict=True)
    job.mkdir(parents=True,exist_ok=False)
    meta={}
    if online:
        meta=platforms.download(source,job,a.max_height)
        write(job/(platform+".json"),meta)
        src=(job/"source.mp4").resolve(strict=True)
    duration=media.length(src)
    if a.srt:
        rows=parse_srt(a.srt)
    elif a.asr:
        rows=transcript(src,a.asr,a.lang,job)
    else:
        rows=[]
    if rows:
        save_srt(job/"source.srt",rows)
    vid=meta.get("id") if platform=="youtube" else None
    ads=adverts.review(duration,rows,vid,channel=meta.get("channel"),
                       words=read(job/"words.json") if (job/"words.json").is_file() else None)
    write(job/"ads.json",ads)
    print("SponsorBlock:",ads["sponsorblock"],"Ad candidates:",len(ads["candidates"]))
    info={"source":str(src),"duration_ms":duration,"sha256":digest(src),
          "markers":meta.get("chapters") or [],"request":a.prompt,
          "language":getattr(a,"lang",None),"video_id":vid,"platform":platform,
          "media_id":meta.get("id"),"source_url":meta.get("source_url")}
    write(job/"source.json",info)
    write(job/"plan.json",{"sha256":info["sha256"],"chapters":[{"title":"Full","keep":[[0,duration]]}],"removed":[]})
    print(job/"plan.json")


def validate(plan, info):
    require(plan["sha256"] == info["sha256"],"Mismatched source")
    chapters=plan["chapters"]
    require(isinstance(chapters,list) and chapters,"No chapters")
    spans=[]
    for c in chapters:
        require(c["title"].strip() and c["keep"],"Missing chapter title or spans")
        spans.extend(c["keep"])
    removed=plan["removed"]
    for item in removed:
        require(item["reason"].strip(),"Explain every cut")
    intervals=spans+[r["span"] for r in removed]
    for start,end in intervals:
        require(type(start) is int and type(end) is int and 0<=start<end<=info["duration_ms"],"Invalid ms range")
    require(spans==sorted(spans),"Keep original chronology")
    cursor=0
    for start,end in sorted(intervals):
        require(start==cursor,"Overlap or undocumented deletion at %d ms"%cursor)
        cursor=end
    require(cursor==info["duration_ms"],"Undocumented tail")
    return spans


def render(a,media):
    job=a.job.resolve()
    info=read(job/"source.json")
    plan=read(job/"plan.json")
    spans=validate(plan,info)
    src=Path(info["source"]).resolve(strict=True)
    require(digest(src)==info["sha256"],"Source changed since prepare")
    rows=parse_srt(job/"source.srt") if (job/"source.srt").exists() else []
    cuts={t for pair in spans for t in pair}
    if (job/"words.json").exists():
        for x,y,w in read(job/"words.json"):
            require(not any(x+15<p<y-15 for p in cuts),"Cut crosses word: "+w)
    summary={"source_ms":info["duration_ms"],"kept_ms":sum(b-a for a,b in spans),
             "check_subtitles_at_ms":sorted(p for p in cuts if any(x<p<y for x,y,_ in rows)),
             "renderer":"windows" if media.win else "ffmpeg","outputs":[]}
    print(json.dumps(summary))
    if a.cmd=="check":
        return
    out=job/a.version
    require(re.fullmatch("[a-zA-Z0-9_-]+",a.version),"Use a new version name")
    out.mkdir()
    write(out/"plan.json",plan)
    groups=[("full","Full",spans)]
    if len(plan["chapters"])>1:
        groups.extend((f"chapter_{i:02}",c["title"],c["keep"]) for i,c in enumerate(plan["chapters"],1))
    for name,title,ranges in groups:
        length=media.export(src,ranges,out/(name+".mp4"))
        subs=remap(rows,ranges)
        if subs:
            save_srt(out/(name+".srt"),subs)
        summary["outputs"].append({"file":name+".mp4","title":title,"actual_ms":length})
    write(out/"report.json",summary)
    print(out/"report.json")


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--version", action="version", version="MyCut 0.5")
    p.add_argument("--native",action="store_true",help="Use Windows MediaComposition")
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("doctor")
    import workflow
    workflow.commands(sub)
    import voicestudio
    voicestudio.commands(sub)
    scan=sub.add_parser("ads",help="Check YouTube chapters and SponsorBlock without downloading media")
    scan.add_argument("url")
    scan.add_argument("--srt",type=Path,help="同时检查本地字幕中的频道口播和推广")
    prep=sub.add_parser("prepare")
    prep.add_argument("source")
    prep.add_argument("job",type=Path)
    prep.add_argument("--prompt",default="")
    group=prep.add_mutually_exclusive_group()
    group.add_argument("--srt",type=Path)
    group.add_argument("--asr",metavar="MODEL")
    prep.add_argument("--lang",choices=["zh","en","ja"])
    prep.add_argument("--max-height",type=int,choices=[144,240,360,480,720,1080,1440,2160])
    for command in ["check","render"]:
        sp=sub.add_parser(command)
        sp.add_argument("job",type=Path)
        if command=="render":
            sp.add_argument("--version",default="v1")
    if len(sys.argv)>1 and sys.argv[1]=="audio":
        import voice
        configure_tools()
        return voice.main(sys.argv[2:])
    a=p.parse_args()
    if hasattr(a, "workflow"):
        configure_tools()
        return a.workflow(a)
    if a.cmd=="ads":
        meta=adverts.youtube(a.url,run)
        require(meta.get("duration"),"Missing video duration")
        rows=parse_srt(a.srt) if a.srt else []
        report=adverts.review(round(meta["duration"]*1000),rows,meta["id"],channel=meta.get("channel"))
        print(json.dumps({"youtube":meta,"ads":report},
                         ensure_ascii=False,indent=2))
        return
    if a.cmd=="doctor":
        print("Python",sys.version.split()[0])
        try:
            service = voicestudio.Client(timeout=2).call("/health")
            print("VoiceStudio", service["status"], service["version"], "(mycut.cmd voicestudio status)")
        except (OSError, ValueError, KeyError, TypeError):
            print("VoiceStudio optional, offline (mycut.cmd voicestudio status)")
        import hongguo
        print("Hongguo jackotom/hongguo-drama web", "available" if hongguo.ready() else "optional, missing")
        for tool in ["ffmpeg","ffprobe","codex","node"]:
            print(tool,shutil.which(tool) or "not on PATH")
        for lib in ["yt_dlp","static_ffmpeg","faster_whisper","sherpa_onnx","soundfile","qwen_tts"]:
            print(lib,"installed" if importlib.util.find_spec(lib) else "optional, missing")
        print("Praat (anime10)", "installed" if importlib.util.find_spec("parselmouth")
              else "missing (setup.cmd audio)")
        from local_audio import UVR, KOKORO
        from music import MODEL
        for model in [UVR,MODEL,KOKORO/"model.int8.onnx",KOKORO/"voices.bin"]:
            print(model.name,"available" if model.is_file() else "missing (setup.cmd audio)")
        from narration import fast_voice_ready
        from qwen_cpu import ready
        import moss_tts
        print("Qwen3 CPU INT4", "available" if ready() else "optional, missing")
        print("MOSS-TTS-Nano ONNX CPU", "available" if moss_tts.ready() else "missing (setup.cmd moss)")
        print("MOSS Musheng reference", "available" if moss_tts.REFERENCE.is_file() else
              "missing (voices/zh-male-musheng04.wav)")
        try:
            from faster_whisper.utils import download_model
            review_model = Path(download_model("small", local_files_only=True))
            review_ready = all((review_model/f).is_file() for f in ("model.bin","config.json","tokenizer.json"))
        except (ImportError, OSError, ValueError):
            review_ready = False
        print("MOSS Chinese verification (Whisper small)", "available" if review_ready else "missing")
        import cosy08
        print("CosyVoice 3 ONNX INT8 08 (4 steps, reference 07)", "available" if cosy08.ready()
              else "missing (setup.cmd cosy08 + voices/zh-female-07.flac)")
        print("Chinese VITS", "available" if fast_voice_ready() else "fallback to Kokoro")
        print("English ASR base.en","available" if (ROOT/"tools/asr-base.en/model.bin").is_file() else "fallback to small")
        with tempfile.TemporaryDirectory() as cache:
            windows_tool(Path(cache))
            print("Windows native compiler OK")
        return
    if not a.native and a.cmd!="check":
        configure_tools()
    with tempfile.TemporaryDirectory() as cache:
        media=Media(Path(cache),a.native)
        if a.cmd=="prepare":
            prepare(a,media)
        else:
            render(a,media)


if __name__=="__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, ImportError, subprocess.CalledProcessError) as exc:
        print("MyCut:", exc,file=sys.stderr)
        sys.exit(2)
