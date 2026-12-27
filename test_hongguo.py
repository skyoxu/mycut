import argparse
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import hongguo as hg
import platforms
import workflow
from mycut import configure_tools, ff, read
from timeline import probe


URL="https://novelquickapp.com/s/short-id/"


class HongguoTests(unittest.TestCase):
    def test_share_and_tracking(self):
        self.assertEqual(platforms.parse_source("点击打开👉"+URL+"?from=x 复制到红果 App"),("hongguo",URL))
        url="https://hongguoduanju.com/player/123456789/v1_abcde"
        self.assertEqual(platforms.parse_source(url+"?user_id=22")[1],url)
        url="https://novelquickapp.com/hongguo/ug/pages/video-animation-share?video_id=12345678&vid=87654321"
        self.assertEqual(platforms.parse_source(url+"&did=4321")[1],url)
        for bad in ("https://novelquickapp.com.evil.org/s/abc","https://novelquickapp.com@localhost/s/abc",
                    "https://hongguoduanju.com:8080/player/123456","https://novelquickapp.com/s/../foo",
                    URL+" "+URL):
            with self.assertRaises(ValueError):
                platforms.parse_source(bad)

    def test_select(self):
        self.assertEqual(hg.requested_episodes("下载第1至3集并合并"),"1-3")
        self.assertEqual(hg.requested_episodes("下载全集，保留原声"),"all")
        self.assertIsNone(hg.requested_episodes("剪掉前3集广告，全集共100集"))
        self.assertEqual(hg.select("3,1-2，3",5,0),[1,2,3])
        self.assertEqual(hg.select("all",3,0),[1,2,3])
        self.assertEqual(hg.select(None,5,3),[3])
        for spec in ("1-","1-99999","0","4-3","","-1",None):
            with self.assertRaises(ValueError):
                hg.select(spec,5,0)

    def test_all_requires_known_total(self):
        catalog=dict(totalKnown=False,total=3,shared=1,episodes={"1":"a"})
        with tempfile.TemporaryDirectory() as td, patch("hongguo.bridge",return_value=catalog) as bridge:
            with self.assertRaisesRegex(ValueError,"总数"):
                hg.fetch(URL,Path(td),episodes="all")
            self.assertEqual(bridge.call_count,1)

    def test_720_portrait_and_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            job=Path(td)
            def fixture(folder,action,**req):
                if action=="resolve":
                    return dict(id="100000",title="试片",total=2,shared=1,episodes={"1":"a","2":"b"})
                self.assertEqual(req["quality"],"720p")
                (folder/"episode-a.mp4").write_bytes(bytes([req["index"]]))
                return dict(file="episode-a.mp4",seconds=100,quality="720p")
            values=[dict(duration=100,width=w,height=h,audio=True) for w,h in [(720,1280),(640,360)]]
            with patch("hongguo.bridge",side_effect=fixture),patch("hongguo.media",side_effect=values),patch("hongguo.verify"):
                hg.fetch(URL,job,height=720,episodes="all",merge=False)
            data=read(job/"hongguo-progress.json")
            self.assertTrue(data["complete"])
            self.assertEqual(data["done"]["1"]["short_side"],720)
            self.assertEqual(data["done"]["2"]["short_side"],360)

    def test_task_selection(self):
        parser=argparse.ArgumentParser()
        workflow.commands(parser.add_subparsers(dest="cmd"))
        with tempfile.TemporaryDirectory() as td:
            for mode in ("run","auto"):
                args=parser.parse_args([mode,"打开 "+URL,"配音","--episodes","1,3-4","--job",str(Path(td)/mode)])
                _,req=workflow.task(args)
                self.assertEqual(req["episodes"],"1,3-4")
                self.assertEqual(req["source"],URL)

    def test_download_missing_retry_and_merge(self):
        configure_tools()
        with tempfile.TemporaryDirectory() as td:
            base=Path(td)
            for i,color in enumerate(("red","blue","green"),1):
                size="320x180" if i<3 else "180x320"
                sound=["-f","lavfi","-i",f"sine=frequency={300*i}:duration=1"] if i<3 else []
                ff("-f","lavfi","-i",f"color=c={color}:s={size}:r=25:d=1",*sound,
                   "-c:v","libx264","-pix_fmt","yuv420p",base/f"{i}.mp4")
            calls=[]
            def fake(folder,action,**req):
                if action=="resolve":
                    return dict(id="100000",title="测试",total=3,shared=2,episodes={"1":"a","2":"b","3":"c"})
                n=req["index"]
                calls.append(n)
                if n==2 and calls.count(2)==1:
                    raise ValueError("暂不可用")
                shutil.copyfile(base/f"{n}.mp4",folder/"episode-abc.mp4")
                return dict(file="episode-abc.mp4",seconds=1)
            job=base/"all"
            with patch("hongguo.bridge",side_effect=fake):
                args=argparse.Namespace(max_height=None,episodes="all",merge=True)
                with self.assertRaisesRegex(ValueError,"缺少 1 集"):
                    hg.download_only(URL,job,args)
                self.assertFalse((job/"source.mp4").exists())
                self.assertEqual(list(read(job/"hongguo-progress.json")["missing"]),["2"])
                hg.download_only(URL,job,args)
                hg.download_only(URL,job,args)
                self.assertEqual(calls,[1,2,3,2])
                merged=probe(job/"source.mp4")
                self.assertEqual([v["tags"]["title"] for v in merged["chapters"]],["第1集","第2集","第3集"])
                self.assertAlmostEqual(float(merged["format"]["duration"]),3,delta=.15)
                self.assertTrue(any(s["codec_type"]=="audio" for s in merged["streams"]))
                pick=base/"pick"
                args.episodes="3,1"
                args.merge=False
                hg.download_only(URL,pick,args)
                self.assertEqual(calls[-2:],[1,3])
                self.assertFalse((pick/"source.mp4").exists())
                self.assertEqual(read(pick/"hongguo.json")["selected"],[1,3])
                self.assertTrue((pick/"episodes/0003.mp4").exists())
                args.episodes="2"
                with self.assertRaisesRegex(ValueError,"任务选择不同"):
                    hg.download_only(URL,pick,args)

    def test_short_preview_fails_closed(self):
        configure_tools()
        with tempfile.TemporaryDirectory() as td:
            def fake(folder,action,**req):
                if action=="resolve":
                    return dict(id="100000",title="测试",total=76,shared=1,episodes={"1":"a"})
                ff("-f","lavfi","-i","color=s=240x320:d=1",folder/"episode-abc.mp4")
                return dict(file="episode-abc.mp4",seconds=165)
            job=Path(td)
            with patch("hongguo.bridge",side_effect=fake),self.assertRaisesRegex(ValueError,"缺少 76 集"):
                hg.fetch(URL,job,episodes="all")
            self.assertTrue((job/"previews/0001-preview.mp4").exists())
            self.assertFalse((job/"source.mp4").exists())
            self.assertEqual(len(read(job/"hongguo-progress.json")["missing"]),76)
