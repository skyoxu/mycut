import unittest
from unittest.mock import patch
import numpy as np
import qwen_cpu
from edition import compile_edit
from narration import Queue, profile


class LocalQwenTest(unittest.TestCase):
    def options(self, **extra):
        info = dict(sha256="x", duration_ms=5000, engine="0.5")
        edit = dict(sha256="x", language="zh", voice_engine="qwen_cpu", title="试听",
                    removed=[], chapters=[dict(title="试音", segments=[
                        dict(span=[0, 5000], bed="mute", lines=["窗户！", "末日近了。"])])])
        edit.update(extra)
        with patch("qwen_cpu.ready", return_value=True):
            return compile_edit(edit, info)[1:]

    def test_explicit_voice(self):
        opts, _ = self.options()
        self.assertEqual(opts["speaker"], "uncle_fu")
        self.assertEqual(self.options(language="en")[0]["speaker"], "ryan")
        self.assertEqual(self.options(voice_gender="female")[0]["speaker"], "vivian")
        for args in [dict(speaker=3), dict(seed=-1), dict(instruct=42), dict(speed=1.2)]:
            with self.assertRaises(ValueError):
                self.options(**args)

    def test_cache_key_and_worker_limit(self):
        opts, chapters = self.options()
        with patch("narration.digest", return_value="a"), patch("narration.version", return_value="b"):
            keys = [profile(dict(opts, **v)) for v in [{}, {"seed":0}, {"speaker":"ryan"},
                                                       {"instruct":"低声说"}, {"language":"en"}]]
            self.assertEqual(len(set(keys)), 5)
            with patch("narration.valid", return_value=False):
                self.assertEqual(Queue(None, opts, chapters, 6).workers, 1)
            with patch("narration.valid", return_value=True):
                self.assertEqual(Queue(None, opts, chapters, 6).workers, 0)

    def test_decode_edges(self):
        class Decoder:
            def run(self, _, inputs):
                codes = inputs["audio_codes"]
                self.n = codes.shape[1]
                return [np.repeat(codes[0, :, 0], 3)]
        decoder = Decoder()
        for n in (1, 17, 18, 25, 34, 35, 127):
            result = qwen_cpu.decode(decoder, np.arange(n)[:, None])
            np.testing.assert_array_equal(result, np.repeat(np.arange(n), 3))
            self.assertEqual(decoder.n, 25)

    def test_frame_isolation(self):
        lengths = []
        class Predictor:
            def run(self, _, data):
                lengths.append(data["old_k"].shape[2])
                shape = (1, 8, data["mask"].shape[-1], 128)
                return np.zeros((1,15,2048)), np.zeros(shape)
        initial = {"old_k":np.zeros((1, 8, 0, 128))}
        steps = [(None,np.zeros((1, 1, 1, z+1))) for z in range(1,16)]
        for _ in range(2):
            qwen_cpu.predict(Predictor(),initial,steps,None,np.zeros((1,16)),np.random.default_rng(0))
        self.assertEqual(lengths, [0, *range(2,16)]*2)
