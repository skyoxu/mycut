"""Stream-copy the chapter video, encode gapless audio, verify and publish atomically."""
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import uuid

from mycut import ROOT, digest, ff, parse_srt, read, require, save_srt, write, stamp
from timeline import ms, FPS, STEP, RATE, probe
from jobstate import key, seal, intact


def guide(folder, report, cues, dims, brief):
    template = (ROOT/"player.template").read_text(encoding="utf-8-sig")
    parts = report["chapters"]
    def js(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(",",":")).replace("<","\\u003c")
    fields = {"TITLE":html.escape(report["title"]), "COUNT":str(len(parts)),
              "RATIO":f"{dims[0]}/{dims[2]}", "LENGTH":stamp(report["duration_ms"])[:8],
              "LIST":js(parts), "TEXT":js(cues), "VIDEO":"full.mp4"}
    page = re.sub("@@([A-Z]+)@@", lambda m:fields[m[1]], template)
    (folder/"课程导航.html").write_text(page, encoding="utf8")
    lines = ["# "+report["title"], "",
             f"原片 {stamp(report['source_ms'])}，成片 {stamp(report['duration_ms'])}，共 {len(cues)} 条字幕。", ""]
    if report.get("video_id"):
        lines += ["原片 https://www.youtube.com/watch?v="+report["video_id"], ""]
    elif report.get("source_url"):
        lines += ["原片 "+report["source_url"], ""]
    lines += [f"- {stamp(p['start_ms'])}　{p['title']}" for p in parts]
    lines += ["","## 删减记录（原片时间）",""]
    for r in report["removed"]:
        a, b = r["span"]
        lines.append(f"- {stamp(a)} – {stamp(b)}　{r['reason']}")
    if report.get("freeze_spans"):
        lines += ["","## 仅画面定格（原片时间，声音保留）",""]
        for r in report["freeze_spans"]:
            a,b = r["span"]
            lines.append(f"- {stamp(a)} – {stamp(b)}　{r['reason']}")
    lines += ["",brief]
    (folder/"章节与剪辑说明.md").write_text("\n".join(lines), encoding="utf8")


def verify(path, frames, cues, dims):
    d = probe(path)
    a,v = [next(s for s in d["streams"] if s["codec_name"]==c) for c in ("aac","h264")]
    require(int(v["nb_frames"]) == frames and (v["width"],v["height"]) == (dims[0],dims[2]),
            f"画面参数异常 {path}")
    require(a["channels"] == 2 and int(a["sample_rate"]) == RATE, "音轨参数不匹配")
    for s in (a,v,d["format"]):
        require(abs(float(s["duration"])*1000-ms(frames)) <= 50, "时长不匹配 "+str(path))
    srt = path.with_suffix(".srt")
    require((parse_srt(srt) if srt.stat().st_size else []) == cues, "字幕不匹配")
    end = 0
    for x,y,text in cues:
        require(end <= x < y <= ms(frames) and text.strip(), f"字幕错位或重叠 {x} {path}")
        end = y
    return d


def hash_video(path, hasher):
    with subprocess.Popen(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(path),
                           "-map","0:v:0","-c:v","copy","-f","h264","-"], stdout=subprocess.PIPE) as proc:
        while chunk := proc.stdout.read(1048576):
            hasher.update(chunk)
        require(proc.wait()==0, "视频读取失败")


def level_check(path,cues):
    import numpy as np
    raw = subprocess.check_output(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(path),
                 "-vn","-ac","1","-ar","16000","-f","f32le","-"])
    data = np.frombuffer(raw, dtype="float32")
    require(np.isfinite(data).all(), "音频包含无效样本")
    levels = []
    for x,y,_ in cues:
        region = data[x*16:y*16]
        require(len(region)>0, "配音时间窗缺失")
        levels.append(20*np.log10(float(np.sqrt(np.mean(region**2)))+1e-10))
    if levels:
        require(min(levels)>-44, f"疑似静音配音 {path} 第 {levels.index(min(levels))+1} 句")
        return round(float(min(levels)), 2)


def escape_meta(text):
    return re.sub(r"([\\;#=])",r"\\\1"," ".join(text.splitlines()))


def assemble(tmp, out, info, edit, paths, dims, log):
    import soundfile as sf
    folder = out/"分章"
    folder.mkdir()
    full = out/"full.mp4"
    language = edit.get("language","original")
    frames, rows, sections, mapping = 0, [], [], []
    meta = [";FFMETADATA1", "title="+escape_meta(edit["title"])]
    concat = ["ffconcat version 1.0"]
    expected = hashlib.sha256()
    log.begin("分章验收",len(paths))
    with sf.SoundFile(tmp/"joined.wav","w",RATE,2,format="RF64",subtype="PCM_16") as joined:
        for i, (path,c) in enumerate(zip(paths,edit["chapters"]),1):
            data = read(path/"timings.json")
            video = folder/f"chapter_{i:02}.mp4"
            for ext in (".mp4",".srt"):
                shutil.copyfile(path/("chapter"+ext),video.with_suffix(ext))
            n, cues = data["frames"], data["cues"]
            verify(video, n, cues, dims)
            db = level_check(video, cues) if language!="original" else None
            hash_video(video, expected)
            start, end = ms(frames), ms(frames+n)
            sections.append(dict(number=i,title=c["title"],video=video.name,start_ms=start,end_ms=end,
                                 frames=n,subtitles=len(cues),quietest_cue_db=db))
            require(len(data["edits"])==len(c["segments"]), "缺少剪辑区间")
            pos = 0
            for (a,b,offset,count),s in zip(data["edits"],c["segments"]):
                require([a,b]==s["span"] and pos==offset and count>0, "剪辑区间不一致")
                pos += count
                mapping.append(dict(chapter=i,source=[a,b],output=[ms(frames+offset),ms(frames+pos)],
                                    speed=round((b-a)*FPS/1000/count,3)))
                if log.data.get("voice_engine",edit.get("voice_engine")) in ("openvoice","cosy08","voicestudio_vc"):
                    mapping[-1]["audio_source"]=s.get("audio_span",s["span"])
            require(pos==n, "时间轴长度错误")
            rows.extend([[start+a,min(start+b,end),text] for a,b,text in cues])
            with sf.SoundFile(path/"mix.wav") as src:
                require(len(src)==n*STEP and src.samplerate==RATE and src.channels==2, "音频样本数错误")
                for block in src.blocks(blocksize=RATE,dtype="int16"):
                    joined.write(block)
            rel = path.relative_to(tmp.parent).as_posix()
            concat.extend([f"file '../{rel}/video.mp4'",f"duration {n/FPS:.9f}"])
            meta += ["[CHAPTER]","TIMEBASE=1/1000",f"START={start}",f"END={end}",
                     f"title={i:02} "+escape_meta(c["title"])]
            frames += n
            log.advance("分章验收")
    log.begin("合集封装")
    (tmp/"list.txt").write_text("\n".join(concat)+"\n",encoding="utf8")
    (tmp/"meta.txt").write_text("\n".join(meta)+"\n",encoding="utf8")
    save_srt(full.with_suffix(".srt"),rows)
    ff("-f","concat","-safe",0,"-i",tmp/"list.txt","-i",tmp/"joined.wav",
       "-f","ffmetadata","-i",tmp/"meta.txt","-map","0:v","-map","1:a","-map_metadata",2,
       "-map_chapters",2,"-c:v","copy","-c:a","aac","-b:a","256k" if log.data.get("keyboard_mix") else "160k","-video_track_timescale",24000,
       "-metadata:s:a:0","language="+{"zh":"zho","en":"eng"}.get(language,"und"),"-movflags","+faststart",full)
    log.advance("合集封装")
    log.begin("整片验收",3)
    d = verify(full,frames,rows,dims)
    require(len(d["chapters"])==len(paths), "章节数有误")
    for a,b in zip(d["chapters"],sections):
        for edge in ("start","end"):
            require(abs(float(a[edge+"_time"])*1000-b[edge+"_ms"])<=2, "章节标记偏移")
    log.advance("整片验收")
    actual = hashlib.sha256()
    hash_video(full, actual)
    require(actual.digest()==expected.digest(), "分章与合集画面不一致")
    log.advance("整片验收")
    ff("-xerror","-threads",4,"-i",full,"-map","0:v","-map","0:a","-f","null","-")
    log.advance("整片验收")
    report = dict(title=edit["title"],source_ms=info["duration_ms"],source_sha256=info["sha256"],
                  video_id=info.get("video_id"),platform=info.get("platform"),source_url=info.get("source_url"),
                  duration_ms=ms(frames),frames=frames,cues=len(rows),
                  chapters=sections,removed=edit["removed"],language=language, mapping=mapping,
                  output_sha256=digest(full),h264_sha256=actual.hexdigest(),match_chapter_video=True,
                  decode_complete=True,encoder=log.data["encoder"])
    if edit.get("voice_engine") in ("voicestudio","voicestudio_vc"):
        report["voice_engine"]=("VoiceStudio · CosyVoice 3 VC" if edit["voice_engine"]=="voicestudio_vc"
                                else "VoiceStudio · OmniVoice GGUF")
        if edit["voice_engine"]=="voicestudio_vc":
            report["voice_conversion"]=log.data["studio_conversion"]
    resolved=log.data.get("voice_engine",edit.get("voice_engine"))
    if resolved=="cosy08":
        report["voice_engine"]="CosyVoice 3 ONNX INT8 · 08"
        report["vc_style"]="07"
        report["voice_conversion"]=log.data["cosy08"]
    if resolved=="openvoice":
        report["voice_engine"]="OpenVoice V2"
        if log.data.get("vc_style"):
            report["vc_style"]=log.data["vc_style"]
        if log.data.get("vc_adaptation"):
            report["vc_adaptation"]=log.data["vc_adaptation"]
    if log.data.get("voice_profile"):
        report["voice_profile"]=log.data["voice_profile"]
    if edit.get("freeze_spans"):
        report["freeze_spans"] = edit["freeze_spans"]
    write(out/"验收记录.json",report)
    return report, rows


def publish(job, info, edit, paths, dims, log):
    from female_translation import translated_cover
    brief = (job/"brief.md").read_text(encoding="utf-8-sig") if (job/"brief.md").exists() else ""
    cover=job/"thumbnail.jpg"
    assets=[digest(cover)] if info.get("video_id") and cover.is_file() else []
    localized=translated_cover(job,info,edit)
    if localized:
        assets.append(("cover.zh.png",digest(localized),info["companion_image"]["sha256"]))
    signature = key("delivery1",edit,brief,[digest(p/"complete.json") for p in paths],
                    digest(ROOT/"player.template"),*assets)
    base = job/("交付-"+signature[:12])
    out = base
    for candidate in job.glob(base.name+"*"):
        if intact(candidate):
            log.begin("复核交付缓存")
            log.advance("复核交付缓存",hit=True)
            return candidate
    if base.exists():
        out = job/(base.name+"-"+uuid.uuid4().hex[:6])
    with tempfile.TemporaryDirectory(dir=job) as tmp:
        tmp = Path(tmp)
        stage = tmp/"delivery"
        stage.mkdir()
        report, rows = assemble(tmp, stage, info, edit, paths, dims, log)
        guide(stage,report,rows,dims,brief)
        if info.get("video_id") and cover.is_file():
            shutil.copyfile(cover,stage/cover.name)
        if localized:
            shutil.copyfile(localized,stage/"full.png")
        write(stage/"edit.json",edit)
        seal(stage,[p for p in stage.rglob("*") if p.is_file()])
        os.rename(stage,out)
    return out
