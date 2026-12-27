"""Local topic recognition and bilingual terminology memory for MyCut."""
import re
import unicodedata
from pathlib import Path

from jobstate import atomic, exclusive, key
from mycut import ROOT, read, require, parse_srt

DOMAINS=("anime","games","culture","wukong","genshin","journey","threekingdoms",
         "galgame","adult_anime","av_names")
TITLES={
    "games":["游戏实况","游戏解说","游戏攻略","gameplay walkthrough"],
    "anime":["动漫解说","动画解说","动漫盘点","anime review"],
    "culture":["中国文化","中华文化","Chinese culture"],
    "wukong":["黑神话悟空","黑神話悟空","Black Myth Wukong"],
    "genshin":["原神","Genshin Impact","Genshin"],
    "journey":["西游记","西遊記","Journey to the West"],
    "threekingdoms":["三国演义","三國演義","Romance of the Three Kingdoms","Romance of Three Kingdoms"],
    "galgame":["美少女游戏","美少女ゲーム","ギャルゲー","galgame","gal game","galge","视觉小说","visual novel","恋爱模拟游戏"],
    "adult_anime":["18禁动漫","18禁动画","成人动画","成人动漫","成人向动画","成人漫画",
                   "成人向けアニメ","アダルトアニメ","成人向け漫画","adult anime","adult manga",
                   "hentai anime","R18动画","R18动漫","成人OVA","成人向OVA","18禁アニメ","成人向けOVA"],
    "av_names":["AV女优","AV女優","日本成人影片演员","日本成人片演员","AV actress",
                "AV actresses","Japanese adult video actress","JAV actress","JAV actresses"],
}
PRIVATE={"av_names","adult_anime"}
MEMORY=ROOT/"term_memory"
CJK=r"\u3400-\u9fff\u3040-\u30ff"


def validate_domains(names):
    require(isinstance(names,list) and all(n in DOMAINS for n in names),
            "glossaries 只能包含 "+", ".join(DOMAINS))
    return list(dict.fromkeys(names))


def base(name):
    validate_domains([name])
    return read(ROOT/"glossaries"/(name+".json"))


def memory():
    f=MEMORY/"memory.json"
    return read(f) if f.is_file() else {}


def variants(r):
    return [r["zh"],r["en"],*r.get("aliases",[])]


def norm(s):
    return " ".join(unicodedata.normalize("NFKC",s).casefold().split())


def learned(name,records):
    return [{"zh":r["zh"],"en":r["en"],"learned":True}
            for r in records.values() if r["domain"]==name and r["state"]=="approved"]


def expression(text):
    value=norm(text)
    if re.search(f"[{CJK}]",value):
        return re.compile(re.escape(value))
    return re.compile(r"(?<![a-z0-9_])"+re.escape(value)+r"(?![a-z0-9_])")


def title_form(s):
    s=norm(s)
    s=re.sub(r"[\s:·_－—-]+"," ",s)
    return re.sub(rf"(?<=[{CJK}]) +(?=[{CJK}])","",s)


def identify(title, prompt, body):
    """Prefer explicit titles. Repetition of one name never substitutes for distinct anchors."""
    headers=[title_form(t) for t in (title,prompt)]
    source=norm(body)
    text=title_form(body)
    selected=[]
    evidence={}
    for name,names in TITLES.items():
        direct=next((pattern for pattern in names if any(expression(title_form(pattern)).search(h) for h in headers)),None)
        mentions=max(len(expression(title_form(p)).findall(text)) for p in names)
        # Never infer mature categories from a person's name or an isolated mention.
        if name in PRIVATE:
            if direct:
                evidence[name]={"explicit":direct}
                selected.append(name)
            continue
        anchors=[row["zh"] for row in base(name) if row.get("anchor") and
                 any(expression(v).search(source) for v in variants(row))]
        if direct or mentions or anchors:
            evidence[name]=dict(explicit=direct,mentions=mentions,anchors=anchors)
        if direct or mentions>=2 or (mentions and anchors) or len(anchors)>=3:
            selected.append(name)
    # When comparing the adaptation with the book, retain both explicit titles.
    # Otherwise prevent a game guide mentioning the same cast from activating the book.
    for first,second in (("wukong","journey"),("journey","wukong")):
        if first in selected and second in selected and evidence[first]["explicit"] and not evidence[second]["explicit"]:
            selected.remove(second)
    return selected,evidence


def scan(job,info,rows=None):
    if rows is None:
        rows=parse_srt(job/"source.srt") if (job/"source.srt").exists() else []
    meta_file=job/(info.get("platform","youtube")+".json") if info.get("platform","youtube") in ("youtube","douyin","bilibili") else None
    title=Path(info.get("source","")).stem
    if meta_file and meta_file.exists():
        title=read(meta_file).get("title") or title
    body="\n".join([str(m.get("title","")) for m in info.get("markers",[]) if isinstance(m,dict)]+
                   [t for _,_,t in rows])
    prompt=info.get("request") or ""
    selected,evidence=identify(title,prompt,body)
    haystack=norm("\n".join([title,prompt,body]))
    records=memory()
    matches=[]
    for name in selected:
        for row in base(name)+learned(name,records):
            if any(expression(word).search(haystack) for word in variants(row)):
                matches.append(dict(domain=name,zh=row["zh"],en=row["en"]))
    pending=[dict(id=uid,domain=r["domain"],zh=r["zh"],en=r["en"],count=len(r["sources"]))
             for uid,r in records.items() if r["state"]=="pending" and r["domain"] in selected
             and any(expression(word).search(haystack) for word in variants(r))]
    data=dict(domains=selected,evidence=evidence,matches=matches,pending=pending)
    atomic(job/"terminology.json",data)
    info["detected_glossaries"]=selected
    return data


def effective(edit,info):
    auto=edit.get("auto_glossaries",True)
    require(type(auto) is bool,"auto_glossaries 必须为布尔值")
    explicit=validate_domains(edit.get("glossaries",[]))
    inferred=validate_domains(info.get("detected_glossaries",[])) if auto else []
    return list(dict.fromkeys(inferred+explicit))


def term_pair(zh,en):
    require(isinstance(zh,str) and isinstance(en,str),"译名必须为文本")
    zh,en=zh.strip(),en.strip()
    require(re.fullmatch(rf"[{CJK}][{CJK}A-Za-z0-9·：\-]{{1,27}}",zh)
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9 '’.,:\-]{1,79}",en),"请检查中英术语长度与标点")
    return zh,en


PAIR=re.compile(rf"(?<![{CJK}])([{CJK}]{{2,16}})\s*[（(]([A-Za-z][A-Za-z0-9 '’.\-]{{1,55}})[）)]")
REVERSE=re.compile(rf"(?<![A-Za-z])([A-Z][A-Za-z0-9'’.-]*(?: [A-Z][A-Za-z0-9'’.-]*){{0,5}})\s*[（(]([{CJK}]{{2,16}})[）)]")


def bilingual(rows):
    for start,_,text in rows:
        for pattern in (PAIR,REVERSE):
            for m in pattern.finditer(text):
                zh,en=m.groups() if pattern==PAIR else m.groups()[::-1]
                try:
                    yield (*term_pair(zh,en),start)
                except ValueError:
                    continue


def used_domains(edit,info):
    default=effective(edit,info)
    chapters=edit.get("chapters",[])
    return list(dict.fromkeys(n for c in chapters for n in
                validate_domains(c.get("glossaries",default)))) if chapters else default


def validate_terms(edit,info):
    names=used_domains(edit,info)
    proposals=edit.get("new_terms",[])
    require(isinstance(proposals,list) and len(proposals)<=200,"new_terms 应为至多 200 条的数组")
    for row in proposals:
        require(isinstance(row,dict) and row.get("domain") in names and row["domain"]!="av_names",
                "候选词必须指定已启用的词库，人物艺名只接受人工维护")
        term_pair(row.get("zh"),row.get("en"))


def matches_known(row,known):
    return any(norm(row["zh"])==norm(k["zh"]) and norm(row["en"])==norm(k["en"]) for k in known)


def conflict(row,other):
    return bool({norm(row["zh"]),norm(row["en"])} & {norm(s) for s in variants(other)})


def merge(store,items,source):
    # Never count one source twice, even when it is re-downloaded or rendered again.
    touched=set()
    builtins={}
    for name,zh,en,editor in items:
        if name not in builtins:
            builtins[name]=base(name)
        known=builtins[name]
        candidate=dict(domain=name,zh=zh,en=en)
        if matches_known(candidate,known):
            continue
        uid=key(name,norm(zh),norm(en))[:16]
        r=store.setdefault(uid,dict(**candidate,state="pending",sources=[],editor_sources=[]))
        if source not in r["sources"]:
            r["sources"].append(source)
        if editor and source not in r["editor_sources"]:
            r["editor_sources"].append(source)
        touched.add(uid)
    for uid in sorted(touched):
        r=store[uid]
        if r["state"]!="pending":
            continue
        others=[x for k,x in store.items() if k!=uid and x["domain"]==r["domain"] and x["state"]!="rejected"]
        r["conflict"]=any(conflict(r,x) for x in builtins[r["domain"]]+others)
        if (r["domain"] not in PRIVATE and not r["conflict"] and len(r["editor_sources"])>=2):
            r["state"]="approved"
    return sorted(touched)


def accumulate(job,info,edit):
    validate_terms(edit,info)
    names=used_domains(edit,info)
    if not names:
        return
    rows=parse_srt(job/"source.srt") if (job/"source.srt").exists() else []
    text=norm("\n".join(t for _,_,t in rows))
    items=[]
    eligible=[n for n in names if n not in PRIVATE and n not in ("anime","games","culture")]
    if not eligible and not any(n in PRIVATE for n in names):
        eligible=names
    if len(eligible)==1 and not PRIVATE.intersection(names):
        items.extend((eligible[0],z,e,False) for z,e,_ in bilingual(rows))
    default=effective(edit,info)
    scripts={}
    for row in edit.get("new_terms",[]):
        domain=row["domain"]
        if domain not in scripts:
            scripts[domain]=norm("\n".join(phrase if isinstance(phrase,str) else phrase["text"]
                for c in edit["chapters"] if domain in c.get("glossaries",default)
                for seg in c["segments"] for phrase in seg.get("lines",[])))
        script=scripts[domain]
        z,e=term_pair(row["zh"],row["en"])
        # Only editor-confirmed pairs grounded in the source and the actual final script count.
        grounded=((expression(z).search(text) and expression(e).search(script)) or
                  (expression(e).search(text) and expression(z).search(script)))
        items.append((row["domain"],z,e,bool(grounded)))
    media=info.get("media_id") or info.get("video_id")
    source=key(info.get("platform"),media) if media else info["sha256"]
    if items:
        MEMORY.mkdir(parents=True,exist_ok=True)
        with exclusive(MEMORY):
            data=memory()
            ids=merge(data,items,source)
            atomic(MEMORY/"memory.json",data)
        results=[dict(id=i,domain=data[i]["domain"],zh=data[i]["zh"],en=data[i]["en"],
                      state=data[i]["state"],count=len(data[i]["sources"])) for i in ids]
    else:
        results=[]
    atomic(job/"term-results.json",dict(domains=names,terms=results))


def command(args):
    if args.action=="scan":
        require(args.item,"请指定任务目录")
        job=Path(args.item)
        result=scan(job,read(job/"source.json"))
        print("识别结果",result["domains"],"匹配",len(result["matches"]),job/"terminology.json")
        return
    if args.action in ("pending","approved","rejected"):
        for uid,r in memory().items():
            if r["state"]==args.action:
                print(uid,r["domain"],r["zh"],r["en"],len(r["sources"]))
        return
    MEMORY.mkdir(parents=True,exist_ok=True)
    with exclusive(MEMORY):
        store=memory()
        require(args.item in store,"未找到候选编号")
        row=store[args.item]
        if args.action=="approve":
            known=base(row["domain"])+learned(row["domain"],{k:v for k,v in store.items() if k!=args.item})
            require(not any(conflict(row,k) for k in known),"与已生效词条冲突，不能覆盖")
        row["state"]="approved" if args.action=="approve" else "rejected"
        atomic(MEMORY/"memory.json",store)
        print(args.item,row["state"])
