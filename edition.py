"""Validate editorial decisions before starting expensive work."""
import re
from mycut import ROOT, read, require, validate
from local_audio import DEFAULT_SPEAKER
import moss_tts

from lexicon import DOMAINS, effective, validate_terms, validate_domains, learned, memory


def entries(domains):
    records=memory()
    for name in validate_domains(domains):
        for row in read(ROOT/"glossaries"/(name+".json"))+learned(name,records):
            require(row["zh"].strip() and row["en"].strip(),"双语词条缺少译名")
            aliases=row.get("aliases",[])
            require(isinstance(aliases,list) and all(isinstance(s,str) and s.strip() for s in aliases),
                    "aliases 应为非空字符串组成的数组")
            yield name,row


def pronunciation(lang,domains):
    data=read(ROOT/"pronunciation.json") if lang=="zh" else {"terms":{},"phrases":{}}
    for _,row in entries(domains):
        if lang=="original":
            continue
        spoken=row.get(lang+"_say",row[lang])
        for word in (row["zh"],row["en"],*row.get("aliases",[])):
            if word in row.get("context_only",[]):
                continue
            group="terms" if re.match("[a-zA-Z0-9_]",word) else "phrases"
            data[group][word]=spoken
    return dictionary(data)


def show_glossary(args):
    domains=args.domain or list(DOMAINS)
    for name,row in entries(domains):
        if args.query.casefold() in " ".join([row["zh"],row["en"],*row.get("aliases",[])]).casefold():
            print(name,row["zh"],row["en"],"; ".join(row.get("aliases",[])),
                  row.get("zh_say",row["zh"]),row.get("en_say",row["en"]),sep="\t")


def dictionary(data):
    """One substitution pass. Do not change fragments of English identifiers."""
    rules = {}
    for group in ("phrases", "terms"):
        for word, spoken in data[group].items():
            require(word.strip() and spoken.strip(), "发音词条不能为空")
            pattern = re.escape(word)
            if group == "terms":
                if (" " in word or word.istitle()) and not word.isupper():
                    pattern = "(?i:"+pattern+")"
                pattern = r"(?<![A-Za-z0-9_])" + pattern
                if re.match("[a-zA-Z0-9_]",word[-1]):
                    pattern += r"(?![A-Za-z0-9_])"
            rules[pattern] = (len(word),spoken)
    if not rules:
        return lambda s: s
    pairs = sorted(rules.items(),key=lambda p:p[1][0],reverse=True)
    regex = re.compile("|".join(f"({p})" for p,_ in pairs))
    return lambda text: regex.sub(lambda m:pairs[m.lastindex-1][1][1],text)


def check_end_trims(trims, duration, chapters):
    """Enforce the minimum trims and the sentence boundaries reviewed by the editor."""
    require(isinstance(trims, dict) and trims and trims.keys() <= {"head", "tail"},
            "end_trims 只能填写指定裁切的 head 和 tail")
    for name, (label, index, segment) in {
        "head": ("开场", 0, chapters[0]["segments"][0]),
        "tail": ("片尾", 1, chapters[-1]["segments"][-1]),
    }.items():
        if name not in trims:
            continue
        record = trims[name]
        require(isinstance(record, dict) and record.keys() == {"requested_ms", "cut_ms"},
                f"{label}需要填写 requested_ms 和 cut_ms")
        requested, cut = record["requested_ms"], record["cut_ms"]
        require(type(requested) is int and 0 < requested < duration and
                type(cut) is int and 0 < cut < duration,
                f"{label}裁切量和剪点必须是原片范围内的整数毫秒")
        actual = cut if name == "head" else duration - cut
        require(actual >= requested, f"{label}裁切不能少于用户指定的 {requested} 毫秒")
        require(segment["span"][index] == cut and segment.get("audio_span", segment["span"])[index] == cut,
                f"{label}画面和声音须在复核过的剪点 {cut} 毫秒对齐")


def assign_freezes(items, chapters, plan, duration):
    require(isinstance(items, list), "freeze_spans 必须是列表")
    last = 0
    for item in items:
        require(isinstance(item, dict) and isinstance(item.get("reason"), str)
                and item["reason"].strip(), "定格需注明原因")
        span = item.get("span")
        require(isinstance(span, list) and len(span)==2 and all(type(t) is int for t in span),
                "定格区间须为两个整数毫秒")
        a,b = span
        require(last <= a < b <= duration, "定格区间须有序、不重叠且在原片内")
        require(not any(a < r["span"][1] and b > r["span"][0] for r in plan["removed"]),
                "定格不能与同步剪除区间重叠")
        last = b
    if not items:
        return
    plan["freeze_spans"] = items
    for chapter in chapters:
        segments = chapter["segments"]
        start,end = segments[0]["span"][0],segments[-1]["span"][1]
        spans = [[max(start,a),min(end,b)] for a,b in (r["span"] for r in items)
                 if a < end and b > start]
        if spans:
            require(sum(b-a for a,b in spans) < sum(s["span"][1]-s["span"][0] for s in segments),
                    "整章定格没有正常参考帧，请调整分章")
            chapter["freeze_spans"] = spans


def compile_edit(edit, info):
    import voicestudio as studio
    require(edit["sha256"] == info["sha256"], "剪辑稿与原片不匹配")
    lang = edit.get("language", "original")
    require(lang in ("original","zh","en"), "language 只能是 original/zh/en")
    validate_terms(edit,info)
    active=effective(edit,info)
    pronounce = pronunciation(lang,active)
    opts = dict(language=lang, speaker=edit.get("speaker", DEFAULT_SPEAKER.get(lang)),
                speed=float(edit.get("speed",1.04)), burn=edit.get("burn",True))
    # Requests saved before output sizing was introduced keep their original geometry.
    if "output_height" in edit or "output_height" in info:
        limit = edit.get("output_height",info.get("output_height"))
        require(type(limit) is int and limit in (720,1080,1440,2160), "成片档位应为 720、1080、1440 或 2160")
        opts["output_height"] = limit
    require(.6 <= opts["speed"] <= 1.6 and type(opts["burn"]) is bool, "检查语速与字幕开关")
    require(type(edit.get("reduce_music_center",False)) is bool,"reduce_music_center 必须为布尔值")
    if "replace_caption_px" in edit:
        px=edit["replace_caption_px"]
        require(opts["burn"] and type(px) is int and px>=24 and px%2==0
                and px<=info["video_size"][1]//4, "原字幕覆盖高度须为偶数且不超过画面高度的四分之一")
        opts["replace_caption_px"]=px
    engine=edit.get("voice_engine","auto" if info.get("engine")=="0.5" else "kokoro")
    require("vs_steps" not in edit or engine==studio.TTS, "vs_steps 仅适用于 OmniVoice GGUF")
    require(engine in (studio.TTS, studio.VC) or not any(k in edit for k in ("vs_profile", "vs_speakers", "vs_splitter")),
            "指定 VoiceStudio 音色时需明确选择 voicestudio 或 voicestudio_vc")
    source_lang=info.get("language") or edit.get("source_language")
    import female_translation as ft
    if (source_lang in ("ja","en") and lang=="zh" and engine=="auto"
            and info.get("zh_female_translation")=="anime10"
            and not any(k in edit for k in ("voice_gender","speaker","voice_preset","instruct","seed"))):
        edit = dict(edit, voice_gender="female")
    translation = (lang=="zh" and edit.get("voice_gender")=="female"
                   and source_lang in ("ja","en") and bool(info.get("zh_female_translation")))
    if "translation_voice" in edit:
        require(translation and engine in ("auto","kokoro") and "speaker" not in edit
                and edit["translation_voice"] in ft.VOICES,
                "translation_voice 只用于日英译中女声，可选 anime10、clear、lively 或 steady")
    if lang=="zh" and edit.get("voice_gender")=="female" and info.get("zh_female_translation"):
        require(source_lang in ("zh","ja","en"), "请核对原声，中文女声译配只支持日语 ja 或英语 en")
        if translation:
            require(opts["burn"], "日英译中女声需烧录中文字幕")
            require(any(s.get("lines") for c in edit["chapters"] for s in c["segments"]),
                    "日英译中女声需要中文配音稿 lines")
    # Resolve before selecting TTS. Saved jobs without this default keep their old path.
    if "vc_mode" in edit:
        require(edit["vc_mode"] in ("quality","fast") and engine=="auto" and
                lang=="zh" and edit.get("voice_gender","female")=="female",
                "vc_mode 仅支持中文女声 auto 的 quality 或 fast")
        require(not any(k in edit for k in ("instruct","seed","voice_preset")),
                "直接换声不使用文字配音的语气、种子或预设")
        engine="cosy08" if edit["vc_mode"]=="quality" else "openvoice"
        if engine=="openvoice":
            require(edit.get("vc_style","07")=="07" and edit.get("vc_adaptive",True) is True,
                    "快速模式使用自适应 07")
            opts["vc_mode"]="fast"
    elif (engine=="auto" and info.get("zh_female_vc")=="cosy08" and lang=="zh"
          and source_lang in (None,"","zh") and edit.get("voice_gender")=="female"
          and "speaker" not in edit and not any(s.get("lines") for c in edit["chapters"] for s in c["segments"])):
        engine="cosy08"
    if engine=="cosy08":
        require(lang=="zh" and edit.get("voice_gender","female")=="female"
                and not any(k in edit for k in ("instruct","seed","voice_preset","vc_style","vc_adaptive")),
                "08 仅支持中文女声原声换声，使用固定的 07 参考音色")
    if (engine=="auto" and edit.get("voice_gender")!="female"
            and not any(k in edit for k in ("speaker","voice_preset","instruct","seed"))):
        if (source_lang,lang)==("en","zh"):
            if info.get("en_zh_default")==moss_tts.EN_ZH_DEFAULT:
                engine=moss_tts.ENGINE
            elif info.get("en_zh_default") in ("arthur","musheng04"):
                engine="qwen_cloud"
        elif (source_lang,lang)==("zh","en") and info.get("zh_en_default")=="d13":
            engine="qwen_cloud"
    if engine in (studio.TTS,studio.VC):
        studio.options(edit,opts)
    elif engine=="qwen_cloud" and lang=="en":
        from qwen31_preview import D13, D13_STYLE, VOICES
        require(source_lang=="zh" and edit.get("voice_gender")!="female"
                and edit.get("speaker",VOICES[D13])==VOICES[D13],
                "D13 Brian 仅用于中文译配英文男声，请核对 source_language 和音色设置")
        require(not any(k in edit for k in ("speed","seed","voice_preset")),
                "D13 使用自然语速，省略 speed、seed 和 voice_preset")
        style=edit.get("instruct",D13_STYLE)
        require(isinstance(style,str) and len(style)<=512,"检查 D13 语气指令")
        opts.update(voice_engine=engine,speaker=VOICES[D13],instruct=style,speed=1.)
    elif engine=="qwen_cloud":
        default="musheng04" if info.get("en_zh_default")=="musheng04" else "Arthur"
        speaker=edit.get("speaker",default)
        require(lang=="zh" and speaker in ("Arthur","musheng04") and
                edit.get("voice_gender")!="female","云端中文男声请选择 musheng04 或 Arthur")
        require(not any(k in edit for k in ("instruct","seed","speed","voice_preset")),
                "云端中文男声使用预设语气与语速，省略 speed、instruct、seed 和 voice_preset")
        opts.update(voice_engine=engine,speaker=speaker,speed=1.)
        if speaker=="musheng04":
            from qwen31_preview import DESIGN, DAGON_STYLE, VOICES
            require(bool(VOICES.get(DESIGN)),"缺少暮声定制音色，请恢复本机暮声音色配置后续跑")
            opts["instruct"]=DAGON_STYLE
    elif engine==moss_tts.ENGINE:
        require(lang=="zh" and edit.get("voice_gender")!="female",
                "MOSS 本地男声用于中文配音")
        requested = edit.get("speaker", moss_tts.DEFAULT_SPEAKER)
        require(isinstance(requested,str),"MOSS 音色可选 musheng04、Weiguo 或 Junhao")
        speaker = next((name for name in moss_tts.SPEAKERS if name.casefold()==requested.casefold()),None)
        require(speaker is not None,"MOSS 音色可选 musheng04、Weiguo 或 Junhao")
        require(not any(k in edit for k in ("speed","instruct","seed","voice_preset")),
                "MOSS 使用预设或参考音色，请省略 speed、instruct、seed 和 voice_preset")
        require(moss_tts.ready(),"缺少本地 MOSS-TTS-Nano ONNX，请运行 setup.cmd moss")
        if source_lang == "en":
            opts["moss_review"] = True
        if speaker==moss_tts.DEFAULT_SPEAKER:
            require(moss_tts.REFERENCE.is_file(),"缺少本地暮声参考录音 voices/zh-male-musheng04.wav")
        opts.update(voice_engine=engine,speaker=speaker,speed=1.)
    elif engine=="qwen_cpu":
        from qwen_cpu import ready, SPEAKERS
        require(lang in ("zh","en"),"Qwen3 需要指定 zh 或 en 配音")
        require(ready(),"缺少本地 Qwen3 INT4 模型，请检查 tools/qwen3-custom-int4")
        default_voice = "vivian" if edit.get("voice_gender")=="female" else (
            "uncle_fu" if lang=="zh" else "ryan")
        speaker = edit.get("speaker", default_voice)
        require(speaker in SPEAKERS,"请使用 Qwen3 音色名，例如 uncle_fu")
        require("speed" not in edit, "Qwen3 请在 instruct 中指定语速，省略 speed")
        instruction = edit.get("instruct","")
        seed = edit.get("seed",955)
        require(isinstance(instruction,str) and len(instruction)<=512,"检查 Qwen3 情绪指令")
        require(type(seed) is int and 0<=seed<2**32,"Qwen3 seed 应为非负 32 位整数")
        opts.update(voice_engine="qwen_cpu",speaker=speaker,instruct=instruction,seed=seed,speed=1.)
    elif lang != "original":
        require(type(opts["speaker"]) is int and 0 <= opts["speaker"] <= 102, "检查音色编号")
    plan = dict(sha256=info["sha256"], removed=edit["removed"], chapters=[])
    vc=engine in ("openvoice","cosy08",studio.VC)
    female_zh=lang=="zh" and edit.get("voice_gender")=="female" and "speaker" not in edit
    if "vc_style" in edit:
        from conversion import VOICE_STYLES
        require(vc and edit["vc_style"] in VOICE_STYLES,"vc_style 仅支持 OpenVoice 的 07、clear 或 spark")
    if "vc_adaptive" in edit:
        require(type(edit["vc_adaptive"]) is bool and vc and lang=="zh" and
                edit.get("vc_style","07")=="07","vc_adaptive 只支持中文 OpenVoice 07 的布尔选项")
    if vc:
        require(lang!="original" and info.get("engine")=="0.5" and
                (not source_lang or source_lang==lang),
                "直接换声只用于 0.5 同语种任务")
        require("speed" not in edit and "speaker" not in edit, "VC 使用原语速与参考音色，不设 TTS 参数")
        if engine in ("openvoice","cosy08"):
            opts.update(voice_engine=engine,speaker=None)
        last=0
    chapters = []
    require(edit["title"].strip(), "请填写影片标题")
    for c in edit["chapters"]:
        voice=pronunciation(lang,validate_domains(c["glossaries"])) if "glossaries" in c else pronounce
        chapter = dict(title=c["title"], segments=[], max_speed=float(c.get("max_speed",1.82)))
        require(1 <= chapter["max_speed"] <= 4, "max_speed 应在 1 到 4 之间")
        for s in c["segments"]:
            if "vs_profile" in s:
                require(engine==studio.VC and "vs_speakers" not in edit,
                        "逐段指定音色仅用于手动分人的 VoiceStudio 直接换声")
                studio.profile_id(s["vs_profile"])
            lines = []
            for phrase in s.get("lines", []):
                require(isinstance(s["lines"], list), "lines 应为数组")
                if isinstance(phrase, str):
                    caption, spoken = phrase, voice(phrase)
                else:
                    caption, spoken = phrase["text"], phrase["say"]
                    if caption == spoken:
                        spoken = voice(caption)
                if translation and engine in ("auto","kokoro") and "speaker" not in edit:
                    # Kokoro can vocalize a leading Chinese book-title mark.
                    spoken=spoken.replace("《","").replace("》","")
                require(caption.strip() and spoken.strip(), "字幕或配音为空")
                lines.append([" ".join(caption.split()), " ".join(spoken.split())])
            bed = s.get("bed", "original" if lang=="original" else edit.get("bed","music"))
            require(bed in ("music","force_music","mute","original"), "bed 应为 music/force_music/mute/original")
            if vc:
                require(not lines and bed in ("music","mute","force_music"),"VC 按原音轨转换，不能指定重配台词或原声床")
                start,end=s.get("audio_span",s["span"])
                require(type(start) is int and type(end) is int and last<=start<end<=info["duration_ms"]
                        and end-start>=42,"VC 原声时间段重叠、过短或越界")
                last=end
            else:
                require("audio_span" not in s,"单独的音轨范围仅用于 VC")
                require((lang=="original" and not lines and bed=="original") or
                    (lang!="original" and ((lines and bed!="original") or
                                           (not lines and "bed" in s))), "原声和重配音区间冲突或缺少台词")
            gain = float(s.get("gain", .94 if bed in ("music","force_music") else 1))
            require(0 <= gain <= 2, "检查背景音量")
            chapter["segments"].append(dict(span=s["span"], lines=lines, bed=bed, gain=gain))
            if engine in ("qwen_cloud",moss_tts.ENGINE,studio.TTS) and lines:
                # Preserve connected speech across subtitle breaks, within one shot.
                if lang=="en":
                    text=" ".join(v for _,v in lines)
                else:
                    text="".join(v if i==len(lines)-1 or v[-1] in "。？！…，；：、.!?,;:" else v+"，"
                                 for i,(_,v) in enumerate(lines))
                require(len(text)<=600,"配音单段台词超过 600 个字符，请在句间拆段")
                chapter["segments"][-1]["narration"]=text
            if vc:
                chapter["segments"][-1]["audio_span"]=[start,end]
                if engine==studio.VC:
                    chapter["segments"][-1]["vs_profile"]=s.get("vs_profile",opts["speaker"])
        chapters.append(chapter)
        plan["chapters"].append({"title":c["title"], "keep":[s["span"] for s in chapter["segments"]]})
    validate(plan, info)
    assign_freezes(edit.get("freeze_spans", []), chapters, plan, info["duration_ms"])
    if "end_trims" in edit:
        check_end_trims(edit["end_trims"], info["duration_ms"], chapters)
    if lang!="original" and not vc:
        from narration import fast_voice_ready
        if female_zh and engine in ("auto","kokoro"):
            engine="kokoro"
            if translation:
                name=edit.get("translation_voice",info["zh_female_translation"])
                require(name in ft.VOICES,"未知的译配女声")
                opts.update(voice_engine=engine,speaker=ft.VOICES[name][0],
                            translation_voice=name,speed=float(edit.get("speed",1.10)))
                if name=="anime10":
                    mode=edit.get("anime10_mix",info.get("anime10_mix","source"))
                    require(mode in ("keys","source"),"anime10_mix 可选 keys 或 source")
                    if mode=="keys" and not edit.get("continuous_music"):
                        opts["keyboard_mix"]="C-v1"
                        for chapter in chapters:
                            for seg in chapter["segments"]:
                                if seg["bed"]=="music":
                                    seg["bed"]="keys"
            else:
                import female07
                opts.update(speaker=female07.SPEAKER,female_profile=female07.VERSION)
        require(engine in ("auto","kokoro","vits","qwen_cpu","qwen_cloud",moss_tts.ENGINE,studio.TTS),
                "voice_engine 可选 auto、kokoro、vits、qwen_cpu、qwen_cloud、moss、openvoice、cosy08、voicestudio 或 voicestudio_vc")
        compatible=lang=="zh" and all(not re.search("[a-zA-Z]",v) for c in chapters
                   for s in c["segments"] for _,v in s["lines"])
        if engine=="auto":
            engine="vits" if compatible and "speaker" not in edit and fast_voice_ready() else "kokoro"
        if engine=="vits":
            require(compatible and fast_voice_ready(),"快速男声仅支持纯中文读稿，检查工具文件或改用 kokoro")
            opts["speaker"]=edit.get("speaker",4)
            require(0<=opts["speaker"]<=4,"VITS 音色范围 0 至 4")
            opts["voice_engine"]="vits"
    if edit.get("voice_preset") == "mystery":
        require(opts.get("voice_engine")=="vits" and opts["speaker"]==1,
                "悬疑旁白需指定 VITS 中文男声 1")
        opts["voice_preset"]="mystery"
    if edit.get("subtitle_layout") == "overlay":
        require(opts["burn"] and not opts.get("replace_caption_px"), "画内字幕与覆盖旧字幕栏不能同时使用")
        opts["subtitle_layout"]="overlay"
    if "caption_box" in edit:
        box=edit["caption_box"]
        require(opts.get("subtitle_layout")=="overlay" and isinstance(box,list) and len(box)==4
                and all(type(x) is int for x in box), "caption_box 需使用 overlay 和成片像素 [x,y,w,h]")
        opts["caption_box"]=box
    if "caption_credit" in edit:
        credit=edit["caption_credit"]
        require("caption_box" in opts and isinstance(credit,list) and len(credit) in (0,2)
                and all(isinstance(t,str) and t.strip() for t in credit),
                "caption_credit 需指定字幕框，支持两行署名或空列表")
        opts["caption_credit"]=credit
    if "logo_mask" in edit:
        mask=edit["logo_mask"]
        require(isinstance(mask,dict) and isinstance(mask.get("file"),str)
                and re.fullmatch(r"[A-Za-z0-9_-]+\.png",mask["file"]),
                "logo_mask.file 需为任务目录中的 PNG 文件名")
        spans=mask.get("spans")
        require(isinstance(spans,list) and spans,"logo_mask.spans 需指定原片时间区间")
        previous=0
        for s in spans:
            require(isinstance(s,list) and len(s)==2 and all(type(v) is int for v in s)
                    and previous<=s[0]<s[1]<=info["duration_ms"],
                    "logo_mask.spans 需使用按序且互不重叠的原片毫秒区间")
            previous=s[1]
        opts["logo_mask"]=mask
    require(type(edit.get("continuous_music",False)) is bool, "continuous_music 必须为布尔值")
    if edit.get("continuous_music"):
        require(info.get("engine")=="0.5" and all(s["bed"]=="music" for c in chapters for s in c["segments"]),
                "连续回混需要 0.5 任务，且所有片段均使用 music")
    if "music_tempo" in edit:
        require(edit.get("continuous_music") and type(edit["music_tempo"]) in (float,int)
                and .5 <= edit["music_tempo"] <= 2,
                "music_tempo 需启用连续回混，取值为 0.5 到 2")
    return plan, opts, chapters
