import argparse
import importlib.util
import tempfile
import unittest
from unittest.mock import Mock, patch
import adverts
from pathlib import Path
from mycut import Media, read, write, prepare, render, validate, save_srt, parse_srt, remap, run


def edit(info):
    return {"sha256":info["sha256"],"chapters":[{"title":"前言","keep":[[0,2000]]},
            {"title":"结论","keep":[[4000,info["duration_ms"]]]}],
            "removed":[{"span":[2000,4000],"reason":"演示用广告段"}]}


class Checks(unittest.TestCase):
    def setUp(self):
        self.info={"sha256":"abc","duration_ms":6000}
        self.plan=edit(self.info)

    def test_change(self):
        self.info["sha256"]="diff"
        with self.assertRaises(ValueError): validate(self.plan,self.info)

    def test_reason(self):
        self.plan["removed"][0]["reason"]=""
        with self.assertRaises(ValueError): validate(self.plan,self.info)

    def test_bounds(self):
        for pair in [[2001,4000],[1900,4000],[4000,2000],[2000,7000],[2.0,4000]]:
            self.plan["removed"][0]["span"]=pair
            with self.assertRaises(ValueError): validate(self.plan,self.info)

    def test_order(self):
        self.plan["chapters"].reverse()
        with self.assertRaises(ValueError): validate(self.plan,self.info)

    def test_retime(self):
        self.assertEqual(remap([[4000,5000,"回放"]],validate(self.plan,self.info)),[[2000,3000,"回放"]])

    def test_subtitle_candidates(self):
        result=adverts.review(6000,[[0,1000,"这是产品评测"],[1000,2000,"感谢本期赞助商"],
                                     [4500,6100,"Use my code today"]])
        self.assertEqual(result["sponsorblock"],"not_requested")
        self.assertEqual([c["span"] for c in result["candidates"]],[[1000,2000],[4500,6000]])

    @patch("adverts.community")
    def test_combined_candidates(self,query):
        query.return_value=("ok",[(200,2300,"SponsorBlock","sponsor"),
                                   (1900,2600,"SponsorBlock","selfpromo")])
        report=adverts.review(6000,[[2500,3000,"优惠码"]],"abcdefghijk")
        self.assertEqual([x["span"] for x in report["candidates"]],[[200,3000]])
        self.assertEqual(len(report["candidates"][0]["evidence"]),3)

    @unittest.skipUnless(importlib.util.find_spec("requests"),"requires setup.cmd")
    @patch("requests.get")
    def test_community(self,get):
        row={"actionType":"skip","category":"sponsor","segment":[1.11,3.25],"videoDuration":6}
        get.return_value.json.return_value=[
            {"videoID":"other","segments":[row]},
            {"videoID":"correct","segments":[dict(row, videoDuration=20),row]}]
        result=adverts.review(6000,[],"correct")
        self.assertEqual(result["sponsorblock"],"duration_mismatch")
        self.assertEqual(len(result["candidates"][0]["evidence"]),1)
        self.assertEqual(result["candidates"][0]["span"],[1110,3250])
        get.return_value.status_code=404
        self.assertEqual(adverts.community("x",6000),("no_matches",[]))
        get.return_value.status_code=200
        get.return_value.json.return_value={}
        self.assertEqual(adverts.community("x",6000),("unavailable",[]))

    def test_reject_non_youtube(self):
        runner=Mock()
        with self.assertRaises(ValueError):
            adverts.youtube("https://youtube.com.example.org/watch?v=abcdefghijk",runner)
        runner.assert_not_called()

    def test_dub_reject_overlapping(self):
        from voice import match_text
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/"voice.srt"
            save_srt(file,[[0,400,"hello"],[300,900,"hi"]])
            with self.assertRaisesRegex(ValueError,"overlapping"):
                match_text(file,file)

    def test_bilingual(self):
        from voice import match_text
        with tempfile.TemporaryDirectory() as folder:
            cn,en=Path(folder)/"zh.srt",Path(folder)/"en.srt"
            save_srt(cn,[[0,400,"大家好"]])
            save_srt(en,[[0,400,"Hello"]])
            self.assertEqual(match_text(cn,en)[0][2],"Hello")
            self.assertEqual(match_text(en,cn)[0][2],"大家好")
            save_srt(en,[[0,401,"Hello"]])
            with self.assertRaises(ValueError): match_text(cn,en)

    def test_native_video(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder)
            media=Media(base,True)
            src=base/"example.mp4"
            import wave, math, array
            tone=base/"tone.wav"
            with wave.open(str(tone),"wb") as w:
                w.setparams((1,2,16000,0,"NONE",""))
                w.writeframes(array.array("h",(int(4000*math.sin(i*0.18)) for i in range(96000))).tobytes())
            run(media.win,"--demo",src,tone)
            self.assertEqual(run(media.win,src,"--tracks"),"1")
            captions=base/"测试.srt"
            save_srt(captions,[[100,1500,"start"],[2100,3600,"ad"],[4200,5600,"结论"]])
            job=base/"project"
            args=argparse.Namespace(job=job,source=str(src),srt=captions,prompt="去广告",cmd="render",version="v1")
            prepare(args,media)
            info=read(job/"source.json")
            write(job/"plan.json",edit(info))
            write(job/"words.json",[[1800,2200,"half"]])
            with self.assertRaisesRegex(ValueError,"crosses word"): render(args,media)
            write(job/"words.json",[[100,1500,"start"]])
            render(args,media)
            out=job/"v1"
            report=read(out/"report.json")
            print(report)
            self.assertEqual(len(report["outputs"]),3)
            for item in report["outputs"]:
                self.assertEqual(run(media.win,out/item["file"],"--tracks"),"1")
            self.assertEqual(parse_srt(out/"full.srt"),[[100,1500,"start"],[2200,3600,"结论"]])
            self.assertEqual(parse_srt(out/"chapter_02.srt"),[[200,1600,"结论"]])
            with self.assertRaises(FileExistsError): render(args,media)

if __name__=="__main__":
    unittest.main()
