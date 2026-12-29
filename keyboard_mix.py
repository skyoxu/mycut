"""Local C preset. All levels refer to the mono signal before stereo duplication."""
from functools import lru_cache
import re
import subprocess

RATE = 48000
CHORDS = [
    (38,(57,60,64,65)), (43,(55,59,62,69)), (36,(55,59,62,64)), (41,(57,60,64,67)),
    (35,(57,62,65,69)), (40,(56,59,62,65)), (33,(55,59,60,64)), (45,(55,57,60,64)),
    (38,(53,57,60,64)), (43,(55,59,62,69)), (36,(55,59,62,64)), (36,(55,57,62,64)),
]


def loudness(x):
    log = subprocess.run(["ffmpeg","-nostdin","-hide_banner","-nostats","-f","f32le",
        "-ar",str(RATE),"-ac","1","-i","-","-af","ebur128=framelog=verbose",
        "-f","null","-"],input=x.astype("f").tobytes(),capture_output=True,check=True).stderr
    return float(re.findall(rb"I:\s*(-?[0-9.]+) LUFS",log)[-1])


@lru_cache(maxsize=96)
def note(midi, decay, pad=False):
    import numpy as np
    t = np.arange(int(4.5*RATE))/RATE
    p = t*2*np.pi*440*2**((midi-69)/12)
    env = (1-np.exp(-t/(.22 if pad else .009)))*np.exp(-t/decay)*np.clip((4.5-t)*3,0,1)
    wave = (.55*np.sin(p)+.45*np.sin(p*1.0018)+.17*np.sin(2*p+.3*np.sin(p))
            +.08*np.sin(3*p)*np.exp(-t*4))
    return (env*wave).astype("f")


def keys(n, chapter=0):
    import numpy as np
    x = np.zeros(n,"f")
    beat = .625
    def play(start, midi, gain, decay, pad=False):
        k = round(start*RATE)
        if k >= n:
            return
        tone = note(midi, decay, pad)[:n-k]
        x[k:k+len(tone)] += gain*tone
    patterns = ((0,2,1,3,2),(1,2,3,2,0),(0,1,3,2,1))
    for j in range((n-1)//120000+1):
        bar = (j+4*chapter)%12
        variation = (chapter+j//12)%3
        bass, chord = CHORDS[bar]
        t = j*4*beat
        play(t,bass,.52,1.1)
        for m in chord:
            play(t,m,.15,1.5,True)
        for idx,k in enumerate(patterns[(bar+variation)%3]):
            if (bar==11 and idx>1) or (variation==1 and idx==1):
                continue
            play(t+(0,.52,1.5,2.05,3.)[idx]*beat,chord[k],(.42,.27,.34,.33,.19)[idx],.7)
    for delay in (.219,.407):
        k = int(delay*RATE)
        x[k:] += .13*x[:-k]
    return x


def master(path, chapter, edits, index):
    import numpy as np
    import soundfile as sf
    data, sr = sf.read(path,dtype="float32",always_2d=True)
    if sr!=RATE or data.shape[1]!=2 or len(edits)!=len(chapter["segments"]):
        raise ValueError("C 版混音需要 48 kHz 双声道及对应剪辑时间表")
    gain = np.zeros(len(data),"f")
    active = np.zeros(len(data),bool)
    for seg,(_,_,start,count) in zip(chapter["segments"],edits):
        span = slice(start*2000,(start+count)*2000)
        if seg["bed"]=="keys":
            gain[span] = seg["gain"]/.94
        if seg["lines"] and seg["bed"] in ("keys","mute"):
            active[span] = True
    def adjust(x,target):
        level = loudness(x)
        return 10**((target-level)/20) if -60<level<0 else 1.
    if active.any():
        data[active] *= adjust(np.where(active,data[:,0],0),-17)
    if gain.any():
        bed = keys(len(data),index)
        start = 0
        for end in np.flatnonzero(np.diff(gain)!=0).tolist()+[len(gain)]:
            end = min(end+1,len(gain))
            if gain[start]>0:
                for portion,duration in ((bed[start:end],.18),(bed[start:end][::-1],.8)):
                    n = min(len(portion),round(duration*RATE))
                    portion[:n] *= np.arange(n)/n
            else:
                bed[start:end] = 0
            start = end
        bed *= adjust(bed,-34)
        data += (bed*gain)[:,None]
    # Leave quieter samples untouched and round only the loudest transients.
    mask = (abs(data)>.84) & (active | (gain>0))[:,None]
    v = data[mask]
    data[mask] = np.sign(v)*(.84+.09*np.tanh((abs(v)-.84)/.09))
    sf.write(path,data,RATE,subtype="PCM_24")
