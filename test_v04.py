"""Regression checks for 0.4. No network, external editor or old project required."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch

import numpy as np
import soundfile as sf

from adverts import youtube
from edition import compile_edit
from jobstate import Journal
from mycut import read
from music import assign, intervals, loop_samples, make_track, prepare, restore, place, RATE


class Changes(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("yt_dlp"), "yt-dlp required")
    def test_prefer_separate_1080_and_respect_override(self):
        for target in (None,720):
            runner = Mock(return_value='{"id":"abcdefghijk"}')
            youtube("https://youtu.be/abcdefghijk",runner,Path("."),target)
            args=runner.call_args.args
            self.assertTrue(args[args.index("-S")+1].startswith(f"res:{target or 1080},"))
            fmt=args[args.index("-f")+1]
            self.assertIn(f"bv[height<={target or 1080}]+ba",fmt)
            self.assertEqual(fmt.endswith("/bv+ba/b"),target is None)

    def test_dictionary(self):
        lines=["重跑后用 Python 和 while", "Pythonista Python_3 meanwhile",
               dict(text="while",say="条件循环")]
        edit=dict(sha256='a',title='t',language="zh",removed=[],
                  chapters=[dict(title="c",segments=[dict(span=[0,3000],lines=lines)])])
        def get():
            return compile_edit(edit,dict(sha256='a',duration_ms=3000))[2][0]["segments"][0]["lines"]
        self.assertEqual(get(),[[lines[0],"再运行一次后用 派森 和 歪尔"],[lines[1],lines[1]],["while","条件循环"]])
        edit["language"]="en"
        self.assertEqual(get()[0][1],lines[0])

    def test_ignore_isolated_noise_and_removed_sections(self):
        self.assertEqual(intervals([0,.01,.20,0,0],3000),[])
        self.assertEqual(intervals([.7,.3,.2,.02],2000),[[0,2000]])
        cs=[{"segments":[dict(span=[0,2000],bed='original'),dict(span=[2000,4000],bed='music'),
                         dict(span=[4000,9000],bed='music'),dict(span=[10000,12000],bed='music')]}]
        self.assertEqual(assign(cs,[[500,5600],[9000,10000]]),[[2000,5600]])
        self.assertEqual(cs[0]['segments'][-1]['bed'],'mute')
        self.assertEqual(cs[0]['segments'][0]['bed'],'original')

    def test_no_music_does_not_load_uvr(self):
        with tempfile.TemporaryDirectory() as tmp,patch('music.detect',return_value=[]),patch('timeline.separate') as uvr:
            j=Path(tmp)
            cs=[{"segments":[dict(span=[0,2000],bed="music")]}]
            self.assertEqual(prepare(j,{},cs,Journal(j)),{})
            self.assertEqual(read(j/'music.json')['blocks'],0)
            uvr.assert_not_called()

    def test_loop_against_steady_tone_and_changing_audio(self):
        rate=4000
        rng=np.random.default_rng(104)
        phrase=rng.normal(size=rate*3).astype("float32")*np.linspace(.01,.2,rate*3)
        self.assertEqual(loop_samples(np.tile(phrase,3),rate),3*rate)
        self.assertIsNone(loop_samples(np.zeros(rate*8),rate))
        self.assertIsNone(loop_samples(rng.normal(size=rate*7),rate))
        self.assertIsNone(loop_samples(np.sin(np.arange(rate*7)*440*2*np.pi/rate),rate))

    def test_rebuild_loop_after_retiming_across_chapters(self):
        with tempfile.TemporaryDirectory() as temp:
            j=Path(temp)
            times=np.arange(RATE*3)/RATE
            cycle=.12*np.sin(2*np.pi*(120*times+60*times**2))*(.6+.4*np.cos(2*np.pi*times/3))
            mono=np.tile(cycle,3)
            sf.write(j/"base.wav",np.column_stack([mono,mono]),RATE)
            track=make_track(j,[0,9000],{0:(j/"base.wav",0)})
            self.assertEqual(track["stored_samples"],RATE*3)
            cs=[dict(segments=[dict(span=[a,b],bed="music",gain=1)]) for a,b in [(0,4000),(4000,9000)]]
            self.assertEqual(assign(cs,[[0,9000]]),[[0,9000]])
            cursors={}
            for n,c in enumerate(cs):
                edit=[[*c["segments"][0]["span"],0,48]]
                sf.write(j/"mix.wav",np.zeros((RATE*2,2)),RATE)
                restore(j,j/"mix.wav",c,edit,{0:track},cursors)
                list(place(c,edit,cursors))
                audio=sf.read(j/"mix.wav")[0][:,0]
                self.assertEqual(len(audio),RATE*2)
                self.assertGreater(np.corrcoef(audio,mono[n*2*RATE:(n+1)*2*RATE])[0,1],.98)
