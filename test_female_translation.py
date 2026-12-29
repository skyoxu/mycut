"""Exercise source-language routing without loading speech models or private media."""

import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import female_translation as ft
import workflow
from edition import compile_edit
from speech05 import signature


class FemaleTranslation(unittest.TestCase):
    def setUp(self):
        self.info = {
            "sha256": "src",
            "engine": "0.5",
            "language": "ja",
            "duration_ms": 4000,
            "zh_female_translation": "clear",
            "zh_female_vc": "cosy08",
        }
        self.segment = {"span": [0, 4000], "lines": ["第一部是魔法少女育成计划。"]}
        self.edit = {
            "sha256": "src",
            "title": "测试",
            "language": "zh",
            "voice_gender": "female",
            "voice_engine": "auto",
            "removed": [],
            "chapters": [{"title": "开场", "segments": [self.segment]}],
        }

    def test_languages_and_voice_choices(self):
        for lang in ["ja", "en"]:
            self.info["language"] = lang
            _, opts, chapters = compile_edit(self.edit, self.info)
            self.assertEqual(opts["speaker"], 54)
            self.assertEqual(opts["translation_voice"], "clear")
            self.assertEqual(opts["voice_engine"], "kokoro")
            self.assertTrue(opts["burn"])
            self.assertNotIn("female_profile", opts)
            self.assertTrue(chapters[0]["segments"][0]["lines"])
            for name, (sid, _, _) in ft.VOICES.items():
                opts = compile_edit(dict(self.edit, translation_voice=name), self.info)[
                    1
                ]
                self.assertEqual(opts["speaker"], sid)
                self.assertIn("asetrate", ft.voice_filter(name))

    def test_original_anime10_default_and_explicit_male(self):
        from moss_tts import EN_ZH_DEFAULT
        for lang in ("ja", "en"):
            info = dict(self.info, language=lang, zh_female_translation=ft.DEFAULT,
                        en_zh_default=EN_ZH_DEFAULT)
            edit = self.edit.copy()
            edit.pop("voice_gender")
            for spec in (self.edit, edit):
                opts = compile_edit(spec, info)[1]
                self.assertEqual((opts["translation_voice"], opts["speaker"]), ("anime10", 39))
        with patch("moss_tts.ready", return_value=True), patch("moss_tts.REFERENCE") as ref:
            ref.is_file.return_value = True
            self.assertEqual(compile_edit(dict(edit, voice_gender="male"), info)[1]["voice_engine"], "moss")

    def test_keyboard_mix_scope(self):
        for lang in ("ja","en"):
            info=dict(self.info, language=lang, zh_female_translation="anime10")
            self.assertNotIn("keyboard_mix",compile_edit(self.edit,info)[1])
            info["anime10_mix"]="keys"
            for bed,want in [("music","keys"),("mute","mute"),("force_music","force_music")]:
                _,opts,chapters=compile_edit(dict(self.edit,bed=bed),info)
                self.assertEqual(opts["keyboard_mix"],"C-v1")
                self.assertEqual(chapters[0]["segments"][0]["bed"],want)
            for override in (dict(anime10_mix="source"),dict(translation_voice="clear"),
                             dict(continuous_music=True)):
                self.assertNotIn("keyboard_mix",compile_edit(dict(self.edit,**override),info)[1])

    def test_keyboard_render(self):
        import numpy as np
        import soundfile as sf
        import keyboard_mix
        from mycut import configure_tools
        configure_tools()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"mix.wav"
            src=np.zeros((3*48000,2),"f")
            src[:48000]=.05
            sf.write(path,src,48000,subtype="PCM_24")
            segments=[dict(bed=b,lines=[],gain=.94) for b in ("original","keys","mute")]
            keyboard_mix.master(path,dict(segments=segments),[(0,0,k*24,24) for k in range(3)],0)
            audio,sr=sf.read(path)
            self.assertEqual((audio.shape,sr),(src.shape,48000))
            self.assertLess(abs(keyboard_mix.loudness(audio[:,0]*(np.arange(len(audio))>=48000))+34),.5)
            np.testing.assert_allclose(src[:48000],audio[:48000],atol=1e-6)
            self.assertFalse(audio[96000:].any())

    def test_title_marks_remain_visible_only(self):
        self.segment["lines"] = ["《魔法少女育成计划》。"]
        lines = compile_edit(self.edit, self.info)[2][0]["segments"][0]["lines"]
        self.assertEqual(lines, [["《魔法少女育成计划》。", "魔法少女育成计划。"]])

    def test_legacy_and_same_language(self):
        legacy = self.info.copy()
        del legacy["zh_female_translation"]
        self.assertEqual(compile_edit(self.edit, legacy)[1]["speaker"], 49)
        self.info["language"] = "zh"
        del self.segment["lines"]
        self.assertEqual(
            compile_edit(self.edit, self.info)[1]["voice_engine"], "cosy08"
        )

    def test_translation_requires_script_original_language_and_captions(self):
        with self.assertRaises(ValueError):
            compile_edit(dict(self.edit, burn=False), self.info)
        with self.assertRaises(ValueError):
            compile_edit(self.edit, dict(self.info, language="fr"))
        del self.segment["lines"]
        with self.assertRaises(ValueError):
            compile_edit(self.edit, self.info)

    def test_setup_ja(self):
        parser = argparse.ArgumentParser()
        workflow.commands(parser.add_subparsers())
        args = parser.parse_args(["run", "movie.mp4", "中文女声", "--lang", "ja"])
        self.assertEqual(args.lang, "ja")
        self.assertEqual(signature("ja"), ("small", "small"))

    def test_detect_samples_and_ignores_container_language(self):
        import faster_whisper

        with (
            patch(
                "female_translation.subprocess.check_output", return_value=bytes(400)
            ) as extract,
            patch.object(faster_whisper, "WhisperModel") as model,
        ):
            model.return_value.detect_language.return_value = ("ja", 0.989, [])
            self.assertEqual(ft.detect("a.mp4", 400000)["language"], "ja")
            self.assertEqual(extract.call_count, 3)
            self.assertEqual(
                len(model.return_value.detect_language.call_args.kwargs["audio"]), 300
            )

    def test_local_cover_match_and_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / "【悲惨】推し.mp4"
            src.touch()
            Image.new("RGB", (100, 60), "red").save(folder / "另一个.jpg")
            self.assertIsNone(ft.companion(src))
            image = src.with_suffix(".jpg")
            Image.new("RGB", (100, 60), "blue").save(image)
            self.info["companion_image"] = ft.companion(src)
            target = folder / "cover.zh.png"
            with self.assertRaises(ValueError):
                ft.translated_cover(folder, self.info, self.edit)
            with Image.open(image) as photo:
                photo.save(target)
            with self.assertRaises(ValueError):
                ft.translated_cover(folder, self.info, self.edit)
            Image.new("RGB", (100, 60), "green").save(target)
            self.assertEqual(ft.translated_cover(folder, self.info, self.edit), target)
            self.assertIsNone(
                ft.translated_cover(folder, dict(self.info, language="zh"), self.edit)
            )
            Image.new("RGB", (50, 60), "green").save(target)
            with self.assertRaises(ValueError):
                ft.translated_cover(folder, self.info, self.edit)
