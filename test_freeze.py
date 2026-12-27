import subprocess
import tempfile
import unittest
from pathlib import Path

from edition import compile_edit
from mycut import configure_tools
from timeline import encode
from workflow import editing_guidance


class FreezeTests(unittest.TestCase):
    def test_policy_and_plan(self):
        for duration in (9000, 1200000, 1500000):
            guidance = editing_guidance(duration)
            for phrase in ("freeze_spans", "直接暴露", "直接点名", "亲属关系暗示", "不得仅凭暗示剪除或定格"):
                self.assertIn(phrase, guidance)
            self.assertIn("仅 01-1、02-1、03-1、10-2、15-1 需要定格", guidance)
            self.assertIn("保留 10-1、10-3、10-4", guidance)
            self.assertIn("作品编号仍单独遮挡", guidance)
        info = dict(sha256="x", duration_ms=6000, engine="0.5")
        edit = dict(sha256="x", language="original", title="样例",
                    removed=[dict(span=[2000,3000], reason="同步剪除")],
                    chapters=[dict(title="上", segments=[dict(span=[0,2000]),dict(span=[3000,4000])]),
                              dict(title="下", segments=[dict(span=[4000,6000])])])
        def compile_spans(*spans):
            return compile_edit(dict(edit, freeze_spans=[dict(span=s, reason="仅画面") for s in spans]),info)
        plan,_,chapters = compile_spans([3500,4500])
        self.assertEqual(chapters[0]["freeze_spans"], [[3500,4000]])
        self.assertEqual(chapters[1]["freeze_spans"], [[4000,4500]])
        self.assertEqual(plan["chapters"][0]["keep"], [[0,2000],[3000,4000]])
        for spans in (([1800,2100],), ([4000,6000],), ([0,500],[200,600]), ([1.5,500],)):
            with self.assertRaises(ValueError):
                compile_spans(*spans)

    def test_encoded_frames(self):
        configure_tools()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            src = folder/"test.mp4"
            # Bright frames must all disappear, including the long tail.
            levels = [240]*24 + [60]*12 + [240]*24 + [100]*12 + [240]*12 + [140]*12 + [240]*84
            subprocess.run(["ffmpeg","-v","error","-f","rawvideo","-pix_fmt","gray","-s","160x90",
                            "-r","24","-i","-","-c:v","libx264","-crf","0","-pix_fmt","yuv420p",str(src)],
                           input=b"".join(bytes([v])*14400 for v in levels),check=True)
            encode(folder,src,156,[[500,3000,0,60],[3500,7500,60,96]],(160,90,90),"x264",False,
                   freeze_spans=[[500,1000],[1500,2500],[4000,7500]])
            data = subprocess.check_output(["ffmpeg","-v","error","-i",str(folder/"video.mp4"),
                                            "-pix_fmt","gray","-f","rawvideo","-"])
            self.assertEqual(len(data),156*14400)
            for i,v in enumerate([60]*48+[100]*12+[140]*96):
                self.assertAlmostEqual(data[i*14400+7000],v,delta=3,msg=f"frame {i}")
