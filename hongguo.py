"""Hongguo public web downloader, verified episode checkpoints and ordered MP4 joins."""
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import parse_qs, urlencode

from jobstate import atomic, exclusive
from mycut import ROOT, digest, ff, read, require
from timeline import probe

HOSTS = {"hongguoduanju.com","www.hongguoduanju.com","applink.novelquickapp.com",
         "novelquickapp.com","www.novelquickapp.com"}
REPO = ROOT/"tools"/"jackotom-hongguo"
PROVIDER = "jackotom/hongguo-drama · web"


def ready():
    return bool(shutil.which("node")) and (REPO/"node_modules/axios/package.json").is_file() and all(
        (REPO/"src/native"/f).is_file() for f in ("hongguo.js","catalog.js","quality-options.json","web-media-guard.js"))


def canonical(url):
    """Never persist a pasted share's tracking fields or arbitrary redirect targets."""
    path=url.path
    base="https://"+url.hostname
    short=re.fullmatch(r"(/s/[\w-]{3,96})/?(?:复制本条消息.*)?",path,re.ASCII)
    if short:
        return base+short[1]+"/"
    if re.fullmatch(r"/player/\d{6,30}(?:/(?:\d{6,30}|v1_[\w-]{5,128}))?/?",path,re.ASCII):
        return base+path.rstrip("/")
    require(re.fullmatch(r"/[\w/-]{0,180}",path,re.ASCII),"不支持的红果分享路径")
    query=parse_qs(url.query,max_num_fields=100)
    keep={}
    for k in ("series_id","seriesId","video_series_id","book_id","video_id","vid","chapter_id"):
        if k in query:
            require(len(query[k])==1 and re.fullmatch(r"\d{6,30}|v1_[\w-]{5,128}",query[k][0],re.ASCII),
                    "无效的红果剧集编号")
            keep[k]=query[k][0]
    require(keep,"请复制红果 App 分享短链或官网剧集页面")
    return base+path+"?"+urlencode(keep)


def requested_episodes(prompt):
    """Only interpret explicit download instructions, never a series title or pasted message."""
    m=re.search(r"(?:下载|获取|选取|合并)\s*(?:这部剧的?)?\s*(全集|全剧|全部剧集|"
                r"第?\s*[0-9]+(?:\s*[-–至到,，、]\s*第?\s*[0-9]+)*\s*集)",prompt)
    if not m:
        return None
    value=m[1]
    if value.startswith("全"):
        return "all"
    return re.sub(r"[第集\s]","",value).translate(str.maketrans("至到、","--,"))


def select(spec, total, shared):
    require(type(total) is int and 1<=total<=10000,"无效的剧集总数")
    spec=(spec if spec is not None else "shared").strip().lower().replace("，",",")
    if spec in ("all","全集"):
        return list(range(1,total+1))
    if spec=="shared":
        require(1<=shared<=total,"分享集编号与官网不匹配，请用 --episodes 指定集数或 all")
        return [shared]
    indices=set()
    for part in spec.split(","):
        m=re.fullmatch(r"([0-9]{1,5})(?:\s*[-–]\s*([0-9]{1,5}))?",part.strip())
        require(m,"集数格式示例 1,3-5 或 all")
        a,b=int(m[1]),int(m[2] or m[1])
        require(1<=a<=b<=total,f"集数必须在 1 到 {total} 之间且顺序正确")
        indices.update(range(a,b+1))
    return sorted(indices)


def bridge(folder, **data):
    require(ready(),"请检查 Node.js、tools/jackotom-hongguo 和本地 axios 依赖")
    try:
        proc=subprocess.run(["node",str(ROOT/"hongguo.mjs")],cwd=folder,encoding="utf8",
            input=json.dumps(data),capture_output=True,timeout=660 if data["action"]=="episode" else 90)
        require(proc.returncode==0,"红果官网组件启动失败")
        result=json.loads(proc.stdout)
    except (subprocess.TimeoutExpired,json.JSONDecodeError):
        raise ValueError("红果官网请求超时或返回格式异常") from None
    if result.get("error"):
        raise ValueError(result["error"])
    return result


def media(path):
    info=probe(path)
    v=next((s for s in info["streams"] if s["codec_type"]=="video"),None)
    a=next((s for s in info["streams"] if s["codec_type"]=="audio"),None)
    seconds=float(info["format"].get("duration",0))
    require(v and v.get("width") and v.get("height") and math.isfinite(seconds) and seconds>0,
            "缺少有效视频轨或时长")
    return dict(duration=seconds,width=v["width"],height=v["height"],
        video=[v.get(k) for k in ("codec_name","pix_fmt","time_base","profile","level","r_frame_rate")],
        audio=[a.get(k) for k in ("codec_name","sample_rate","channels")] if a else None)


def verify(path):
    ff("-xerror","-protocol_whitelist","file,pipe","-i",path,"-map","0:v:0","-map","0:a:0?",
       "-f","null","-")


def normalize(src, out, details, w, h, with_audio):
    args=["-i",src]
    if with_audio and not details["audio"]:
        args+=["-f","lavfi","-i","anullsrc=r=48000:cl=stereo"]
    if with_audio:
        args+=["-map","0:a:0" if details["audio"] else "1:a:0","-af","apad",
               "-c:a","aac","-ac","2","-ar","48000","-b:a","160k"]
    ff(*args,"-map","0:v:0","-vf",f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
       f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30","-c:v","libx264","-preset","veryfast",
       "-crf","19","-pix_fmt","yuv420p","-t",str(details["duration"]),out)


def join(files, numbers, dest):
    require(files and len(files)==len(numbers) and not dest.exists(),"请检查分集列表或使用新的输出目录")
    tracks=[media(f) for f in files]
    chapters=[]
    pos=0
    meta=[";FFMETADATA1"]
    for n,t in zip(numbers,tracks):
        end=pos+t["duration"]
        chapters.append(dict(title=f"第{n}集",start_time=round(pos,3),end_time=round(end,3)))
        meta.extend(["[CHAPTER]","TIMEBASE=1/1000",f"START={round(pos*1000)}",
                     f"END={round(end*1000)}",f"title=第{n}集"])
        pos=end
    with tempfile.TemporaryDirectory(dir=dest.parent) as td:
        tmp=Path(td)
        if len(files)==1:
            shutil.copyfile(files[0],tmp/"result.mp4")
        else:
            compatible=all(all(t[k]==tracks[0][k] for k in ("width","height","video","audio"))
                           for t in tracks)
            (tmp/"meta.txt").write_text("\n".join(meta)+"\n",encoding="utf8")
            for convert in ([False,True] if compatible else [True]):
                items=[]
                for i,(f,t) in enumerate(zip(files,tracks)):
                    if convert:
                        w,h=tracks[0]["width"],tracks[0]["height"]
                        f0=tmp/f"{i}.mp4"
                        normalize(f,f0,t,w+w%2,h+h%2,any(r["audio"] for r in tracks))
                        f=f0
                    name=f.resolve().as_posix().replace("'","'\\''")
                    require("\n" not in name and "\r" not in name,"无效的本地分集文件名")
                    items.append("file '"+name+"'")
                (tmp/"list.txt").write_text("\n".join(items)+"\n",encoding="utf8")
                result=tmp/f"mux{int(convert)}.mp4"
                try:
                    ff("-f","concat","-safe","0","-protocol_whitelist","file","-i",tmp/"list.txt",
                       "-f","ffmetadata","-i",tmp/"meta.txt","-map","0:v:0","-map","0:a:0?",
                       "-map_chapters","1","-c","copy","-movflags","+faststart",result)
                    verify(result)
                    require(abs(media(result)["duration"]-pos)<max(.3,len(files)*.08),"合并时长异常")
                    actual=probe(result)["chapters"]
                    require(len(actual)==len(files) and all(abs(float(a["start_time"])-c["start_time"])<.1
                            for a,c in zip(actual,chapters)),"合并章节时间不一致")
                    result.rename(tmp/"result.mp4")
                    break
                except (ValueError,subprocess.CalledProcessError):
                    if convert:
                        raise ValueError("分集合并校验失败，已保留原文件") from None
        (tmp/"result.mp4").rename(dest)
    return chapters


def merge_local(a):
    files=[f.resolve(strict=True) for f in a.files]
    require(len(files)>=2 and all(p.is_file() and p.suffix.lower()==".mp4" for p in files),
            "请按顺序提供至少两个本地 MP4 文件")
    job=a.job.resolve()
    job.mkdir(parents=True,exist_ok=False)
    chapters=join(files,list(range(1,len(files)+1)),job/"source.mp4")
    atomic(job/"merge.json",dict(chapters=chapters,files=[p.name for p in files]))
    print(job/"source.mp4",len(files),"集",media(job/"source.mp4")["duration"],"s")


def fetch(url,job,height=None,episodes=None,merge=True):
    """Resume at episode boundaries. A partial season must never become source.mp4."""
    report=job/"hongguo-progress.json"
    state=read(report) if report.is_file() else {}
    request=dict(url=url,episodes=episodes,max_height=height)
    require(not state or state["request"]==request,"当前任务选择不同，请使用新目录")
    if state.get("complete") and (not merge or state.get("merged")):
        for item in state["done"].values():
            require(digest(job/item["file"])==item["sha256"],"已下载的分集被修改，请使用新目录")
        if state.get("merged"):
            require(digest(job/"source.mp4")==state["merged"],"已合并文件被修改，请使用新目录")
        return state["metadata"]
    data=bridge(job,action="resolve",url=url)
    require(data.get("totalKnown",True) or str(episodes).strip().lower() not in ("all","全集"),
            "官网未标明全集总数，无法确认完整性，请指定集数")
    quality=next((f"{n}p" for n in (1080,720,540,360) if n<=(height or 720)),"auto")
    wanted=select(episodes,data["total"],data["shared"])
    require(not state or (state["id"]==data["id"] and state["selected"]==wanted),
            "剧集或选集范围发生变化，请新建任务")
    folder=job/"episodes"
    folder.mkdir(exist_ok=True)
    tried=set(state.get("attempted",state.get("available",[])))
    previous=state.get("missing",{})
    for n in wanted:
        if str(n) in data["episodes"]:
            tried.add(n)
    state.update(request=request,id=data["id"],title=data["title"],total=data["total"],
                 selected=wanted,missing={},complete=False,provider=PROVIDER,quality=quality,
                 listed=data.get("listed",len(data["episodes"])),available=sorted(map(int,data["episodes"])),
                 attempted=sorted(tried))
    done=state.setdefault("done",{})
    atomic(report,state)
    print(f'{data["title"]} · 共 {data["total"]} 集 · 选中 {len(wanted)} 集 · 官网开放 {len(state["available"])} 集 · 目标 {quality}',flush=True)
    for i,n in enumerate(wanted,1):
        k=str(n)
        item=data["episodes"].get(k)
        path=folder/f"{n:04}.mp4"
        if k in done:
            require(path.is_file() and digest(path)==done[k]["sha256"],"已保存分集发生变化，请使用新目录")
            print(f"{i}/{len(wanted)} · 复用第 {n} 集",flush=True)
            continue
        if not item:
            state["missing"][k]=previous.get(k,"官网目录未开放")
            continue
        try:
            require(not path.exists(),"已有同名文件，未覆盖")
            with tempfile.TemporaryDirectory(dir=job) as td:
                temp=Path(td)
                result=bridge(temp,action="episode",id=data["id"],item=item,index=n,quality=quality)
                require(re.fullmatch(r"episode-[\da-f-]+\.mp4",result["file"]),"无效的下载文件名")
                clip=temp/result["file"]
                t=media(clip)
                verify(clip)
                expected=result.get("seconds",0)
                if (expected and t["duration"]<expected-max(1,expected*.015)) or (
                        not expected and t["duration"]<=10.1):
                    previews=job/"previews"
                    previews.mkdir(exist_ok=True)
                    preview=previews/f"{n:04}-preview.mp4"
                    if not preview.exists():
                        clip.rename(preview)
                    raise ValueError(f'仅收到 {t["duration"]:.2f} 秒预览，正片标注 {expected or "未知"} 秒')
                short=min(t["width"],t["height"])
                require(not height or short<=height,"官网视频超过指定画质上限")
                checksum=digest(clip)
                require(not any(v["sha256"]==checksum for v in done.values()),"官网重复返回了同一视频")
                clip.rename(path)
                done[k]=dict(file=path.relative_to(job).as_posix(),duration=t["duration"],sha256=checksum,
                             video_size=[t["width"],t["height"]],short_side=short,
                             audio=bool(t["audio"]),reported=result.get("quality"),decode_complete=True)
                print(f"{i}/{len(wanted)} · 第 {n} 集已校验 · {short}p · {t['duration']:.2f} 秒",flush=True)
        except (ValueError,subprocess.CalledProcessError) as exc:
            reason=str(exc) if isinstance(exc,ValueError) else "视频解码失败"
            state["missing"][k]=reason
            print(f"{i}/{len(wanted)} · 第 {n} 集 · {reason}",flush=True)
        atomic(report,state)
    atomic(report,state)
    require(not state["missing"],f'缺少 {len(state["missing"])} 集，未生成合集。详情见 {report}')
    files=[job/done[str(n)]["file"] for n in wanted]
    meta=dict(platform="hongguo",id=data["id"],source_url=url,title=data["title"],
              total=data["total"],selected=wanted,chapters=[])
    if merge or len(files)==1:
        output=job/"source.mp4"
        meta["chapters"]=join(files,wanted,output)
        state["merged"]=digest(output)
        t=media(output)
        meta.update(duration=t["duration"],video_size=[t["width"],t["height"]])
    state.update(metadata=meta,complete=True)
    atomic(report,state)
    return meta


def download_only(url,job,a):
    require(not job.exists() or (job/"hongguo-progress.json").is_file() and not (job/"request.json").exists(),
            "请指定新目录或相同的红果下载任务")
    job.mkdir(parents=True,exist_ok=True)
    with exclusive(job):
        meta=fetch(url,job,a.max_height,a.episodes,a.merge)
        atomic(job/"hongguo.json",meta)
        print(job/"episodes")
        if (job/"source.mp4").exists():
            print(job/"source.mp4",meta["duration"],"s")
