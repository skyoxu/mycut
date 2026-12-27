"""Audio stage after cut. A mix always starts from separate stems."""
import argparse
from pathlib import Path
import shutil
from mycut import Media, ff, parse_srt, require, run, write
from local_audio import DEFAULT_SPEAKER, kokoro, separate
import tempfile


def match_text(original, translated):
    a,b=parse_srt(original),parse_srt(translated)
    require(b, "Empty subtitle file")
    require([x[:2] for x in a]==[x[:2] for x in b],"Translation changed subtitle timing")
    require(all(x[1]<=y[0] for x,y in zip(b,b[1:])), "Resolve overlapping speech before dubbing")
    return b


def external_python(root,python):
    exe=python or root/".venv"/"Scripts"/"python.exe"
    return exe.resolve(strict=True)


def pyvt(a,out):
    require(a.allow_online_tts,"Edge TTS sends translated text to Microsoft. Pass --allow-online-tts only with consent.")
    root=a.pyvt.resolve(strict=True)
    voice=a.speaker or {"zh":"zh-CN-YunyangNeural","en":"en-US-GuyNeural"}[a.lang]
    dest=out/"tts"
    dest.mkdir()
    run(external_python(root,a.python),root/"cli.py","--task","tts","--name",a.srt.resolve(),
        "--output-dir",dest,"--target_language_code","zh-cn" if a.lang=="zh" else "en",
        "--tts_type","0","--voice_role",voice,"--voice_autorate",cwd=root)
    files=[p for p in dest.rglob("*") if p.suffix.lower() in {".wav",".mp3",".m4a",".flac",".aac"}]
    require(len(files)==1,"Check pyVideoTrans output. Retry mix using --recorded with one verified audio file")
    return files[0]


def qwen(a):
    if a.qwen == "local":
        from qwen_cpu import QwenCPU
        speaker = a.speaker or ("uncle_fu" if a.lang=="zh" else "ryan")
        return QwenCPU(speaker,a.lang,a.instruct)
    import torch
    from qwen_tts import Qwen3TTSModel
    gpu=torch.cuda.is_available()
    model=Qwen3TTSModel.from_pretrained(a.qwen,device_map="cuda:0" if gpu else "cpu",
                                       dtype=torch.float16 if gpu else torch.float32)
    speaker=a.speaker or ("Vivian" if a.lang=="zh" else "Ryan")
    def generate(text):
        clips,rate=model.generate_custom_voice(text=text,language={"zh":"Chinese","en":"English"}[a.lang],speaker=speaker)
        return clips[0],rate
    return generate


def timed_voice(generate,rows,out):
    import soundfile as sf
    import numpy as np
    import wave
    target=out/"voice.wav"
    timings=[]
    with wave.open(str(target),"wb") as track, tempfile.TemporaryDirectory(dir=out) as tmp:
        track.setparams((1,2,24000,0,"NONE","not compressed"))
        for i,(start,end,text) in enumerate(rows,1):
            samples,rate=generate(text)
            samples=np.asarray(samples).reshape(-1)
            audible=np.flatnonzero(np.abs(samples)>0.002)
            require(len(audible)>0 and np.isfinite(samples).all(), f"Invalid speech at line {i}")
            samples=samples[max(0,audible[0]-rate//40):audible[-1]+rate//20]
            raw=Path(tmp)/"line.wav"
            sf.write(raw,samples,rate)
            speed=max(1.0,len(samples)*1000/rate/(end-start))
            require(speed<=1.22,f"Line {i} too long. Shorten its translation and retry")
            if speed>1 or rate!=24000:
                fitted=Path(tmp)/"fit.wav"
                ff("-i",raw,"-af",f"atempo={speed}","-ar","24000","-ac","1","-c:a","pcm_s16le",fitted)
                fitted.replace(raw)
            track.writeframes(b"\0\0"*(start*24-track.getnframes()))
            with wave.open(str(raw),"rb") as clip:
                frames=(end-start)*24
                track.writeframes(clip.readframes(frames))
                tail=np.frombuffer(clip.readframes(clip.getnframes()),dtype="<i2")
                require(not len(tail) or np.max(np.abs(tail.astype(float)))<100, f"Line {i} exceeds window")
            timings.append({"line":i,"start_ms":start,"end_ms":track.getnframes()/24,"speed":speed})
    write(out/"timings.json",timings)
    return target


def main(argv):
    p=argparse.ArgumentParser(prog="mycut audio")
    p.add_argument("movie",type=Path)
    p.add_argument("out",type=Path)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--separate",action="store_true")
    mode.add_argument("--recorded",type=Path,help="Already synchronized voice stem")
    mode.add_argument("--rvc",type=Path,help="RVC source directory")
    mode.add_argument("--pyvt",type=Path,help="pyVideoTrans source directory with cli.py")
    mode.add_argument("--qwen",help="local for MyCut CPU INT4, or a Qwen3-TTS CustomVoice model ID or folder")
    p.add_argument("--instruct",default="",help="Voice direction for --qwen local")
    mode.add_argument("--kokoro",action="store_true",help="Local bilingual TTS with a numbered preset voice")
    mode.add_argument("--shift",type=float,help="Shift the vocal stem by -8..8 semitones without changing tempo")
    p.add_argument("--srt",type=Path)
    p.add_argument("--lang",choices=["zh","en"])
    from edition import DOMAINS,pronunciation
    p.add_argument("--glossary",action="append",choices=DOMAINS,default=[])
    p.add_argument("--speaker")
    p.add_argument("--model",type=Path)
    p.add_argument("--python",type=Path)
    p.add_argument("--vocals",type=Path)
    p.add_argument("--bg",type=Path)
    p.add_argument("--allow-online-tts",action="store_true")
    a=p.parse_args(argv)
    require(not a.instruct or a.qwen=="local","--instruct 仅用于 --qwen local")
    movie=a.movie.resolve(strict=True)
    require(shutil.which("ffmpeg") and shutil.which("ffprobe"),"Install FFmpeg for audio")
    out=a.out.resolve()
    if a.separate:
        out.mkdir(parents=True)
        return separate(movie,out)
    if a.pyvt:
        require(a.allow_online_tts,"Online TTS requires explicit consent")
    if a.rvc:
        require(a.model and a.model.is_file(),"RVC requires --model")
    if a.shift is not None:
        require(0 < abs(a.shift) <= 8, "Choose a non-zero shift between -8 and 8 semitones")
    if a.pyvt or a.qwen or a.kokoro:
        require(a.srt and a.lang,"Set --lang and --srt translated.srt")
        rows=match_text(movie.with_suffix(".srt"),a.srt)
    if a.kokoro and a.speaker is None:
        a.speaker=str(DEFAULT_SPEAKER[a.lang])
    if a.bg:
        require(a.bg.is_file(),"Missing background track")
        if a.rvc or a.shift is not None:
            require(a.vocals and a.vocals.is_file(),"Provide synchronized --vocals with --bg")
    else:
        require(not a.vocals,"Provide --bg with --vocals")
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        media=Media(Path(tmp))
        duration=media.length(movie)
        if a.pyvt or a.qwen or a.kokoro:
            require(rows[-1][1]<=duration+100,"Subtitle extends beyond the video")
        if not a.bg:
            stems=out/"stems"
            stems.mkdir()
            separate(movie,stems)
            a.bg,a.vocals=stems/"instrumental.wav",stems/"vocals.wav"
        require(abs(media.length(a.bg)-duration)<=250,"Background stem duration differs from edited video")
        if a.rvc or a.shift is not None:
            require(abs(media.length(a.vocals)-duration)<=250,"Vocal stem duration differs from edited video")
        if a.rvc:
            root=a.rvc.resolve(strict=True)
            voice=out/"voice.wav"
            run(external_python(root,a.python),root/"infer"/"cli.py","--model",a.model.resolve(strict=True),
                "--input",a.vocals.resolve(strict=True),"--output",voice,cwd=root)
        elif a.pyvt:
            voice=pyvt(a,out)
        elif a.qwen or a.kokoro:
            engine=kokoro(a.lang,a.speaker) if a.kokoro else qwen(a)
            speak=pronunciation(a.lang,a.glossary)
            voice=timed_voice(lambda text:engine(speak(text)),rows,out)
        elif a.shift is not None:
            voice=out/"voice.wav"
            ff("-i",a.vocals,"-af",f"rubberband=pitch={2**(a.shift/12)}:formant=shifted",
               "-t",duration/1000,voice)
        else:
            voice=a.recorded.resolve(strict=True)
        spoken=media.length(voice)
        require(spoken<=duration+100,"Voice track exceeds video duration")
        if a.rvc or a.shift is not None:
            require(abs(spoken-duration)<=250,"Voice conversion changed duration")
        target=out/"dub.mp4"
        ff("-i",movie,"-i",a.bg,"-i",voice,"-filter_complex",
           "[1:a:0][2:a:0]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95:level=false:latency=1,apad[m]",
           "-map","0:v:0","-map","[m]","-c:v","copy","-c:a","aac","-b:a","192k","-t",duration/1000,target)
        require(abs(media.length(target)-duration)<150,"Dubbed duration mismatch")
        sub=a.srt or movie.with_suffix(".srt")
        if sub.is_file():
            shutil.copyfile(sub,out/"dub.srt")
        engine=next(k for k in ("kokoro","qwen","pyvt","rvc","shift","recorded") if getattr(a,k))
        write(out/"report.json",{"movie":str(movie),"voice":str(voice),"background":str(a.bg.resolve()),
              "engine":engine,"speaker":a.speaker,"semitones":a.shift,"actual_ms":media.length(target),
              "video_ms":duration,"voice_ms":spoken,"target_language":a.lang})
