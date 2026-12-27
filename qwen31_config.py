"""Account-scoped Windows storage for the MyCut Qwen 3.1 preview."""
import base64
import ctypes
import json
import os
from pathlib import Path
import re
import tempfile


CONFIG = Path(os.environ.get("LOCALAPPDATA") or Path.home()/"AppData"/"Local") / "MyCut"/"qwen31.json"


def validate(workspace, key):
    if not isinstance(workspace, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,62}", workspace):
        raise ValueError("请填写北京地域的业务空间 ID，不要粘贴整个网址。")
    if not isinstance(key, str) or not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("请填写有效的北京地域 API Key。")


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def _dpapi(data, *, decrypt=False):
    if os.name != "nt":
        raise OSError("需要 Windows 数据保护功能")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    ptr = ctypes.POINTER(_Blob)
    fn.argtypes = [ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_uint32, ptr]
    fn.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.addressof(buf))
    target = _Blob()
    try:
        # UI_FORBIDDEN only. Never set the machine-wide protection flag.
        if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(target.data, target.size)
    finally:
        ctypes.memset(source.data, 0, source.size)
        if target.data:
            ctypes.memset(target.data, 0, target.size)
            free(target.data)


def save(workspace, key):
    validate(workspace, key)
    protected = _dpapi(json.dumps([workspace, key]).encode("utf8"))
    payload = {"version": 1, "dpapi": base64.b64encode(protected).decode("ascii")}
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(dir=CONFIG.parent, delete=False, mode="w", encoding="utf8")
    try:
        with temp:
            json.dump(payload, temp)
        os.replace(temp.name, CONFIG)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def load():
    try:
        raw = CONFIG.read_text(encoding="utf8")
    except FileNotFoundError:
        return None
    try:
        payload = json.loads(raw)
        if payload["version"] != 1:
            raise ValueError
        pair = json.loads(_dpapi(base64.b64decode(payload["dpapi"], validate=True), decrypt=True))
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError
        validate(*pair)
        return tuple(pair)
    except (ValueError, TypeError, KeyError, OSError):
        raise ValueError("无法读取已保存的配置，请在原 Windows 账户下打开，或重新填写并保存。") from None


def forget():
    CONFIG.unlink(missing_ok=True)
