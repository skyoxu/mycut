"""Fast local transcription with source- and model-specific checkpoints."""
from pathlib import Path
from importlib.metadata import version
import os
from jobstate import key, atomic, intact, seal, exclusive
from mycut import ROOT, read, digest, require


def signature(lang):
    folder=ROOT/"tools/asr-base.en"
    if lang=="en" and all((folder/s).is_file() for s in ("model.bin","config.json","vocabulary.txt","tokenizer.json")):
        return str(folder),key(*[digest(folder/s) for s in ("model.bin","config.json","vocabulary.txt","tokenizer.json")])
    return "small","small"


def transcribe(job,info,lang,log):
    model,tag=signature(lang)
    token=key("asr05-v2",info["sha256"],lang,tag,version("faster-whisper"))
    folder=ROOT/"jobs/_cache/asr"/token[:28]
    folder.mkdir(parents=True,exist_ok=True)
    with exclusive(folder):
        hit=intact(folder)
        if not hit:
            from faster_whisper import WhisperModel,BatchedInferencePipeline
            log.log("本地批量识别 "+Path(model).name+" · 保留词级时间码")
            engine=WhisperModel(model,device="cpu",compute_type="int8",cpu_threads=min(os.cpu_count() or 2,5))
            pipeline=BatchedInferencePipeline(model=engine)
            rows,words=[],[]
            segments,_=pipeline.transcribe(info["source"],language=lang,beam_size=1,best_of=1,
                word_timestamps=True,batch_size=4,vad_filter=True,
                vad_parameters=dict(min_silence_duration_ms=550,speech_pad_ms=250))
            last=-1
            for seg in segments:
                a=max(0,round(seg.start*1000))
                b=min(info["duration_ms"],round(seg.end*1000))
                if not seg.text.strip() or b<=a:
                    continue
                if rows and a<rows[-1][1]:
                    if a<=rows[-1][0]:
                        rows[-1][1]=max(rows[-1][1],b)
                        rows[-1][2]+=" "+seg.text.strip()
                    else:
                        rows[-1][1]=a
                        rows.append([a,b,seg.text.strip()])
                else:
                    rows.append([a,b,seg.text.strip()])
                words.extend([round(w.start*1000),round(w.end*1000),w.word] for w in seg.words or [] if w.end>w.start)
                pct=min(100,b*100//info["duration_ms"])
                if pct//10>last:
                    log.log(f"英语音轨转写 {pct}%" if lang=="en" else f"音轨转写 {pct}%")
                    last=pct//10
            require(rows and words,"未识别到带有时间戳的语音")
            atomic(folder/"result.json",dict(rows=rows,words=words,model=Path(model).name))
            seal(folder,[folder/"result.json"])
        result=read(folder/"result.json")
    atomic(job/"words.json",result["words"])
    return result["rows"],result["model"],hit
