import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from edition import compile_edit, pronunciation, entries, DOMAINS
from platforms import parse_source, public_item, resolve
from mycut import configure_tools, ff, read, run
from jobstate import Journal
from workflow import prepare


class PlatformTests(unittest.TestCase):
    @staticmethod
    def youtube_audio_error(availability="public", status=403):
        from adverts import YOUTUBE_PAIR

        media = {"id": "testCase001", "availability": availability, "age_limit": 0}
        formats = [
            {"format_id": "137", "ext": "mp4", "vcodec": "avc1", "acodec": "none"},
            {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a"},
        ]
        return subprocess.CalledProcessError(
            1, "yt_dlp", output=YOUTUBE_PAIR + json.dumps(media) + "\t" + json.dumps(formats),
            stderr=f"ERROR: unable to download video data: HTTP Error {status}: Forbidden",
        )

    def test_retry_youtube_audio_403_and_reuse_picture(self):
        import adverts
        from timeline import probe

        configure_tools()
        url = "https://www.youtube.com/watch?v=testCase001"
        with tempfile.TemporaryDirectory() as tmp, patch("adverts.shutil.which",return_value="node"):
            job = Path(tmp)
            picture = job/"source.f137.mp4"
            ff("-f","lavfi","-i","color=c=black:s=160x90:r=24","-t","1","-c:v","libx264",picture)
            attempts = []

            def runner(*args, cwd=None, capture_stderr=False):
                if args[0] == "ffmpeg":
                    return run(*args)
                attempts.append(args)
                self.assertTrue(capture_stderr)
                self.assertEqual(args[-2:],("--",url))
                if len(attempts) == 1:
                    self.assertIn("--js-runtimes",args)
                    raise self.youtube_audio_error()
                self.assertEqual(args[args.index("-f")+1],"ba[ext=m4a]/ba")
                self.assertEqual(args[args.index("--js-runtimes")+1],"node")
                ff("-f","lavfi","-i","anullsrc=r=44100:cl=mono","-t","1","-c:a","aac",cwd/"audio.m4a")
                return json.dumps({"id": "testCase001"})

            with patch("adverts.YOUTUBE_PREVIEW_CACHE",job):
                self.assertTrue(adverts.youtube(url,runner,job)["audio_retry"])
            self.assertEqual(len(attempts),2)
            self.assertTrue(picture.is_file())
            streams=probe(job/"source.mp4")["streams"]
            self.assertEqual({s["codec_type"] for s in streams},{"video","audio"})

    def test_youtube_retry_requires_audio_failure_on_accessible_video(self):
        import adverts

        video = "testCase001"
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp)
            self.assertIsNone(adverts.youtube_audio_failure(self.youtube_audio_error(), job, video))
            (job/"source.f137.mp4").write_bytes(b"video")
            self.assertIsNone(adverts.youtube_audio_failure(self.youtube_audio_error("needs_auth"), job, video))
            self.assertIsNone(adverts.youtube_audio_failure(self.youtube_audio_error(status=404), job, video))
            (job/"source.f140.m4a").write_bytes(b"audio")
            self.assertIsNone(adverts.youtube_audio_failure(self.youtube_audio_error(), job, video))

    def test_youtube_cached_picture_downloads_m4a_directly(self):
        import adverts
        from timeline import probe

        configure_tools()
        video = "testCase002"
        url = "https://www.youtube.com/watch?v="+video
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = root/"job"
            job.mkdir()
            picture = root/f"{video}-visual-review"/"visual.mp4"
            picture.parent.mkdir()
            ff("-f","lavfi","-i","color=c=black:s=160x90:r=24","-t","1","-c:v","libx264",picture)
            original = picture.read_bytes()
            attempts = []

            def runner(*args, cwd=None, capture_stderr=False):
                if args[0] == "ffmpeg":
                    return run(*args)
                attempts.append(args)
                self.assertTrue(capture_stderr)
                self.assertEqual(args[args.index("-f")+1],"ba[ext=m4a]/ba")
                self.assertEqual(args[-2:],("--",url))
                ff("-f","lavfi","-i","anullsrc=r=44100:cl=mono","-t","1","-c:a","aac",cwd/"audio.m4a")
                return json.dumps({"id":video})

            with patch("adverts.YOUTUBE_PREVIEW_CACHE",root):
                meta = adverts.youtube(url,runner,job)
            self.assertEqual(len(attempts),1)
            self.assertTrue(meta["picture_reused"])
            self.assertEqual(meta["audio_format"],"m4a")
            self.assertNotIn("audio_retry",meta)
            self.assertEqual(picture.read_bytes(),original)
            streams = probe(job/"source.mp4")["streams"]
            self.assertEqual({s["codec_type"] for s in streams},{"video","audio"})

    def test_youtube_mismatched_picture_falls_back_to_normal_download(self):
        import adverts

        configure_tools()
        video = "testCase002"
        url = "https://www.youtube.com/watch?v="+video
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = root/"job"
            job.mkdir()
            picture = root/f"{video}-visual-review"/"visual.mp4"
            picture.parent.mkdir()
            ff("-f","lavfi","-i","color=c=black:s=160x90:r=24","-t","1","-c:v","libx264",picture)
            selectors = []

            def runner(*args, cwd=None, capture_stderr=False):
                selector = args[args.index("-f")+1]
                selectors.append(selector)
                if selector == adverts.YOUTUBE_AUDIO:
                    ff("-f","lavfi","-i","anullsrc=r=44100:cl=mono","-t","3","-c:a","aac",cwd/"audio.m4a")
                else:
                    self.assertFalse((job/"source.mp4").exists())
                    self.assertIs(cwd,job)
                return json.dumps({"id":video})

            with patch("adverts.YOUTUBE_PREVIEW_CACHE",root):
                meta = adverts.youtube(url,runner,job,height=720)
            self.assertEqual(selectors,[adverts.YOUTUBE_AUDIO,
                                       "bv[height<=720]+ba[ext=m4a]/bv[height<=720]+ba/b[height<=720]"])
            self.assertNotIn("picture_reused",meta)

    def test_douyin_app_text(self):
        self.assertEqual(parse_source("发给你 https://v.douyin.com/Ab-23_/ 复制打开抖音！"),
                         ("douyin","https://v.douyin.com/Ab-23_/"))
        self.assertEqual(parse_source("https://www.iesdouyin.com/share/video/1234567890123456789/?from=x"),
                         ("douyin","https://www.douyin.com/video/1234567890123456789"))

    def test_single_page_only(self):
        for ident in ("av1074402","BV1bK411W797"):
            base="https://www.bilibili.com/video/"+ident
            self.assertEqual(parse_source(base+"/?spm_id_from=abc&p=2&t=3")[1],base+"?p=2")
            self.assertEqual(parse_source(base)[1],base+"?p=1")
        for url in ("https://www.bilibili.com/video/av123?p=0","https://x.yt.example.com/video/av1",
                    "https://v.douyin.com.evil.com/demo/","https://evil.com@b23.tv/demo",
                    "https://www.douyin.com/user/example","https://b23.tv/111 https://b23.tv/222"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                parse_source(url)

    @patch("requests.get")
    def test_redirect_host(self,get):
        r=get.return_value.__enter__.return_value
        r.is_redirect=True
        r.headers={"Location":"https://other.example.com/test"}
        with self.assertRaisesRegex(ValueError,"跨平台"):
            resolve("douyin","https://v.douyin.com/Test/")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        r.headers={"Location":"https://www.bilibili.com/video/BV1bK411W797/?p=4&share=abc"}
        self.assertEqual(resolve("bilibili","https://b23.tv/Test/"),"https://www.bilibili.com/video/BV1bK411W797?p=4")

    def test_parse_data_without_scripts(self):
        v={"aweme_id":"12345","video":{"play_addr":{"url_list":["https://example.com/"]}}}
        data={"loaderData":{"a":None,"b":{"videoInfoRes":{"item_list":[v]}}}}
        html='<script>window._ROUTER_DATA = '+json.dumps(data)+';alert(1)</script>'
        self.assertEqual(public_item(html,"12345"),v)
        with self.assertRaises(ValueError):
            public_item(html,"12346")

    @patch('workflow.transcript',return_value=[[0,1000,"感谢本期赞助商"]])
    @patch('workflow.captions',side_effect=AssertionError)
    @patch('adverts.community',side_effect=AssertionError)
    @patch('timeline.dimensions',return_value=(720,1280,1280))
    @patch('workflow.Media.length',return_value=2000)
    def test_no_cross_platform_requests(self,*mocks):
        with tempfile.TemporaryDirectory() as tmp:
            for platform,source in (("douyin","https://v.douyin.com/demo/"),
                                     ("bilibili","https://www.bilibili.com/video/av12345?p=2")):
                job=Path(tmp)/platform
                job.mkdir()
                (job/"source.mp4").write_bytes(b"source")
                opts=dict(source=source,prompt="去广告",max_height=None,lang="zh",asr="small")
                with patch("platforms.download",return_value=dict(id="12345",platform=platform,source_url=source)) as dl:
                    info=prepare(job,opts,Journal(job))
                    self.assertEqual(info['platform'],platform)
                    self.assertIsNone(info['video_id'])
                    self.assertEqual(info['source_url'],source)
                    self.assertEqual(len(read(job/"ads.json")["candidates"]),1)
                    prepare(job,opts,Journal(job))
                    self.assertEqual(dl.call_count,1)


class BilingualTests(unittest.TestCase):
    def test_all_domains(self):
        self.assertGreaterEqual(len(list(entries(list(DOMAINS)))),144)
        zh=pronunciation('zh',list(DOMAINS))
        en=pronunciation('en',list(DOMAINS))
        self.assertEqual(zh('DLC 和 NPC，Journey to the West，Spirited Away'),
                         '可下载内容 和 非玩家角色，西游记，千与千寻')
        self.assertEqual(en('孙悟空，开放世界，分镜'), 'Sun Wukong，open world，storyboard')
        self.assertEqual(en('NPC'), 'N P C')
        self.assertEqual(zh('NPC_test MyNPC NPC2'), 'NPC_test MyNPC NPC2')
        self.assertEqual(zh('重阳节'), '崇阳节')
        self.assertEqual(zh('action role-playing game'), '动作角色扮演游戏')
        self.assertEqual(pronunciation('zh',[])('DLC 和 NPC'), 'DLC 和 NPC')
        with self.assertRaises(ValueError):
            pronunciation('zh',['../secret'])

    def test_preserve_subtitles_and_overrides(self):
        edit=dict(sha256='a',title='demo',language='en',glossaries=['games','culture'],removed=[],
            chapters=[dict(title='cut',segments=[dict(span=[0,1000],lines=['中秋节',dict(text='NPC',say='guide')])])])
        c=compile_edit(edit,dict(sha256='a',duration_ms=1000))[2][0]
        self.assertEqual(c['segments'][0]['lines'],[['中秋节','Mid-Autumn Festival'],['NPC','guide']])
