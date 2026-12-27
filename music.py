"""Detect music locally, separate kept sections and build a natural-speed score."""
from pathlib import Path
import os
import subprocess
import tempfile

from mycut import ROOT, digest, read, require
from jobstate import atomic, key, intact, seal

MODEL = ROOT / "tools/yamnet.onnx"
MODEL_HASH = "844ee869ca5426d12c6aa1876280c40099487bda74827da1ccbeeaffbe7143dd"
RATE = 48000
HOP = 480  # YAMNet milliseconds
BLOCK = 30000


def intervals(scores, duration):
    # Group closely spaced hits so speech masking a quiet score does not chop it up.
    hits = [i for i,s in enumerate(scores) if s >= .06]
    regions = []
    while hits:
        stop = next((n for n in range(1,len(hits)) if hits[n]-hits[n-1]>10),len(hits))
        g,hits = hits[:stop],hits[stop:]
        if len(g)<3 and max(scores[i] for i in g)<.55:
            continue
        a,b = max(0,(g[0]-1)*HOP), min(duration,g[-1]*HOP+1455)
        if a<b:
            regions.append([a,b])
    return regions


def detect(job,info,log):
    import numpy as np
    import onnxruntime as ort
    path = job/"music-detection.json"
    stamp = key("yamnet1",info["sha256"],MODEL_HASH)
    log.begin("音乐检测")
    if path.exists() and read(path).get("key")==stamp:
        log.advance("音乐检测",hit=True)
        return read(path)["regions_ms"]
    require(MODEL.exists() and digest(MODEL)==MODEL_HASH,"缺少音乐检测模型或校验失败，请执行 setup.cmd audio")
    opt=ort.SessionOptions()
    opt.intra_op_num_threads=3
    model=ort.InferenceSession(str(MODEL),sess_options=opt,providers=["CPUExecutionProvider"])
    scores=[]
    with tempfile.TemporaryDirectory(dir=job) as tmp:
        f=Path(tmp)/"mono.raw"
        subprocess.run(["ffmpeg","-v","error","-nostdin","-i",info["source"],"-map","0:a:0",
                        "-ac","1","-ar","16000","-f","f32le",str(f)],check=True)
        x=np.memmap(f,mode="r",dtype="float32")
        try:
            for i in range(0,len(x),7680*50):
                batch=x[i:i+7680*51+240].copy()
                if len(batch)<15600:
                    batch=np.pad(batch,(0,15600-len(batch)))
                # Index 132 is Music in the pinned AudioSet class map.
                scores.extend(model.run(["output_0"],{"waveform":batch})[0][:50,132].tolist())
        finally:
            del x
    regions=intervals(scores,info["duration_ms"])
    atomic(path,dict(key=stamp,model="YAMNet",hop_ms=HOP,regions_ms=regions,
                     music_score=[round(v,5) for v in scores]))
    log.advance("音乐检测")
    return regions


def assign(chapters,regions):
    """Mark source intersections without changing words, retained spans or original effects."""
    tracks=[]
    for chapter in chapters:
        for seg in chapter["segments"]:
            if seg["bed"] not in ("music","force_music"):
                continue
            a,b=seg["span"]
            seg["pieces"]=[]
            for start,end in ([seg["span"]] if seg["bed"]=="force_music" else regions):
                x,y=max(a,start),min(b,end)
                if y<=x:
                    continue
                if tracks and tracks[-1][1]==x:
                    tracks[-1][1]=y
                else:
                    tracks.append([x,y])
                seg["pieces"].append([x,y,tracks[-1][0]])
            seg["bed"]="score" if seg["pieces"] else "mute"
    return tracks


def loop_samples(signal, rate):
    """Conservative loop finder. Confirm repeated waveform, not just a steady beat."""
    import numpy as np
    step=rate//100
    n=len(signal)//step
    if n<400:
        return None
    x=signal[:n*step].astype('float32')
    env=np.sqrt((x.reshape(n,step)**2).mean(1))
    # A stationary sinusoid may beat against the short analysis windows.
    long_env=env[:n//10*10].reshape(-1,10).mean(1)
    if np.std(env)<.0008 or np.std(long_env)<.025*np.mean(long_env):
        return None
    centered=env-env.mean()
    spectrum=np.fft.rfft(centered,n=2*n)
    corr=np.fft.irfft(abs(spectrum)**2,n=2*n)[:n]/np.arange(n,0,-1)
    peaks=[i for i in range(200,n//2+1) if corr[i]>.50*corr[0] and corr[i-1]<corr[i]>=corr[i+1]]
    for i in sorted(sorted(peaks,key=corr.__getitem__,reverse=True)[:16]):
        # Refine a 10 ms envelope estimate to a sample-accurate phase.
        a=x[:rate]
        if np.std(a)<.0005:
            continue
        lo=i*step-step
        window=x[lo:lo+len(a)+2*step]
        lag=lo+int(np.argmax(np.correlate(window,a,'valid')))
        if lag*2>len(signal)+step or lag<=0:
            continue
        left,right=x[:-lag],x[lag:]
        if np.dot(left,right)>.78*float(np.linalg.norm(left))*float(np.linalg.norm(right)):
            return lag
    return None


def make_track(job,span,beds):
    import numpy as np
    import soundfile as sf
    a,b=span
    blocks=range(a//BLOCK,(b-1)//BLOCK+1)
    tag=key("track1",span,[beds[i][0].parent.name for i in blocks])[:22]
    folder=job/"tracks"/tag
    folder.mkdir(exist_ok=True,parents=True)
    path=folder/"score.wav"
    if not intact(folder):
        with tempfile.TemporaryDirectory(dir=folder) as td:
            raw=Path(td)/"raw.wav"
            with sf.SoundFile(raw,'w',RATE,2,format="RF64",subtype="PCM_16") as output:
                for i in blocks:
                    f,start=beds[i]
                    x,y=max(a,i*BLOCK),min(b,(i+1)*BLOCK)
                    chunk=sf.read(f,start=(x-start)*48,frames=(y-x)*48,dtype="float32")[0]
                    output.write(chunk)
            # Bound memory for long songs. Confirm candidate across the remaining track too.
            with sf.SoundFile(raw) as src:
                length=len(src)
                probe=src.read(180*RATE,dtype="float32").mean(1)
                period=loop_samples(probe[::12],4000)
                if period:
                    period*=12
                    for offset in range(len(probe),length,RATE*10):
                        src.seek(offset)
                        sample=src.read(RATE*10,dtype="float32").mean(1)[::12]
                        ref=probe[np.arange(offset,offset+12*len(sample),12)%period]
                        if np.dot(sample,ref)<.72*np.linalg.norm(sample)*np.linalg.norm(ref):
                            period=None
                            break
                src.seek(0)
                with sf.SoundFile(Path(td)/"track.wav","w",RATE,2,format="RF64",subtype="PCM_16") as out:
                    remaining=period or length
                    while remaining:
                        data=src.read(min(remaining,10*RATE),dtype="int16")
                        require(len(data)>0,"音乐轨长度异常")
                        out.write(data)
                        remaining-=len(data)
            os.replace(Path(td)/"track.wav",path)
            atomic(folder/"track.json",dict(span=span,source_samples=length,period_samples=period,
                                            stored_samples=period or length,tag=tag))
            seal(folder,[path,folder/"track.json"])
    return read(folder/"track.json")


def prepare(job,info,chapters,log,progress=None):
    from timeline import stem_blocks
    if not any(s["bed"] in ("music","force_music") for c in chapters for s in c["segments"]):
        atomic(job/"music.json",dict(detected_ms=[],kept_ms=[],blocks=0,tracks=[],skipped=True))
        return {}
    regions=detect(job,info,log) if any(s["bed"]=="music" for c in chapters for s in c["segments"]) else []
    spans=assign(chapters,regions)
    beds=stem_blocks(job,info,spans,log,progress)
    tracks={a:make_track(job,[a,b],beds) for a,b in spans}
    atomic(job/"music.json",dict(detected_ms=regions,kept_ms=spans,blocks=len(beds),tracks=list(tracks.values())))
    log.log(f"音乐保留 {len(tracks)} 段，分离 {len(beds)} 块，确认循环 {sum(bool(t['period_samples']) for t in tracks.values())} 段")
    return tracks


def place(chapter,edits,cursors):
    from timeline import STEP
    for seg,(a,b,frame,count) in zip(chapter["segments"],edits):
        a,b=seg.get("audio_span",(a,b))
        for x,y,track in seg.get("pieces",[]):
            left=round((x-a)*count*STEP/(b-a))
            right=round((y-a)*count*STEP/(b-a))
            offset=cursors.get(track,0)
            cursors[track]=offset+right-left
            yield track,frame*STEP+left,right-left,offset,seg["gain"],y


def attenuate_center(x):
    """Reduce residual centered speech in a stereo bed. Keep the side channel intact."""
    import numpy as np
    mid=(x[:,0]+x[:,1])*.5
    side=(x[:,0]-x[:,1])*.5
    block=RATE//40
    starts=np.arange(0,len(x),block)
    ratio=np.add.reduceat(side**2,starts)/(np.add.reduceat(mid**2,starts)+1e-8)
    weights=np.clip(1.45*ratio,.045,1.)
    center=mid*np.interp(np.arange(len(x)),starts+block//2,weights)
    return np.column_stack((center+side,center-side)).astype("float32")


def restore(job,wav,chapter,edits,tracks,cursors,reduce_center=False):
    """Mix after retiming. Natural playback continues across cuts within a track."""
    import numpy as np
    import soundfile as sf
    with sf.SoundFile(wav,"r+") as out:
        for track,pos,n,offset,gain,end in place(chapter,edits,dict(cursors)):
            spec=tracks[track]
            period=spec["period_samples"]
            with sf.SoundFile(job/"tracks"/spec["tag"]/"score.wav") as src:
                require(len(src)>0,"背景音乐轨为空")
                base=spec.get("start_sample",0)
                length=min(spec.get("limit",len(src)),len(src)-base)
                done=0
                while done<n:
                    index=offset+done
                    if not period and index>=length:
                        break
                    src.seek(base+index%length)
                    x=src.read(min(n-done,RATE*5,length-index%length),dtype="float32")
                    require(len(x),"音乐轨读取失败")
                    if reduce_center:
                        x=attenuate_center(x)
                    idx=np.arange(len(x))
                    ramp=np.minimum(1,(idx+index)/(RATE*.035))
                    if period:
                        phase=(index+idx)%period
                        ramp=np.minimum(ramp,np.minimum(phase,period-phase)/(RATE*.005))
                    else:
                        ramp=np.minimum(ramp,(length-index-idx)/(RATE*.1))
                    if end==spec["span"][1]:
                        ramp=np.minimum(ramp,(n-done-idx)/(RATE*.1))
                    out.seek(pos+done)
                    mix=out.read(len(x),dtype="float32")+x*(gain*ramp[:,None])
                    out.seek(pos+done)
                    out.write(np.clip(mix,-.99,.99).astype("float32"))
                    done+=len(x)
