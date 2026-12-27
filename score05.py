"""Whole-recording music and game ambience extraction for new MyCut jobs."""
from pathlib import Path
import tempfile
import os
import numpy as np
import soundfile as sf

from mycut import ff, require, digest, read
from music import MODEL, MODEL_HASH, HOP, intervals, assign, loop_samples, RATE
from jobstate import key, seal, intact, atomic

# Local YAMNet class map in tools/yamnet_class_map.csv
FX=[48,352,420,421,422,428,430,439,453,454,460,462,463,464,466,478,483,498]
MUSIC=[132,133,267]
SPEECH=[0,1,2,3,5]


def classify(model,x):
    result=[]
    for i in range(0,len(x),7680*50):
        y=x[i:i+7680*51+240].copy()
        if len(y)<15600:
            y=np.pad(y,(0,15600-len(y)))
        scores=model.run(["output_0"],{"waveform":y})[0][:50]
        result.append(np.stack([scores[:,ids].max(1) for ids in (MUSIC,FX,SPEECH)],axis=1))
    return np.concatenate(result)


def classifier():
    import onnxruntime as ort
    require(MODEL.is_file() and digest(MODEL)==MODEL_HASH,"音乐分类模型缺失或损坏")
    opt=ort.SessionOptions()
    opt.intra_op_num_threads=2
    return ort.InferenceSession(str(MODEL),opt,providers=["CPUExecutionProvider"])


def spatial(x,speech,stereo):
    """Suppress components shared by L and R under speech; retain natural mono elsewhere."""
    mid=(x[:,:,0]+x[:,:,1])*.5
    side=(x[:,:,0]-x[:,:,1])*.5
    if not stereo:
        return mid,side
    ratio=np.abs(side)/(.0005+np.abs(mid))
    # A narrow stereo image at voice frequencies is likely centered narration.
    mask=np.clip((ratio-.12)/.43,0.,1.)**2
    protected=speech[:,None]
    return (mid*((1-protected)+protected*.42*mask)+side*protected*mask*.74,
            side*((1-protected)+protected*.58*mask))


def smooth(x,length,axis):
    pads=[(0,0),(0,0)]
    pads[axis]=(length//2+1,length//2)
    y=np.pad(x,pads,mode="edge").cumsum(axis=axis,dtype=np.float64)
    return ((y[length:]-y[:-length]) if axis==0 else (y[:,length:]-y[:,:-length]))/length


def split(x,probs,stereo=True):
    """Stream a single STFT with overlap. The two outputs share the original sample clock."""
    size=2048
    hop=512
    win=np.hanning(size).astype('float32')[:,None]
    # Bounded working set. Overlapping context also covers the harmonic estimate.
    for left in range(0,len(x),hop*320):
        right=min(len(x),left+hop*320)
        margin=hop*12
        a,b=left-margin,right+margin
        part=np.pad(x[max(0,a):b],((max(0,-a),max(0,b-len(x))),(0,0)))
        frames=np.lib.stride_tricks.sliding_window_view(part,size,axis=0)[::hop].transpose(0,2,1)
        freq=np.fft.rfft(frames*win,axis=1)
        times=(a+np.arange(len(frames))*hop+size/2)/RATE
        idx=np.clip((times/(HOP/1000)).astype(int),0,len(probs)-1)
        music,effects,voice=probs[idx].T
        guard=np.clip((voice-.015)*6,0,1)
        mid,side=spatial(freq,guard,stereo)
        amp=np.abs(mid)+np.abs(side)
        sustained=smooth(amp,15,0)
        transient=smooth(amp,13,1)
        # Harmonic/percussive soft mask, biased by the learned event class.
        strength=((.35+np.sqrt(music))/(.55+1.5*np.sqrt(effects)))[:,None]
        h=(sustained*strength)**2
        share=h/(h+transient**2+1.e-10)
        clean=np.stack([mid+side,mid-side],axis=2)
        def inverse(spec):
            data=np.fft.irfft(spec,axis=1)*win/1.5
            out=np.zeros_like(part)
            for i in range(4):
                s=data[i::4].reshape(-1,2)
                out[i*hop:i*hop+len(s)]+=s
            return out[margin:margin+right-left]
        music_data=inverse(clean*share[:,:,None])
        yield music_data,inverse(clean)-music_data


def read16(path,side=False):
    # 48k stems, box filter before downsampling for local classification.
    with sf.SoundFile(path) as f:
        dst=np.empty(len(f)//3,dtype='float32')
        for a in range(0,len(dst),16000*30):
            n=min(len(dst)-a,16000*30)
            x=f.read(n*3,dtype="float32")
            x=(x[:,0]-x[:,1])*.5 if side else x.mean(1)
            dst[a:a+n]=x.reshape(n,3).mean(1)
    return dst


def neighborhoods(v):
    y=np.pad(v,(1,1),mode="edge")
    return np.maximum.reduce([y[:-2],y[1:-1],y[2:]])


def analyze(path,model):
    mid=read16(path)
    side=read16(path,True)
    ratio=float(np.linalg.norm(side)/(np.linalg.norm(mid)+1e-6))
    prob=classify(model,mid)
    if ratio>.01:
        ambient=classify(model,np.clip(side*6,-1,1))
        prob[:,:2]=np.maximum(prob[:,:2],ambient[:,:2])
    # Preserve a score even when a strong transient coincides with it.
    prob[:,2]=neighborhoods(prob[:,2])
    return prob,ratio


def verified_period(x,rate):
    period=loop_samples(x,rate)
    if not period:
        return None
    # Reject a local coincidence caused by silence or a single loud event.
    for i in range(0,len(x)-period,rate):
        a=x[i:min(len(x)-period,i+rate)]
        b=x[i+period:i+period+len(a)]
        if len(a)>=rate//2 and np.dot(a,b)<.76*np.linalg.norm(a)*np.linalg.norm(b):
            return None
    return period


def unique_spans(x,regions):
    """Find exact consecutive cycles in musical cues. Also check for a run after an intro."""
    spans=[]
    removed=[]
    for start,end in regions:
        a,b=start*4,end*4
        at=a
        while at+16000<=b:
            stop=min(b,at+4000*90)
            period=verified_period(x[at:stop],4000)
            if not period and stop-at>=4000*12:
                # A finite repeating middle section can have both an intro and an outro.
                period=verified_period(x[at:at+4000*12],4000)
            if not period:
                at+=4000*4
                continue
            pos=at+period
            while pos+period<=b:
                one=x[at:at+period]
                two=x[pos:pos+period]
                if np.dot(one,two)<.80*np.linalg.norm(one)*np.linalg.norm(two) or not np.any(two):
                    break
                pos+=period
            if pos<at+period*2:
                at+=4000*4
                continue
            z=(at+period+2)//4
            spans.append([a//4,z])
            removed.append([z,(pos+2)//4])
            a=at=((pos+2)//4)*4
        if a<b:
            spans.append([a//4,end])
    return spans,removed

def extract(tmp,info,force,log,progress):
    import shutil
    original=tmp/"stereo.raw"
    ff("-i",info["source"],"-map","0:a:0","-ar",RATE,"-ac",2,"-f","f32le",original)
    x=np.memmap(original,dtype="float32",mode="r").reshape(-1,2)
    require(len(x)>0,"无法读取音乐")
    model=classifier()
    mid=x[:len(x)//3*3].reshape(-1,3,2).mean((1,2))
    side=x[:len(x)//3*3].reshape(-1,3,2)
    side=(side[:,:,0]-side[:,:,1]).mean(1)*.5
    ratio=float(np.linalg.norm(side)/(np.linalg.norm(mid)+1.e-6))
    p=classify(model,mid)
    if ratio>.01:
        ambient=classify(model,np.clip(side*6,-1,1))
        p[:,:2]=np.maximum(p[:,:2],ambient[:,:2])
    p[:,2]=neighborhoods(p[:,2])
    del mid,side
    duration=min(info["duration_ms"],len(x)//48)
    regions=intervals(p[:,0].tolist(),duration)
    events=intervals(p[:,1].tolist(),duration)
    report=dict(engine="0.5",detected_ms=regions,effects_ms=events,stereo_ratio=ratio,
        method="skip",skipped=not (force or regions),hop_ms=HOP,blocks=0,
        score_columns=["music","effect","speech"],scores=np.round(p,4).tolist(),removed_loops_ms=[],
        speech_rejected_ms=[],usable_ms=[],sample_rate=RATE)
    log.log(f"整轨分类 · 音乐 {len(regions)} 段 · 音效 {len(events)} 段 · 声道比 {ratio:.3f}")
    if report["skipped"]:
        return report
    if progress:
        progress()
    stereo=ratio>.01
    report["method"]="stereo-mask" if stereo else "mono-uvr"
    if not stereo and np.max(p[:,2])>.15:
        from local_audio import separate
        # A mono mix has no spatial cues. Load UVR just once for the whole recording.
        separate(info["source"],tmp)
        ff("-i",tmp/"instrumental.wav","-ac",2,"-ar",RATE,"-f","f32le",tmp/"mono.raw")
        del x
        x=np.memmap(tmp/"mono.raw",dtype="float32",mode="r").reshape(-1,2)
    elif not stereo:
        report["method"]="mono-music"
    if stereo and np.max(p[:,2])>.25:
        # Cover short false negatives between spoken phrases.
        v=p[:,2].copy()
        for _ in range(2):
            v=neighborhoods(v)
        p[:,2]=np.maximum(p[:,2],v*.45)
    n=0
    last=0
    def wav(path):
        return sf.SoundFile(path,'w',RATE,2,format="RF64",subtype="PCM_16")
    raw=tmp/"raw.wav"
    with wav(raw) as m,wav(tmp/"effects.wav") as e:
        for music,effects in split(x,p,stereo):
            m.write(music)
            e.write(effects)
            n+=len(music)
            pct=n*100//len(x)
            if pct-last>=20:
                last=pct
                log.log(f"整轨分离 {pct}%")
                if progress:
                    progress()
    del x
    # Check the isolated score independently; reject residual narration before remix.
    audio=read16(raw)
    scan=classify(model,np.clip(audio*5,-1,1))
    count=min(len(scan),len(p))
    speech=np.maximum(scan[:count,2],.50*neighborhoods(scan[:count,2]))
    unsafe=(speech>.60)&(p[:count,2]>.04)
    report["speech_rejected_ms"]=[[int(i)*HOP,min(duration,(int(i)+1)*HOP)] for i in np.flatnonzero(unsafe) if i*HOP<duration]
    report["residual_speech_score"]=np.round(speech,4).tolist()
    g=np.where(unsafe,0.,1.).astype('float32')
    # Make transient-only windows quiet; avoid cutting percussion in a sustained score.
    g[(p[:count,1]>.35)&(p[:count,0]<.025)]=0.
    # The class score is not an amplitude. Reduce ambiguous intervals progressively
    # while preserving the quieter notes behind speech.
    duck=np.interp(speech,[0,.05,.15,.30,.60],[1.,1.,.6,.14,.035])
    g=np.minimum(g,np.where(p[:count,2]>.04,duck,1.))
    grid=np.arange(count)*HOP*48+HOP*24
    with sf.SoundFile(raw) as src,wav(tmp/"music-full.wav") as dst:
        for start in range(0,n,10*RATE):
            data=src.read(10*RATE,dtype="float32")
            # Hold rejected intervals at zero; only ramp on their safe neighbours.
            pos=np.arange(start,start+len(data))
            env=np.minimum(np.interp(pos-HOP*9,grid,g),np.interp(pos+HOP*9,grid,g))
            dst.write(data*env[:,None])
    regions=intervals(np.maximum(p[:count,0],scan[:count,0]).tolist(),duration)
    report["detected_ms"]=regions
    reduced=read16(tmp/"music-full.wav")[::4].copy()
    _,drops=unique_spans(reduced,regions or [[0,duration]])
    report["removed_loops_ms"]=drops
    report["usable_ms"]=subtract(regions,drops)
    out=tmp/"score.wav"
    if not drops:
        try:
            os.link(tmp/"music-full.wav",out)
        except OSError:
            shutil.copyfile(tmp/"music-full.wav",out)
    else:
        with sf.SoundFile(tmp/"music-full.wav") as src,wav(out) as dst:
            for a,b in subtract([[0,duration]],drops):
                src.seek(a*48)
                for k in range(a*48,b*48,10*RATE):
                    data=src.read(min(10*RATE,b*48-k),dtype="float32")
                    ramp=min(960,len(data))
                    if k==a*48 and a:
                        data[:ramp]*=np.linspace(0,1,ramp)[:,None]
                    if k+len(data)==b*48 and b<duration:
                        data[-ramp:]*=np.linspace(1,0,ramp)[:,None]
                    dst.write(data)
    report.update(original_samples=n,stored_samples=sf.info(out).frames)
    return report


def subtract(spans,drops):
    for u,v in drops:
        spans=[[x,y] for a,b in spans for x,y in ((a,min(b,u)),(max(a,v),b)) if x<y]
    return spans


def balance(folder,report):
    """Lift quiet instrumentation with limited gain; screen the audible result for speech."""
    import shutil
    if report["skipped"]:
        return report
    tag=key("balance-v1",report["tag"])[:24]
    out=folder.parent/tag
    if intact(out):
        return read(out/"analysis.json")
    out.mkdir(exist_ok=True)
    model=classifier()
    raw=folder/"music-full.wav"
    music=read16(raw)
    length=len(music)
    step=7680
    grid=np.arange(0,length,step)
    rms=np.sqrt(np.add.reduceat(music**2,grid)/step)
    # Estimate local level over about 2.4 seconds; never normalize a near-silent gap.
    rms=np.sqrt(np.convolve(np.pad(rms*rms,2,mode='edge'),np.ones(5)/5,mode='valid'))
    gain=np.clip(.014/np.maximum(rms,.0001),1,5.5)
    risk=np.array(report["residual_speech_score"])
    confidence=classify(model,np.clip(music*8,-1,1))
    count=min(len(gain),len(risk),len(confidence))
    risk=np.maximum(risk[:count],confidence[:count,2])
    tonal=neighborhoods(confidence[:count,0])
    gain[:count]=1+(gain[:count]-1)*np.clip(tonal*5,.15,1)*np.clip(1-risk*4,0,1)
    centers=grid+step
    trial=music*np.interp(np.arange(length),centers,gain).astype("float32")
    check=classify(model,np.clip(trial*5,-1,1))
    reject=np.flatnonzero((check[:,2]>.34)&(check[:,0]<.55))
    for i in reject:
        gain[max(0,i-1):i+3]=0.
    # Reapply on stereo material. No time stretching, no changes to isolated effects.
    def render(name,spans):
        with sf.SoundFile(raw) as src, sf.SoundFile(out/name,"w",RATE,2,format="RF64",subtype="PCM_16") as dst:
            for a,b in spans:
                src.seek(a)
                for k in range(a,b,10*RATE):
                    data=src.read(min(10*RATE,b-k),dtype="float32")
                    g=np.interp(np.arange(k,k+len(data)),centers*3,gain)
                    z=min(960,len(data))
                    if a and k==a:
                        g[:z]*=np.linspace(0,1,z)
                    if b<len(src) and k+len(data)==b:
                        g[-z:]*=np.linspace(1,0,z)
                    dst.write(np.clip(data*g[:,None],-.94,.94))
    n=sf.info(raw).frames
    render("music-full.wav",[[0,n]])
    drops=report["removed_loops_ms"]
    if drops:
        render("score.wav",subtract([[0,n]],[[a*48,b*48] for a,b in drops]))
    else:
        shutil.copyfile(out/"music-full.wav",out/"score.wav")
    shutil.copyfile(folder/"effects.wav",out/"effects.wav")
    result=dict(report,raw_tag=report["tag"],tag=tag,additional_ducks_ms=(reject*HOP).tolist(),
                max_gain=round(float(max(gain)),2))
    atomic(out/"analysis.json",result)
    seal(out,[out/name for name in ("music-full.wav","score.wav","effects.wav","analysis.json")])
    return result


def retime_score(job,track,tempo):
    """Change tempo once on the isolated score, before chapter boundaries."""
    start=track["start_sample"]
    end=start+track["limit"]
    tag=key("score-tempo-v1",track["tag"],start,end,tempo)[:24]
    folder=job/"tracks"/tag
    folder.mkdir(exist_ok=True,parents=True)
    out=folder/"score.wav"
    if not intact(folder):
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            path=Path(temp)/"score.wav"
            ff("-i",job/"tracks"/track["tag"]/"score.wav","-af",
               f"atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS,atempo={tempo}",
               "-c:a","pcm_f32le",path)
            os.replace(path,out)
        seal(folder,[out])
    return dict(track,tag=tag,start_sample=0,limit=sf.info(out).frames)


def prepare(job,info,chapters,log,progress=None):
    wanted=[s for c in chapters for s in c["segments"] if s["bed"] in ("music","force_music")]
    if not wanted:
        atomic(job/"music.json",dict(skipped=True,blocks=0,engine="0.5"))
        return {}
    force=any(s["bed"]=="force_music" for s in wanted)
    tag=key("whole-05-v1",info["sha256"],MODEL_HASH,force)[:24]
    folder=job/"tracks"/tag
    folder.mkdir(exist_ok=True,parents=True)
    log.begin("背景整轨")
    hit=intact(folder)
    if not hit:
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            tmp=Path(tmp)
            report=extract(tmp,info,force,log,progress)
            report["tag"]=tag
            files=[]
            for name in ("music-full.wav","effects.wav","score.wav"):
                if (tmp/name).exists():
                    os.replace(tmp/name,folder/name)
                    files.append(folder/name)
            atomic(folder/"analysis.json",report)
            seal(folder,files+[folder/"analysis.json"])
    report=balance(folder,read(folder/"analysis.json"))
    tag=report["tag"]
    drops=report["removed_loops_ms"]
    selected=report["detected_ms"]+[s["span"] for s in wanted if s["bed"]=="force_music"]
    merged=[]
    for a,b in sorted(selected):
        if merged and merged[-1][1]>=a:
            merged[-1][1]=max(merged[-1][1],b)
        else:
            merged.append([a,b])
    # Decoded sample lengths round down to ms, container timestamps can round up.
    if (info.get("continuous_music") and merged and
            info.get("duration_ms")==merged[-1][1]+1):
        merged[-1][1]=info["duration_ms"]
    for s in wanted:
        s["bed"]="music"
    spans=assign(chapters,subtract(merged,drops))
    tracks={a:dict(tag=tag,span=[a,b],period_samples=None,
            start_sample=48*(a-sum(y-x for x,y in drops if y<=a)),limit=48*(b-a)) for a,b in spans}
    if info.get("continuous_music"):
        # One source score, one playback cursor across cuts and chapters.
        require(len(merged)==1 and not drops and spans and
                all(s["pieces"] and s["pieces"][0][:2]==list(s["span"]) for s in wanted),
                "连续回混需要同一段无重复配乐覆盖全部保留镜头")
        first,last=spans[0][0],spans[-1][1]
        for s in wanted:
            s["pieces"][0][2]=first
        tracks={first:dict(tag=tag,span=[first,last],period_samples=None,
                           start_sample=48*first,limit=48*(merged[0][1]-first))}
        report=dict(report,continuous_music=True)
        tempo=info.get("music_tempo",1)
        if tempo!=1:
            report.update(music_tempo=tempo,original_track=tracks[first])
            tracks[first]=retime_score(job,tracks[first],tempo)
    atomic(job/"music.json",dict(report,kept_ms=spans,tracks=list(tracks.values())))
    log.advance("背景整轨",hit=hit)
    log.log(f"整轨 {report['method']} · 回混 {len(spans)} 段 · 去重复 {len(drops)} 处")
    return tracks
