import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
import soundfile as sf
from PIL import Image

from adverts import thumbnail
from conversion import mix_voice, spectrum, reference_file
from edition import compile_edit


class ConversionTests(unittest.TestCase):
    def test_07_adapts_to_kept_speech_only(self):
        import female07
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/"speech.wav"
            rate=22050
            t=np.arange(rate*2)/rate
            x=np.concatenate([.1*np.sin(2*np.pi*f*t) for f in (150,270,0)])
            sf.write(p,x,rate)
            high=female07.tuning(p,p,[[2000,4000]])
            self.assertEqual(high["mode"],"adaptive")
            self.assertAlmostEqual(high["source"]["hz"],270,delta=4)
            self.assertLess(high["semitones"],0)
            self.assertLess(high["saturation"],.43)
            low=female07.tuning(p,p,[[0,2000]])
            self.assertEqual(low["semitones"],2)
            for spans in ([[4000,6000]],[[1000,1050]],[]):
                fallback=female07.tuning(p,p,spans)
                self.assertEqual(fallback["mode"],"fallback")
                self.assertEqual(female07.voice_filter(fallback),female07.FILTER)

    def test_adaptive_07_cache_and_clock(self):
        from conversion import style_voice
        from mycut import configure_tools, read
        from jobstate import Journal
        configure_tools()
        with tempfile.TemporaryDirectory() as folder:
            j=Path(folder)
            p=j/"speech.wav"
            sf.write(p,.12*np.sin(2*np.pi*270*np.arange(96000)/48000),48000)
            def styled(spans):
                return style_voice(j,p,"07",Journal(j),guide=p,adaptive_spans=spans)
            legacy=styled(None)
            new=styled([[0,2000]])
            self.assertNotEqual(legacy,new)
            self.assertEqual(new,styled([[0,2000]]))
            self.assertNotEqual(new,styled([[500,2000]]))
            self.assertEqual(sf.info(new).frames,96000)
            profile=read(new.parent/"profile.json")
            self.assertAlmostEqual(profile["result"]["hz"],240,delta=5)

    def test_female_07_selection_and_overrides(self):
        from conversion import selected_style
        import female07
        vc=dict(voice_engine="openvoice",language="zh")
        with tempfile.TemporaryDirectory() as folder:
            j=Path(folder)
            self.assertEqual(selected_style(j,vc),"07")
            with patch.object(female07,"REFERENCE",j/"zh-female-07.flac"):
                with self.assertRaisesRegex(ValueError,"07"):
                    reference_file(j,"07")
                female07.REFERENCE.touch()
                self.assertEqual(reference_file(j,"07"),female07.REFERENCE)
            self.assertIsNone(selected_style(j,dict(vc,language="en")))
            self.assertIsNone(selected_style(j,dict(language="original")))
            self.assertEqual(selected_style(j,dict(vc,vc_style="spark")),"spark")
            (j/"vc-reference.wav").touch()
            self.assertIsNone(selected_style(j,vc))
            self.assertEqual(reference_file(j),j/"vc-reference.wav")
            self.assertEqual(selected_style(j,dict(vc,vc_style="07")),"07")
        info=dict(engine="0.5",duration_ms=1500,sha256="x")
        edit=dict(title="测试",sha256="x",language="zh",voice_gender="female",removed=[],
                  chapters=[dict(title="第一章",segments=[dict(span=[0,1500],lines=["早上好。"])])])
        opts=compile_edit(edit,info)[1]
        self.assertEqual((opts["speaker"],opts["female_profile"]),(49,female07.VERSION))
        for opt in (dict(language="en"),dict(speaker=46),dict(voice_gender="male")):
            self.assertNotIn("female_profile",compile_edit(dict(edit,**opt),info)[1])

    def test_female_07_stereo_clock(self):
        from conversion import style_voice
        from mycut import configure_tools
        from jobstate import Journal
        configure_tools()
        with tempfile.TemporaryDirectory() as folder:
            j=Path(folder)
            p=j/"recording.wav"
            x=.12*np.sin(2*np.pi*240*np.arange(97001)/48000)
            sf.write(p,x,48000)
            out=style_voice(j,p,"07",Journal(j),guide=p)
            y,r=sf.read(out)
            self.assertEqual((r,y.shape),(48000,(len(x),2)))
            self.assertGreater(np.std(y[:,0]-y[:,1]),.001)
            self.assertLess(np.max(abs(y)),1.)
            self.assertAlmostEqual(np.argmax(abs(np.fft.rfft(y[24000:72000,0]))),259,delta=2)
            sf.write(p,x[:44100],22050,subtype="FLOAT")
            out=style_voice(j,p,"07",Journal(j),guide=p)
            self.assertEqual(sf.info(out).frames,96000)

    def test_vc_style_changes_pitch_only_on_a_copy(self):
        from conversion import style_voice
        from mycut import configure_tools
        from jobstate import Journal
        configure_tools()
        with tempfile.TemporaryDirectory() as temp:
            j=Path(temp)
            p=j/"input.wav"
            wave=.12*np.sin(2*np.pi*235*np.arange(96000)/48000)
            sf.write(p,wave,48000)
            log=Journal(j)
            for style,hz in (("clear",261),("spark",275)):
                path=style_voice(j,p,style,log)
                self.assertEqual(style_voice(j,p,style,log),path)
                x,rate=sf.read(path)
                self.assertEqual((len(x),rate),(len(wave),48000))
                self.assertAlmostEqual(np.argmax(np.abs(np.fft.rfft(x[24000:72000]))),hz,delta=2)
            np.testing.assert_allclose(sf.read(p)[0],wave,atol=.00004)

    @patch("requests.get")
    def test_original_cover_size_fallback_and_cache(self,get):
        def jpeg(width):
            f=io.BytesIO()
            Image.new("RGB",(width,90)).save(f,format="JPEG")
            return f.getvalue()
        data=jpeg(640)
        get.side_effect=[SimpleNamespace(status_code=200,content=jpeg(120)),
                         SimpleNamespace(status_code=200,content=data)]
        with tempfile.TemporaryDirectory() as temp:
            j=Path(temp)
            for _ in range(2):
                self.assertEqual(thumbnail(j,"abcdefghijk").read_bytes(),data)
            self.assertIsNone(thumbnail(j,"not/a/video"))
            self.assertEqual(get.call_count,2)

    def test_voice_clock_ignores_video_cuts_and_text_boundaries(self):
        with tempfile.TemporaryDirectory() as temp:
            j=Path(temp)
            x=np.sin(np.arange(96000)*.02)*.2
            sf.write(j/"voice.wav",x,48000,subtype="FLOAT")
            chapter=dict(segments=[dict(span=[25,300],audio_span=[0,700]),
                                   dict(span=[1300,1750],audio_span=[700,2000])])
            rows=[[500,1500,"跨剪点的同一句话"]]
            n,cues,edits=mix_voice(j,j/"voice.wav",chapter,rows)
            self.assertEqual(n,48)
            self.assertEqual(cues,rows)
            self.assertEqual(edits[1][:2],[1300,1750])
            y,sr=sf.read(j/"mix.wav")
            self.assertEqual(sr,48000)
            np.testing.assert_allclose(x,y[:,0],atol=.00004)

    def test_vc_does_not_resynthesize_changed_lines(self):
        info=dict(engine="0.5",sha256="x",duration_ms=1000,language="zh")
        s=dict(span=[0,1000])
        edit=dict(title="试音",sha256="x",language="zh",voice_engine="openvoice",
                  chapters=[dict(title="第一章",segments=[s])],removed=[])
        self.assertEqual(compile_edit(edit,info)[1]["voice_engine"],"openvoice")
        for opt in (dict(language="en"),dict(speed=1.1),dict(speaker=1)):
            with self.assertRaises(ValueError):
                compile_edit(dict(edit,**opt),info)
        s["lines"]=["新台词"]
        with self.assertRaises(ValueError):
            compile_edit(edit,info)

    def test_reference_and_feature_shape(self):
        with tempfile.TemporaryDirectory() as temp:
            j=Path(temp)
            with patch("narration.fast_voice",return_value=lambda t:(np.zeros(48000),16000)) as make:
                self.assertEqual(reference_file(j),reference_file(j))
                make.assert_called_once()
            self.assertEqual(spectrum(np.zeros(2560,dtype=np.float32)).shape,(1,10,513))
