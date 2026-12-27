"""Local recording-to-recording OpenVoice V2 conversion. No subtitle synthesis."""
import os
from pathlib import Path
import subprocess
import tempfile

import numpy as np
import soundfile as sf

from mycut import ROOT, digest, require, read
from jobstate import key, atomic, intact, seal
import female07

MODELS=ROOT/"tools"/"openvoice-v2"
SR=22050
HOP=256

# Post-process only the isolated VC stem. Keep the source clock and the backing track.
VOICE_STYLES={
    female07.STYLE: female07.FILTER,
    "clear": "highpass=f=120,rubberband=pitch=1.10957:formant=shifted:pitchq=quality:transients=mixed,equalizer=f=880:t=q:w=1.1:g=-1.2,equalizer=f=3200:t=q:w=1:g=2.4,equalizer=f=6900:t=q:w=2:g=-1.4",
    "spark": "highpass=f=140,rubberband=pitch=1.16878:formant=shifted:pitchq=quality:transients=mixed,equalizer=f=900:t=q:w=1:g=-1.4,equalizer=f=2850:t=q:w=1.25:g=3.2,equalizer=f=4700:t=q:w=1.4:g=1.3,equalizer=f=7050:t=q:w=1.5:g=-2.2,chorus=0.94:0.94:8:0.075:0.8:0.45",
}


def style_voice(job,recording,style,log,guide=None,adaptive_spans=None):
    from mycut import ff
    effect=VOICE_STYLES[style]
    tag=key("vc-tone-1",digest(recording),effect)[:24]
    if style==female07.STYLE:
        guide=guide or recording
        tag=key(female07.VERSION,tag,digest(guide))[:24]
        if adaptive_spans is not None:
            tag=key(tag,female07.ADAPTIVE_VERSION,female07.TARGET_HZ,adaptive_spans)[:24]
    folder=job/"vc-tone"/tag
    folder.mkdir(parents=True,exist_ok=True)
    out=folder/"voice.wav"
    log.begin("女声音色调整")
    hit=intact(folder)
    if not hit and style==female07.STYLE:
        profile=None
        version=female07.VERSION
        if adaptive_spans is not None:
            version=female07.ADAPTIVE_VERSION
            profile=female07.tuning(guide,recording,adaptive_spans)
            log.log(f"07 {profile['mode']} · 原声 {profile['source']['hz']} Hz · 转换后 {profile['converted']['hz']} Hz · 调整 {profile['semitones']:+.2f} 半音")
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            path=Path(tmp)/"master.wav"
            female07.master(recording,path,guide,profile)
            if profile:
                profile["result"]=female07.pitch_stats(path,adaptive_spans)
            os.replace(path,out)
        atomic(folder/"profile.json",dict(style=style,version=version,frames=sf.info(out).frames,**(profile or {})))
        seal(folder,[out,folder/"profile.json"])
    elif not hit:
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            path=Path(tmp)/"filtered.wav"
            meta=sf.info(recording)
            require(meta.channels==1 and meta.samplerate==48000,"需要 48 kHz 单声道人声")
            ff("-i",recording,"-af",effect+f",apad,atrim=end_sample={meta.frames}",
               "-c:a","pcm_f32le",path)
            require(sf.info(path).frames==meta.frames,"人声时长有偏差")
            with sf.SoundFile(path) as src:
                energy=0.
                peak=0.
                for block in src.blocks(blocksize=48000,dtype="float32"):
                    energy+=float(block@block)
                    peak=max(peak,float(np.max(abs(block))))
            require(np.isfinite(energy) and energy>0,"音色调整后音频无效")
            gain=min(.099/(energy/meta.frames)**.5,.92/peak)
            ff("-i",path,"-af",f"volume={gain}","-c:a","pcm_s24le",Path(tmp)/out.name)
            os.replace(Path(tmp)/out.name,out)
        atomic(folder/"profile.json",dict(style=style,effect=effect,frames=meta.frames,gain=gain))
        seal(folder,[out,folder/"profile.json"])
    log.advance("女声音色调整",hit=hit)
    return out


def selected_style(job,edit):
    if "vc_style" in edit:
        return edit["vc_style"]
    if (edit.get("language")=="zh" and edit.get("voice_engine")=="openvoice"
            and not (job/"vc-reference.wav").exists()):
        return female07.STYLE
    return None


def reference_file(job,style=None):
    """A local synthetic voice supplies the timbre only, never the commentary."""
    if style==female07.STYLE:
        require(female07.REFERENCE.is_file(),"缺少 07 号中文女声参考音色")
        return female07.REFERENCE
    ref=job/"vc-reference.wav"
    if ref.is_file():
        return ref
    from narration import fast_voice
    speak=fast_voice({"speaker":0,"speed":1.0})
    audio,rate=speak("这次年度评选，最让我意外的是，四部作品并列第三。")
    with tempfile.TemporaryDirectory(dir=job) as temp:
        path=Path(temp)/"reference.wav"
        sf.write(path,audio,rate)
        path.rename(ref)
    return ref


def mono(path, seconds=None):
    args=["ffmpeg","-nostdin","-v","error","-i",str(path)]
    if seconds:
        args+=["-t",str(seconds)]
    result=subprocess.check_output(args+["-vn","-ar",str(SR),"-ac","1","-f","f32le","-"])
    return np.frombuffer(result,dtype="<f4").copy()


def spectrum(x):
    frames=np.lib.stride_tricks.sliding_window_view(np.pad(x,384,mode="reflect"),1024)[::HOP]
    vals=np.fft.rfft(frames*np.hanning(1025)[:-1].astype("float32"),axis=1)
    return np.sqrt(vals.real**2+vals.imag**2+1e-6).astype("float32")[None]


class Converter:
    def __init__(self,threads=3):
        import onnxruntime as rt
        cfg=rt.SessionOptions()
        cfg.intra_op_num_threads=threads
        cfg.inter_op_num_threads=1
        cfg.graph_optimization_level=rt.GraphOptimizationLevel.ORT_ENABLE_ALL
        cfg.add_session_config_entry("session.intra_op.allow_spinning","0")
        def model(name):
            path=MODELS/name
            hashes=read(ROOT/"models05.json")["openvoice-v2"]["files"]
            require(path.is_file() and digest(path)==hashes[name],"请用 setup.cmd audio 安装 OpenVoice V2")
            return rt.InferenceSession(str(path),cfg,providers=["CPUExecutionProvider"])
        self.encoder=model("tone_encoder.onnx")
        self.converter=model("tone_converter.onnx")

    def embed(self,x):
        return self.encoder.run(None,{self.encoder.get_inputs()[0].name:spectrum(x)})[0].reshape(1,256,1)

    def run(self,x,source,target,tau=.15):
        spec=spectrum(x).transpose(0,2,1).copy()
        inputs=dict(spec=spec,lengths=np.array([spec.shape[-1]],np.int64),
                    source=source,target=target,tau=np.array([tau],np.float32))
        return self.converter.run(None,inputs)[0].ravel()


def vocal_file(job,info,log):
    from local_audio import separate,UVR
    dest=job/("stems-"+key(info["sha256"],digest(UVR))[:16])
    log.begin("原人声分离")
    hit=intact(dest)
    if not hit:
        dest.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest) as tmp:
            folder=Path(tmp)
            separate(info["source"],folder)
            for name in ("vocals.wav","instrumental.wav","report.json"):
                os.replace(folder/name,dest/name)
        seal(dest,[dest/n for n in ("vocals.wav","instrumental.wav","report.json")])
    log.advance("原人声分离",hit=hit)
    return dest/"vocals.wav"


def convert(job,vocal,reference,log):
    """Convert on the original sample clock. Blend overlaps, never concatenate cues."""
    import math
    from mycut import ff
    tag=key("openvoice-v2-1",digest(vocal),digest(reference),digest(MODELS/"tone_encoder.onnx"),
            digest(MODELS/"tone_converter.onnx"))[:24]
    audition=reference==female07.REFERENCE
    if audition:
        tag=key(tag,"07-native-float-tau-0.16")[:24]
    dest=job/"vc"/tag
    dest.mkdir(parents=True,exist_ok=True)
    out=dest/"voice.wav"
    if intact(dest):
        log.begin("音色转换")
        log.advance("音色转换",hit=True)
        return out
    x=mono(vocal)
    require(len(x)>=SR//2,"原人声太短")
    model=Converter()
    # Use a single source embedding, with only energetic windows contributing.
    length=min(10*SR,len(x))
    slices=[x[p:p+length] for p in np.linspace(0,len(x)-length,8,dtype=int)]
    slices.sort(key=lambda w:float(w@w),reverse=True)
    source=np.mean([model.embed(s) for s in slices[:5]],axis=0)
    ref=mono(reference,20)
    require(len(ref)>=2*SR and np.max(abs(ref))>.01,"参考音色不足两秒或无声")
    target=model.embed(ref)
    step,margin,blend=1280*HOP,64*HOP,8*HOP
    log.begin("音色转换",math.ceil(len(x)/step))
    y=np.zeros_like(x)
    for start in range(0,len(x),step):
        a=max(0,start-margin)
        b=min(start+step+margin,len(x))
        end=min(start+step+blend,len(x))
        work=dest/f"block-{start}.wav"
        marker=work.with_suffix(".json")
        try:
            cached=(read(marker)["hash"]==digest(work) and sf.info(work).frames==end-start)
        except (OSError,ValueError,KeyError):
            cached=False
        if not cached:
            chunk=np.pad(x[a:b],(0,(-int(b-a))%HOP))
            z=model.run(chunk,source,target,tau=.16 if audition else .15)[start-a:end-a]
            require(len(z)==end-start and np.isfinite(z).all(),"音色转换长度异常")
            sf.write(work.with_suffix(".tmp.wav"),z,SR,subtype="FLOAT")
            os.replace(work.with_suffix(".tmp.wav"),work)
            atomic(marker,dict(hash=digest(work)))
        part=sf.read(work,dtype="float32")[0]
        if start:
            n=min(blend,len(part))
            fade=np.linspace(0,1,n,dtype="float32")
            part[:n]=y[start:start+n]*(1-fade)+part[:n]*fade
        y[start:end]=part
        log.advance("音色转换")
    rms=float(np.sqrt(np.mean(y*y)))
    require(rms>.001,"转换后未检测到人声")
    if not audition:
        y*=min(.099/rms,.92/float(abs(y).max()))
    with tempfile.TemporaryDirectory(dir=dest) as temp:
        wav=Path(temp)/"voice.wav"
        sf.write(wav,y,SR,subtype="FLOAT")
        if audition:
            # The 07 chain resamples in the same filter graph as the original audition.
            os.replace(wav,out)
        else:
            ff("-i",wav,"-ar",48000,"-ac",1,"-c:a","pcm_s24le",Path(temp)/"final.wav")
            os.replace(Path(temp)/"final.wav",out)
    atomic(dest/"conversion.json",dict(engine="OpenVoice V2",input_samples=len(x),output_samples=len(y),
           sample_rate=SR,reference_sha256=digest(reference),voice_sha256=digest(out)))
    seal(dest,[out,dest/"conversion.json"])
    return out


def mix_voice(folder,recording,chapter,rows):
    """Use absolute frame boundaries so neighbouring chapters share the same cut."""
    from timeline import STEP, RATE, FPS, ms
    from mycut import save_srt,write
    edits,groups,cues=[],[],[]
    frames=0
    for segment in chapter["segments"]:
        a,b=segment["audio_span"]
        first,last=round(a*FPS/1000),round(b*FPS/1000)
        size=last-first
        require(size>0,"换声片段不足一帧")
        if groups and groups[-1][1]==a:
            groups[-1][1]=b
        else:
            groups.append([a,b,frames])
        edits.append([*segment["span"],frames,size])
        frames+=size
    with sf.SoundFile(recording) as src,sf.SoundFile(folder/"mix.wav","w",RATE,2,subtype="PCM_16") as dest:
        require(src.samplerate==RATE and src.channels in (1,2),"转换后人声采样率错误")
        for a,b,offset in groups:
            left,right=round(a*FPS/1000),round(b*FPS/1000)
            src.seek(left*STEP)
            data=src.read((right-left)*STEP,dtype="float32",fill_value=0)
            dest.write(np.column_stack((data,data)) if src.channels==1 else data)
            for x,y,t in rows:
                start=max(ms(offset),x-ms(left)+ms(offset))
                end=min(ms(offset+right-left),y-ms(left)+ms(offset))
                if start<end:
                    cues.append([start,end,t])
    save_srt(folder/"chapter.srt",cues)
    write(folder/"timings.json",dict(edits=edits,frames=frames,cues=cues))
    return frames,cues,edits
