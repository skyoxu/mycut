"""Offline integration check. Pass a fresh job path, e.g. jobs/demo."""
from pathlib import Path
import subprocess
import sys

import numpy as np
import soundfile as sf

from local_audio import kokoro
from mycut import ROOT, configure_tools, ff, parse_srt, read, run, save_srt, write
from voice import timed_voice


def cli(*args):
    subprocess.run([sys.executable, str(ROOT/"mycut.py"), *map(str,args)],check=True)


def music(path):
    rate = 44100
    t = np.arange(15*rate)/rate
    notes = np.array([60, 64, 67, 71, 69, 65, 62, 67])
    freq = 440*2**((notes[(t*2).astype(int)%8]-69)/12)
    phase = 2*np.pi*freq*t
    piano = (np.sin(phase)+0.25*np.sin(2*phase))*np.exp(-4*(t % .5))*np.minimum(1,(t % .5)*70)
    bed = .065*piano + .028*np.sin(2*np.pi*110*t)
    sf.write(path, np.stack([bed,np.roll(bed,170)],axis=1), rate)


def main(folder):
    folder.mkdir(parents=True)
    configure_tools()
    en = [[200,4500,"Today we will learn how sound works."],
          [5200,9500,"This video is sponsored by a local store."],
          [10200,14500,"Higher frequencies produce higher notes."]]
    zh = [[200,4500,"今天我们来了解声音的原理。"],[5200,9500,"频率越高，音调越高。"]]
    src = folder/"demo.mp4"
    save_srt(src.with_suffix(".srt"),en)
    voice = timed_voice(kokoro("en",0),en,folder)
    music(folder/"music.wav")
    ff("-f","lavfi","-i","testsrc2=size=320x180:rate=25:duration=15",
       "-i",folder/"music.wav","-i",voice,"-filter_complex",
       "[1:a][2:a]amix=inputs=2:normalize=0[a]","-map","0:v","-map","[a]",
       "-c:v","libx264","-c:a","aac","-b:a","192k",src)
    job = folder/"cut"
    cli("prepare",src,job,"--srt",src.with_suffix(".srt"),"--lang","en")
    assert [c["span"] for c in read(job/"ads.json")["candidates"]] == [[5200,9500]]
    plan = read(job/"plan.json")
    assert plan["removed"] == []
    plan["chapters"] = [{"title":"示例","keep":[[0,5000],[10000,15000]]}]
    plan["removed"] = [{"span":[5000,10000],"reason":"自测赞助口播"}]
    write(job/"plan.json",plan)
    cli("check",job)
    cli("render",job)
    full = job/"v1/full.mp4"
    assert len(parse_srt(full.with_suffix(".srt"))) == 2
    translated = full.with_suffix(".zh.srt")
    save_srt(translated,zh)
    cli("audio",full,folder/"zh","--kokoro","--srt",translated,"--lang","zh")
    stems = folder/"zh/stems"
    bg = stems/"instrumental.wav"
    vocals = stems/"vocals.wav"
    cli("audio",full,folder/"shift","--shift","-3","--vocals",vocals,"--bg",bg)
    cli("audio",full,folder/"preset","--kokoro","--srt",full.with_suffix(".srt"),
        "--lang","en","--speaker",1,"--bg",bg)
    cli("audio",folder/"zh/dub.mp4",folder/"en","--kokoro","--srt",full.with_suffix(".srt"),
        "--lang","en","--bg",bg)
    for name in ["zh","en","shift","preset"]:
        target = folder/name/"dub.mp4"
        ff("-i",target,"-map","0:v:0","-map","0:a:0","-f","null","-")
        print(name,read(target.parent/"report.json"))
        assert abs(read(target.parent/"report.json")["actual_ms"]-10000)<150
        assert run("ffmpeg","-v","error","-i",target,"-map","0:v:0","-c","copy","-f","hash","-") == \
               run("ffmpeg","-v","error","-i",full,"-map","0:v:0","-c","copy","-f","hash","-")
    # Measure residual music in the speech estimate against the known input.
    reference = sf.read(folder/"music.wav")[0][:4*44100,0]
    energies = {}
    for name,path in [("vocals",vocals),("music",bg)]:
        data = sf.read(path)[0][:len(reference),0]
        size = 2*len(reference)
        corr = np.fft.irfft(np.fft.rfft(data,size)*np.fft.rfft(reference,size).conj())
        energies[name] = round(float(abs(corr).max()/np.dot(reference,reference)),3)
    print("Relative music amplitude",energies)
    assert energies["music"] > 0.5 and energies["vocals"] < 0.5


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
