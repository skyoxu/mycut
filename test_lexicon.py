import argparse
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import lexicon
from edition import compile_edit, pronunciation, entries, DOMAINS
from mycut import read, save_srt, write


class LexiconTest(unittest.TestCase):
    def setUp(self):
        env=tempfile.TemporaryDirectory()
        self.addCleanup(env.cleanup)
        self.root=Path(env.name)
        store=patch.object(lexicon,"MEMORY",self.root/"memory")
        store.start()
        self.addCleanup(store.stop)

    def test_sources(self):
        for title,name in [("黑神話：悟空","wukong"),("原神角色","genshin"),
                           ("Journey to the West","journey"),("三國演義","threekingdoms"),
                           ("GALGAME 实况","galgame"),("18禁アニメ","adult_anime"),("AV女優","av_names")]:
            self.assertIn(name,lexicon.identify(title,"","")[0])
        self.assertEqual(lexicon.identify("孙悟空","","孙悟空，猪八戒，花果山"*20)[0],[])
        self.assertEqual(lexicon.identify("别名","","派蒙与钟离到达璃月")[0],["genshin"])
        self.assertEqual(lexicon.identify("三上悠亚","","Yua Mikami, 苍井空, AV女优")[0],[])
        self.assertEqual(lexicon.identify("黑神话悟空","","西游记西游记，白龙马和唐僧")[0],["wukong"])
        self.assertEqual(set(lexicon.identify("黑神话悟空与西游记","","")[0]),{"journey","wukong"})

    def test_dictionary(self):
        self.assertGreaterEqual(len(list(entries(list(DOMAINS)))),438)
        self.assertEqual(pronunciation("zh",["galgame"])("press a key / Key社"),"press a key / 键社")
        self.assertEqual(pronunciation("zh",["genshin"])("Xingqiu / Paimon"),"星秋 / 派蒙")
        self.assertEqual(pronunciation("en",["av_names"])("三上悠亜"),"Yua Mikami")
        self.assertEqual(pronunciation("zh",["galgame"])("共通ルート"),"共通线")
        self.assertEqual(pronunciation("en",["adult_anime"])("成人向けアニメ"),"Japanese adult animation")
        self.assertEqual(pronunciation("zh",["threekingdoms"])("Liu Bei and Liu Shan"),"刘备 and 刘善")
        self.assertEqual(pronunciation("en",["journey"])("三打白骨精"),"Three Battles with the White Bone Demon")
        with self.assertRaises(ValueError):
            list(entries(["../../outside"]))

    def test_overrides(self):
        info=dict(sha256="x",duration_ms=5000,detected_glossaries=["wukong"])
        edit=dict(sha256="x",title="剪辑",language="en",removed=[],chapters=[
            dict(title="选段",segments=[dict(span=[0,5000],lines=["金箍棒"])])])
        def spoken():
            return compile_edit(edit,info)[2][0]["segments"][0]["lines"][0]
        self.assertEqual(spoken(),["金箍棒","Jingubang"])
        edit["chapters"][0]["glossaries"]=["journey"]
        self.assertEqual(spoken(),["金箍棒","Ruyi Jingu Bang"])
        del edit["chapters"][0]["glossaries"]
        edit["auto_glossaries"]=False
        self.assertEqual(spoken(),["金箍棒","金箍棒"])

    def test_scanning_repeated_sources_and_approval(self):
        job=self.root
        info=dict(source="x.mp4",platform="bilibili",media_id="BVexample",sha256="source1")
        write(job/"bilibili.json",{"title":"原神攻略"})
        save_srt(job/"source.srt",[[0,1000,"派蒙"],[1100,3000,"测试秘境（Trial Domain）"]])
        result=lexicon.scan(job,info)
        self.assertIn("genshin",result["domains"])
        self.assertTrue(any(x["en"]=="Paimon" for x in result["matches"]))
        edit=dict(chapters=[dict(segments=[dict(lines=["Trial Domain"])])],
                  new_terms=[dict(domain="genshin",zh="测试秘境",en="Trial Domain")])
        for _ in range(2):
            lexicon.accumulate(job,info,edit)
        row=read(job/"term-results.json")["terms"][0]
        self.assertEqual((row["count"],row["state"]),(1,"pending"))
        self.assertEqual(lexicon.scan(job,info)["pending"][0]["id"],row["id"])
        self.assertEqual(pronunciation("en",["genshin"])("测试秘境"),"测试秘境")
        info.update(media_id="BVexample2",sha256="source2")
        lexicon.accumulate(job,info,edit)
        self.assertEqual(lexicon.scan(job,info)["pending"],[])
        self.assertEqual(pronunciation("en",["genshin"])("测试秘境"),"Trial Domain")
        self.assertEqual(pronunciation("en",["wukong"])("测试秘境"),"测试秘境")
        lexicon.command(argparse.Namespace(action="reject",item=row["id"]))
        self.assertEqual(pronunciation("en",["genshin"])("测试秘境"),"测试秘境")

    def test_chapter_isolation(self):
        save_srt(self.root/"source.srt",[[0,2000,"星海（Star Sea）"]])
        edit=dict(chapters=[dict(glossaries=["genshin"],segments=[]),
                            dict(glossaries=["av_names"],segments=[dict(lines=["Star Sea"])])])
        lexicon.accumulate(self.root,dict(sha256="1"),edit)
        self.assertEqual(read(self.root/"term-results.json")["terms"],[])
        edit["new_terms"]=[dict(domain="genshin",zh="星海",en="Star Sea")]
        lexicon.accumulate(self.root,dict(sha256="2"),edit)
        self.assertEqual(next(iter(lexicon.memory().values()))["editor_sources"],[])

    def test_conflicts_and_untrusted_pairs(self):
        data={}
        for src in ("a","b","c"):
            lexicon.merge(data,[("genshin","新地点","New Place",False),
                         ("genshin","派蒙","Other Name",True),
                         ("genshin","测试名称","Example One",True),
                         ("genshin","测试名称","Example Two",True),
                         ("adult_anime","测试术语","Demo Label",True)],src)
        self.assertTrue(all(x["state"]=="pending" for x in data.values()))
        self.assertRaises(ValueError,lexicon.validate_terms,dict(glossaries=["av_names"],
            new_terms=[dict(domain="av_names",zh="测试",en="Test")]),{})
        with self.assertRaises(ValueError):
            lexicon.term_pair("测试","<script>alert(1)</script>")

    def test_only_paired_subtitles_stay_pending(self):
        self.assertEqual(list(lexicon.bilingual([(1,10,"星海（Star Sea）"),(11,20,"Red Tide (赤潮)")])),
                         [("星海","Star Sea",1),("赤潮","Red Tide",11)])
        save_srt(self.root/"source.srt",[[0,2000,"星海（Star Sea）"]])
        for n in range(3):
            lexicon.accumulate(self.root,dict(sha256=str(n)),dict(glossaries=["genshin"],chapters=[]))
        item=read(self.root/"term-results.json")["terms"][0]
        self.assertEqual(item["state"],"pending")
        self.assertEqual(item["count"],3)
        lexicon.command(argparse.Namespace(action="approve",item=item["id"]))
        self.assertEqual(pronunciation("en",["genshin"])("星海"),"Star Sea")
