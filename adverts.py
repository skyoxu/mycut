"""Collect evidence for editorial review. No function here changes the edit plan."""
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


YOUTUBE_PAIR = "MYCUT_YOUTUBE_PAIR "
YOUTUBE_FIELDS = "%(.{id,title,channel,duration,chapters,license})j"
HTTP_403 = re.compile(r"\bHTTP(?: Error)?\s+403\b", re.I)
YOUTUBE_PREVIEW_CACHE = Path(__file__).resolve().parent/"jobs"/"_cache"
YOUTUBE_AUDIO = "ba[ext=m4a]/ba"


def thumbnail(job, video):
    """Keep the best public original JPEG as-is. No screenshot fallback."""
    import io
    import requests
    from PIL import Image
    if not video or not re.fullmatch(r"[A-Za-z0-9_-]{11}",video):
        return None
    dest=job/"thumbnail.jpg"
    if dest.is_file():
        return dest
    for variant in ("maxresdefault","sddefault","hqdefault","mqdefault"):
        url=f"https://i.ytimg.com/vi/{video}/{variant}.jpg"
        try:
            response=requests.get(url,timeout=(4,10),allow_redirects=False)
            if response.status_code!=200:
                continue
            data=response.content
            with Image.open(io.BytesIO(data)) as img:
                if img.format!="JPEG" or img.width<320:
                    continue
                img.load()
            with dest.open("xb") as f:
                f.write(data)
            return dest
        except (requests.RequestException,OSError,ValueError):
            continue
    print("YouTube 原封面暂不可用，保留视频并继续",flush=True)
    return None


def youtube(url, run, job=None, height=None):
    host = urlsplit(url).hostname or ""
    if not (host in ("youtube.com", "youtu.be") or host.endswith(".youtube.com")):
        raise ValueError("Expected a YouTube video link")
    from yt_dlp.extractor.youtube import YoutubeIE
    if not YoutubeIE.suitable(url):
        raise ValueError("Use a single YouTube video link")
    video = YoutubeIE.extract_id(url)
    return ytdlp("https://www.youtube.com/watch?v=" + video,run,job,height,video)


def ytdlp(canonical,run,job,height,video=None):
    args = [sys.executable, "-X", "utf8", "-m", "yt_dlp", "--ignore-config",
            "--no-playlist", "--no-progress", "--socket-timeout", "20",
            "--match-filters", "!is_live & !is_upcoming"]
    node = shutil.which("node")
    if node:
        args += ["--js-runtimes", "node"]
    base_args = args.copy()
    retry_audio = bool(video and job is not None and node)
    if job is None:
        args += ["--simulate", "--print", YOUTUBE_FIELDS]
    else:
        if video and not (job/"source.mp4").exists():
            picture = YOUTUBE_PREVIEW_CACHE/f"{video}-visual-review"/"visual.mp4"
            duration = picture_duration(picture, height)
            if duration is not None:
                audio_args = base_args.copy()
                audio_args[audio_args.index("--match-filters")+1] += (
                    " & availability~='^(public|unlisted)$' & age_limit<18"
                )
                meta = download_youtube_audio(canonical,audio_args,run,job,video,picture,duration,
                                              retry_on_403=retry_audio)
                if meta is not None:
                    return meta
                print("缓存画面与当前音轨时长不符 · 重新获取同一音画组合",flush=True)
        target = height or 1080
        args += ["--no-simulate", "--print", "after_move:" + YOUTUBE_FIELDS,
                 "--remux-video", "mp4", "--merge-output-format", "mp4",
                 "-S", f"res:{target},vcodec:h264,acodec:aac,channels:2", "-o", "source.%(ext)s"]
        selector = f"bv[height<={target}]+ba/b[height<={target}]"
        if video:
            selector = f"bv[height<={target}]+ba[ext=m4a]/"+selector
        if not height:
            selector += ("/bv+ba[ext=m4a]" if video else "")+"/bv+ba/b"
        args += ["-f", selector]
        if retry_audio:
            args += ["--print", "before_dl:" + YOUTUBE_PAIR
                     + "%(.{id,availability,age_limit})j\t%(requested_formats.:.{format_id,ext,vcodec,acodec})j"]
    # Do not forward playlist, tracking parameters or time offsets.
    try:
        if retry_audio:
            raw = run(*args, "--", canonical, cwd=job, capture_stderr=True)
        else:
            raw = run(*args, "--", canonical, cwd=job)
    except subprocess.CalledProcessError as exc:
        picture = youtube_audio_failure(exc, job, video) if retry_audio else None
        if picture is None:
            raise
        meta = retry_youtube_audio(canonical,base_args,run,job,video,picture)
    else:
        rows = [line for line in raw.splitlines() if line and not line.startswith(YOUTUBE_PAIR)]
        if not rows:
            raise ValueError("No recorded video available")
        meta = json.loads(rows[-1])
    if video and meta.get("id") != video:
        raise ValueError("Unexpected video ID")
    return meta


def youtube_audio_failure(error, job, video):
    """Identify a media-URL failure after the matching picture finished."""
    messages = error.stderr or ""
    if not HTTP_403.search(messages):
        return None
    for line in (error.stdout or "").splitlines():
        if line.startswith(YOUTUBE_PAIR):
            try:
                item, streams = map(json.loads, line[len(YOUTUBE_PAIR):].split("\t", 1))
                if (item["id"] != video or item["availability"] not in ("public", "unlisted")
                        or not 0 <= item["age_limit"] < 18 or len(streams) != 2):
                    return None
                picture, audio = streams
                if (picture["vcodec"] in ("none", None) or picture["acodec"] != "none"
                        or audio["vcodec"] != "none" or audio["acodec"] in ("none", None)):
                    return None
                for stream in streams:
                    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", stream[k]) for k in ("format_id", "ext")):
                        return None
                found = job/f"source.f{picture['format_id']}.{picture['ext']}"
                attempted_audio = job/f"source.f{audio['format_id']}.{audio['ext']}"
            except (ValueError, KeyError, TypeError):
                return None
            if found.is_file() and found.stat().st_size > 0 and not attempted_audio.is_file():
                return found
            return None
    return None


def picture_duration(picture,height=None):
    from timeline import probe

    if not picture.is_file():
        return None
    try:
        info = probe(picture)
        streams = info["streams"]
        if len(streams)!=1 or streams[0]["codec_type"]!="video":
            return None
        if streams[0].get("disposition",{}).get("attached_pic"):
            return None
        if height and streams[0]["height"]>height:
            return None
        duration = float(info["format"]["duration"])
        return duration if math.isfinite(duration) and duration>0 else None
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError):
        return None


def retry_youtube_audio(canonical,base_args,run,job,video,picture):
    duration = picture_duration(picture)
    if duration is None:
        raise ValueError("YouTube 音轨重试前无法确认已下载画面")
    meta = download_youtube_audio(canonical,base_args,run,job,video,picture,duration,after_403=True)
    if meta is None:
        raise ValueError("YouTube 重试音轨与已下载画面的时长不符")
    return meta


def download_youtube_audio(canonical,base_args,run,job,video,picture,duration,*,
                           after_403=False,retry_on_403=False):
    from timeline import probe

    print("YouTube 音轨返回 403 · 用 Node 重新解析并单独重试一次" if after_403 else
          "YouTube 已有缓存画面 · 直接下载音轨，优先 M4A",flush=True)
    with tempfile.TemporaryDirectory(dir=job,prefix=".youtube-audio-") as temp:
        folder = Path(temp)
        try:
            raw = run(*base_args,"--no-simulate","--socket-timeout","15","--retries","0" if after_403 else "1",
                      "-f",YOUTUBE_AUDIO,"-o","audio.%(ext)s",
                      "--print","after_move:" + YOUTUBE_FIELDS,"--",canonical,
                      cwd=folder,capture_stderr=True)
        except subprocess.CalledProcessError as exc:
            forbidden = bool(HTTP_403.search(exc.stderr or ""))
            if forbidden and retry_on_403:
                return download_youtube_audio(canonical,base_args,run,job,video,picture,duration,after_403=True)
            detail = "HTTP 403" if forbidden else "未取得音轨"
            stage = "重试" if after_403 else "下载"
            raise ValueError(f"YouTube 音轨{stage}失败 · {detail}，请检查平台访问状态或提供本地原片") from exc
        rows = raw.splitlines()
        meta = json.loads(rows[-1]) if rows else {}
        recordings = [p for p in folder.glob("audio.*") if p.suffix not in (".part", ".ytdl") and p.is_file()]
        if meta.get("id") != video or len(recordings) != 1:
            raise ValueError("YouTube 未取得匹配的完整音轨")
        recording = recordings[0]
        audio_info = probe(recording)
        if {stream["codec_type"] for stream in audio_info["streams"]} != {"audio"}:
            raise ValueError("YouTube 未取得可用的独立音轨")
        audio_s = float(audio_info["format"]["duration"])
        if not math.isfinite(audio_s) or audio_s<=0:
            raise ValueError("YouTube 音轨时长无效")
        if abs(duration-audio_s)>1:
            return None
        staged = folder/"source.mp4"
        run("ffmpeg","-nostdin","-v","error","-n","-i",picture,"-i",recording,
            "-map","0:v:0","-map","1:a:0","-c:v","copy","-c:a",
            "copy" if recording.suffix==".m4a" else "aac","-shortest",staged)
        if {stream["codec_type"] for stream in probe(staged)["streams"]} != {"video","audio"}:
            raise ValueError("YouTube 音轨合并未通过验证")
        source = job/"source.mp4"
        if source.exists():
            raise ValueError("任务已有 source.mp4，请使用新目录重试")
        staged.rename(source)
        meta.update(picture_reused=True,audio_format=recording.suffix[1:])
        if after_403:
            meta["audio_retry"] = True
        print("YouTube 已合并缓存画面与音轨",flush=True)
        return meta


def community(video, duration):
    import requests
    prefix = hashlib.sha256(video.encode("ascii")).hexdigest()[:4]
    try:
        response = requests.get("https://sponsor.ajay.app/api/skipSegments/" + prefix,
                                params={"service": "YouTube", "categories": '["sponsor","selfpromo"]',
                                        "actionTypes": '["skip"]'}, timeout=(5, 15))
        if response.status_code == 404:
            return "no_matches", []
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, list):
            raise ValueError("Unexpected SponsorBlock response")
        hits, stale = [], False
        for entry in data:
            if entry["videoID"] != video:
                continue
            for row in entry["segments"]:
                if row["category"] not in ("sponsor", "selfpromo") or row["actionType"] != "skip":
                    continue
                if row.get("videoDuration") and abs(row["videoDuration"] * 1000 - duration) > 1500:
                    stale = True
                    continue
                start, end = [round(x * 1000) for x in row["segment"]]
                if 0 <= start < min(duration, end):
                    hits.append((start, min(duration, end), "SponsorBlock", row["category"]))
        return ("duration_mismatch" if stale else "ok" if hits else "no_matches"), hits
    except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError) as exc:
        print("SponsorBlock unavailable:", exc, file=sys.stderr)
        return "unavailable", []


PROMO = re.compile(
    r"本[期集次].{0,12}(?:赞助|贊助|冠名)|(?:感谢|感謝).{0,18}(?:赞助|贊助)|"
    r"超[级級](?:感[谢謝]|[谢謝]{2})|小[额額][赞贊]助|"
    r"(?:加入|成[为為])(?:本[频頻]道|[频頻]道|我的)?[会會][员員]|"
    r"优惠码|優惠碼|折扣[码碼]|专属链接|專屬連結|点击.{0,6}(?:购买|下单)|"
    r"\b(?:sponsored by|thanks to (?:our|today's) sponsor|(?:promo|discount|coupon) code|"
    r"use (?:my|our) code|affiliate link|sign up (?:using|with) my link)\b", re.I)


RULE_VERSION = "channel-phrases-v2"
PADDING_MS = 2000
CHANNEL_GUIDANCE = (
    "默认删除所有含“肥宅”的相关短语，包括问答称呼、自我介绍和片尾署名，短片也执行。"
    "读取 ads.json 的 channel_phrase 证据，复听同音误识别及漏字。以完整短语首尾各外扩2秒，"
    "遇半句向外移至自然停顿，合并相邻广告，音画、字幕和配音文稿同步去除，试听接缝。"
    "误报、时间戳偏差或用户明确要求保留时按 README 记录逐条例外。"
)

# The short name may be split across cues. Do not infer a spoken mention
# solely from a channel name, or join words across a long pause.
_NAME = re.compile(r"肥宅|菲仔|肥仔|菲宅")
_INTRO = re.compile(
    r"(?:(?:大家好|各位好|哈[啰囉喽嘍]|嗨|(?:感[谢謝]|[谢謝]{2})(?:大家)?收看|"
    r"(?:可能)?有人(?:想|要)?[问問]了?)[!！。]?)?"
    r"(?:我是|我叫|[这這][里裡]是|我是你[们們]的)?\Z"
)
_ENDING = re.compile(
    r"(?:ms)?(?:[!！。]?(?:我[们們])?下[期集次回](?:再)?[见見]|再[见見]|拜拜|"
    r"(?:有|也)[没沒]有[^。！？!?\n]{1,12}?(?:的|[吗嗎呢啊]))?", re.I
)


def _mentions(units, channel, word_timing):
    chars, times = [], []
    for a, b, text in units:
        if b <= a:
            continue
        if times and a - times[-1][1] > 750:
            chars.append("\n")
            times.append((a, a))
        text = re.sub(r"[\s，,、：:·…~～\-]+", "", text)
        chars.extend(text)
        times.extend([(a, b)] * len(text))
    text = "".join(chars)
    for name in _NAME.finditer(text):
        left = _INTRO.search(text, max(0,name.start()-24), name.start()).start()
        right = _ENDING.match(text, name.end()).end()
        alias = name.group() != "肥宅"
        if alias and left == name.start():
            continue
        a, b = times[left][0], times[right-1][1]
        # A long, unpunctuated ASR cue can contain several unrelated sentences.
        # Never mark that entire cue as a mandatory deletion without word timing.
        action = "review" if (alias and "肥宅" not in channel) or (
            not word_timing and b-a > 8000) else "remove"
        yield dict(source="channel_phrase", label=text[left:right], action=action,
                   phrase_span=[a,b], timing="words" if word_timing else "subtitle",
                   alias=alias)


def channel_phrases(duration, rows, words=None, channel=""):
    """Prefer word times, retaining subtitle-only hits when ASR omitted a word."""
    word_hits = list(_mentions(words or [], channel or "", True))
    hits = word_hits.copy()
    matched = set()
    for cue in _mentions(rows, channel or "", False):
        a,b = cue["phrase_span"]
        for i,hit in enumerate(word_hits):
            if (i not in matched and hit["alias"] == cue["alias"]
                    and a < hit["phrase_span"][1] and hit["phrase_span"][0] < b):
                matched.add(i)
                break
        else:
            hits.append(cue)
    for hit in hits:
        a,b = hit["phrase_span"]
        if a < duration and b > 0:
            hit["span"] = [max(0,a-PADDING_MS),min(duration,b+PADDING_MS)]
            yield hit


def check_channel_cuts(report, edit):
    """Check each rule's own interval, never the union with a community hint."""
    exceptions = edit.get("channel_exceptions", [])
    if not isinstance(exceptions,list) or not all(
            isinstance(e,dict) and isinstance(e.get("reason"),str) and e["reason"].strip()
            and isinstance(e.get("phrase_span"),list) for e in exceptions):
        raise ValueError("channel_exceptions 需逐条填写 phrase_span 和复核理由 reason")
    for candidate in report["candidates"]:
        for hit in candidate["evidence"]:
            if hit["source"] != "channel_phrase" or hit["action"] != "remove":
                continue
            if any(e["phrase_span"] == hit["phrase_span"] for e in exceptions):
                continue
            a,b = hit["span"]
            for chapter in edit["chapters"]:
                for segment in chapter["segments"]:
                    for field in ("span","audio_span"):
                        if field in segment:
                            x,y = segment[field]
                            if x < b and y > a:
                                raise ValueError(f"频道广告未剪净，{field} 仍覆盖 {a}–{b} 毫秒内的内容。"
                                                 "请按 ads.json 向外对齐完整句，误报按 README 记录。")


def review(duration, rows, video=None, *, words=None, channel=""):
    status, hits = community(video, duration) if video else ("not_requested", [])
    for start, end, text in rows:
        match = PROMO.search(" ".join(text.split()))
        if match and start < duration:
            hits.append((start, min(duration, end), "transcript", match.group()))
    evidence = [dict(source=source,label=label,span=[a,b]) for a,b,source,label in hits]
    evidence.extend(channel_phrases(duration, rows, words, channel))
    candidates = []
    for entry in sorted(evidence, key=lambda e:e["span"]):
        start,end = entry["span"]
        if not candidates or start >= candidates[-1]["span"][1]:
            candidates.append({"span": [start, end], "evidence": []})
        item = candidates[-1]
        item["span"][1] = max(item["span"][1], end)
        item["evidence"].append(entry)
    return {"video_id": video, "duration_ms": duration, "sponsorblock": status,
            "transcript_checked": bool(rows), "review_required": True, "candidates": candidates,
            "rule_version": RULE_VERSION}
