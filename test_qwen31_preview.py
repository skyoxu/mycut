import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import wave
import os
import qwen31_config as config
import qwen31_preview as p


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class PreviewConfigTest(unittest.TestCase):
    def setUp(self):
        local = tempfile.TemporaryDirectory()
        self.addCleanup(local.cleanup)
        field = patch.object(config, "CONFIG", Path(local.name)/"MyCut"/"qwen31.json")
        self.path = field.start()
        self.addCleanup(field.stop)

    def test_encrypted_update_and_forget(self):
        self.assertIsNone(config.load())
        config.save("ws-test123", "sk-test123")
        self.assertNotIn("ws-test123", self.path.read_text())
        self.assertNotIn("sk-test123", self.path.read_text())
        self.assertEqual(config.load(), ("ws-test123", "sk-test123"))
        config.save("ws-next", "sk-next")
        self.assertEqual(config.load(), ("ws-next", "sk-next"))
        config.forget()
        self.assertIsNone(config.load())

    def test_preserve_config_on_failure(self):
        config.save("ws-test", "sk-before")
        with self.assertRaises(ValueError):
            config.save("ws-test", "")
        with patch.object(config.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                config.save("ws-test", "sk-after")
        self.assertEqual(config.load(), ("ws-test", "sk-before"))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_corrupt_file(self):
        self.path.parent.mkdir()
        self.path.write_text('{"version":1,"dpapi":"dGVzdA=="}')
        with self.assertRaises(ValueError):
            config.load()


class Reply(io.BytesIO):
    status = 200


class PreviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        log = patch.object(p, "DIAG", self.root/"log.jsonl")
        log.start()
        self.addCleanup(log.stop)
        sample = io.BytesIO()
        with wave.open(sample, "wb") as f:
            f.setparams((1, 2, 24000, 0, "NONE", ""))
            f.writeframes(bytes(400))
        self.wav = sample.getvalue()
        self.requests = []

    def open(self, req, timeout):
        self.requests.append(req)
        if req.data:
            self.assertEqual(req.get_header("X-dashscope-sse"), "enable")
            self.assertEqual(req.get_header("Authorization"), "Bearer sk-TESTONLY")
            if isinstance(self.reply, Exception):
                raise self.reply
            return Reply(self.reply)
        self.assertIsNone(req.get_header("Authorization"))
        self.assertEqual(req.get_method(), "GET")
        return Reply(self.wav)

    def run_preview(self):
        return p.synth("ws-fake", "sk-TESTONLY", next(iter(p.VOICES)), "试音正文",
                       "试音指令", self.root/"试听", self)

    def test_local_uncle_fu(self):
        import numpy as np
        with patch("qwen_cpu.QwenCPU") as factory, patch.object(p, "synth") as cloud:
            engine = factory.return_value
            engine.return_value = np.ones(2400)*.02, 24000
            preview = p.LocalPreview()
            first = preview.generate("试音", "低声说", self.root)
            second = preview.generate("试音", "大声说", self.root)
            factory.assert_called_once_with(speaker="uncle_fu",language="zh",seed=955)
            self.assertEqual(engine.instruct,"大声说")
            self.assertNotEqual(first,second)
            self.assertTrue(p.valid_wave(first.read_bytes()))
            cloud.assert_not_called()

    def test_stream(self):
        parts = [dict(output=dict(type="sentence-synthesis", audio=dict(
            data=base64.b64encode(chunk).decode()))) for chunk in (self.wav[:35],self.wav[35:])]
        parts.append(dict(output=dict(finish_reason="stop"),usage=dict(characters=8)))
        self.reply = b"".join(b"data: "+json.dumps(item).encode()+b"\r\n\r\n" for item in parts)
        path, count = self.run_preview()
        self.assertEqual(path.read_bytes(), self.wav)
        self.assertEqual(count, 8)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(json.loads(self.requests[0].data)["model"],p.MODEL)

    def test_flash_compare(self):
        self.reply = json.dumps({"output":{"audio":{"data":base64.b64encode(self.wav).decode()}},
                                 "usage":{"input_tokens":50,"output_tokens":85}}).encode()
        real = p.synth
        folder = self.root/"cloud"
        with patch.object(p,"synth",side_effect=lambda *a,**kw:real(*a,opener=self,**kw)):
            clips = p.compare_flash("ws-test","sk-TESTONLY","台词","语气",folder)
        self.assertEqual(len(clips),5)
        self.assertEqual(len(self.requests),5)
        for (file,usage,_), req, voice in zip(clips,self.requests,p.FLASH_VOICES.values()):
            body = json.loads(req.data)
            self.assertEqual(body["model"], "qwen-audio-3.1-tts-flash")
            self.assertEqual(body["input"]["voice"],voice)
            self.assertEqual(body["input"]["text"],"台词")
            self.assertEqual(body["input"]["instruction"],"语气")
            self.assertAlmostEqual(p.flash_cost(usage),0.001095)
            self.assertEqual(file.read_bytes(),self.wav)
        self.assertIsNone(p.flash_cost({}))

    def test_d13_production_request(self):
        import narration
        from edition import compile_edit
        info=dict(sha256="x",duration_ms=5000,engine="0.5",language="zh",zh_en_default="d13")
        edit=dict(title="片段",sha256="x",language="en",removed=[],chapters=[
            dict(title="开篇",segments=[dict(span=[0,5000],lines=["The end is near.","I hear something."])])])
        _,opts,chapters=compile_edit(edit,info)
        self.reply=json.dumps({"output":{"audio":{"data":base64.b64encode(self.wav).decode()}}}).encode()
        (self.root/"jobs/_cache").mkdir(parents=True)
        with patch.object(narration,"ROOT",self.root), patch.object(config,"load",return_value=("ws-test","sk-TESTONLY")), \
                patch.object(p.urllib.request,"build_opener",return_value=self), \
                patch.object(narration,"synth",create=True), patch.object(narration,"voice_preset",create=True):
            narration.init_engine(opts)
            _,rate=narration.synth(next(narration.speech_texts(chapters[0])))
        self.assertEqual(rate,24000)
        self.assertEqual(len(self.requests),1)
        self.assertEqual(json.loads(self.requests[0].data),dict(model="qwen-audio-3.1-tts-flash",
            input=dict(voice="Brian_v3.1",text="The end is near. I hear something.",
                       instruction=p.D13_STYLE,format="wav",sample_rate=24000)))

    def test_elders_pcm_stream(self):
        event = dict(output=dict(audio=dict(data=base64.b64encode(bytes(400)).decode()),
                                 finish_reason="stop"),usage=dict(characters=64))
        self.reply = b"data: "+json.dumps(event).encode()+b"\n"
        real = p.synth
        with patch.object(p,"synth",side_effect=lambda *a,**kw:real(*a,opener=self,**kw)):
            clips = p.compare_flash("ws-test","sk-TESTONLY","台词","语气",self.root/"elder",
                                    group=p.ELDER_COMPARE)
        self.assertEqual(len(clips),3)
        self.assertEqual(len(self.requests),3)
        for (file,usage,_), req, voice in zip(clips,self.requests,p.ELDERS.values()):
            body = json.loads(req.data)
            self.assertEqual(body["model"],"qwen3-tts-flash")
            self.assertEqual(body["input"],dict(voice=voice,text="台词",language_type="Chinese"))
            self.assertTrue(req.full_url.endswith("aigc/multimodal-generation/generation"))
            self.assertAlmostEqual(p.character_cost(p.ELDER_COMPARE,usage["characters"]),.00512)
            self.assertEqual(file.read_bytes(),self.wav)

    def test_design_uses_plus(self):
        self.reply = json.dumps({"output":{"audio":{"data":base64.b64encode(self.wav).decode()}}}).encode()
        path = self.root/"voice.json"
        ident = p.MODEL+"-vd-mcstory-test"
        path.write_text(json.dumps(dict(model=p.FLASH,voice_id=ident)))
        self.assertIsNone(p.designed_voice(path))
        path.write_text(json.dumps(dict(model=p.MODEL,voice_id=ident)))
        for name in (p.NIGHT,p.DESIGN):
            with patch.dict(p.VOICES,{name:p.designed_voice(path)}):
                p.synth("ws-fake","sk-TESTONLY",name,"台词","低语",self.root,self)
            body = json.loads(self.requests[-1].data)
            self.assertEqual(body["model"],p.MODEL)
            self.assertEqual(body["input"]["voice"],ident)
            self.assertEqual(body["input"]["instruction"],"低语")
            self.assertAlmostEqual(p.character_cost(name,64),.00896)

    def test_flash_batch_stops_on_error(self):
        with patch.object(p, "synth",side_effect=p.PreviewError("测试失败")) as mock:
            with self.assertRaises(p.PreviewError):
                p.compare_flash("ws-abc","sk-test","台词","语气",self.root/"group")
            self.assertEqual(mock.call_count,1)

    def test_download_same_request(self):
        self.reply = b'{"output":{"audio":{"url":"http://fake.aliyuncs.com/a.wav?secret=hidden"}}}'
        path, _ = self.run_preview()
        self.assertEqual(path.read_bytes(), self.wav)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[1].type, "https")
        self.assertNotIn("hidden",p.DIAG.read_text())

    def test_non_stream_audio(self):
        self.reply = json.dumps({"output":{"audio":{"data":base64.b64encode(self.wav).decode()}}}).encode()
        path, _ = self.run_preview()
        self.assertEqual(path.read_bytes(), self.wav)

    def test_api_error_with_http_success(self):
        self.reply = json.dumps({"request_id":"id-123","code":"InvalidParameter",
                                 "message":"sk-TESTONLY 试音正文 试音指令"}).encode()
        with self.assertRaisesRegex(p.PreviewError, "InvalidParameter") as err:
            self.run_preview()
        log = p.DIAG.read_text(encoding="utf8") + str(err.exception)
        self.assertIn("id-123", log)
        for token in ("sk-TESTONLY","试音正文","试音指令","ws-fake"):
            self.assertNotIn(token,log)

    def test_failed_auth(self):
        self.reply = HTTPError("https://example.invalid",401,"",{},Reply(b'{"code":"InvalidApiKey"}'))
        with self.assertRaisesRegex(p.PreviewError,"401.*InvalidApiKey"):
            self.run_preview()

    def test_reject_incomplete_stream(self):
        self.reply = b'data: {"output":{"audio":{"data":"AQID"}}}\n'
        with self.assertRaisesRegex(p.PreviewError,"提前结束"):
            self.run_preview()
        self.assertEqual(list((self.root/"试听").iterdir()),[])

    def test_missing_and_foreign_urls(self):
        for url in ("", "https://invalid.example/output.wav"):
            self.reply = json.dumps({"output":{"audio":{"url":url}}}).encode()
            with self.assertRaises(p.PreviewError):
                self.run_preview()
        self.assertEqual(len(self.requests),2)
