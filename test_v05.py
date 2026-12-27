"""Local checks for 0.5, including removing an actual loop rather than replaying it."""
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest
import numpy as np
import soundfile as sf
from score05 import unique_spans, split, subtract, prepare
from music import restore, RATE
from jobstate import Journal
from workflow import edit_stamp,wait_for_edit
from mycut import write,read
from edition import compile_edit


class Fifth(unittest.TestCase):
    def test_caption_box_preserves_silent_cuts(self):
        from timeline import styles
        with tempfile.TemporaryDirectory() as tmp:
            ass=Path(tmp)/"example.ass"
            styles(ass,[(100,1800,"Some of the rooms were arranged in a circle.")],
                   "Example",(1280,720,720),[266,632,748,82],
                   [(0,1000),(1000,2000),(4000,4600)])
            data=ass.read_text(encoding="utf8")
            self.assertEqual(data.count("Dialogue: 0,"),2)
            self.assertIn("0:00:00.00,0:00:02.00",data)
            self.assertIn("0:00:04.00,0:00:04.60",data)
            self.assertIn(r"\pos(266,632)",data)
            self.assertIn(r"\pos(640,673)",data)
            self.assertIn(r"\N",data)

    def test_full_layer_and_silent_centre(self):
        rng=np.random.default_rng(1)
        x=rng.normal(0,.05,(RATE*4+25,2)).astype('float32')
        scores=np.tile([.9,.1,0.],(10,1))
        parts=list(split(x,scores))
        mix=np.concatenate([a+b for a,b in parts])
        self.assertEqual(len(mix),len(x))
        self.assertLess(np.max(abs(x-mix)),.001)
        scores[:,2]=1.
        x[:,1]=x[:,0]
        self.assertLess(max(np.max(abs(a)) for a,b in split(x,scores)),1e-6)

    def test_collapse_and_exclusions(self):
        x=np.random.default_rng(11).normal(size=12000).astype('float32')*np.linspace(.1,.6,12000)
        self.assertEqual(unique_spans(np.tile(x,3),[[0,9000]]),([[0,3000]],[[3000,9000]]))
        self.assertEqual(subtract([[50,80],[120,250]],[[170,220]]),[[50,80],[120,170],[220,250]])
        self.assertEqual(unique_spans(np.zeros(40000),[[0,10000]])[1],[])

    def test_cache_and_trimmed_track_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            j=Path(tmp)
            def fake(folder,*_):
                signal=np.repeat([.125,.5],RATE)
                sf.write(folder/'score.wav',np.column_stack([signal,signal]),RATE)
                return dict(detected_ms=[[0,3000]],removed_loops_ms=[[1000,2000]],method="test")
            def run():
                chap={"segments":[dict(span=[2000,3000],bed="music",gain=1)]}
                tracks=prepare(j,dict(sha256="abc"),[chap],Journal(j))
                sf.write(j/'mix.wav',np.zeros((RATE,2)),RATE)
                restore(j,j/'mix.wav',chap,[[2000,3000,0,24]],tracks,{})
                self.assertAlmostEqual(sf.read(j/'mix.wav')[0][RATE//2,0],.5,places=3)
            with patch("score05.extract",side_effect=fake) as work, patch("score05.balance",side_effect=lambda f,r:r):
                run()
                run()
                self.assertEqual(work.call_count,1)

    def test_continuous_music_across_retimed_chapters(self):
        from music import place
        with tempfile.TemporaryDirectory() as tmp:
            j=Path(tmp)
            def fake(folder,*_):
                signal=np.repeat([.125,.25,.5,.75],RATE)
                sf.write(folder/'score.wav',np.column_stack([signal,signal]),RATE)
                return dict(detected_ms=[[0,3999]],removed_loops_ms=[],method="test")
            chapters=[dict(segments=[dict(span=span,bed="music",gain=1)])
                      for span in ([0,1000],[3000,4000])]
            with patch("score05.extract",side_effect=fake), patch("score05.balance",side_effect=lambda f,r:r):
                tracks=prepare(j,dict(sha256="abc",duration_ms=4000,continuous_music=True),chapters,Journal(j))
            cursor={}
            for c,edits,expected in zip(chapters,([[0,1000,0,48]],[[3000,4000,0,24]]),(.25,.5)):
                sf.write(j/'mix.wav',np.zeros((RATE*edits[0][3]//24,2)),RATE)
                restore(j,j/'mix.wav',c,edits,tracks,cursor)
                list(place(c,edits,cursor))
                self.assertAlmostEqual(sf.read(j/'mix.wav')[0][-RATE//2,0],expected,places=3)

    def test_score_tempo_preserves_pitch_and_source(self):
        from score05 import retime_score
        from mycut import configure_tools
        configure_tools()
        with tempfile.TemporaryDirectory() as tmp:
            j=Path(tmp)
            src=j/"tracks"/"raw"
            src.mkdir(parents=True)
            tone=np.sin(np.arange(RATE*3)*440*2*np.pi/RATE)*.2
            sf.write(src/"score.wav",np.column_stack([tone,tone]),RATE)
            spec=dict(tag="raw",start_sample=RATE,limit=2*RATE)
            adjusted=retime_score(j,spec,.9)
            self.assertEqual(retime_score(j,spec,.9),adjusted)
            self.assertEqual(sf.info(src/"score.wav").frames,3*RATE)
            data,rate=sf.read(j/"tracks"/adjusted["tag"]/"score.wav")
            self.assertAlmostEqual(len(data)/rate,2/.9,delta=.04)
            self.assertEqual(np.argmax(abs(np.fft.rfft(data[:rate,0]))),440)

    def test_manual_voice_and_validation(self):
        info=dict(sha256="x",duration_ms=1000,engine="0.5")
        d=dict(sha256="x",language="zh",title="片段",removed=[],
               chapters=[dict(title="开头",segments=[dict(span=[0,1000],lines=["开场"])])])
        with patch("narration.fast_voice_ready",return_value=True):
            self.assertEqual(compile_edit(d,info)[1]["speaker"],4)
            self.assertEqual(compile_edit(dict(d,speaker=58),info)[1]["speaker"],58)
            d["chapters"][0]["segments"][0]["lines"]=["含 ASCII 的读稿"]
            self.assertEqual(compile_edit(d,info)[1]["speaker"],58)

    def test_stamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            j=Path(tmp)
            for name in ("edit.json","brief.md","source.json","source.srt","request.json"):
                write(j/name,{})
            write(j/"validated.json",edit_stamp(j))
            wait_for_edit(j,Journal(j),1)
            write(j/"edit.json",dict(changed=True))
            self.assertNotEqual(read(j/"validated.json"),edit_stamp(j))
