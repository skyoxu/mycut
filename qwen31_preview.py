"""Local Qwen3 and optional Beijing Model Studio voice previews."""
import base64
import binascii
import io
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
from threading import Thread
import time
import tkinter as tk
from tkinter import ttk
import urllib.error
import urllib.request
import urllib.parse
import uuid
import wave
import webbrowser
import qwen31_config as config

MODEL = "qwen-audio-3.1-tts-plus"
FLASH = "qwen-audio-3.1-tts-flash"
QWEN3 = "qwen3-tts-flash"
D13 = "Brian（D13 英文男声）"
D13_TEXT = ("The end is near... I hear something outside my door! "
            "It sounds like a huge, slimy body slamming against it... again and again.")
D13_STYLE = ("用美式英语说，二十岁出头的青年男人，惊恐万分，嗓音带着哭腔，声音一直发抖。"
             "紧张时突然倒吸一口气，喘着气说下去，越说越急，尾音带着恐惧。")
ELDERS = {"沧明子（男）":"Eldric Sage", "徐大爷（男）":"Arthur", "田叔（男）":"Vincent"}
ELDER_COMPARE = "年长男声对比 · 云端 Qwen3 · 分别生成 3 次"
DESIGN = "暮声（定制男声）"
DESIGN_CONFIG = config.CONFIG.with_name("qwen31-fushu-design.json")
NIGHT = "守夜（定制年长男声）"
NIGHT_CONFIG = config.CONFIG.with_name("qwen31-shouye-design.json")
NIGHT_STYLE = "用苍老沙哑的气声，贴近耳边极轻地低语。害怕得喘不过气，句间吸气，声音发颤。听到动静后压着嗓子加快语速，在‘一下下’后停顿，最后三个字突然加重。"


def designed_voice(path):
    try:
        saved = json.loads(path.read_text(encoding="utf8"))
        ident = saved["voice_id"]
        if saved["model"] == MODEL and re.fullmatch(re.escape(MODEL)+r"-vd-mcstory-[A-Za-z0-9_-]+",ident):
            return ident
    except (ValueError, KeyError, TypeError, OSError):
        pass
    return None

FLASH_VOICES = {
    "龙三叔（男）": "longsanshu_v3.1",
    "龙小诚（男）": "longxiaocheng_v3.1",
    "龙书（男）": "longshu_v3.1",
    "龙楠（男）": "longnan_v3.1",
    "龙天（男）": "longtian_v3.1",
}
COMPARE = "五个男声对比 · 云端 3.1 Flash · 分别生成 5 次"
GROUPS = {COMPARE: FLASH_VOICES, ELDER_COMPARE: ELDERS}
DAGON_TEXT = "末日近了。我听见门外有动静。好像有个又大又滑的东西，正一下下撞着门！"
DAGON_STYLE = "先绝望地低声说，突然听到动静，变得紧张，惊恐地颤抖着，语速加快。"
LOCAL_VOICE = "福叔（男） · 本地 Qwen3 · 《达贡》03"
VOICES = {"许南川（男）": "xunanchuan_v3.1", "龙安灵心（女）": "longanlingxin_v3.1",
          "龙安欢（女）": "longanhuan_v3.1", "龙安风悦（女）": "longanfengyue_v3.1",
          **FLASH_VOICES, **ELDERS, D13: "Brian_v3.1"}
for name, path in ((NIGHT, NIGHT_CONFIG), (DESIGN, DESIGN_CONFIG)):
    if custom_id := designed_voice(path):
        VOICES[name] = custom_id
OUTPUT = Path(__file__).resolve().parent / "jobs" / "Qwen31试听"
DIAG = OUTPUT.parent / "Qwen31-diagnostics.jsonl"
CONSOLE = "https://bailian.console.aliyun.com/cn-beijing/"
SAMPLE = "夜里两点，整座灯塔只剩下我一个人。可就在刚才，楼梯上响起了脚步声。一步，又一步。等等……它停在我的门外了。"
STYLE = "成熟低沉的男声，像在讲亲身经历的悬疑故事。开头克制，脚步声出现后逐渐紧张，最后一句放轻，留出停顿。"


def units(text):
    return len(text) + len(re.findall(r"[\u3400-\u9fff\uf900-\ufaff\uac00-\ud7af]", text))


def model_for(voice):
    if voice in ELDERS or voice == ELDER_COMPARE:
        return QWEN3
    return FLASH if voice in FLASH_VOICES or voice in (COMPARE, D13) else MODEL


def flash_cost(usage):
    if not all(type(usage.get(k)) is int for k in ("input_tokens", "output_tokens")):
        return None
    return (1.5*usage["input_tokens"] + 12*usage["output_tokens"])/1_000_000


def character_cost(voice, amount):
    rate = {QWEN3: .8, MODEL: 1.4}[model_for(voice)]
    return rate * amount / 10000


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class PreviewError(Exception):
    """A display-safe error, never a raw HTTP response or a signed URL."""


def report(meta, reason):
    code = meta.get("code", "")
    request = meta.get("request_id", "")
    status = meta.get("http")
    hint = ""
    if status == 401 or "InvalidApiKey" in code:
        hint = "请核对北京地域的 API Key。"
    elif status == 403 or "AccessDenied" in code:
        hint = "请检查空间授权和模型权限。"
    elif status == 429 or "Throttling" in code:
        hint = "请检查调用频率和额度。"
    elif "Arrearage" in code:
        hint = "请检查账户余额。"
    elif status == 400 or "InvalidParameter" in code:
        hint = "请核对模型、音色与台词长度。"
    if meta.get("stage") == "下载":
        hint = "合成可能已计费，请勿重复提交。"
    details = " ".join(filter(None, [f"HTTP {status}" if status else "", code,
                                      f"请求编号 {request}" if request else ""]))
    return f"{meta['stage']} · {reason} {hint} {details}".strip()


def record(meta):
    # Only fixed diagnostic fields, with server-side identifiers validated below.
    try:
        DIAG.parent.mkdir(exist_ok=True, parents=True)
        with DIAG.open("a", encoding="utf8") as f:
            f.write(json.dumps(meta, ensure_ascii=False)+"\n")
    except OSError:
        pass


def unpack(result, meta):
    if not isinstance(result, dict):
        raise PreviewError("服务返回的内容格式异常。")
    for field in ("request_id", "code"):
        value = result.get(field)
        if (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", value)
                and not value.lower().startswith(("sk-", "bearer"))):
            meta[field] = value
    usage = result.get("usage") or {}
    if isinstance(usage, dict):
        for name in ("characters", "input_tokens", "output_tokens"):
            if type(usage.get(name)) is int:
                meta[name] = usage[name]
    if result.get("code") not in (None, "", 0, 200, "200", "Success"):
        raise PreviewError("百炼返回业务错误。")
    out = result.get("output") or {}
    if not isinstance(out, dict):
        raise PreviewError("百炼返回的合成结果格式异常。")
    audio = out.get("audio") or {}
    if not isinstance(audio, dict):
        raise PreviewError("音频字段格式异常。")
    return out, audio


def read_audio(reply, meta):
    chunks = bytearray()
    link = ""
    complete = False
    # The gateway can return a JSON error even for an SSE request.
    def events():
        for raw in reply:
            line = raw.strip()
            if line.startswith(b"data:"):
                value = line[5:].strip()
                if value == b"[DONE]":
                    return
                if value:
                    yield json.loads(value)
            elif line.startswith(b"{"):
                meta["mode"] = "json"
                yield json.loads(line + b"\n" + reply.read())
                return
    meta["mode"] = "sse"
    for result in events():
        out, audio = unpack(result, meta)
        link = audio.get("url") or link
        if audio.get("data"):
            try:
                chunks.extend(base64.b64decode(audio["data"], validate=True))
            except (binascii.Error, ValueError, TypeError):
                raise PreviewError("音频块解码失败。") from None
        if out.get("finish_reason") == "stop":
            complete = True
            break
    meta["bytes"] = len(chunks)
    if not complete and meta["mode"] == "sse":
        raise PreviewError("数据流提前结束，未保存不完整音频。请先核对调用记录。")
    if chunks:
        return bytes(chunks), link
    if not link:
        raise PreviewError("服务未返回音频数据或下载链接，请先核对调用记录。")
    return None, link


def download(client, link, meta):
    meta["stage"] = "下载"
    meta.pop("http", None)
    parts = urllib.parse.urlsplit(link.strip())
    if (not parts.hostname or parts.username or parts.password or
            not parts.hostname.endswith((".aliyuncs.com", ".aliyuncs.com.cn", ".aliyun.com"))
            or parts.scheme not in ("https","http") or parts.port not in (443, None)):
        raise PreviewError("下载地址不在允许的阿里云域名范围内。")
    # Never pass the model API key to storage or downgrade to plain HTTP.
    target = urllib.parse.urlunsplit(parts._replace(scheme="https"))
    with client.open(urllib.request.Request(target), timeout=90) as reply:
        meta["http"] = reply.status
        return reply.read()


def valid_wave(data):
    if not data:
        return False
    try:
        with wave.open(io.BytesIO(data), "rb") as audio:
            return audio.getnframes() > 0 and bool(audio.readframes(1))
    except (wave.Error, EOFError):
        return False


def synth(workspace, key, voice, text, style, folder, opener=None, *, usage=None):
    config.validate(workspace, key)
    if not text.strip() or voice not in VOICES:
        raise ValueError("请选择音色并填写试音台词。")
    model = model_for(voice)
    base = f"https://{workspace}.cn-beijing.maas.aliyuncs.com/api/v1/services/"
    if model == QWEN3:
        if len(text) > 600:
            raise ValueError("云端 Qwen3 单次试音上限为 600 字符，请缩短台词。")
        url = base + "aigc/multimodal-generation/generation"
        fields = dict(voice=VOICES[voice], text=text, language_type="Chinese")
    else:
        url = base + "audio/tts/SpeechSynthesizer"
        fields = dict(voice=VOICES[voice], text=text, format="wav", sample_rate=24000)
        if style:
            fields["instruction"] = style
    payload = json.dumps({"model": model, "input": fields}, ensure_ascii=False).encode()
    req = urllib.request.Request(url, payload, {"Content-Type":"application/json",
                                              "X-DashScope-SSE":"enable"})
    req.add_unredirected_header("Authorization", "Bearer " + key)
    client = opener or urllib.request.build_opener(NoRedirect())
    meta = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"),stage="准备目录",ok=False,
                model=model, voice=voice)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        meta["stage"] = "请求百炼"
        with client.open(req, timeout=120) as reply:
            meta.update(stage="接收音频",http=reply.status)
            data, link = read_audio(reply, meta)
        if model == QWEN3 and data and not data.startswith(b"RIFF") and len(data)%2 == 0:
            # Qwen3 streaming returns mono PCM16 at 24 kHz, unlike the 3.1 WAV stream.
            buf = io.BytesIO()
            with wave.open(buf,"wb") as f:
                f.setparams((1,2,24000,0,"NONE",""))
                f.writeframes(data)
            data = buf.getvalue()
        if not valid_wave(data) and link:
            data = download(client,link,meta)
        if not valid_wave(data):
            raise PreviewError("收到的 WAV 无效，请先核对调用记录。")
        meta.update(stage="保存音频",bytes=len(data))
        filename = time.strftime("%Y%m%d-%H%M%S") + "-" + voice + "-" + uuid.uuid4().hex[:6] + ".wav"
        dest = folder / filename
        with dest.open("xb") as f:
            f.write(data)
        meta["ok"] = True
        if usage is not None:
            usage.update({k: meta[k] for k in ("characters", "input_tokens", "output_tokens") if k in meta})
        return dest, meta.get("characters")
    except urllib.error.HTTPError as exc:
        meta.update(http=exc.code,error="HTTPError")
        if meta["stage"] == "请求百炼":
            try:
                unpack(json.loads(exc.read(65536)),meta)
            except (ValueError, PreviewError, OSError):
                pass
        raise PreviewError(report(meta,"请求失败。")) from None
    except Exception as exc:
        meta["error"] = type(exc).__name__
        if isinstance(exc, PreviewError):
            reason = str(exc)
            meta["reason"] = reason
        else:
            reason = "处理失败，请先核对调用记录。" + type(exc).__name__
        raise PreviewError(report(meta,reason)) from None
    finally:
        record(meta)


def compare_flash(workspace, key, text, style, folder, progress=None, *, group=COMPARE):
    """One independent synthesis per voice. Never re-submit a paid request on failure."""
    config.validate(workspace, key)
    if not text.strip():
        raise ValueError("请先填写对比台词。")
    folder.mkdir(parents=True, exist_ok=False)
    clips = []
    members = GROUPS[group]
    for i, name in enumerate(members, 1):
        if progress:
            progress(f"正在生成 {i}/{len(members)} · {name}")
        usage = {}
        start = time.monotonic()
        try:
            path, _ = synth(workspace, key, name, text, style, folder, usage=usage)
        except PreviewError as exc:
            raise PreviewError(f"{name}失败，已保留 {len(clips)} 条，批次停止。{exc}") from None
        dest = folder / f"{i:02d}-{name.removesuffix('（男）')}.wav"
        path.rename(dest)
        clips.append((dest, usage, time.monotonic()-start))
    return clips


class LocalPreview:
    """Keep one model per preview window. The UI serializes requests."""
    def __init__(self):
        self.engine = None

    def generate(self, text, style, folder):
        import qwen_cpu
        import soundfile as sf
        if not text.strip():
            raise PreviewError("请填写试音台词。")
        if self.engine is None:
            self.engine = qwen_cpu.QwenCPU(speaker="uncle_fu", language="zh", seed=955)
        self.engine.instruct = style
        audio, rate = self.engine(text)
        folder.mkdir(parents=True, exist_ok=True)
        name = time.strftime("%Y%m%d-%H%M%S") + "-福叔-Qwen3-" + uuid.uuid4().hex[:6] + ".wav"
        dest = folder / name
        with dest.open("xb") as f:
            sf.write(f, audio, rate, format="WAV", subtype="PCM_16")
        return dest


def build(root):
    root.title("MyCut  ·  Qwen 本地与云端试音")
    root.option_add("*Font", ("Microsoft YaHei UI", 10))
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)
    body = ttk.Frame(root, padding=20)
    body.grid(sticky="nsew")
    body.columnconfigure(0, weight=1)
    body.rowconfigure(7, weight=1)
    def put(widget, row, **kw):
        widget.grid(row=row, column=0, sticky="ew", pady=4, **kw)
        return widget
    heading = put(ttk.Label(body,font=("Microsoft YaHei UI",15,"bold")),0)
    voices = {LOCAL_VOICE: LOCAL_VOICE}
    tiers = {QWEN3:"Qwen3 Flash", MODEL:"3.1 Plus", FLASH:"3.1 Flash"}
    for name in dict.fromkeys((NIGHT, DESIGN, ELDER_COMPARE, *ELDERS, COMPARE, *FLASH_VOICES, *VOICES)):
        if name in GROUPS:
            voices[name] = name
        elif name in VOICES:
            voices[f"{name} · 云端 {tiers[model_for(name)]}"] = name
    voice = put(ttk.Combobox(body,values=list(voices),state="readonly",height=12),1)
    voice.current(0)
    inputs = put(ttk.Frame(body),2)
    inputs.columnconfigure(1,weight=1)
    def entry(row, title, page, mask):
        ttk.Label(inputs,text=title,width=15).grid(row=row,column=0,sticky="w")
        field = ttk.Entry(inputs, show=mask)
        field.grid(row=row,column=1,sticky="ew",pady=4,padx=(0,10))
        ttk.Button(inputs,text="前往百炼",command=lambda:webbrowser.open(CONSOLE+page)).grid(row=row,column=2)
        return field
    workspace = entry(0,"业务空间 ID","settings/workspace","")
    key = entry(1,"API Key","model/settings/api-key","*")
    settings = put(ttk.Frame(body),3)
    remember = tk.BooleanVar(master=root, value=True)
    ttk.Checkbutton(settings,text="生成时自动保存（Windows 账户加密）",
                    variable=remember).pack(side="left")
    def save_settings():
        try:
            config.save(workspace.get().strip(), key.get().strip())
        except ValueError as exc:
            message.config(text=str(exc))
            return False
        except OSError:
            message.config(text="无法加密或写入本机配置。请检查目录权限，或取消自动保存后临时使用。")
            return False
        message.config(text="配置已加密保存在本机，下次打开会自动填入。")
        return True
    def forget_settings():
        try:
            config.forget()
        except OSError:
            message.config(text="无法删除配置文件，请检查目录权限。")
            return
        remember.set(False)
        workspace.delete(0, "end")
        key.delete(0, "end")
        message.config(text="已清除本机配置。百炼上的密钥仍然有效。")
        workspace.focus_set()
    ttk.Button(settings,text="清除配置",command=forget_settings).pack(side="right")
    ttk.Button(settings,text="保存配置",command=save_settings).pack(side="right",padx=8)
    put(ttk.Label(body,text="语气指令"),4)
    style = put(ttk.Entry(body),5)
    style.insert(0,STYLE)
    prompt = put(ttk.Frame(body),6)
    ttk.Label(prompt,text="试音台词").pack(side="left")
    def fill_dagon():
        selected = voices[voice.get()]
        script.delete("1.0","end")
        script.insert("1.0",D13_TEXT if selected == D13 else DAGON_TEXT)
        style.config(state="normal")
        style.delete(0,"end")
        style.insert(0,{NIGHT:NIGHT_STYLE, D13:D13_STYLE}.get(selected,DAGON_STYLE))
        if model_for(selected) == QWEN3:
            style.config(state="disabled")
    ttk.Button(prompt,text="填入《达贡》台词和语气",command=fill_dagon).pack(side="right")
    script = tk.Text(body,width=64,height=5,wrap="char",padx=8,pady=6)
    script.grid(row=7,column=0,sticky="nsew",pady=4)
    script.insert("1.0", SAMPLE)
    cost = put(ttk.Label(body),8)
    def update_cost(*_):
        amount = units(script.get("1.0","end-1c").strip())
        selected = voices[voice.get()]
        if selected == LOCAL_VOICE:
            cost.config(text="本机生成 · 无调用费 · 建议先用一两句话试听")
        elif model_for(selected) == FLASH:
            cost.config(text="Flash 按 Token 计费 · 输入 ¥1.5 / 百万，输出 ¥12 / 百万。以北京地域账单为准。")
        else:
            amount *= len(GROUPS[selected]) if selected in GROUPS else 1
            cost.config(text=f"合计约 {amount} 个计费字符，预计 ¥{character_cost(selected,amount):.4f}，未扣免费额度。以百炼账单为准。")
        script.edit_modified(False)
    script.bind("<<Modified>>",update_cost)
    update_cost()
    notice = put(ttk.Label(body),9)
    buttons = put(ttk.Frame(body),10)
    message = put(ttk.Label(body,text="生成后可直接播放，文件会保存到 jobs / Qwen31试听。",wraplength=540),11)
    results = Queue()
    local = LocalPreview()
    def worker(args):
        try:
            if args[2] == LOCAL_VOICE:
                start = time.monotonic()
                path = local.generate(*args[3:])
                results.put((path, f"已保存 {path.name}，本地耗时 {time.monotonic()-start:.1f} 秒。"))
                return
            if args[2] in GROUPS:
                label = "年长男声对比" if args[2] == ELDER_COMPARE else "五声对比"
                folder = OUTPUT / (time.strftime("%Y%m%d-%H%M%S")+f"-{label}-"+uuid.uuid4().hex[:6])
                clips = compare_flash(*args[:2],args[3],args[4],folder,
                                      lambda text:results.put(("progress",text)),group=args[2])
                if args[2] == ELDER_COMPARE:
                    costs = [character_cost(args[2],u["characters"]) if "characters" in u else None for _,u,_ in clips]
                else:
                    costs = [flash_cost(u) for _,u,_ in clips]
                price = "" if None in costs else f"按标价约 ¥{sum(costs):.5f}，未扣免费额度。"
                results.put((folder,f"已保存 {len(clips)} 条音频。{price}点击“查看对比”逐条试听。"))
                return
            counts = {}
            path, amount = synth(*args,usage=counts)
            usage = f"计费字符 {amount} 个。" if isinstance(amount,int) else ""
            if model_for(args[2]) == FLASH:
                fee = flash_cost(counts)
                usage = "" if fee is None else f"按标价约 ¥{fee:.5f}，未扣免费额度。"
            results.put((path, "已保存 " + path.name + "  " + usage))
        except (PreviewError, ValueError) as exc:
            results.put((None,str(exc) if type(exc) in (PreviewError, ValueError) else "返回格式异常，请检查百炼调用记录。"))
        except Exception:
            results.put((None,"本地生成失败，请检查模型与输出目录。未调用云端。" if args[2] == LOCAL_VOICE
                         else "网络异常或保存失败。请先核对百炼记录，避免重复扣费。"))
    def poll():
        try:
            path, status = results.get_nowait()
        except Empty:
            root.after(150,poll)
            return
        message.config(text=status)
        if path == "progress":
            root.after(150,poll)
            return
        voice.config(state="readonly")
        send.config(state="normal")
        if path:
            play.config(text="查看对比" if path.is_dir() else "播放",
                        state="normal",command=lambda:os.startfile(str(path)))
    def submit():
        selected = voices[voice.get()]
        offline = selected == LOCAL_VOICE
        credentials = ("", "")
        if not offline:
            if remember.get() and not save_settings():
                return
            credentials = (workspace.get().strip(),key.get().strip())
        args = (*credentials,selected,script.get("1.0","end-1c").strip(),style.get().strip(),OUTPUT)
        voice.config(state="disabled")
        send.config(state="disabled")
        play.config(state="disabled")
        message.config(text="福叔正在本机配音，长句可能需要几分钟。" if offline else "正在处理，请勿重复提交或关闭窗口。")
        Thread(target=worker,args=(args,),daemon=True).start()
        root.after(150,poll)
    send = ttk.Button(buttons,text="发送并生成",command=submit)
    send.pack(side="left")
    play = ttk.Button(buttons,text="播放",state="disabled")
    play.pack(side="left",padx=10)
    def open_dir():
        OUTPUT.mkdir(parents=True,exist_ok=True)
        os.startfile(str(OUTPUT))
    ttk.Button(buttons,text="打开音频目录",command=open_dir).pack(side="right")
    loaded = False
    def select_voice(*_):
        nonlocal loaded
        update_cost()
        selected = voices[voice.get()]
        model = model_for(selected)
        # Switch the built-in example without overwriting custom text or directions.
        sample = script.get("1.0","end-1c")
        if ((selected == D13 and sample in (SAMPLE,DAGON_TEXT))
                or (selected != D13 and sample == D13_TEXT)):
            script.delete("1.0","end")
            script.insert("1.0",D13_TEXT if selected == D13 else DAGON_TEXT)
        if ((selected == D13 and style.get() in (STYLE,DAGON_STYLE,NIGHT_STYLE))
                or (selected != D13 and style.get() == D13_STYLE)):
            style.config(state="normal")
            style.delete(0,"end")
            style.insert(0,{NIGHT:NIGHT_STYLE, D13:D13_STYLE}.get(selected,DAGON_STYLE))
        style.config(state="disabled" if model == QWEN3 else "normal")
        if selected == LOCAL_VOICE:
            inputs.grid_remove()
            settings.grid_remove()
            heading.config(text="Qwen3-TTS 1.7B   /   本地试音")
            notice.config(text="台词和语气指令只在本机处理，无需 API Key。")
            send.config(text="本地生成")
            message.config(text="已选择《达贡》03 的原音色。音频保存到 jobs / Qwen31试听。")
            script.focus_set()
            return
        inputs.grid()
        settings.grid()
        heading.config(text=f"Qwen TTS {tiers[model]}   /   北京")
        count = len(GROUPS[selected]) if selected in GROUPS else 1
        fields = "台词和音色（不支持语气指令）" if model == QWEN3 else "台词、语气指令和音色"
        notice.config(text=f"将{fields}发送至阿里云百炼 {count} 次，按次计量，可能产生费用。")
        send.config(text=f"发送并生成 {count} 条" if count > 1 else "发送并生成")
        message.config(text="已选择云端音色。音频保存到 jobs / Qwen31试听。")
        if not loaded:
            loaded = True
            try:
                saved = config.load()
            except (ValueError, OSError):
                remember.set(False)
                message.config(text="无法读取本机配置。请用原 Windows 账户打开，或重新填写并点击保存配置。")
                saved = None
            if saved:
                workspace.insert(0, saved[0])
                key.insert(0, saved[1])
                message.config(text="已自动填入本机配置。更换密钥后可点击保存配置。")
        (script if key.get() else workspace).focus_set()
    voice.bind("<<ComboboxSelected>>",select_voice)
    select_voice()


if __name__ == "__main__":
    window = tk.Tk()
    build(window)
    window.mainloop()
