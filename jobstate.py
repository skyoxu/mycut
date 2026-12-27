"""Persistent job journal and immutable, verified checkpoints for MyCut."""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
import time
import uuid

from mycut import digest, read, write


def key(*args):
    return hashlib.sha256(json.dumps(args, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def atomic(path, data):
    tmp = path.with_name(uuid.uuid4().hex + ".tmp")
    write(tmp, data)
    os.replace(tmp, path)


def seal(folder, files):
    atomic(folder/"complete.json", {str(p.relative_to(folder)): digest(p) for p in files})


def intact(folder):
    try:
        hashes = read(folder/"complete.json")
        return bool(hashes) and all(digest(folder/name) == value for name, value in hashes.items())
    except (ValueError, OSError, AttributeError, TypeError):
        return False


@contextmanager
def exclusive(job):
    import msvcrt
    with (job/".lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as e:
            raise ValueError("任务正在运行，请用 status 查看进度") from e
        yield  # closing the handle also releases the lock on process termination


class Journal:
    def __init__(self, job):
        self.job = job
        self.path = job/"status.json"
        self.start = time.monotonic()
        self.data = {"start": datetime.now().isoformat(timespec="seconds"), "pid": os.getpid(),
                     "status": "running", "stages": {}, "cache_hits": {}, "elapsed_s": 0}
        self.timers = {}
        self.last = {}

    def log(self, message):
        now = time.monotonic()
        self.data["elapsed_s"] = round(now-self.start, 3)
        self.data["updated"] = datetime.now().isoformat(timespec="seconds")
        self.data["message"] = message
        for name, start in self.timers.items():
            self.data["stages"][name]["elapsed_s"] = round(now-start, 3)
        atomic(self.path, self.data)
        with (self.job/"progress.log").open("a", encoding="utf8") as f:
            print(self.data["updated"], message, file=f)
        print(message, flush=True)

    def begin(self, name, total=1):
        self.timers[name] = time.monotonic()
        self.data["stages"][name] = {"done": 0, "total": total, "elapsed_s": 0}
        self.log(f"{name} 0/{total}")

    def advance(self, name, count=1, hit=False):
        s = self.data["stages"][name]
        s["done"] += count
        if hit:
            hits = self.data["cache_hits"]
            hits[name] = hits.get(name, 0) + count
        done, total = s["done"], s["total"]
        now = time.monotonic()
        finish = done == total
        if finish or now-self.last.get(name, 0) >= 2:
            self.last[name] = now
            elapsed = now - self.timers[name]
            self.log(f"{name} {done}/{total} ({done/total:.0%}) · {elapsed:.1f}s"
                     + (f" · 复用 {self.data['cache_hits'][name]}" if name in self.data["cache_hits"] else ""))
        if finish:
            del self.timers[name]

    def end(self, state, message):
        self.data["status"] = state
        self.log(f"{message} · 本次用时 {time.monotonic()-self.start:.1f}s")
        with (self.job/"runs.jsonl").open("a", encoding="utf8") as f:
            print(json.dumps(self.data, ensure_ascii=False), file=f)
