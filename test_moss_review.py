import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import moss_review as review
import narration
from edition import compile_edit
from timeline import checked_edges, RATE


class MOSSChecks(unittest.TestCase):
    def test_local_threads(self):
        with patch.object(narration,"synth",None,create=True), patch("moss_tts.MossVoice") as voice:
            opts=dict(voice_engine="moss", speaker="musheng04")
            narration.init_engine(dict(opts,moss_review=True))
            voice.assert_called_with("musheng04",threads=2)
            narration.init_engine(opts)
            voice.assert_called_with("musheng04",threads=4)

    def test_selection(self):
        info = dict(sha256="abc", duration_ms=6000, language="en", engine="0.5",
                    en_zh_default="moss_musheng")
        edit = dict(sha256="abc", title="译配", language="zh", removed=[],
                    chapters=[dict(title="一",segments=[dict(span=[0,6000],lines=["这里是南极。"])])])
        with patch("moss_tts.ready", return_value=True), patch("moss_tts.REFERENCE") as ref:
            ref.is_file.return_value = True
            opts = compile_edit(edit,info)[1]
            self.assertTrue(opts["moss_review"])
            self.assertEqual(opts["speaker"], "musheng04")
            explicit = dict(edit, voice_engine="moss", speaker="Junhao")
            self.assertNotIn("moss_review",compile_edit(explicit,dict(info,language="zh"))[1])

    def test_match(self):
        text = "直到中午，我们才看见了雪山。地平线终于有了起伏。"
        self.assertFalse(review.compare(text, "直到中午。地平线终于有了起伏。")["ok"])
        self.assertFalse(review.compare(text, "直到中午，我们才看见了雪山。")["ok"])
        self.assertFalse(review.compare(text, text+text)["ok"])
        self.assertTrue(review.compare("南纬八十三度，航向南极。","南纬83度 航向难及")["ok"])
        self.assertTrue(review.compare("薄雾里看不清海岸。","薄雾里看不清海岸")["ok"])
        self.assertFalse(review.compare("天黑了。","")["ok"])
        self.assertEqual("".join(review.split(text)),text)

    def test_repair_and_reuse(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(narration,"ROOT",Path(tmp)):
            text = "风声越来越近了。我们终于看见了冰川上巨大的山脉。"
            model = "mock"
            parts = review.split(text)
            for t in [text]+parts:
                narration.persist(narration.cache_file(model,t), np.full(24000,.1))
            def asr(path, beam):
                if path == narration.cache_file(model,text):
                    return parts[0]
                return next(t for t in parts if narration.cache_file(model,t)==path)
            with patch.object(review,"recognize",side_effect=asr) as check:
                path,report,hit = review.verify({},model,text)
                self.assertFalse(hit)
                self.assertTrue(report["repaired"])
                self.assertEqual("".join(c["text"] for c in report["children"]),text)
                check.reset_mock()
                self.assertTrue(review.verify({},model,text)[2])
                check.assert_not_called()
                path.write_bytes(b"bad")
                self.assertIsNone(review.cached(model,text))
                self.assertIsNone(review.cached("different",text))

    def test_failure_stops(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(narration,"ROOT",Path(tmp)):
            narration.persist(narration.cache_file("mock","无法核对。"),np.full(24000,.1))
            with patch.object(review,"recognize",return_value=""), self.assertRaises(ValueError):
                review.verify({},"mock","无法核对。")
            self.assertIsNone(review.cached("mock","无法核对。"))

    def test_silence(self):
        clip=np.ones(RATE*3)*.1
        clip[RATE:RATE*2]=0
        cues=[(s,s) for s in ["冷风吹来，","天黑了。","四下无人。"]]
        changes=[]
        with patch("timeline.phrase_edges", side_effect=[[0,RATE,RATE*2,RATE*3],[0,RATE*2,RATE*3]]):
            lines,edges=checked_edges(clip,cues,changes,0)
        self.assertEqual(len(lines),2)
        self.assertEqual("".join(x for x,_ in lines),"冷风吹来，天黑了。四下无人。")
        self.assertEqual(changes[0]["action"],"merge")
        self.assertEqual(edges[-1],len(clip))
        with self.assertRaises(ValueError):
            checked_edges(clip*0,cues,[],0)
