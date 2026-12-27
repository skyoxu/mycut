"""Local CPU inference for the pinned Qwen3-TTS CustomVoice 1.7B export."""
import json
import time
from pathlib import Path

MODEL = Path(__file__).resolve().parent / "tools" / "qwen3-custom-int4"
PARTS = ("text_embed", "codec_embed", "residual_embed", "predictor_kv",
         "talker_cache", "tok_decoder")
SPEAKERS = ("uncle_fu", "vivian", "serena", "ryan", "aiden", "ono_anna",
            "sohee", "eric", "dylan")


def ready():
    files = ["config.json", "vocab.json", "merges.txt", "hashes.json"]
    return all((MODEL / name).is_file() for name in files + [x+".onnx" for x in PARTS])


def sample(scores, temperature, rng):
    import numpy as np
    top = np.argpartition(scores, -50)[-50:]
    weights = np.exp((scores[top].astype(np.float64) - scores[top].max()) / temperature)
    return rng.choice(top, p=weights / weights.sum())


def predict(session, empty, steps, hidden, code, rng):
    # The first step consumes both the hidden state and the initial codec.
    # Later steps append one KV pair per layer; never reuse it across frames.
    past = empty
    for group, (positions, mask) in enumerate(steps, 1):
        logits, *kv = session.run(None, dict(codec_ids=code, talker_hidden=hidden,
                                              step_ids=positions, mask=mask, **past))
        code[0, group] = sample(logits[0, group-1], .88, rng)
        past = dict(zip(empty, kv))


def decode(session, codes):
    import numpy as np
    # The vocoder accepts 25 frames per window. Keep six frames of context.
    length = len(codes)
    pieces = []
    for i in range(0, length, 17):
        start = max(0, i - 6)
        indices = np.arange(start, start + 25).clip(0, length - 1)
        chunk = session.run(None, {"audio_codes": codes[indices][None]})[0].ravel()
        hop = len(chunk) // 25
        pieces.append(chunk[(i-start)*hop:(min(i+17,length)-start)*hop])
    return np.concatenate(pieces)


class QwenCPU:
    def __init__(self, speaker="uncle_fu", language="zh", instruct="", seed=955, threads=5):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer, models, pre_tokenizers
        if not ready():
            raise ValueError("请先安装本地 Qwen3-TTS INT4 模型")
        if speaker not in SPEAKERS or language not in ("zh", "en"):
            raise ValueError("未知的 Qwen3 音色或语种")
        self.instruct = instruct
        self.seed = seed
        self.stats = {}
        self.tokenizer = Tokenizer(models.BPE.from_file(str(MODEL/"vocab.json"), str(MODEL/"merges.txt")))
        self.tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
        def load(name):
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1 if name.endswith("_embed") else threads
            opts.inter_op_num_threads = 1
            opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
            opts.log_severity_level = 3
            return ort.InferenceSession(str(MODEL/(name+".onnx")), opts,
                                        providers=["CPUExecutionProvider"])
        self.text, self.codec, self.residual, self.pred, self.talk, self.decoder = map(load, PARTS)
        self.empty = {i.name: np.empty((1, 8, 0, 128), np.float32)
                      for i in self.pred.get_inputs() if i.name.startswith("old_")}
        self.steps = []
        for z in range(1, 16):
            positions = np.array([0, 1] if z == 1 else [z], np.int64)
            mask = np.zeros((1, 1, len(positions), z+1), np.float32)
            if z == 1:
                mask[0, 0, 0, 1] = -np.inf
            self.steps.append((positions, mask))
        config = json.loads((MODEL/"config.json").read_text(encoding="utf8"))
        tc = config["talker_config"]
        self.eos = tc["codec_eos_token_id"]
        self.pad, bos, self.end_text = [self.te([config["tts_"+k+"_token_id"]])
                                        for k in ["pad", "bos", "eos"]]
        lang = {"zh": "chinese", "en": "english"}[language]
        pre = self.ce([tc["codec_think_id"], tc["codec_think_bos_id"],
                       tc["codec_language_id"][lang], tc["codec_think_eos_id"],
                       tc["spk_id"][speaker], tc["codec_pad_id"]])
        self.prefix = [self.te([151644]+self.ids("assistant\n")),
                       pre + np.concatenate([np.repeat(self.pad, 5, 1), bos], 1)]
        self.codec_pad = tc["codec_pad_id"]
        self.final = self.pad + self.ce([tc["codec_bos_id"]])

    def ids(self, text):
        return self.tokenizer.encode(text).ids

    def te(self, seq):
        import numpy as np
        return self.text.run(None, {"text_ids": np.array([seq], np.int64)})[0]

    def ce(self, seq):
        import numpy as np
        return self.codec.run(None, {"codec_ids": np.array([seq], np.int64)})[0]

    def __call__(self, text):
        import numpy as np
        start = time.perf_counter()
        rng = np.random.default_rng(self.seed)
        ids = self.ids(text)
        if not ids or len(ids) > 512:
            raise ValueError("Qwen3 旁白为空或过长，请按语义分段")
        prefix = list(self.prefix)
        if self.instruct:
            prefix.insert(0, self.te([151644]+self.ids("user\n"+self.instruct)+[151645]+self.ids("\n")))
        body = np.concatenate([self.te(ids), self.end_text], 1) + self.ce([self.codec_pad]*(len(ids)+1))
        x = np.concatenate(prefix+[body, self.final], axis=1)
        past = {i.name: np.empty((1, 8, 0, 128), np.float32) for i in self.talk.get_inputs()[3:]}
        done = []
        pos = 0
        history = set()
        details = 0.0
        for _ in range(min(2048, max(128, 12 * len(text) + 60))):
            stop = pos + x.shape[1]
            scores, h, *cache = self.talk.run(None, dict(
                inputs_embeds=x, attention_mask=np.ones([1, stop], np.int64),
                position_ids=np.tile(np.arange(pos, stop, dtype=np.int64), (3, 1, 1)), **past))
            past = dict(zip(past, cache))
            pos = stop
            p = scores[0, -1].copy()
            end = p[self.eos]
            p[-1024:] = -np.inf
            p[self.eos] = end
            if history:
                idx = list(history)
                p[idx] = np.where(p[idx] < 0, p[idx]*1.045, p[idx]/1.045)
            first = sample(p, .82, rng)
            if first == self.eos:
                break
            history.add(first)
            code = np.zeros((1, 16), np.int64)
            code[0, 0] = first
            t = time.perf_counter()
            predict(self.pred, self.empty, self.steps, h[:, -1].copy(), code, rng)
            details += time.perf_counter()-t
            done.append(code[0])
            x = self.pad + self.residual.run(None, {"codec_ids": code})[0][:, None]
        else:
            raise ValueError("Qwen3 未生成结束标记，已拒绝保存截断的音频，请缩短本段")
        if not done:
            raise ValueError("Qwen3 未生成语音")
        before_decode = time.perf_counter()
        audio = decode(self.decoder, np.asarray(done))
        if not np.isfinite(audio).all() or np.max(np.abs(audio)) < .002:
            raise ValueError("Qwen3 输出音频无效")
        self.stats = dict(frames=len(done), details=details, main=before_decode-start-details,
                          decode=time.perf_counter()-before_decode, total=time.perf_counter()-start)
        return audio, 24000
