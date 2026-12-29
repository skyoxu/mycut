"""Build the audio, subtitles and the frame-accurate video timeline from one edit."""
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import unicodedata

from jobstate import key, seal, intact
from mycut import digest, ff, run, require, save_srt, write
from local_audio import UVR, separate

FPS, RATE = 24, 48000
STEP = RATE//FPS


def ms(frames):
    return round(frames*1000/FPS)


def probe(path):
    return json.loads(run("ffprobe", "-v", "error", "-show_streams", "-show_format",
                          "-show_chapters", "-of", "json", path))


def dimensions(src, burn):
    stream = next(s for s in probe(src)["streams"] if s["codec_type"] == "video")
    w, h = stream["width"], stream["height"]
    if any(int(d.get("rotation", 0)) % 180 for d in stream.get("side_data_list", [])):
        w, h = h, w
    w += w % 2
    h += h % 2
    return w, h, h + (max(24, round(w/32)*2) if burn else 0)


def output_dimensions(src, opts):
    """Keep source measurement separate from export sizing and caption layout."""
    limit = opts.get("output_height")
    cover = opts.get("replace_caption_px",0)
    band = opts["burn"] and opts.get("subtitle_layout")!="overlay" and not (limit or cover)
    w,h,full = dimensions(src,band)
    if limit:
        # Fit within the selected landscape or portrait frame, never upscale.
        factor = min(1, limit/min(w,h), (limit*16/9)/max(w,h))
        w = max(2,2*round(w*factor/2))
        full = max(2,2*round(h*factor/2))
        cover = min(full-2, max(2,2*round(cover*full/h/2))) if cover else 0
        h = full
    return w,h-cover,full


def suppress_leakage(folder):
    """Use the estimated vocal spectrum as a soft mask on UVR's instrumental stem."""
    import numpy as np
    import soundfile as sf
    music, rate = sf.read(folder/"instrumental.wav",dtype="float32")
    voice, _ = sf.read(folder/"vocals.wav",dtype="float32")
    n = 2048
    window = np.hanning(n)[:,None].astype("float32")
    clean = np.zeros_like(music)
    for start in range(0,len(music)-n+1,n//4):
        span = slice(start,start+n)
        m = np.fft.rfft(music[span]*window,axis=0)
        v = np.fft.rfft(voice[span]*window,axis=0)
        gain = np.clip(1.18*abs(m)/(abs(m)+.7*abs(v)+.0001),.01,1)**2.5
        clean[span] += np.fft.irfft(m*gain,axis=0)*window/1.5
    sf.write(folder/"clean.wav",clean,rate)


def stem_blocks(job, info, spans, log, progress=None):
    # Only blocks overlapping a requested music interval need UVR.
    blocks = sorted({i for a, b in spans for i in range(a//30000, (b-1)//30000+1)})
    beds = {}
    if not blocks:
        return beds
    model = digest(UVR)
    log.begin("背景分离", len(blocks))
    for i in blocks:
        a = max(0, i*30000-2000)
        b = min(info["duration_ms"], (i+1)*30000+2000)
        folder = job/"beds"/key(info["sha256"], model, a, b, "uvr2")[:20]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder/"music.wav"
        hit = intact(folder)
        if not hit:
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                tmp = Path(tmp)
                ff("-ss", a/1000, "-i", info["source"], "-t", (b-a)/1000,
                   "-vn", "-ac", 2, "-ar", 44100, tmp/"mix-in.wav")
                separate(tmp/"mix-in.wav", tmp)
                suppress_leakage(tmp)
                ff("-i", tmp/"clean.wav", "-ar", RATE, tmp/"out.wav")
                os.replace(tmp/"out.wav", path)
                seal(folder, [path])
        beds[i] = (path, a)
        log.advance("背景分离", hit=hit)
        if progress:
            progress()
    return beds


def fade(data, millis=8):
    import numpy as np
    n = min(len(data)//2, millis*48)
    if n:
        ramp = np.linspace(0, 1, n).reshape((-1,)+(1,)*(data.ndim-1))
        data[:n] *= ramp
        data[-n:] *= ramp[::-1]
    return data


def speech(path):
    import numpy as np
    import soundfile as sf
    x, sr = sf.read(path, dtype="float32")
    require(sr == 24000 and x.ndim == 1 and len(x) > 1000, "Invalid speech file")
    clip = np.empty(2*len(x), dtype="float32")
    clip[::2] = x
    clip[1::2] = (x+np.roll(x, -1))*.5
    clip *= min(.094/max(.001, np.sqrt(np.mean(clip**2))), .935/max(abs(clip).max(), .001))
    return fade(clip)


def background(src, segment, length):
    import numpy as np
    a, b = segment["span"]
    raw = subprocess.check_output(["ffmpeg","-nostdin","-v","error","-ss",str(a/1000),
        "-i",str(src),"-t",str((b-a)/1000),"-vn","-ar","48000","-ac","2","-f","f32le","-"])
    require(raw, "空背景音轨")
    tempo = len(raw)/8/length
    if abs(tempo-1) > .005:
        chain = []
        while tempo < .5:
            chain.append("atempo=0.5")
            tempo *= 2
        chain.append(f"atempo={tempo:.8f}")
        raw = subprocess.check_output(["ffmpeg","-v","error","-f","f32le","-ar","48000","-ac","2",
            "-i","-","-af",",".join(chain),"-f","f32le","-"], input=raw)
    return fade(np.frombuffer(raw, dtype=np.float32).reshape(-1,2)[:length].copy(), 20)


def phrase_edges(clip, lines):
    """Snap subtitle changes to quiet syllable boundaries without slicing the voice."""
    import numpy as np
    n=len(clip)
    weights=[max(1,sum(1.45 if ch in "。？！…!?" else 1 for ch in text)) for _,text in lines]
    edges=[0]
    hop=RATE//100
    power=np.mean(clip[:n//hop*hop].reshape(-1,hop)**2,axis=1)
    energy=np.convolve(power,[.15,.2,.3,.2,.15],"same")
    for i,weight in enumerate(np.cumsum(weights)[:-1]):
        expected=n*weight/sum(weights)
        radius=min(RATE*1.15,n*min(weights[i:i+2])*.42/sum(weights))
        ticks=np.arange(len(energy))
        distance=(ticks*hop-expected)/max(radius,1)
        cost=distance**2 + np.clip(energy/.0002,0,1)*1.2
        nearest=int(cost.argmin())*hop
        edges.append(nearest if abs(expected-nearest)<radius else round(expected))
    edges.append(n)
    return edges


def paragraph(path, duration):
    import numpy as np
    clip=speech(path)
    # Limit time compression for slow readings. Longer paragraphs extend the shot.
    tempo=min(1.16,len(clip)/RATE/max(.5,duration-.24))
    if tempo>1.025:
        raw=subprocess.check_output(["ffmpeg","-v","error","-f","f32le","-ar",str(RATE),
             "-ac","1","-i","-","-af",f"atempo={tempo:.6f}","-f","f32le","-"],input=clip.tobytes())
        clip=fade(np.frombuffer(raw,dtype="float32").copy())
    return clip


def checked_edges(clip, lines, fixes, offset):
    """Review the final tempo-adjusted voice, before adding music or encoding."""
    import numpy as np
    lines = list(lines)
    while True:
        edges = phrase_edges(clip, lines)
        for i, (a, b) in enumerate(zip(edges, edges[1:])):
            region = clip[a:b]
            quiet = not len(region) or np.mean(region**2) < 1e-4
            if not quiet and b-a >= RATE*.48:
                continue
            candidates = [k for k in (i-1,i) if 0 <= k < len(lines)-1]
            if not candidates:
                require(not quiet, "整段配音静音，请核对：" + lines[i][0][:24])
                continue
            k = min(candidates, key=lambda j: len(lines[j][0])+len(lines[j+1][0]))
            text = lines[k][0]+lines[k+1][0]
            if len(text)>26:
                # A long neighbour cannot be merged legibly. Keep each caption
                # and share the available spoken interval between the two.
                lo, hi = edges[k], edges[k+2]
                cut = lo + round((hi-lo)*len(lines[k][0])/len(text))
                if all(len(v) and np.mean(v**2)>=1e-4 for v in (clip[lo:cut],clip[cut:hi])):
                    edges[k+1] = cut
                    fixes.append(dict(ms=round((offset+a)/48), text=lines[i][0], action="retime"))
                    continue
                require(not quiet, "字幕落在静音区且相邻字幕过长，请拆句：" + lines[i][0])
                continue
            fixes.append(dict(ms=round((offset+a)/48), text=lines[i][0], action="merge"))
            lines[k:k+2] = [(text, lines[k][1]+lines[k+1][1])]
            break
        else:
            return lines, edges


def mix(folder, src, chapter, voices, original, source_rows):
    import numpy as np
    import soundfile as sf
    from mycut import remap
    cues, edits, frames = [], [], 0
    fixes = []
    with sf.SoundFile(folder/"mix.wav", "w", RATE, 2, subtype="PCM_16") as out:
        for seg in chapter["segments"]:
            a, b = seg["span"]
            lines = seg["lines"]
            duration = (b-a)/1000
            if "narration" in seg:
                clips=[paragraph(voices[seg["narration"]],duration)]
            else:
                clips = [] if original else [speech(voices[t]) for _, t in lines]
            if clips:
                spoken = sum(map(len, clips))/RATE
                seconds = max(spoken + .135*(len(clips)-1)+.26,
                              min(duration, spoken*1.08+.57), duration/chapter["max_speed"])
                size = math.ceil(seconds*FPS)
            else:
                size = max(1, round(duration*FPS))
            data = np.zeros((size*STEP,2), "float32")
            if seg["bed"] == "original":
                bed = background(src, seg, len(data))
                data[:len(bed)] += bed * seg["gain"]
            gap = (len(data)-sum(map(len, clips)))/(len(clips)+.7)
            pos = round(.47*gap)
            for clip, (caption, _) in zip(clips, lines):
                data[pos:pos+len(clip)] += clip[:,None]
                start = frames*STEP+pos
                end = start+len(clip)+min(int(.65*gap), 10000)
                if "narration" in seg:
                    if "reviewed_audio" in chapter:
                        lines, edges = checked_edges(clip,lines,fixes,start)
                    else:
                        edges=phrase_edges(clip,lines)
                    edges[-1]=end-start
                    for (text,_),left,right in zip(lines,edges,edges[1:]):
                        cues.append([round((start+left)/48),round((start+right)/48),text])
                else:
                    cues.append([round(start/48), round(end/48), caption])
                pos += len(clip)+round(gap)
            if original:
                for x, y, text in remap(source_rows, [[a,b]]):
                    start = ms(frames)+round(x*size*1000/FPS/(b-a))
                    end = min(ms(frames+size), ms(frames)+round(y*size*1000/FPS/(b-a)))
                    if start < end:
                        cues.append([start, end, text])
            edits.append([a,b,frames,size])
            frames += size
            out.write(data/max(1., float(abs(data).max())/.985))
    save_srt(folder/"chapter.srt", cues)
    timing = {"edits":edits, "frames":frames, "cues":cues}
    if "reviewed_audio" in chapter:
        timing["caption_fixes"] = fixes
    write(folder/"timings.json", timing)
    return frames, cues, edits


def ass_time(t):
    k = round(t/10)
    return f"{k//360000}:{k//6000%60:02d}:{k//100%60:02d}.{k%100:02d}"


def styles(path, cues, title, dims, caption_box=None, box_spans=None, caption_credit=None):
    w, h, vh = dims
    y = round((h+vh)/2)
    data = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {vh}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,Microsoft YaHei,56,&H00FAFAFA,&H0,&H0,&H0,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1
Style: Tag,Microsoft YaHei,34,&H00ACDE79,&H0,&H0,&H0,-1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    def line(style, x, width, size, a, b, text):
        safe = " ".join(text.split()).translate(str.maketrans("\\{}", "＼｛｝"))
        units = sum(1 if unicodedata.east_asian_width(c) in "WF" else .62 for c in safe)
        size = max(1, int(min(size, width/max(1,units))))
        return f"Dialogue: 0,{a},{b},{style},,0,0,0,,{{\\pos({x},{y})\\fs{size}}}{safe}\n"
    if caption_box:
        # Cover only the original subtitle area, leaving corner credits untouched.
        from PIL import ImageFont
        import re
        x,top,width,height=caption_box
        font=ImageFont.truetype("arialbd.ttf",100)
        # Keep the original artwork visible on dialogue-free cuts and end cards.
        runs = []
        for a,b in (box_spans if box_spans is not None else [(0,32400000)]):
            if runs and runs[-1][1] == a:
                runs[-1][1] = b
            else:
                runs.append([a,b])
        for a,b in runs:
            data+=f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Main,,0,0,0,,{{\\an7\\pos({x},{top})\\p1\\1c&H151316&}}m 0 0 l {width} 0 {width} {height} 0 {height}\n"
            if caption_credit is not None:
                num,_,name=title.partition("  ·  ")
                def label(px,py,size,color,text,anchor):
                    safe=" ".join(text.split()).translate(str.maketrans("\\{}", "＼｛｝"))
                    return (f"Dialogue: 1,{ass_time(a)},{ass_time(b)},Main,,0,0,0,,"
                            f"{{\\an{anchor}\\pos({px},{py})\\fs{size}\\1c&H{color}&}}{safe}\n")
                mid=top+height//2
                inset=round(width*.021)
                side=round(width*.202)
                left,right=x+inset,x+width-inset
                data+=label(left,mid-height//6,round(height*.21),"92BBDD","CHAPTER  "+num,4)
                title_size=min(round(height*.27),int((side-inset)*100/max(1,font.getlength(name))))
                data+=label(left,mid+height//7,title_size,"DEDCDC",name,4)
                for index,text in enumerate(caption_credit):
                    data+=label(right,mid+(2*index-1)*round(height*.18),round(height*.248),"F3F3F3",text,6)
        if caption_credit is not None:
            x+=round(width*.202)
            width-=2*round(width*.202)
        for a,b,text in cues:
            words=text.translate(str.maketrans("\\{}", "＼｛｝")).split()
            if re.search(r"[\u3400-\u9fff]",text):
                # Arial's missing-glyph widths underestimate CJK text.
                caption=" ".join(words)
                units=sum(1 if unicodedata.east_asian_width(c) in "WF" else .65 for c in caption)
                size=max(1,int(min(w*.039,height*.72,(width-30)/max(units,1))))
                data+=f"Dialogue: 1,{ass_time(a)},{ass_time(b)},Main,,0,0,0,,{{\\pos({x+width//2},{top+height//2})\\fnMicrosoft YaHei\\b1\\fs{size}}}{caption}\n"
                continue
            def measure(t):
                return font.getlength(t)/100
            full=" ".join(words)
            rows=[full]
            size=min(round(w*.030), (height-8)//2)
            available=width-36
            if len(words)>1 and measure(full)*size>available:
                def cost(i):
                    left,right=" ".join(words[:i])," ".join(words[i:])
                    return max(measure(left),measure(right)) - (1.1 if re.search(r"[,.;!?]$",left) else 0)
                k=min(range(1,len(words)),key=cost)
                rows=[" ".join(words[:k])," ".join(words[k:])]
            size=max(1,min(size,int(available/max(map(measure,rows)))))
            caption=r"\N".join(rows)
            data+=f"Dialogue: 1,{ass_time(a)},{ass_time(b)},Main,,0,0,0,,{{\\pos({x+width//2},{top+height//2})\\fnArial\\b1\\fs{size}}}{caption}\n"
        path.write_text(data,encoding="utf8")
        return
    if h == vh:
        # Retain the full artwork. Give the text a warm white fill and dark outline.
        y = round(.898*h)
        style = ("Style: Story,Microsoft YaHei,56,&H00E5F1F5,&H0,&H1007080B,&H90000000,"
                 f"0,0,0,0,100,100,0,0,1,{w*.00185:.2f},{w*.0011:.2f},5,0,0,0,1\n")
        data = data.replace("\n[Events]",style+"\n[Events]")
        for a,b,text in cues:
            data += line("Story", round(w/2), .90*w, .031*w, ass_time(a), ass_time(b), text)
        path.write_text(data, encoding="utf8")
        return
    data += line("Tag", round(.094*w), .16*w, .018*w, "0:00:00.00", "9:00:00.00", title)
    for a,b,text in cues:
        data += line("Main", round(.59*w), .77*w, .031*w, ass_time(a), ass_time(b), text)
    path.write_text(data, encoding="utf8")


def codec(name):
    if name == "qsv":
        return ["-c:v","h264_qsv","-preset","veryfast","-global_quality","20","-bf","0","-pix_fmt","nv12"]
    return ["-c:v","libx264","-threads","4","-preset","ultrafast","-crf","16","-pix_fmt","yuv420p"]


def qsv_works(dims):
    w, _, h = dims
    try:
        subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i",f"color=s={w}x{h}",
                        "-frames:v","8",*codec("qsv"),"-f","null","-"], timeout=15,
                       check=True, capture_output=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def encode(folder, src, frames, edits, dims, encoder, burn, resize=False, logo_spans=None,
           freeze_spans=None):
    base = edits[0][0]
    # A balanced expression avoids deep nesting on chapters with many short cuts.
    def mapping(items):
        if len(items) == 1:
            a,b,pos,n = items[0]
            return f"({pos}+(PTS*TB-{(a-base)/1000:.3f})*{n*1000/(b-a):.10f})"
        mid = len(items)//2
        return (f"if(lt(PTS*TB,{(items[mid][0]-base)/1000:.3f}),"
                f"{mapping(items[:mid])},{mapping(items[mid:])})")
    ranges = []
    for a,b,*_ in edits:
        if ranges and a == ranges[-1][1]:
            ranges[-1][1] = b
        else:
            ranges.append([a,b])
    select = "+".join(f"between(t,{(a-base)/1000:.3f},{(b-base)/1000-.0001:.4f})" for a,b in ranges)
    clock, tail = "setpts=PTS-STARTPTS", "stop_duration=2"
    if freeze_spans:
        # Drop unsafe frames before retiming. Preserve timestamp gaps so fps
        # holds the last safe frame (or backfills from the first safe frame).
        clock, tail = "settb=AVTB", f"stop={frames}"
        def intervals(spans):
            return "+".join(f"between(round(pts/1000),{a-base},{b-base-1})" for a,b in spans)
        select = f"({intervals(ranges)})*not({intervals(freeze_spans)})"
    w,h,height = dims
    scale = f"scale={w}:{height}:flags=lanczos," if resize else ""
    # h is the image area above the caption band. Normally the entire frame is kept.
    crop=f"crop={w}:{h}:0:0," if burn else ""
    vf = (f"{clock},select='{select}',settb=AVTB,setpts='({mapping(edits)})/{FPS}/TB',"
          f"fps={FPS}:start_time=0,tpad=stop_mode=clone:{tail},{scale}{crop}pad={w}:{height}:0:0:color=0x101d2a")
    if logo_spans:
        frame_spans=[]
        for a,b,offset,count in edits:
            for left,right in logo_spans:
                if max(a,left)>=min(b,right):
                    continue
                start=offset+math.floor((max(a,left)-a)*count/(b-a))
                end=offset+math.ceil((min(b,right)-a)*count/(b-a))
                if frame_spans and frame_spans[-1][1]==start:
                    frame_spans[-1][1]=end
                else:
                    frame_spans.append([start,end])
        if frame_spans:
            enabled="+".join(f"between(n,{a},{b-1})" for a,b in frame_spans)
            vf+=f",removelogo=filename=logo-mask.png:enable='{enabled}'"
    if burn:
        vf += ",ass=caption.ass"
    (folder/"filter.txt").write_text(vf, encoding="ascii")
    run("ffmpeg","-v","error","-nostdin","-n","-threads",2,"-ss",base/1000,
        "-t",(edits[-1][1]-base)/1000,"-i",src,"-map","0:v:0","-an","-filter_threads",1,
        "-/filter:v","filter.txt","-frames:v",frames,*codec(encoder),"-g",120,
        "-video_track_timescale",24000,"video.mp4",cwd=folder)
    require(int(probe(folder/"video.mp4")["streams"][0]["nb_frames"]) == frames, "编码帧数不匹配")
