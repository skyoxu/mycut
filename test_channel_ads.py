import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import adverts
import workflow
from mycut import configure_tools, digest, ff, read, save_srt, write


class ChannelAdsTests(unittest.TestCase):
    def test_fundraising_and_membership_are_review_candidates(self):
        cues = [[0,800,"本期先聊一个故事"], [1800,5000,"可以用下方的超級感謝功能小額贊助"],
                [85000,89000,"這就是今天的結論"], [90000,94000,"點下方加入頻道會員"]]
        report = adverts.review(100000,cues)
        self.assertEqual([item["span"] for item in report["candidates"]],[[1800,5000],[90000,94000]])
        self.assertEqual([item["evidence"][0]["label"] for item in report["candidates"]],
                         ["超級感謝","加入頻道會員"])
        adverts.check_channel_cuts(report,dict(chapters=[dict(segments=[dict(span=[0,100000])])]))

    def test_intro_across_cues_and_signoff(self):
        cues = [[0,800,"大家好！"], [900,1600,"我是肥"], [1600,1900," 宅 MS"],
                [8000,8900,"謝謝大家收看，我是肥宅"], [9000,9600,"下期見"]]
        report = adverts.review(10000,cues)
        self.assertEqual([c["span"] for c in report["candidates"]],[[0,3900],[6000,10000]])
        self.assertEqual(report["candidates"][0]["evidence"][0]["phrase_span"],[0,1900])

    def test_every_mention_even_if_windows_overlap(self):
        rows = [[3000,4000,"肥 宅，你怎么看？"],[5000,5400,"又是肥宅"]]
        items = adverts.review(15000,rows)["candidates"]
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]["span"],[1000,7400])
        self.assertEqual(len(items[0]["evidence"]),2)
        self.assertEqual(adverts.review(15000,[[0,200,"肥"],[11000,11700,"宅"]])["candidates"],[])

    def test_question_timing_and_alias(self):
        rows = [[1000,11000,"前面的内容可能有人想問了"],[11100,22000,"肥宅有沒有更好的我是說後文"],
                [25000,27000,"我是菲仔下次見"]]
        words = [[9800,11000,"可能有人想問了"],[11100,11300,"肥"],[11300,11500,"宅"],
                 [11500,12500,"有沒有更好的"],[12500,12900,"我是說"]]
        hits = list(adverts.channel_phrases(27000,rows,words,"肥宅MS"))
        self.assertEqual([x["span"] for x in hits],[[7800,14500],[23000,27000]])
        self.assertEqual([x["action"] for x in hits],["remove","remove"])
        self.assertTrue(hits[1]["alias"])
        self.assertEqual(list(adverts.channel_phrases(27000,rows))[-1]["action"],"review")
        self.assertFalse(list(adverts.channel_phrases(5000,[[0,800,"菲仔和肥仔"]])))
        self.assertFalse(list(adverts.channel_phrases(5000,[],channel="肥宅MS")))

    @patch("adverts.community",return_value=("ok",[(0,9000,"SponsorBlock","sponsor")]))
    def test_only_channel_evidence_is_mandatory(self, community):
        report = adverts.review(10000,[[5000,6000,"我是肥宅"]],"abcdefghijk")
        segment = dict(span=[0,3000],audio_span=[8000,10000])
        edit = dict(chapters=[dict(segments=[segment])])
        adverts.check_channel_cuts(report,edit)
        segment["audio_span"] = [7999,10000]
        with self.assertRaisesRegex(ValueError,"audio_span"):
            adverts.check_channel_cuts(report,edit)
        edit["channel_exceptions"] = [dict(phrase_span=[5000,6000],reason="用户明确要求保留署名")]
        adverts.check_channel_cuts(report,edit)
        edit["channel_exceptions"][0]["reason"] = " "
        with self.assertRaises(ValueError):
            adverts.check_channel_cuts(report,edit)

    def test_run_cache_lint_and_resume(self):
        configure_tools()
        parser = argparse.ArgumentParser()
        workflow.commands(parser.add_subparsers(dest="cmd"))
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            source, srt, job = folder/"test.mp4",folder/"input.srt",folder/"job"
            ff("-f","lavfi","-i","color=size=160x90:rate=1:duration=15","-c:v","libx264",source)
            save_srt(srt,[[5000,6000,"我是肥宅"]])
            args = parser.parse_args(["run",str(source),"换声","--job",str(job),"--srt",str(srt)])
            workflow.execute(args)
            self.assertIn("肥宅",read(job/"status.json")["editing_guidance"])
            self.assertEqual(read(job/"ads.json")["candidates"][0]["span"],[3000,8000])
            # Same SRT, different word timestamps. Review must not reuse the old cut.
            write(job/"words.json",[[5100,5700,"我是肥宅"]])
            workflow.execute(args)
            self.assertEqual(read(job/"ads.json")["candidates"][0]["span"],[3100,7700])
            edit = dict(sha256=digest(source),title="测试",removed=[],
                        chapters=[dict(title="全片",segments=[dict(span=[0,15000])])])
            write(job/"edit.json",edit)
            for command in ("lint","resume"):
                with self.assertRaisesRegex(ValueError,"频道广告未剪净"):
                    workflow.execute(parser.parse_args([command,str(job)]))
            edit["chapters"][0]["segments"] = [dict(span=[0,3000]),dict(span=[8000,15000])]
            edit["removed"] = [dict(span=[3000,8000],reason="频道署名")]
            write(job/"edit.json",edit)
            workflow.execute(parser.parse_args(["lint",str(job)]))
