"""Pipeline speech generation, separation and chapter encoding. Keep resumable artifacts."""
import os
import shutil
from pathlib import Path
import subprocess
import tempfile

from mycut import read, ff, require, digest, parse_srt
from jobstate import atomic, key, seal, intact
from timeline import output_dimensions, mix, styles, encode, qsv_works, ms
import music
import voicestudio
from narration import Queue
from edition import compile_edit


def render(job, info, edit, log, workers, encoder):
    plan, opts, chapters = compile_edit(edit, info)
    atomic(job/"plan.json", plan)
    atomic(job/"pronunciations.json", [
        dict(chapter=i,span=s["span"],text=t,say=v)
        for i,c in enumerate(chapters,1) for s in c["segments"]
        for t,v in s["lines"] if t!=v])
    require(digest(Path(info["source"])) == info["sha256"], "原片已改变，请重新准备任务")
    original = opts["language"] == "original"
    vc=opts.get("voice_engine") in ("openvoice","cosy08",voicestudio.VC)
    subs = job/("vc.srt" if vc and (job/"vc.srt").exists() else "source.srt")
    rows = parse_srt(subs) if (original or vc) and subs.exists() else []
    dims = output_dimensions(info["source"], opts)
    if "caption_box" in opts:
        x,y,w,h=opts["caption_box"]
        require(x>=0 and y>=0 and w>=120 and h>=40 and x+w<=dims[0] and y+h<=dims[2],
                "caption_box 尺寸或位置超出成片范围")
    logo=opts.get("logo_mask")
    logo_file=None
    if logo:
        from PIL import Image
        logo_file=job/logo["file"]
        require(logo_file.is_file(),"缺少 logo_mask 文件")
        with Image.open(logo_file) as mask:
            require(mask.size==(dims[0],dims[2]),"logo_mask 尺寸必须与成片一致")
        opts["logo_mask_digest"]=digest(logo_file)
    log.data["output_size"] = [dims[0],dims[2]]
    log.log(f"成片尺寸 {dims[0]}×{dims[2]}")
    with Queue(log, opts, chapters, workers) as queue:
        settings = job/"encoder.json"
        signature = key(info["sha256"], dims, encoder)
        chosen = None
        if settings.exists() and read(settings)["signature"] == signature:
            chosen = read(settings)["chosen"]
        if not chosen:
            chosen = "qsv" if encoder=="qsv" or (encoder=="auto" and queue.workers) else "x264"
        if chosen == "qsv" and not qsv_works(dims):
            log.log("Quick Sync 探测失败，切换 x264")
            chosen = "x264"
        if info.get("engine")=="0.5":
            from score05 import prepare
        else:
            prepare=music.prepare
        log.data["voice_engine"]=opts.get("voice_engine","original" if original else "kokoro")
        if opts.get("translation_voice"):
            from female_translation import VOICES
            log.data["voice_profile"]=VOICES[opts["translation_voice"]][2]
            log.log("本地中文女声译配 · "+log.data["voice_profile"])
        if opts.get("keyboard_mix"):
            log.data["keyboard_mix"]=opts["keyboard_mix"]
            log.log("C 版混音 · 本地轻键盘伴奏，旁白按自然时长播放")
        log.data["speaker"]=opts.get("speaker")
        if edit.get("continuous_music"):
            info = dict(info, continuous_music=True, music_tempo=edit.get("music_tempo",1))
        if vc:
            from conversion import convert, vocal_file, mix_voice, reference_file, selected_style
            if opts["voice_engine"]=="cosy08":
                import cosy08
                require(cosy08.ready(),"请运行 setup.cmd cosy08 并检查 voices/zh-female-07.flac")
                style=None
                vocal=vocal_file(job,info,log)
                recording=cosy08.convert_track(job,vocal,chapters,log)
                log.data["vc_style"]="07"
            elif opts["voice_engine"]==voicestudio.VC:
                from studio_conversion import convert_track
                style=None
                vocal=vocal_file(job,info,log)
                recording=convert_track(job,vocal,chapters,opts,log)
            else:
                style="07" if opts.get("vc_mode")=="fast" else selected_style(job,edit)
                reference=reference_file(job,style)
                vocal=vocal_file(job,info,log)
                recording=convert(job,vocal,reference,log)
            opts["voice_digest"]=digest(recording)
            for c in chapters:
                for s in c["segments"]:
                    s["video_span"]=s["span"]
                    s["span"]=s["audio_span"]
        tracks = prepare(job, info, chapters, log, queue.collect)
        if vc:
            for c in chapters:
                for s in c["segments"]:
                    s["span"]=s.pop("video_span")
        music_report=read(job/"music.json")
        raw_tag=music_report.get("raw_tag")
        original_track=music_report.get("original_track")
        inputs = key("chapter-box-v2" if "caption_box" in opts else "chapter-v2", info["sha256"], opts, queue.model, dims,
                     digest(subs) if rows else None)
        tone=None
        if vc and style:
            from conversion import style_voice
            adaptive=(style=="07" and opts["language"]=="zh" and
                      (opts.get("vc_mode")=="fast" or edit.get("vc_adaptive",info.get("vc_adaptive",False))))
            spans=[s["audio_span"] for c in chapters for s in c["segments"]] if adaptive else None
            recording=style_voice(job,recording,style,log,guide=vocal,adaptive_spans=spans)
            if adaptive:
                log.data["vc_adaptation"]=read(recording.parent/"profile.json")
            log.data["vc_style"]=style
            tone=digest(recording)
        if opts.get("female_profile"):
            import female07
            log.data["voice_profile"]=female07.STYLE
        while True:
            atomic(settings, {"chosen":chosen, "signature":signature})
            log.data["encoder"] = chosen
            log.data["workers"] = queue.workers
            log.log(f"视频编码 {chosen} · 配音进程 {queue.workers}")
            paths = []
            cursors = {}
            log.begin("分章制作", len(chapters))
            for i, c in enumerate(chapters, 1):
                queue.collect(c)
                if opts.get("moss_review"):
                    # Include the actual reviewed audio in the chapter checkpoint.
                    c["reviewed_audio"] = [queue.reports[s["narration"]]["sha256"]
                                           for s in c["segments"] if "narration" in s]
                # Only invalidate chapters using a changed separation result.
                bed_keys = sorted({(key(tracks[k]) if "start_sample" in tracks[k] else tracks[k]["tag"],cursors.get(k,0)) for s in c["segments"]
                                   for _,_,k in s.get("pieces",[])})
                cache=key(inputs, i, c, chosen, *bed_keys)
                prior=job/"chapters"/cache[:24]
                video_source=None
                if (raw_tag or original_track) and bed_keys:
                    raw_keys=sorted({(key(original_track or dict(tracks[k],tag=raw_tag)),cursors.get(k,0))
                        for s in c["segments"] for _,_,k in s.get("pieces",[])})
                    video_source=job/"chapters"/key(inputs,i,c,chosen,*raw_keys)[:24]
                reduce_center=bool(bed_keys and edit.get("reduce_music_center"))
                base_cache=key(cache,"center-v1") if reduce_center else cache
                folder=job/"chapters"/(key(base_cache,tone) if tone else base_cache)[:24]
                folder.mkdir(exist_ok=True, parents=True)
                if intact(folder):
                    if opts.get("moss_review"):
                        fixes = read(folder/"timings.json").get("caption_fixes", [])
                        log.data.setdefault("caption_fixes", {})[str(i)] = fixes
                    list(music.place(c,read(folder/"timings.json")["edits"],cursors))
                    log.advance("分章制作", hit=True)
                    paths.append(folder)
                    continue
                log.log(f"制作 {i}/{len(chapters)} · {c['title']}")
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    tmp = Path(tmp)
                    if vc:
                        frames,cues,edits=mix_voice(tmp,recording,c,rows)
                    else:
                        frames, cues, edits = mix(tmp, info["source"], c, queue.paths, original, rows)
                        if opts.get("moss_review"):
                            fixes = read(tmp/"timings.json").get("caption_fixes", [])
                            log.data.setdefault("caption_fixes", {})[str(i)] = fixes
                            log.log(f"第 {i} 章编码前字幕检查 · 修正 {len(fixes)} 处")
                        if opts.get("female_profile") and cues:
                            female07.master_narration(tmp,c,edits)
                    if opts["burn"]:
                        box = opts.get("caption_box")
                        spans = None
                        if box and not original and not vc:
                            spans = [(ms(offset),ms(offset+count))
                                     for s,(_,_,offset,count) in zip(c["segments"],edits)
                                     if s["lines"]]
                        styles(tmp/"caption.ass", cues, f"{i:02}  ·  {c['title']}", dims, box, spans,
                               opts.get("caption_credit"))
                    try:
                        lookup=prior if reduce_center or tone else video_source
                        if lookup and intact(lookup) and read(lookup/"timings.json")==read(tmp/"timings.json"):
                            shutil.copyfile(lookup/"video.mp4",tmp/"video.mp4")
                            log.log(f"第 {i} 章复用画面，重新混音")
                        else:
                            if logo_file:
                                shutil.copyfile(logo_file,tmp/"logo-mask.png")
                            encode(tmp, info["source"], frames, edits, dims, chosen, opts["burn"],
                                   bool(opts.get("output_height")),logo["spans"] if logo else None,
                                   c.get("freeze_spans"))
                    except (subprocess.CalledProcessError, ValueError):
                        if chosen != "qsv":
                            raise
                        log.log("Quick Sync 编码失败，整批回退 x264，保持视频参数一致")
                        chosen = "x264"
                        break
                    if opts.get("keyboard_mix"):
                        import keyboard_mix
                        keyboard_mix.master(tmp/"mix.wav",c,edits,i-1)
                    if bed_keys:
                        music.restore(job,tmp/"mix.wav",c,edits,tracks,cursors,reduce_center)
                        list(music.place(c,edits,cursors))
                    ff("-i",tmp/"video.mp4","-i",tmp/"mix.wav","-map","0:v","-map","1:a",
                       "-c:v","copy","-c:a","aac","-b:a","256k" if opts.get("keyboard_mix") else "160k","-metadata","title="+c["title"],
                       "-metadata:s:a:0","language="+{"zh":"zho","en":"eng"}.get(opts["language"],"und"),
                       "-movflags","+faststart",tmp/"chapter.mp4")
                    files = []
                    for name in ("video.mp4","mix.wav","chapter.mp4","chapter.srt","timings.json"):
                        os.replace(tmp/name, folder/name)
                        files.append(folder/name)
                    seal(folder, files)
                paths.append(folder)
                queue.collect()
                log.advance("分章制作")
            else:
                return paths, dims
