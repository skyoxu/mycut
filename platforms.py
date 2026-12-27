"""Single-video inputs. Keep signed playback URLs and tracking parameters out of job metadata."""
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit, parse_qs, urljoin

import adverts
from mycut import require, run, write

MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1")
DOUYIN = {"v.douyin.com","douyin.com","www.douyin.com","iesdouyin.com","www.iesdouyin.com"}
BILI = {"bilibili.com","www.bilibili.com","m.bilibili.com","b23.tv"}


def parse_source(value):
    """Parse one URL or a share message, without following arbitrary URLs."""
    links=re.findall(r'https?://[^\s<>"，。；！？、【】（）]+',value,re.I)
    if not links:
        return "local",str(Path(value).resolve(strict=True))
    require(len(links)==1,"请一次只提供一个视频链接")
    raw=links[0].rstrip('.,;!)]\'')
    url=urlsplit(raw)
    require(url.username is None and url.password is None and url.port is None, "链接中不能包含账号或端口")
    host=url.hostname or ""
    import hongguo
    if host in hongguo.HOSTS:
        return "hongguo",hongguo.canonical(url)
    if host in ("youtube.com","youtu.be") or host.endswith(".youtube.com"):
        return "youtube", raw
    if host in ("v.douyin.com","b23.tv"):
        code=re.fullmatch(r"/([A-Za-z0-9_-]{3,64})/?",url.path)
        require(code,"无效的视频短链接")
        return ("douyin" if host=="v.douyin.com" else "bilibili"),f"https://{host}/{code[1]}/"
    if host in DOUYIN:
        match=re.fullmatch(r"/(?:share/)?video/([0-9]{5,22})/?",url.path)
        require(match,"请提供抖音单条视频链接，不支持主页、图集或直播")
        return "douyin",f"https://www.douyin.com/video/{match[1]}"
    if host in BILI:
        match=re.fullmatch(r"/video/([Bb][Vv][A-Za-z0-9]{10}|[Aa][Vv][0-9]{1,20})/?",url.path)
        require(match,"请提供 B 站 /video/BV… 或 /video/av… 单稿地址")
        ident=match[1]
        ident=('BV' if ident[:2].lower()=='bv' else 'av')+ident[2:]
        pages=parse_qs(url.query,keep_blank_values=True).get('p',['1'])
        require(len(pages)==1 and re.fullmatch(r"[1-9]\d{0,4}",pages[0]),"B 站分 P 参数无效")
        return "bilibili",f"https://www.bilibili.com/video/{ident}?p={pages[0]}"
    raise ValueError("仅支持 YouTube、抖音、B 站、红果或本地文件")


def resolve(platform,url):
    import requests
    for _ in range(4):
        if urlsplit(url).hostname not in ("v.douyin.com","b23.tv"):
            return url
        with requests.get(url,headers={"User-Agent":MOBILE},allow_redirects=False,
                          timeout=(5,15),stream=True) as r:
            require(r.is_redirect,"短链接已过期或平台要求验证，请提供原视频地址")
            target=urljoin(url,r.headers["Location"])
            require(urlsplit(target).hostname in (DOUYIN if platform=="douyin" else BILI),
                    "拒绝跨平台短链接跳转")
            kind,url=parse_source(target)
            require(kind==platform,"短链接与平台不匹配")
    raise ValueError("视频短链接重定向次数过多")


def public_item(page,video):
    # Parse data only. Never execute scripts from a share page.
    try:
        payload=re.split(r'_ROUTER_DATA\s*=\s*',page,1)[1]
        data=json.JSONDecoder().raw_decode(payload)[0]
        for section in data['loaderData'].values():
            if not isinstance(section,dict):
                continue
            for item in section.get('videoInfoRes',{}).get('item_list',[]):
                if str(item.get("aweme_id"))==video and item.get('video',{}).get('play_addr'):
                    return item
    except (ValueError,TypeError,AttributeError,KeyError,IndexError):
        pass
    raise ValueError("抖音分享页没有可用的公开视频，可能已失效、需要登录或不是视频")


def douyin(url,job,height):
    import requests
    import yt_dlp
    video=url.rsplit("/",1)[-1]
    page=f"https://www.iesdouyin.com/share/video/{video}/"
    headers={"User-Agent":MOBILE}
    with requests.get(page,headers=headers,timeout=(5,20),allow_redirects=False) as reply:
        require(reply.status_code==200,"抖音公开分享页不可用，请核对链接或使用本地文件")
        item=public_item(reply.content.decode("utf8"),video)
    clip=item["video"]
    if height:
        require(clip.get('height',0)<=height,"抖音分享页只有高于指定上限的画质，可不指定 --max-height")
    urls=clip["play_addr"].get("url_list",[])
    meta=dict(id=video,title=item.get('desc') or video,
              channel=(item.get('author') or {}).get('nickname'),duration=clip.get("duration",0)/1000,
              chapters=[])
    # Feed yt-dlp only the published watermarked stream, never rewrite media URLs.
    with tempfile.TemporaryDirectory(dir=job) as tmp:
        dest=Path(tmp)/"media.mp4"
        for media in urls:
            u=urlsplit(media)
            if (u.scheme!="https" or u.username is not None or u.port is not None or
                not any((u.hostname or "").endswith("."+d) for d in
                        ("douyin.com","snssdk.com","douyinvod.com","douyinpic.com","amemv.com","bytecdn.cn"))):
                continue
            try:
                with yt_dlp.YoutubeDL({"outtmpl":str(dest),"quiet":True,"noprogress":True,
                                      "socket_timeout":20,"retries":2,"noplaylist":True,
                                      "overwrites":True,"no_warnings":True}) as dl:
                    dl.process_ie_result({"id":video,"title":video,"url":media,"ext":"mp4",
                                          "http_headers":headers,"extractor":"DouyinShare",
                                          "extractor_key":"DouyinShare","webpage_url":page})
                require(dest.exists() and dest.stat().st_size>0,"空视频")
                run("ffprobe","-v","error","-show_format",dest)
                dest.rename(job/"source.mp4")
                return meta
            except (yt_dlp.utils.DownloadError,subprocess.CalledProcessError):
                continue
    raise ValueError("未能下载抖音公开分享视频，请检查访问权限或提供本地文件")


def download(source,job,height=None,*,episodes=None):
    platform,url=parse_source(source)
    require(platform!="local","下载命令需要视频链接")
    if platform=="hongguo":
        import hongguo
        return hongguo.fetch(url,job,height,episodes,merge=True)
    if platform=="youtube":
        meta=adverts.youtube(url,run,job,height)
        adverts.thumbnail(job,meta["id"])
        return meta
    import requests
    try:
        url=resolve(platform,url)
        if platform=="douyin":
            meta=douyin(url,job,height)
        else:
            meta=adverts.ytdlp(url,run,job,height)
    except requests.RequestException as e:
        raise ValueError(f"{platform} 连接失败，请检查网络和分享链接") from e
    except subprocess.CalledProcessError as e:
        raise ValueError("下载失败，请确认视频分 P 存在且可公开播放") from e
    meta.update(platform=platform,source_url=url)
    return meta


def download_only(a):
    platform,source=parse_source(a.source)
    require(platform!="local","下载命令需要视频链接")
    job=a.job.resolve()
    if platform=="hongguo":
        import hongguo
        return hongguo.download_only(source,job,a)
    require(not (a.episodes or a.merge),"选集与合并选项只适用于红果")
    job.mkdir(parents=True,exist_ok=False)
    meta=download(source,job,a.max_height)
    path=job/"source.mp4"
    from timeline import probe
    d=probe(path)
    video=next((s for s in d['streams'] if s['codec_type']=='video'),None)
    require(video,"没有可解码的视频流")
    meta.update(video_size=[video["width"],video["height"]],duration=float(d["format"]["duration"]))
    write(job/(platform+".json"),meta)
    print(path,meta["video_size"],meta["duration"],"s")
