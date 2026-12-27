"""Offline protocol tests with generated tones. No VoiceStudio account or weights needed."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

from edition import compile_edit
from jobstate import Journal
from mycut import configure_tools, read, write
import narration
import studio_conversion as vc
import voicestudio as vs


class StudioTest(unittest.TestCase):
    def setUp(self):
        configure_tools()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.calls = []
        self.terms = True
        self.vc_mode = True
        self.voice_url = "/audio/test.wav"
        self.diar_error = False
        self.vocal = self.root/"dry.wav"
        self.tone = .12*np.sin(2*np.pi*210*np.arange(96000)/24000)
        sf.write(self.vocal, self.tone, 24000)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                owner.calls.append((self.path, body, self.headers))
                schema = {"paths": {"/convert": {"post": {"requestBody": {"content": {
                    "multipart/form-data": {"schema": {"$ref": "#/components/schemas/Body"}}}}}}},
                    "components": {"schemas": {"Body": {"properties": {"keep_delivery": {}}}}}}
                data = {
                    "/openapi.json": schema,
                    "/engines/sidecar/cosyvoice/install/status": {"installed": True},
                    "/models/licenses/acceptance/Serveurperso/OmniVoice-GGUF": {"accepted": owner.terms},
                    "/engines/omnivoice-gguf/quants": {"options": [{"installed": True, "in_use": True}]},
                    "/engines/asr": {"active": "faster-whisper"},
                    "/profiles": [{"id":"p1"}, {"id":"p2"}] if not body else {"id":"p1"},
                    "/elevenlabs/v1/speech-to-text": {"words":[
                        dict(type="word", speaker_id="speaker_0", start=0., end=.8),
                        dict(type="spacing"), dict(type="word", speaker_id="speaker_1", start=1.2, end=2.)]},
                    "/convert": {"engine":"cosyvoice" if owner.vc_mode else "other",
                                 "text":"", "audio_url":owner.voice_url},
                }.get(self.path)
                if self.path == "/link":
                    self.send_response(302)
                    self.send_header("Location", "/profiles")
                    self.end_headers()
                    return
                if self.path in ("/v1/audio/speech", "/audio/test.wav"):
                    response = vs.wav_bytes(owner.tone[:24000], 24000)
                else:
                    response = json.dumps(data).encode()
                self.send_response(200)
                if owner.diar_error and self.path.startswith("/elevenlabs/"):
                    self.send_header("X-OmniVoice-Diarization-Error", "unavailable")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            do_POST = do_GET

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.03), daemon=True).start()
        cfg = self.root/"test.json"
        write(cfg, dict(port=server.server_port, api_key="fixture"))
        self.enterContext(patch.object(vs, "CONFIG", cfg))
        self.enterContext(patch.dict("os.environ", {"MYCUT_VOICESTUDIO_KEY":""}))
        self.info = dict(sha256="x", duration_ms=2000, language="zh", engine="0.5")
        self.seg = dict(span=[0,2000], bed="mute")
        self.edit = dict(sha256="x", language="zh", title="测试", removed=[],
                         voice_engine=vs.VC, vs_profile="p1", chapters=[dict(title="开篇", segments=[self.seg])])

    def test_offline_validation(self):
        for change in (dict(vs_profile=""), dict(language="en"), dict(vc_style="07"),
                       dict(vs_speakers=["p1","p2"]), dict(voice_engine="auto"),
                       dict(voice_engine=vs.TTS, speed=1.3), dict(speaker=7)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_edit(dict(self.edit, **change), self.info)
        self.seg["lines"] = ["一句话"]
        with self.assertRaises(ValueError):
            compile_edit(self.edit, self.info)
        self.assertEqual(self.calls, [])

    def test_gguf_text_cache_and_licence(self):
        self.seg["lines"] = [{"text":"行长来了", "say":"HANG2长来了"}, "Hello!"]
        edit = dict(self.edit, voice_engine=vs.TTS)
        _, opts, chapters = compile_edit(edit, self.info)
        seg = chapters[0]["segments"][0]
        self.assertEqual(seg["lines"][0][0],"行长来了")
        self.assertEqual(seg["narration"],"HANG2长来了，Hello!")
        self.assertNotEqual(narration.profile(opts), narration.profile(dict(opts,seed=0)))
        self.assertNotEqual(narration.profile(opts), narration.profile(dict(opts,speaker="p2")))
        self.terms = False
        with self.assertRaisesRegex(ValueError, "许可"):
            vs.check_tts(opts)
        self.assertFalse(any(path=="/v1/audio/speech" for path,*_ in self.calls))
        self.terms = True
        vs.check_tts(opts)
        with patch.object(narration,"synth",create=True), patch.object(narration,"voice_preset",create=True):
            narration.init_engine(opts)
            target = self.root/"result.wav"
            narration.generate(seg["narration"], target)
            narration.generate(seg["narration"], target)
            self.assertTrue(narration.valid(target))
        calls = [json.loads(b) for p,b,_ in self.calls if p=="/v1/audio/speech"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["voice"], "p1")
        self.assertEqual(calls[0]["model"], "omnivoice-gguf")
        self.assertEqual(calls[0]["language"], "zh")
        self.assertEqual(calls[0]["input"], seg["narration"])
        del edit["vs_profile"]
        _, design, _ = compile_edit(dict(edit,instruct="female, high pitch"), self.info)
        self.assertEqual(design["speaker"], "default")
        self.assertNotEqual(narration.profile(design), narration.profile(opts))
        _, fast, _ = compile_edit(dict(edit,instruct="female, high pitch",vs_steps=8), self.info)
        self.assertNotEqual(narration.profile(design),narration.profile(fast))
        vs.Client().speech("你好",fast)
        self.assertEqual(json.loads(self.calls[-1][1])["num_step"],8)
        for steps in (0,True,-1,2.5,65):
            with self.assertRaises(ValueError):
                compile_edit(dict(edit,instruct="female",vs_steps=steps), self.info)

    def test_cut_at_quiet_gap(self):
        path = self.root/"long.wav"
        rate = 16000
        x = np.ones(rate*40, dtype="float32")*.2
        x[rate*13:rate*14]=0.
        sf.write(path,x,rate)
        with sf.SoundFile(path) as stream:
            rows = list(vc.blocks(stream, [[0,40000,"p1"]]))
        self.assertTrue(13000 <= rows[0][1] < 14000)
        self.assertEqual(sum(b-a for a,b,_ in rows),40000)
        self.assertTrue(all(1000 <= b-a <= 16000 for a,b,_ in rows))
        self.assertTrue(all(left[1]==right[0] for left,right in zip(rows,rows[1:])))

    def test_register_and_local_only(self):
        client = vs.Client()
        self.assertEqual(client.register("本机测试", self.vocal, "测试文字", "zh"), "p1")
        path, data, headers = self.calls[0]
        self.assertEqual(path,"/profiles")
        self.assertEqual(headers["Authorization"], "Bearer fixture")
        self.assertIn(b'name="ref_audio"', data)
        self.assertIn("测试文字".encode(), data)
        self.assertNotIn(b"fixture",data)
        with self.assertRaisesRegex(ValueError,"302"):
            client.call("/link")
        self.assertEqual(len(self.calls), 2)
        for address in ("https://example.com/test.wav", "//example.com/test.wav", "/audio/../test.wav"):
            self.voice_url = address
            with self.assertRaises(ValueError):
                client.convert(b"sample", "p1", "zh")
        self.vc_mode = False
        self.voice_url = "/audio/test.wav"
        with self.assertRaisesRegex(ValueError,"直接换声"):
            client.convert(b"sample", "p1", "zh")
        self.assertFalse(any(c[0].startswith("/audio/") for c in self.calls))

    def test_vc_clock_manual_roles_and_resume(self):
        self.edit["chapters"][0]["segments"] = [
            dict(span=[0,800], audio_span=[0,1000], bed="mute"),
            dict(span=[800,2000], audio_span=[2500,3500], vs_profile="p2", bed="mute")]
        self.edit["removed"] = [dict(span=[2000,4000], reason="测试")]
        _, opts, chapters = compile_edit(self.edit,dict(self.info,duration_ms=4000))
        log = Journal(self.root)
        def convert():
            return vc.convert_track(self.root,self.vocal,chapters,opts,log)
        original = vs.Client.convert
        def interrupted(client, data, profile, lang):
            if profile=="p2":
                raise ValueError("interrupted")
            return original(client,data,profile,lang)
        with patch.object(vs.Client,"convert",interrupted), self.assertRaisesRegex(ValueError,"interrupted"):
            convert()
        out = convert()
        count = len(self.calls)
        self.assertEqual(convert(), out)
        self.assertEqual(len(self.calls), count)
        self.assertEqual(sf.info(out).samplerate,48000)
        data, rate = sf.read(out)
        self.assertEqual(len(data), 168000)
        self.assertEqual(float(abs(data[48000:120000]).max()), 0.)
        parts = [b for p,b,_ in self.calls if p=="/convert"]
        self.assertEqual(len(parts),2)
        self.assertIn(b'name="keep_delivery"\r\n\r\ntrue',parts[0])
        self.assertIn(b'name="profile_id"\r\n\r\np2',parts[1])
        self.assertEqual(read(out.parent/"conversion.json")["speakers"],2)
        self.assertNotIn("fixture",str(log.data))

    def test_speakers(self):
        del self.edit["vs_profile"]
        _, opts, chapters = compile_edit(dict(self.edit,vs_speakers=["p1","p2"]),self.info)
        log = Journal(self.root)
        self.diar_error = True
        with self.assertRaisesRegex(ValueError,"区分说话人"):
            vc.convert_track(self.root,self.vocal,chapters,opts,log)
        self.diar_error = False
        vc.convert_track(self.root,self.vocal,chapters,opts,log)
        self.assertEqual(log.data["studio_conversion"]["spans"],[[0,1000,"p1"],[1000,2000,"p2"]])
        bad = [dict(start=0,end=1,speaker_id="speaker_0"),dict(start=.5,end=1.5,speaker_id="speaker_1")]
        for words in ([], bad, bad[:1], [dict(start=0,end=1)]):
            with self.assertRaises(ValueError):
                vc.speaker_turns(words, ["a","b"], 2000)
        self.assertEqual(vc.ranges([[0,250,None],[400,1000,None]],[[0,500,"a"],[500,1000,"b"]]),
                         [[0,250,"a"],[400,500,"a"],[500,1000,"b"]])

    def test_local_alternating_speakers(self):
        import studio_speakers as speakers
        features = speakers.features(self.tone[:16000].astype("float32"))
        self.assertEqual(features.shape, (1,98,80))
        self.assertTrue(np.allclose(features.mean(axis=1),0,atol=1e-5))
        self.assertEqual(speakers.cluster([[1,0],[0,1],[1,.03],[.02,1]],2),[0,1,0,1])
        with self.assertRaises(ValueError):
            speakers.cluster([[0,1],[0,1],[.02,1]],2)
        with self.assertRaises(ValueError):
            compile_edit(dict(self.edit,vs_splitter="campplus"),self.info)
        del self.edit["vs_profile"]
        _, opts, chapters = compile_edit(dict(self.edit,vs_speakers=["p2","p1"],
                                               vs_splitter="campplus"), self.info)
        words = [dict(start=0.,end=.92,speaker_id="speaker_0"),
                 dict(start=1.08,end=1.8,speaker_id="speaker_1")]
        with patch.object(speakers, "MODEL", self.vocal), patch.object(speakers, "identify", return_value=words):
            log = Journal(self.root)
            vc.convert_track(self.root,self.vocal,chapters,opts,log)
        self.assertEqual(log.data["studio_conversion"]["spans"],[[0,1000,"p2"],[1000,2000,"p1"]])
        self.assertFalse(any(p.startswith("/elevenlabs") for p,_,_ in self.calls))

    def test_repeated_tool_setup_keeps_path_stable(self):
        import os
        path = os.environ["PATH"]
        configure_tools()
        self.assertEqual(os.environ["PATH"],path)
