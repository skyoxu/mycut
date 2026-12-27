# MyCut 中英文词库

处理视频时照常给出素材和剪辑要求即可。可以直接写“按《西游记》小说的译名翻译，游戏画面部分用《黑神话：悟空》的译名”。下表列出首批词库。数量按中英词条计算，别名不另计。

| 词库 | 编号 | 首批条数 | 收录范围与核对参考 |
|---|---|---:|---|
| [黑神话：悟空](wukong.json) | wukong | 48 | 主角、首领、章节地点、法术与道具。[PlayStation 游戏介绍](https://www.playstation.com/en-us/games/black-myth-wukong/)、[土地庙位置](https://progameguides.com/black-myth-wukong/all-keepers-shrine-locations-black-myth-wukong/)、[首领索引](https://www.dexerto.com/gaming/all-bosses-in-black-myth-wukong-where-to-find-them-2871150/) |
| [原神](genshin.json) | genshin | 54 | 角色、区域、组织、资源及玩法。[英文角色页](https://genshin.hoyoverse.com/m/en/character/mondstadt)、[官方资讯](https://genshin.hoyoverse.com/m/en/news/detail/11605) |
| [西游记](journey.json) | journey | 43 | 人物别称、法宝、地名与故事。[人物索引](https://en.wikipedia.org/wiki/List_of_Journey_to_the_West_characters) |
| [三国演义](threekingdoms.json) | threekingdoms | 47 | 人物、字号、战役、兵器及典故。[人物索引](https://sanguoyanyi.org/characters/) |
| [Galgame 与视觉小说](galgame.json) | galgame | 55 | 作品、厂商、路线、结局、演出、存读档和汉化。[术语索引](https://galgameinfowiki.github.io/glossary.html)、[作品英文页](https://store.steampowered.com/app/412830/?l=english) |
| [日本成人动漫](adult_anime.json) | adult_anime | 37 | 年龄分级、发行、制作、版本、部分片名和厂牌。[动画术语](https://en.wikipedia.org/wiki/Glossary_of_anime_and_manga)、[片名一](https://en.wikipedia.org/wiki/Cream_Lemon)、[片名二](https://en.wikipedia.org/wiki/Urotsukid%C5%8Dji)、[Green Bunny](https://en.wikipedia.org/wiki/List_of_titles_by_Green_Bunny)、[Pink Pineapple](https://en.wikipedia.org/wiki/List_of_titles_by_Pink_Pineapple) |
| [日本 AV 女优公开艺名](av_names.json) | av_names | 10 | 简体、日文、罗马字及常用写法。公开参考列于下方 |
| [动漫](anime.json)、[游戏](games.json)、[中国文化](culture.json) | anime、games、culture | 144 | 通用词，按语境与作品库搭配 |

公开艺名参考包括[苍井空](https://en.wikipedia.org/wiki/Sola_Aoi)、[小泽玛利亚](https://en.wikipedia.org/wiki/Maria_Ozawa)、[三上悠亚](https://en.wikipedia.org/wiki/Yua_Mikami)、[波多野结衣](https://en.wikipedia.org/wiki/Yui_Hatano)、[吉泽明步](https://en.wikipedia.org/wiki/Akiho_Yoshizawa)、[明日花绮罗](https://en.wikipedia.org/wiki/Kirara_Asuka)、[冲田杏梨](https://en.wikipedia.org/wiki/Anri_Okita)、[饭岛爱](https://en.wikipedia.org/wiki/Ai_Iijima)、[原纱央莉](https://en.wikipedia.org/wiki/Saori_Hara)及[柚木蒂娜](https://en.wikipedia.org/wiki/Tina_Yuzuki)。仅用于字幕和读音对照，按公开艺名维护，不采集私人身份资料。

上述资料用于核对部分名称。英文栏兼有官方用名、常见译名、拼音和编辑译法。遇到指定译本、地区版本或游戏内术语，以当前素材和用户要求为准。

## 识别与使用

- 标题、文件名或剪辑要求明确点名时直接选用。其余情况检查章节名和字幕。作品名重复出现、作品名与一个专属词同时出现，或命中三个不同专属词，都可触发。重复说同一个人名只计一个线索。单独说“孙悟空”不足以区分游戏和小说。
- 成人专题仅在标题、文件名或需求明确提到相关类别，或编辑指定词库时启用。单独出现姓名不会触发。识别依据来自文字，不做人脸或声纹识别。
- 任务目录的 terminology.json 中，domains 是自动选择的词库，evidence 列出依据，matches 列出已命中的译名，pending 仅供复核。编辑用这些信息统一显示字幕。配音单独处理读法，例如字幕“行秋”可以读成“星秋”。
- edit.json 根部的 glossaries 可补充领域。设置 "auto_glossaries": false 后只用手动指定项。单章可用 "glossaries": ["journey"] 单独选小说词库，另一章用 "glossaries": ["wukong"] 选游戏词库。同章同词不同义时为具体句子填写 text 和 say。
- 新增基础词条时在对应 JSON 数组填写 zh、en，可加 aliases、zh_say、en_say。anchor 只用于有辨识力的词。context_only 数组可列出容易误替换的拼写，这些写法允许查询，配音不自动替换。新增独立作品库还需在 lexicon.py 的 DOMAINS 和 TITLES 登记编号及识别名称。

## 持续积累

1. 交付通过后，单一明确领域的字幕中形如“中文名（English Name）”的词对可进入候选。混有成人专题时关闭这类自动摘录。编辑把核实过的新译名写在 edit.json 的 new_terms 中，每项含 domain、zh、en。
2. 本地 term_memory/memory.json 按词库保存新词及来源标识。线上按平台和视频编号去重，本地按文件内容去重。任务的 term-results.json 记录本次涉及的候选和状态。
3. 普通词条在两个不同来源均由编辑确认、原字幕和对应章节成稿中分别出现中英文、且与同库已有译名及别名无冲突时自动生效。单纯出现双语括注不会自动生效。冲突词保留待核对，内置词不会被覆盖。成人动漫候选需另行确认，公开艺名库只手工维护。
4. 同一素材跨平台转载或重新编码后可能被计为不同来源。出现误译时可用 reject 停止以后复用，已交付文件保持原样。

日常处理无须执行以下命令。检查词库时可使用这些命令，把“任务目录”和“候选编号”换成相应值。

~~~powershell
.\mycut.cmd glossary 行秋
.\mycut.cmd terms scan "任务目录"
.\mycut.cmd terms pending
.\mycut.cmd terms approved
.\mycut.cmd terms rejected
.\mycut.cmd terms approve 候选编号
.\mycut.cmd terms reject 候选编号
~~~
