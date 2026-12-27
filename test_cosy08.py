"""Routing and offline VC checkpoints without user recordings or model downloads."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

import cosy08
from edition import compile_edit
from jobstate import Journal, atomic
from mycut import digest
from studio_conversion import blocks
from workflow import task


class FemaleRouting(unittest.TestCase):
    def setUp(self):
        self.info = {
            "engine": "0.5",
            "sha256": "test",
            "duration_ms": 9000,
            "language": "zh",
            "zh_female_vc": "cosy08",
        }
        self.seg = {"span": [0, 9000], "bed": "mute"}
        self.edit = {
            "sha256": "test",
            "title": "测试",
            "removed": [],
            "language": "zh",
            "voice_gender": "female",
            "voice_engine": "auto",
            "chapters": [{"title": "测试", "segments": [self.seg]}],
        }

    def options(self, **changes):
        return compile_edit(dict(self.edit, **changes), self.info)[1]

    def test_auto_uses_audio_not_text(self):
        self.seg["audio_span"] = [80, 8900]
        _, opts, chapters = compile_edit(self.edit, self.info)
        self.assertEqual(opts["voice_engine"], "cosy08")
        self.assertIsNone(opts["speaker"])
        self.assertEqual(chapters[0]["segments"][0]["audio_span"], [80, 8900])
        self.assertNotIn("female_profile", opts)
        self.assertEqual(
            self.options(voice_engine="openvoice")["voice_engine"], "openvoice"
        )

    def test_fast_and_explicit_upgrade(self):
        del self.info["zh_female_vc"]
        self.assertNotEqual(self.options().get("voice_engine"), "cosy08")
        self.assertEqual(
            self.options(voice_engine="openvoice", vc_adaptive=True)["voice_engine"],
            "openvoice",
        )
        fast = self.options(vc_mode="fast")
        self.assertEqual((fast["voice_engine"], fast["vc_mode"]), ("openvoice", "fast"))
        self.assertEqual(self.options(vc_mode="quality")["voice_engine"], "cosy08")
        self.assertEqual(self.options(voice_engine="cosy08")["voice_engine"], "cosy08")

    def test_text_and_translation_use_tts(self):
        self.seg["lines"] = ["门外有声音。"]
        for language in ["zh", "en"]:
            self.info["language"] = language
            result = self.options()
            self.assertIn("female_profile", result)
            self.assertNotEqual(result.get("voice_engine"), "cosy08")
            with self.assertRaises(ValueError):
                self.options(vc_mode="quality")

    def test_reject_incompatible_parameters(self):
        for spec in [
            {"vc_mode": "unknown"},
            {"vc_mode": "fast", "vc_adaptive": False},
            {"vc_mode": "fast", "seed": 1},
            {"vc_mode": "quality", "speed": 1},
            {"vc_mode": "quality", "voice_gender": "male"},
            {"voice_engine": "cosy08", "vc_style": "07"},
            {"voice_engine": "cosy08", "speaker": 7},
            {"voice_engine": "cosy08", "language": "en"},
        ]:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.options(**spec)
        self.info["language"] = "en"
        with self.assertRaises(ValueError):
            self.options(voice_engine="cosy08")

    def test_new_job_persists_mode_and_legacy_request_stays_unchanged(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "original.mp4"
            src.touch()
            args = SimpleNamespace(
                cmd="run",
                source=str(src),
                job=Path(tmp) / "job",
                prompt="中文女声",
                lang="zh",
                asr="fast",
                srt=None,
                max_height=None,
                output_height=720,
            )
            job, req = task(args)
            self.assertEqual(req.pop("zh_female_vc"), "cosy08")
            atomic(job / "request.json", req)
            self.assertEqual(task(args), (job, req))


class OfflineTrack(unittest.TestCase):
    def test_filter_tables(self):
        self.assertEqual(digest(cosy08.FILTERS), cosy08.FILTER_HASH)
        with np.load(cosy08.FILTERS, allow_pickle=False) as bank:
            self.assertEqual(bank["whisper"].shape, (128, 201))
            self.assertEqual(bank["mel"].shape, (80, 961))

    def test_silence_boundary(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "long.wav"
            data = np.full(18000, 0.1)
            data[12300:12400] = 0
            sf.write(path, data, 1000)
            with sf.SoundFile(path) as src:
                left, right = list(blocks(src, [[0, 18000, "07"]]))
            self.assertEqual(left[1], right[0])
            self.assertTrue(12300 <= left[1] <= 12400)

    def test_resume_partial_track_and_reference_change(self):
        with (
            TemporaryDirectory() as tmp,
            patch.object(cosy08, "ready", return_value=True),
            patch.object(cosy08, "Converter") as model,
            patch.object(cosy08.female07, "REFERENCE", Path(tmp) / "ref"),
            patch.object(
                cosy08,
                "resample",
                side_effect=lambda x, src, dst: np.repeat(x, dst // src),
            ),
        ):
            job = Path(tmp)
            ref = cosy08.female07.REFERENCE
            ref.write_bytes(b"voice-one")
            vocal = job / "input.wav"
            sf.write(vocal, np.full(48000, 0.1), 24000)
            chapters = [
                {"segments": [{"audio_span": [0, 500]}, {"audio_span": [1200, 2000]}]}
            ]

            def convert():
                return cosy08.convert_track(job, vocal, chapters, Journal(job))

            infer = model.return_value.infer
            waveform = np.full(19200, 0.25, dtype=np.float32)
            infer.side_effect = [waveform, RuntimeError("interrupted")]
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                convert()
            infer.side_effect = None
            infer.return_value = waveform
            path = convert()
            self.assertEqual(infer.call_count, 3)
            y, sr = sf.read(path)
            self.assertEqual((sr, len(y)), (48000, 96000))
            self.assertTrue((y[:24000] == 0.25).all())
            self.assertFalse(y[24000:57600].any())
            self.assertTrue((y[57600:] == 0.25).all())
            self.assertEqual(path, convert())
            self.assertEqual(model.call_count, 2)
            ref.write_bytes(b"voice-two")
            self.assertNotEqual(path, convert())
            self.assertEqual(infer.call_count, 5)
