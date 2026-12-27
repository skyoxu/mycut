"""Opt-in VoiceStudio integration. All requests go directly to the loopback socket."""
import http.client
import io
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

from mycut import ROOT, read, require
from jobstate import key

VC, TTS = "voicestudio_vc", "voicestudio"
MODEL = "omnivoice-gguf"
CONFIG = ROOT / "voicestudio.local.json"
LOCAL_ASR = {"faster-whisper", "whisperx", "pytorch-whisper", "mlx-whisper", "sherpa-onnx-asr", "funasr"}


def settings():
    cfg = read(CONFIG) if CONFIG.is_file() else {}
    require(isinstance(cfg, dict) and not set(cfg) - {"port", "timeout", "api_key", "revision"},
            "VoiceStudio 配置只接受 port、timeout、api_key 和 revision")
    port = cfg.get("port", 3900)
    timeout = cfg.get("timeout", 1800)
    token = os.getenv("MYCUT_VOICESTUDIO_KEY") or cfg.get("api_key", "")
    require(type(port) is int and 1 <= port <= 65535 and type(timeout) is int and 1 <= timeout <= 7200,
            "检查 VoiceStudio 本机端口和超时秒数")
    require(isinstance(token, str) and (not token or re.fullmatch("[!-~]+", token)), "VoiceStudio 密钥格式有误")
    return port, timeout, token, str(cfg.get("revision", "1"))


def profile_id(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value)
            and value.lower() != "default", "请填写 VoiceStudio 本地音色 ID")
    return value


def model_key(opts):
    port, _, _, revision = settings()
    base = key("voicestudio-1", port, revision, MODEL, opts["language"], opts["speaker"],
               opts["speed"], opts["seed"], opts["instruct"])
    return key(base, opts["vs_steps"]) if "vs_steps" in opts else base


def multipart(fields, field, wav):
    boundary = uuid.uuid4().hex
    data = bytearray()
    for k, v in fields.items():
        data.extend((f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode())
    data.extend((f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="voice.wav"\r\n'
                 'Content-Type: audio/wav\r\n\r\n').encode())
    data.extend(wav)
    data.extend(f"\r\n--{boundary}--\r\n".encode())
    return bytes(data), "multipart/form-data; boundary=" + boundary


def wav_bytes(samples, sr):
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def decode(data, rate):
    import numpy as np
    import soundfile as sf
    require(data[:4] == b"RIFF" and data[8:12] == b"WAVE", "VoiceStudio 未返回 WAV 音频")
    with sf.SoundFile(io.BytesIO(data)) as wav:
        require(8000 <= wav.samplerate <= 96000 and 1 <= wav.channels <= 2
                and 0 < wav.frames <= wav.samplerate * 600, "VoiceStudio 音频规格异常")
        x = wav.read(dtype="float32", always_2d=True).mean(axis=1)
        sr = wav.samplerate
    require(np.isfinite(x).all() and np.max(abs(x)) > .002, "VoiceStudio 返回无效或静音音频")
    if sr != rate:
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(sr),
             "-ac", "1", "-i", "-", "-ar", str(rate), "-f", "f32le", "-"], input=x.tobytes())
        x = np.frombuffer(raw, dtype="float32")
    return x


class Client:
    def __init__(self, timeout=None):
        self.port, configured, self.token, self.revision = settings()
        self.timeout = timeout or configured

    def call(self, route, fields=None, upload=None, *, audio=False):
        # No URL joining, proxies or redirects. Never log a response body, script or credential.
        require(re.fullmatch(r"/[A-Za-z0-9_./-]+", route) and not route.startswith("//") and ".." not in route,
                "VoiceStudio 返回了无效路径")
        headers, body = {}, None
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if upload:
            body, headers["Content-Type"] = multipart(fields, *upload)
        elif fields is not None:
            body = json.dumps(fields, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            conn.request("GET" if body is None else "POST", route, body=body, headers=headers)
            response = conn.getresponse()
            if response.status not in (200, 201):
                hint = {401:"检查 API 密钥", 403:"检查本机权限或模型许可", 404:"检查版本或音色 ID",
                        413:"音频太长", 422:"检查配音参数", 503:"检查模型安装及加载状态"}.get(response.status,
                        "查看本机 VoiceStudio 日志")
                raise ValueError(f"VoiceStudio {route} HTTP {response.status}，{hint}")
            require(not response.getheader("X-OmniVoice-Diarization-Error"),
                    "VoiceStudio 未能区分说话人，请检查本地分人模型或手动分段")
            limit = (128 if audio else 16) * 1024 ** 2
            data = response.read(limit + 1)
            require(len(data) <= limit, "VoiceStudio 响应超出大小限制")
            if audio:
                return data
            return json.loads(data)
        except (http.client.HTTPException, OSError) as exc:
            raise ValueError(f"VoiceStudio 本机端口 {self.port} 连接失败或超时，请检查服务后续跑") from exc
        finally:
            conn.close()

    def ready(self, engine, profiles=()):
        # Full engine inventories can spend minutes probing unrelated GPU runtimes.
        if engine == "cosyvoice":
            status = self.call("/engines/sidecar/cosyvoice/install/status")
            require(status.get("installed"), "请先安装 VoiceStudio 的 CosyVoice 3 独立引擎")
            schema = self.call("/openapi.json")
            body = schema["paths"]["/convert"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
            form = schema["components"]["schemas"][body["$ref"].split("/")[-1]] if "$ref" in body else body
            require("keep_delivery" in form["properties"], "当前 VoiceStudio 不支持 Keep my delivery 直接换声")
        elif engine == MODEL:
            terms = self.call("/models/licenses/acceptance/Serveurperso/OmniVoice-GGUF")
            require(terms.get("accepted"), "请先在 VoiceStudio 核对 OmniVoice GGUF 的模型许可")
            quants = self.call("/engines/omnivoice-gguf/quants")
            require(any(q["installed"] and q["in_use"] for q in quants["options"]),
                    "VoiceStudio 没有可用的 OmniVoice GGUF 权重")
        else:
            raise ValueError("未知的 VoiceStudio 引擎")
        if profiles:
            available = {p["id"] for p in self.call("/profiles")}
            require(set(profiles) <= available, "VoiceStudio 找不到指定音色，请核对 profiles 列表")

    def register(self, name, path, transcript, language):
        import soundfile as sf
        require(name.strip() and transcript.strip(), "请提供音色名称和准确的参考录音文字")
        with sf.SoundFile(path) as f:
            require(2 <= f.frames / f.samplerate <= 25, "请使用 2 到 25 秒的授权参考录音")
            data = wav_bytes(f.read(dtype="float32", always_2d=True).mean(axis=1), f.samplerate)
        values = dict(name=name, ref_text=transcript, language=language, kind="clone", engine=MODEL)
        return profile_id(self.call("/profiles", values, ("ref_audio", data))["id"])

    def speech(self, text, opts):
        args = dict(model=MODEL, voice=opts["speaker"], input=text, response_format="wav",
                    language=opts["language"], speed=opts["speed"], seed=opts["seed"])
        if opts["instruct"]:
            args["instruct"] = opts["instruct"]
        if "vs_steps" in opts:
            args["num_step"] = opts["vs_steps"]
        return decode(self.call("/v1/audio/speech", args, audio=True), 24000), 24000

    def convert(self, data, voice, language):
        fields = dict(profile_id=profile_id(voice), language=language, match_duration="true", keep_delivery="true")
        out = self.call("/convert", fields, ("audio", data))
        require(out.get("engine") == "cosyvoice" and not out.get("text"),
                "VoiceStudio 未确认 CosyVoice 直接换声，已停止，避免重新朗读")
        path = out.get("audio_url", "")
        require(re.fullmatch(r"/audio/[A-Za-z0-9_-]+\.wav", path), "VoiceStudio 未返回本机 WAV 路径")
        return decode(self.call(path, audio=True), 48000)

    def speakers(self, wav, count, lang):
        engine = self.call("/engines/asr")
        require(engine.get("enabled", True) and engine.get("active") in LOCAL_ASR,
                "请先在 VoiceStudio 选择本地语音识别引擎")
        data = self.call("/elevenlabs/v1/speech-to-text",
                         dict(diarize="true", num_speakers=count, language_code=lang,
                              timestamps_granularity="word"), ("file", wav))
        return [w for w in data["words"] if w.get("type") == "word"]


def options(edit, opts):
    """Keep private connection settings out of plans, status and command arguments."""
    engine = edit["voice_engine"]
    require(opts["language"] in ("zh", "en") and "voice_preset" not in edit and "speaker" not in edit,
            "VoiceStudio 请指定 zh 或 en，使用 vs_profile 选择音色，省略 speaker 和 voice_preset")
    voice = edit.get("vs_profile")
    group = edit.get("vs_speakers")
    if "vs_splitter" in edit:
        require(engine == VC and group is not None and edit["vs_splitter"] in ("campplus","voicestudio"),
                "vs_splitter 仅用于自动分人，可选 campplus 或 voicestudio")
    if engine == VC:
        require(not any(k in edit for k in ("instruct", "seed", "speed", "vc_style", "vc_adaptive")),
                "VoiceStudio 直接换声保留原语速，只使用参考音色")
        if group is not None:
            require(voice is None and isinstance(group, list) and 2 <= len(group) <= 8
                    and len(set(map(profile_id, group))) == len(group), "vs_speakers 需要 2 至 8 个不同的音色 ID")
            opts["vs_speakers"] = group
            opts["vs_splitter"] = edit.get("vs_splitter", "voicestudio")
        else:
            profile_id(voice)
        opts.update(voice_engine=engine, speaker=voice, speed=1.)
        return
    require(group is None, "自动区分说话人仅用于 VoiceStudio 直接换声")
    require("speed" not in edit, "OmniVoice GGUF 使用自然语速，请省略 speed")
    if "vs_steps" in edit:
        steps = edit["vs_steps"]
        require(type(steps) is int and 1 <= steps <= 64, "OmniVoice GGUF 的 vs_steps 应为 1 至 64 的整数")
        opts["vs_steps"] = steps
    style, seed = edit.get("instruct", ""), edit.get("seed", 42)
    require(isinstance(style, str) and len(style) <= 512 and type(seed) is int and 0 <= seed < 2**31,
            "检查 VoiceStudio 风格标签和随机种子")
    require(voice is not None or style.strip(), "请指定 vs_profile 或用 instruct 设计音色")
    opts.update(voice_engine=engine, speaker=profile_id(voice) if voice is not None else "default",
                instruct=style, seed=seed, speed=1.)


def synthesizer(opts):
    from functools import partial
    return partial(Client().speech, opts=opts)


def check_tts(opts):
    Client().ready(MODEL, [] if opts["speaker"] == "default" else [opts["speaker"]])


def serve(gguf_backend=None):
    """Run the optional project-local checkout in the foreground, never alter a global install."""
    home = ROOT / "tools" / "voicestudio"
    python = home / ".venv/Scripts/python.exe"
    require(python.is_file() and (home / "backend/main.py").is_file(), "未找到独立后端，请先启动本机 VoiceStudio")
    port, _, token, _ = settings()
    env = dict(os.environ, OMNIVOICE_PORT=str(port), OMNIVOICE_DATA_DIR=str(home / ".data"),
               HF_HOME=str(home / ".hf"), HF_HUB_CACHE=str(home / ".hf/hub"),
               UV_CACHE_DIR=str(home / ".uv_cache"), UV_PYTHON_INSTALL_DIR=str(home / ".pythons"),
               HF_HUB_DISABLE_TELEMETRY="1", OMNIVOICE_MCP_DISABLE="1", OMNIVOICE_API_KEY=token,
               OMNIVOICE_PRELOAD_CAPTURE_ASR="0", OMNIVOICE_PRELOAD_WATERMARK="0",
               PYTHONNOUSERSITE="1", PYTHONUTF8="1", OMP_NUM_THREADS="4")
    env.pop("PYTHONPATH", None)
    env.pop("VIRTUAL_ENV", None)
    if gguf_backend:
        env["OMNIVOICE_GGUF_BACKEND"] = gguf_backend
        env.pop("OMNIVOICE_GGUF_DEVICE", None)
    env["PATH"] = os.pathsep.join([str(python.parent), str(home / ".bootstrap/Scripts"), env["PATH"]])
    if (home / ".pack/bin/checksums.sha256").is_file():
        env["OMNIVOICE_GGUF_BIN_DIR"] = str(home / ".pack/bin")
    subprocess.run([python, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
                   cwd=home / "backend", env=env, check=True)


def command(args):
    if args.action == "serve":
        return serve(args.gguf_backend)
    client = Client()
    if args.action == "status":
        health = client.call("/health")
        print("VoiceStudio", health["version"], health["status"], health.get("device",""))
        for name in ("cosyvoice", MODEL):
            try:
                client.ready(name)
            except ValueError as exc:
                print(name, str(exc))
            else:
                print(name, "预检通过")
        dia = client.call("/engines/diarisation")
        print("VoiceStudio 区分说话人", dia["active"], "已安装" if dia["installed"] else "未安装")
        from studio_speakers import MODEL as campplus
        print("CAMPPlus 停顿分人", "已安装" if campplus.is_file() else "未安装")
        return
    if args.action == "profiles":
        for item in client.call("/profiles"):
            print(item["id"], item.get("name", ""))
        return
    if args.action == "register":
        print("vs_profile", client.register(args.name, args.reference, args.text, args.lang))
        return
    import soundfile as sf
    require(not args.out.exists() and args.out.suffix.lower() == ".wav", "请指定未使用的 WAV 文件名")
    start = time.monotonic()
    if args.action == "sample":
        opts = dict(language=args.lang)
        edit = dict(voice_engine=TTS, vs_profile=args.profile, instruct=args.instruct, seed=args.seed)
        if args.steps is not None:
            edit["vs_steps"] = args.steps
        options(edit, opts)
        check_tts(opts)
        x, rate = synthesizer(opts)(args.text)
    else:
        client.ready("cosyvoice", [args.profile])
        with sf.SoundFile(args.source) as f:
            require(.5 <= f.frames/f.samplerate <= 90, "试听使用 0.5 至 90 秒的干声，长视频请使用正式工作流")
            data = wav_bytes(f.read(dtype="float32", always_2d=True).mean(axis=1), f.samplerate)
        x, rate = client.convert(data, args.profile, args.lang), 48000
    elapsed = time.monotonic() - start
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("xb") as f:
        f.write(wav_bytes(x, rate))
    seconds = len(x) / rate
    print(f"{args.out.resolve()} · 音频 {seconds:.2f} 秒 · 实耗 {elapsed:.2f} 秒 · RTF {elapsed / seconds:.3f}")


def commands(sub):
    parser = sub.add_parser("voicestudio", help="本地 VoiceStudio 服务、音色与试听")
    parser.set_defaults(workflow=command)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("status", "profiles"):
        actions.add_parser(name)
    server = actions.add_parser("serve",help="在当前窗口启动项目内的独立后端")
    server.add_argument("--gguf-backend",choices=("cpu","vulkan","cuda"),
                        help="只为这次服务指定 GGUF 计算设备")
    reg = actions.add_parser("register", help="在本地保存授权参考音色")
    reg.add_argument("reference", type=Path)
    reg.add_argument("--name", required=True)
    reg.add_argument("--text", required=True)
    sample = actions.add_parser("sample", help="合成配音试听")
    sample.add_argument("--text", required=True)
    sample.add_argument("--instruct", default="")
    sample.add_argument("--seed", type=int, default=42)
    sample.add_argument("--steps", type=int, help="GGUF 采样步数 1 至 64，留空沿用引擎设置")
    vc = actions.add_parser("convert", help="直接转换短干声音色")
    vc.add_argument("source", type=Path)
    for cmd in (sample, vc):
        cmd.add_argument("--out", required=True, type=Path)
        cmd.add_argument("--profile", required=cmd == vc)
    for cmd in (reg, sample, vc):
        cmd.add_argument("--lang", choices=["zh", "en"], default="zh")
