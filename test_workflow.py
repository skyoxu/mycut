import argparse
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from edition import compile_edit
from jobstate import intact, seal
from mycut import configure_tools, digest, ff, read, save_srt, write
from workflow import commands, execute, json3, editor, editing_guidance


class WorkflowTests(unittest.TestCase):
    def test_d13_default_only_for_new_chinese_to_english_dubs(self):
        from narration import profile, speech_texts
        import qwen31_preview as p
        info=dict(sha256="x",duration_ms=6000,engine="0.5",language="zh",zh_en_default="d13")
        lines=["I hear something", "outside my door!", "Again... and again."]
        edit=dict(sha256="x",language="en",title="故事",removed=[],chapters=[
            dict(title="开篇",segments=[dict(span=[0,6000],lines=lines)])])
        _,opts,chapters=compile_edit(edit,info)
        self.assertEqual((opts["voice_engine"],opts["speaker"],opts["instruct"]),
                         ("qwen_cloud","Brian_v3.1",p.D13_STYLE))
        self.assertEqual(list(speech_texts(chapters[0])),[" ".join(lines)])
        self.assertEqual([v[0] for v in chapters[0]["segments"][0]["lines"]],lines)
        self.assertEqual(compile_edit(dict(edit,source_language="zh",voice_engine="auto"),
                                      dict(info,language=None))[1],opts)
        legacy=info.copy()
        del legacy["zh_en_default"]
        for other in (legacy,dict(info,language="en"),dict(info,language=None)):
            self.assertEqual(compile_edit(edit,other)[1]["speaker"],2)
        for changes in (dict(voice_gender="female"),dict(voice_engine="kokoro"),dict(speaker=16)):
            self.assertEqual(compile_edit(dict(edit,**changes),info)[1]["speaker"],changes.get("speaker",2))
        custom=compile_edit(dict(edit,voice_engine="qwen_cloud",instruct="Speak calmly."),legacy)[1]
        self.assertEqual(custom["speaker"],"Brian_v3.1")
        self.assertNotEqual(profile(opts),profile(custom))
        with self.assertRaisesRegex(ValueError,"D13"):
            compile_edit(dict(edit,voice_engine="qwen_cloud",speaker=13),info)
        with self.assertRaisesRegex(ValueError,"600"):
            compile_edit(dict(edit,chapters=[dict(title="长句",segments=[
                dict(span=[0,6000],lines=["a"*300,"b"*300])])]),info)

    def test_d13_keeps_legacy_job_identity(self):
        from workflow import task
        parser=argparse.ArgumentParser()
        commands(parser.add_subparsers(dest="cmd"))
        with tempfile.TemporaryDirectory() as tmp, patch("workflow.ROOT",Path(tmp)):
            src=Path(tmp)/"story.mp4"
            src.touch()
            args=parser.parse_args(["run",str(src),"译配英文","--lang","zh"])
            job,req=task(args)
            self.assertEqual(req.pop("zh_en_default"),"d13")
            write(job/"request.json",req)
            self.assertEqual(task(args),(job,req))
            self.assertEqual(task(parser.parse_args(["resume",str(job)])),(job,req))

    def test_moss_new_requests_and_resume(self):
        from moss_tts import EN_ZH_DEFAULT
        from workflow import task
        parser=argparse.ArgumentParser()
        commands(parser.add_subparsers(dest="cmd"))
        with tempfile.TemporaryDirectory() as tmp, patch("workflow.ROOT",Path(tmp)):
            for cmd in ("run","auto"):
                args=parser.parse_args([cmd,"https://youtu.be/testCase003",cmd,"--lang","en"])
                job,req=task(args)
                self.assertEqual(req["en_zh_default"],EN_ZH_DEFAULT)
                self.assertEqual(task(args),(job,req))
                prior=req.copy()
                del prior["en_zh_default"]
                for old in (dict(req,en_zh_default="arthur"),dict(req,en_zh_default="musheng04"),prior):
                    write(job/"request.json",old)
                    self.assertEqual(task(args),(job,old))
                    self.assertEqual(task(parser.parse_args(["resume",str(job)])),(job,old))

    def test_moss_voice_selection_and_connected_narration(self):
        import moss_tts
        from narration import speech_texts

        info = dict(sha256="x",duration_ms=6000,engine="0.5",language="en",
                    en_zh_default=moss_tts.EN_ZH_DEFAULT)
        lines = ["等等", "门外有声音。"]
        edit = dict(sha256="x",language="zh",title="故事",removed=[],chapters=[
            dict(title="开篇",segments=[dict(span=[0,6000],lines=lines)])])
        with tempfile.TemporaryDirectory() as tmp, patch.object(moss_tts,"ready",return_value=True):
            reference = Path(tmp)/"reference.wav"
            with patch.object(moss_tts,"REFERENCE",reference):
                with self.assertRaisesRegex(ValueError,"暮声"):
                    compile_edit(edit,info)
                reference.touch()
                _,opts,chapters=compile_edit(edit,info)
                self.assertEqual((opts["voice_engine"],opts["speaker"]),("moss","musheng04"))
                self.assertEqual(list(speech_texts(chapters[0])),["等等，门外有声音。"])
                self.assertEqual([row[0] for row in chapters[0]["segments"][0]["lines"]],lines)
                self.assertEqual(compile_edit(dict(edit,source_language="en"),dict(info,language=None))[1],opts)
            for name in ("Weiguo","Junhao"):
                self.assertEqual(compile_edit(dict(edit,voice_engine="moss",speaker=name),info)[1]["speaker"],name)
            self.assertIn("female_profile",compile_edit(dict(edit,voice_gender="female"),info)[1])
        with patch.object(moss_tts,"ready",return_value=False):
            with self.assertRaisesRegex(ValueError,"setup.cmd moss"):
                compile_edit(edit,info)

    def test_musheng04_voice_and_style(self):
        import narration
        import qwen31_preview as preview
        info=dict(sha256="x",duration_ms=6000,engine="0.5",language="en",en_zh_default="musheng04")
        edit=dict(sha256="x",language="zh",title="故事",removed=[],chapters=[
            dict(title="开篇",segments=[dict(span=[0,6000],lines=["天黑了。","我听见脚步声。"])])])
        with patch.dict(preview.VOICES,{preview.DESIGN:"test-voice"}):
            _,opts,chapters=compile_edit(edit,info)
            self.assertEqual((opts["voice_engine"],opts["speaker"],opts["instruct"]),
                             ("qwen_cloud","musheng04",preview.DAGON_STYLE))
            self.assertEqual(compile_edit(dict(edit,source_language="en"),dict(info,language=None))[1],opts)
            self.assertIn("female_profile",compile_edit(dict(edit,voice_gender="female"),info)[1])
            arthur=compile_edit(dict(edit,voice_engine="qwen_cloud",speaker="Arthur"),info)[1]
            self.assertEqual(arthur["speaker"],"Arthur")
            model=narration.profile(opts)
            self.assertNotEqual(model,narration.profile(arthur))
            self.assertNotEqual(model,narration.profile(dict(opts,instruct="平静")))
            with patch.object(narration,"cloud_voice") as call, patch.object(narration,"synth",create=True):
                narration.init_engine(opts)
                narration.synth(next(narration.speech_texts(chapters[0])))
                call.assert_called_once_with("天黑了。我听见脚步声。",voice=preview.DESIGN,style=preview.DAGON_STYLE)
            preview.VOICES[preview.DESIGN]="another-voice"
            self.assertNotEqual(model,narration.profile(opts))
            del preview.VOICES[preview.DESIGN]
            with self.assertRaisesRegex(ValueError,"暮声"):
                compile_edit(edit,info)

    def test_english_dub_default_and_legacy(self):
        from narration import speech_texts
        info=dict(sha256="x",duration_ms=6000,engine="0.5",language="en")
        edit=dict(sha256="x",language="zh",title="故事",removed=[],chapters=[
            dict(title="开篇",segments=[dict(span=[0,6000],lines=["天黑了。","我听见脚步声。"])])])
        with patch("narration.fast_voice_ready",return_value=True):
            self.assertEqual(compile_edit(edit,info)[1]["speaker"],4)
            info["en_zh_default"]="arthur"
            _,opts,chapters=compile_edit(edit,info)
            self.assertEqual((opts["voice_engine"],opts["speaker"]),("qwen_cloud","Arthur"))
            self.assertEqual(list(speech_texts(chapters[0])),["天黑了。我听见脚步声。"])
            self.assertEqual(len(chapters[0]["segments"][0]["lines"]),2)
            self.assertEqual(compile_edit(dict(edit,voice_engine="vits"),info)[1]["speaker"],4)
            self.assertEqual(compile_edit(dict(edit,speaker=58),info)[1]["speaker"],58)
            self.assertIn("female_profile",compile_edit(dict(edit,voice_gender="female"),info)[1])
            self.assertEqual(compile_edit(edit,dict(info,language="zh"))[1]["speaker"],4)
            self.assertEqual(compile_edit(edit,dict(info,language=None))[1]["speaker"],4)
            self.assertEqual(compile_edit(dict(edit,source_language="en"),dict(info,language=None))[1]["speaker"],"Arthur")
            with self.assertRaisesRegex(ValueError,"语速"):
                compile_edit(dict(edit,instruct="低声",voice_engine="qwen_cloud"),info)

    def test_cloud_caption_pause(self):
        import numpy as np
        from timeline import phrase_edges,RATE
        clip=np.full(RATE*4,.1,dtype="float32")
        clip[2*RATE+4800:2*RATE+9600]=0
        edges=phrase_edges(clip,[("风声。","风声。"),("雨声。","雨声。")])
        self.assertEqual((edges[0],edges[-1]),(0,len(clip)))
        self.assertTrue(2*RATE+4800<=edges[1]<=2*RATE+9600)

    def test_output_size_defaults_and_resume_geometry(self):
        from timeline import output_dimensions
        parser=argparse.ArgumentParser()
        commands(parser.add_subparsers(dest="cmd"))
        for cmd in ("run","auto"):
            req=parser.parse_args([cmd,"input.mp4","测试","--max-height","1080"])
            self.assertEqual((req.output_height,req.max_height),(720,1080))
            self.assertEqual(parser.parse_args([cmd,"input.mp4","测试","--output-height","1080"]).output_height,1080)
        with patch("timeline.dimensions",return_value=(1920,1080,1080)):
            opts=dict(output_height=720,burn=True)
            self.assertEqual(output_dimensions("src",opts),(1280,720,720))
            self.assertEqual(output_dimensions("src",dict(opts,burn=False)),(1280,720,720))
            self.assertEqual(output_dimensions("src",dict(opts,replace_caption_px=150)),(1280,620,720))
            self.assertEqual(output_dimensions("src",dict(burn=True,replace_caption_px=150)),(1920,930,1080))
        with patch("timeline.dimensions",return_value=(1080,1920,1920)):
            self.assertEqual(output_dimensions("src",opts),(720,1280,1280))
        with patch("timeline.dimensions",return_value=(640,360,360)):
            self.assertEqual(output_dimensions("src",opts),(640,360,360))
        with patch("timeline.dimensions",return_value=(1920,1080,1200)):
            self.assertEqual(output_dimensions("src",dict(burn=True)),(1920,1080,1200))

    def test_short_source_boundary(self):
        for ms in (1, 338083, 1199999):
            self.assertIn("默认不精简",editing_guidance(ms))
        for ms in (1200000, 1200001, 3600000):
            self.assertNotIn("默认不精简",editing_guidance(ms))

    def test_reviewed_sentence_end_trims(self):
        info = dict(sha256="x", duration_ms=746405, engine="0.5", language="zh")
        trims = dict(head=dict(requested_ms=5000, cut_ms=7250),
                     tail=dict(requested_ms=22000, cut_ms=723750))

        def cut(start, end, **segment_options):
            return dict(title="故事", sha256="x", language="zh", voice_engine="openvoice",
                        end_trims=trims, removed=[
                            dict(span=[0, start], reason="剪开场"),
                            dict(span=[end, info["duration_ms"]], reason="剪片尾"),
                        ], chapters=[dict(title="正文", segments=[
                            dict(span=[start, end], bed="music", **segment_options)])])

        _, _, chapters = compile_edit(cut(7250, 723750), info)
        self.assertEqual(chapters[0]["segments"][0]["audio_span"], [7250, 723750])
        for edit in (cut(5000, 723750), cut(7250, 724405),
                     cut(7250, 723750, audio_span=[5000, 723750])):
            with self.subTest(edit=edit), self.assertRaisesRegex(ValueError, "画面和声音"):
                compile_edit(edit, info)
        for name, time in (("head", 4999), ("tail", 724406)):
            edit = cut(4999, 723750) if name == "head" else cut(7250, 724406)
            edit["end_trims"] = {name: dict(trims[name], cut_ms=time)}
            with self.subTest(side=name), self.assertRaisesRegex(ValueError, "不能少于"):
                compile_edit(edit, info)
        for name in trims:
            edit = cut(7250, 723750)
            edit["end_trims"] = {name: trims[name]}
            compile_edit(edit, info)

    def test_start_model_and_effort(self):
        # Run the launcher against an isolated argument recorder, never a live model.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            shutil.copyfile(Path(__file__).with_name("mycut.cmd"), folder/"mycut.cmd")
            (folder/"codex.cmd").write_text("@echo %~1 %~2 %~3 %~4\n",encoding="ascii")
            result = subprocess.run([os.environ["COMSPEC"],"/d","/c","mycut.cmd","start"],
                                    cwd=folder,env={**os.environ,"PATH":tmp},
                                    check=True,capture_output=True,text=True)
            self.assertEqual(result.stdout.strip(),"-m gpt-6.2-sol -c model_reasoning_effort='high'")

    def test_auto_does_not_recurse(self):
        with patch.dict(os.environ, {"CODEX_THREAD_ID":"active"}), patch("workflow.subprocess.run") as proc:
            with self.assertRaisesRegex(ValueError,"会话内"):
                editor(Path("unused"))
            proc.assert_not_called()

    def test_external_auto_handoff(self):
        with tempfile.TemporaryDirectory() as temp, patch("workflow.ROOT",Path(temp)):
            root = Path(temp)
            job = root/"jobs"/"example"
            job.mkdir(parents=True)
            write(job/"source.json",dict(duration_ms=338083))
            def fill(args, input, cwd, check):
                self.assertEqual(args[1],"exec")
                self.assertEqual(args[2:6],["-m","gpt-6.2-sol","-c","model_reasoning_effort='high'"])
                self.assertIn("workspace-write",args)
                self.assertIn(job.name,input.decode("utf8"))
                prompt = input.decode("utf8")
                self.assertIn("默认不精简",prompt)
                self.assertIn("肥宅",prompt)
                self.assertIn("各外扩2秒",prompt)
                self.assertIn("开场向后移到下一句完整话的句首",prompt)
                self.assertIn("片尾向前收在上一句说完的停顿",prompt)
                self.assertIn("默认剪去正片前独立的频道介绍、问候、募资和片头",prompt)
                self.assertIn("同语种中文女声换声默认用本地 08",prompt)
                self.assertIn("07 参考音色",prompt)
                self.assertIn("vc_mode=fast",prompt)
                self.assertEqual(cwd,root)
                self.assertTrue(check)
                write(job/"edit.json",{})
                (job/"brief.md").write_text("test")
            with patch.dict(os.environ,{"CODEX_THREAD_ID":""}), patch("workflow.shutil.which",return_value="codex"), patch("workflow.subprocess.run",side_effect=fill):
                editor(job)

    def test_cache_keys_and_voice_settings(self):
        from narration import profile, cache_file
        with tempfile.TemporaryDirectory() as tmp, patch("narration.KOKORO",Path(tmp)), patch("narration.version",return_value="1"):
            model = Path(tmp)/"model"
            model.write_bytes(b"a")
            settings=dict(language="zh",speaker=58,speed=1.04)
            cache = profile(settings)
            self.assertNotEqual(cache,profile(dict(settings,speaker=57)))
            self.assertNotEqual(cache,profile(dict(settings,speed=1.05)))
            self.assertNotEqual(cache_file(cache,"甲"),cache_file(cache,"乙"))
            model.write_bytes(b"b")
            self.assertNotEqual(cache,profile(settings))

    def test_json3(self):
        def cue(a,t):
            return {"tStartMs":a,"dDurationMs":1200,"segs":[dict(utf8=t)]}
        self.assertEqual(json3({"events":[cue(0,"one"),cue(0,"two"),cue(500,"three")]},1000),
                         [[0,500,"one two"],[500,1000,"three"]])

    def test_editorial_guard(self):
        info = dict(sha256="id",duration_ms=3000)
        segment = dict(span=[0,3000],lines=[{"text":"Python","say":"派森"}])
        edit = dict(title="测试",sha256="id",language="zh",chapters=[
            dict(title="章节",segments=[segment])],removed=[])
        _,opts,chapters = compile_edit(edit,info)
        self.assertEqual(opts["speaker"],58)
        video=dict(info,video_size=[1920,1080])
        self.assertEqual(compile_edit(dict(edit,replace_caption_px=160),video)[1]["replace_caption_px"],160)
        for change in (dict(replace_caption_px=160,burn=False),dict(replace_caption_px=161),
                       dict(replace_caption_px=272),dict(replace_caption_px=-4)):
            with self.assertRaises(ValueError):
                compile_edit(dict(edit,**change),video)
        self.assertEqual(chapters[0]["segments"][0]["lines"],[["Python","派森"]])
        segment["bed"]="original"
        with self.assertRaises(ValueError):
            compile_edit(edit,info)
        segment["bed"]="mute"
        segment["span"]=[100,3000]
        with self.assertRaises(ValueError):
            compile_edit(edit,info)

    def test_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            p=folder/"clip"
            p.write_bytes(b"abc")
            seal(folder,[p])
            self.assertTrue(intact(folder))
            p.write_bytes(b"def")
            self.assertFalse(intact(folder))

    def test_interrupt_resume_and_reuse(self):
        configure_tools()
        parser=argparse.ArgumentParser()
        commands(parser.add_subparsers(dest="cmd"))
        with tempfile.TemporaryDirectory() as tmp:
            parent=Path(tmp)
            src=parent/"test.mp4"
            job=parent/"test job"
            srt=src.with_suffix(".srt")
            ff("-f","lavfi","-i","testsrc2=size=320x180:rate=30:duration=6",
               "-f","lavfi","-i","sine=frequency=440:duration=6","-c:v","libx264","-c:a","aac",src)
            save_srt(srt,[[0,1500,"Start"],[2100,3400,"Promo code"],[4000,5700,"End"]])
            args=parser.parse_args(["run",str(src),"删除促销","--job",str(job),"--srt",str(srt)])
            execute(args)
            self.assertEqual(read(job/"status.json")["status"],"awaiting_edit")
            self.assertEqual(read(job/"source.json")["zh_en_default"],"d13")
            self.assertIn("默认不精简",read(job/"status.json")["editing_guidance"])
            self.assertEqual(len(read(job/"ads.json")["candidates"]),1)
            edit=dict(sha256=digest(src),title="测试 </script> & 安全",
                      chapters=[dict(title="开头",segments=[dict(span=[0,2000])]),
                                dict(title="结尾",segments=[dict(span=[4000,6000])])],
                      removed=[dict(span=[2000,4000],reason="促销")])
            write(job/"edit.json",edit)
            import production
            encode = production.encode
            calls = []
            def stop(*args):
                if calls:
                    raise KeyboardInterrupt()
                calls.append(1)
                return encode(*args)
            with patch("production.encode",side_effect=stop), self.assertRaises(KeyboardInterrupt):
                execute(args)
            self.assertEqual(read(job/"status.json")["status"],"interrupted")
            resume=parser.parse_args(["resume",str(job)])
            execute(resume)
            status=read(job/"status.json")
            self.assertEqual(status["cache_hits"]["分章制作"],1)
            out=Path(status["delivery"])
            report=read(out/"验收记录.json")
            self.assertTrue(report["decode_complete"])
            self.assertEqual(report["duration_ms"],4000)
            self.assertEqual(report["cues"],2)
            self.assertNotIn("测试 </script>",(out/"课程导航.html").read_text(encoding="utf8"))
            with patch("production.encode",side_effect=AssertionError), patch("delivery.assemble",side_effect=AssertionError):
                execute(args)
            self.assertEqual(read(job/"status.json")["delivery"],str(out))
            edit["chapters"][1]["title"]="新结尾"
            write(job/"edit.json",edit)
            execute(resume)
            status=read(job/"status.json")
            self.assertEqual(status["cache_hits"]["分章制作"],1)
            self.assertNotEqual(status["delivery"],str(out))
            self.assertTrue(intact(out))
            src.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError,"原片"):
                execute(resume)
