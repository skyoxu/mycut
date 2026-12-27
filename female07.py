"""MyCut audition 07. Kokoro 49 supplies the reference, not speaker index 7."""
import json
from pathlib import Path
import subprocess
import tempfile

import numpy as np
import soundfile as sf

from mycut import ROOT, ff, require

STYLE = "07"
SPEAKER = 49
REFERENCE = ROOT / "voices" / "zh-female-07.flac"
VERSION = "zh-female-07-v1"
ADAPTIVE_VERSION = "zh-female-07-adaptive-v2"
TARGET_HZ = 240.0
RATE = 48000
FILTER = (
    "aresample=48000,highpass=f=135,"
    f"rubberband=pitch={2**(1.3/12)}:pitchq=quality:formant=preserved:transients=mixed,"
    "equalizer=f=430:t=q:w=0.95:g=2.4,equalizer=f=1030:t=q:w=1.2:g=-0.4,"
    "equalizer=f=1700:t=q:w=1.15:g=3,treble=f=4800:g=2.2,"
    "equalizer=f=7100:t=q:w=1.9:g=-2.4,"
    "acompressor=threshold=0.085:ratio=2.45:attack=13:release=95:knee=2.6:makeup=1.22"
)


def pitch_stats(path, spans):
    """Windowed autocorrelation on up to 2400 energy-gated frames of retained speech."""
    with sf.SoundFile(path) as src:
        rate=src.samplerate
        width=round(.050*rate)
        step=round(.020*rate)
        grids=[]
        for a,b in spans:
            start=(a*rate+999)//1000
            stop=min(len(src),b*rate//1000)-width+1
            if stop>start:
                grids.append(np.arange(start,stop,step))
        if not grids:
            return dict(hz=None,voiced=0)
        starts=np.concatenate(grids)
        if len(starts)>2400:
            starts=starts[np.linspace(0,len(starts)-1,2400,dtype=int)]
        # Box-filter before decimation, preserving an exact integer lag scale.
        stride=max(1,round(rate/12000))
        n=width//stride
        win=np.hanning(n)
        lags=np.arange(int(np.ceil(rate/stride/420)),int(rate/stride/75)+1)
        norm=np.correlate(win,win,"full")[n-1:n+lags[-1]+1]
        rms=[]; freq=[]; quality=[]
        for chunk in np.array_split(starts,(len(starts)+95)//96):
            data=np.empty((len(chunk),n))
            for i,pos in enumerate(chunk):
                src.seek(int(pos))
                data[i]=src.read(n*stride,dtype="float32").reshape(n,-1).mean(1)
            data-=data.mean(axis=1,keepdims=True)
            rms.extend(np.sqrt((data*data).mean(axis=1)))
            spectrum=np.fft.rfft(data*win,n*2)
            ac=np.fft.irfft(abs(spectrum)**2)[:,:len(norm)]/norm
            ac/=np.maximum(ac[:,:1],1e-12)
            q=ac[:,lags]
            peaks=(q>ac[:,lags-1]) & (q>=ac[:,lags+1])
            indices=np.argmax(np.where(peaks,q-.055*np.log2(lags),-10),axis=1)
            freq.extend(rate/stride/lags[indices])
            quality.extend(np.where(peaks,q,0)[np.arange(len(chunk)),indices])
    valid=(np.array(quality)>.58)&(np.array(rms)>max(.001,np.percentile(rms,90)*.158))
    hz=np.array(freq)[valid]
    reliable=len(hz)>=24 and len(hz)>=len(starts)*.12
    return dict(hz=round(float(np.median(hz)),2) if reliable else None,voiced=len(hz))


def tuning(guide, recording, spans):
    # Use one correction per recording. Following instantaneous F0 would flatten speech.
    orig=pitch_stats(guide,spans)
    vc=pitch_stats(recording,spans)
    if orig["hz"] and vc["hz"]:
        shift=round(float(np.clip(12*np.log2(TARGET_HZ/vc["hz"]),-3,2)),2)
        if abs(shift)<.18:
            shift=0.
        high=max((orig["hz"]-165)/85,(vc["hz"]-230)/55)
        soften=round(float(np.clip(high,0,1)),3)
        mode="adaptive"
    else:
        shift,soften,mode=1.3,0.,"fallback"
    return dict(mode=mode,source=orig,converted=vc,target_hz=TARGET_HZ,
                semitones=shift,soften=soften,saturation=round(.43-.20*soften,3))


def voice_filter(profile):
    if not profile or profile["mode"]=="fallback":
        return FILTER
    shift=profile["semitones"]
    soft=profile["soften"]
    filters=["aresample=48000","highpass=f=135"]
    if shift:
        filters.append(f"rubberband=pitch={2**(shift/12)}:pitchq=quality:formant=preserved:transients=mixed")
    filters.extend(["equalizer=f=430:t=q:w=0.95:g=2.4","equalizer=f=1030:t=q:w=1.2:g=-0.4",
                    f"equalizer=f=1700:t=q:w=1.15:g={3-1.6*soft}",
                    f"treble=f=4800:g={2.2-1.0*soft}",
                    "equalizer=f=7100:t=q:w=1.9:g=-2.4",
                    "acompressor=threshold=0.085:ratio=2.45:attack=13:release=95:knee=2.6:makeup=1.22"])
    return ",".join(filters)


def pause_gain(guide):
    """Use the original vocal envelope, with a short lookaround to protect consonants."""
    with sf.SoundFile(guide) as src:
        hop = src.samplerate // 100
        levels = []
        for x in src.blocks(blocksize=hop*1000, dtype="float32", always_2d=True):
            x = np.pad(x, ((0, -len(x) % hop), (0, 0)))
            levels.append(np.sqrt(np.mean(x.reshape(-1, hop*src.channels)**2, axis=1)))
    env = np.concatenate(levels)
    peak = np.lib.stride_tricks.sliding_window_view(np.pad(env, (5,4)), 10).max(1)
    gain = np.interp(20*np.log10(peak+1e-8), [-54,-49,-41,-36], [.09,.28,.89,1.])
    return np.convolve(np.pad(gain, 3, mode="edge"), [.05,.12,.20,.26,.20,.12,.05], mode="valid")


def master(source, output, guide, profile=None):
    """Apply the audition chain to isolated speech. Work in blocks for long recordings."""
    meta = sf.info(source)
    frames = round(meta.frames*RATE/meta.samplerate)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)
        filtered, saturated, tone, stereo = [root/(n+".wav") for n in ("eq","sat","tone","wide")]
        ff("-i",source,"-ac",1,"-af",voice_filter(profile)+f",apad,atrim=end_sample={frames}",
           "-c:a","pcm_f32le",filtered)
        energy = sum(float(x@x) for x in sf.blocks(filtered, blocksize=RATE, dtype="float32"))
        require(np.isfinite(energy) and energy > 0, "07 号音色缺少有效人声")
        scale = .148 / np.sqrt(energy/frames)
        with sf.SoundFile(saturated,"w",RATE,1,subtype="FLOAT") as dst:
            for x in sf.blocks(filtered,blocksize=RATE):
                x *= scale
                wet=profile["saturation"] if profile else .43
                dst.write((1-wet)*x + wet*(np.tanh(x*4.9+.13)-np.tanh(.13))/3.55)
        ff("-i",saturated,"-af","highpass=f=105,lowpass=f=11300","-c:a","pcm_f32le",tone)
        # Keep the delay phase continuous across read boundaries.
        tail = np.zeros(640)
        with sf.SoundFile(stereo,"w",RATE,2,subtype="FLOAT") as dst:
            for y in sf.blocks(tone,blocksize=RATE):
                samples = np.concatenate((tail,y))
                idx = np.arange(len(y))+len(tail)
                phase = (np.arange(len(y))+dst.tell())*(2*np.pi/RATE)
                def layer(delay,depth,hz):
                    pos = idx-(delay+depth*np.sin(phase*hz))*48
                    return y+.075*np.interp(pos,np.arange(len(samples)),samples)
                dst.write(np.column_stack((layer(7.3,.53,.69),layer(11.4,.69,.83))))
                tail = samples[-640:]
        meter = subprocess.run(["ffmpeg","-nostdin","-hide_banner","-i",str(stereo),"-af",
            "loudnorm=I=-17:TP=-1.5:LRA=11:print_format=json","-f","null","-"],
            capture_output=True,check=True).stderr.decode("utf8",errors="replace")
        levels,_ = json.JSONDecoder().raw_decode(meter[meter.rindex("{"):])
        db = min(-17-float(levels["input_i"]), -1.7-float(levels["input_tp"]))
        require(np.isfinite(db), "无法测量 07 号音色响度")
        envelope = pause_gain(guide)
        grid = np.arange(len(envelope))
        with sf.SoundFile(output,"w",RATE,2,subtype="PCM_24") as dst:
            for x in sf.blocks(stereo,blocksize=RATE):
                clock = (dst.tell()+np.arange(len(x)))/480-.5
                dst.write(x*10**(db/20)*np.interp(clock,grid,envelope)[:,None])
            require(dst.tell()==frames,"07 号音色处理后时长不一致")


def master_narration(folder,chapter,edits):
    """Process the dubbed spans only, before the music is restored."""
    from timeline import STEP
    mix = folder/"mix.wav"
    dry, styled = folder/"female-dry.wav",folder/"female-master.wav"
    spans = [(pos*STEP,size*STEP) for s,(_,_,pos,size) in zip(chapter["segments"],edits) if s["lines"]]
    with sf.SoundFile(mix) as source, sf.SoundFile(dry,"w",RATE,1,subtype="FLOAT") as dst:
        for start,count in spans:
            source.seek(start)
            dst.write(source.read(count,dtype="float32")[:,0])
    master(dry,styled,dry)
    with sf.SoundFile(mix,"r+") as target, sf.SoundFile(styled) as src:
        for start,count in spans:
            target.seek(start)
            target.write(src.read(count,dtype="float32"))
