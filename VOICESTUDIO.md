# MyCut 的本地 VoiceStudio 选项

原有任务不需要安装 VoiceStudio。新任务只有明确选择下面的引擎才启用。[默认中文同语种女声](README.md#中文女声换声)直接使用本地 CosyVoice 3 ONNX INT8 四步（08，07 参考音色），快速模式使用自适应 OpenVoice 07，这两种模式都无需启动 VoiceStudio，英译中男声使用本地 MOSS 暮声 04。

| 需要 | voice_engine | 输入 |
| --- | --- | --- |
| 保留原语种、节奏、停顿和情绪的直接换声 | `voicestudio_vc` | 0.5 任务的原人声、音色 ID 和校对过的 `vc.srt` |
| 翻译、改稿、克隆或设计声音 | `voicestudio` | 中文或英文 `lines`，以及音色 ID 或声音设计标签 |

## 启动与检查

1. 使用独立环境的 [VoiceStudio](https://github.com/debpalash/VoiceStudio)。MyCut 通过本机 HTTP 接口调用它，不在 MyCut 的 Python 环境内导入 VoiceStudio。对接版本为 [0.6.4-beta.2 源码](https://github.com/debpalash/VoiceStudio/tree/7853ed89d7041890dd1eb0436e6349fa8802b9a3)。旧版可能没有直接换声、许可状态或分人接口。
2. 可以启动 VoiceStudio 桌面端。另一种方式是针对已独立部署到 `tools/voicestudio` 的源码环境，在项目根目录运行 `mycut.cmd voicestudio serve` 并保留该窗口。它使用该目录下的 `.venv`、`.data`、`.hf`，以及可选的 `.pack/bin` 原生运行文件。桌面版与独立环境的音色库各自独立。只启动其中一个实例。
3. 用 VoiceStudio 模型目录安装 CosyVoice 3 的独立引擎。直接换声要求支持 [Keep my delivery](https://github.com/debpalash/VoiceStudio/blob/main/backend/api/routers/voice_convert.py)。OmniVoice 选用 [GGUF 引擎](https://github.com/debpalash/VoiceStudio/blob/main/docs/engines/omnivoice-gguf.md)，检查 Windows 原生运行文件与配套的模型和分词器。请先核对 [上游模型许可说明](https://github.com/debpalash/VoiceStudio/blob/main/LICENSE-NOTICE.md)。VoiceStudio 把 OmniVoice GGUF 标为非商业用途。MyCut 不代为接受模型条款。
4. 运行以下命令检查服务与音色。预检只检查接口和安装状态，实际模型加载以一次成功试听为准。

```powershell
.\mycut.cmd doctor
.\mycut.cmd voicestudio status
.\mycut.cmd voicestudio profiles
```

默认只直连 `127.0.0.1:3900`，不使用代理，不跟随重定向。可在项目根创建不入库的 `voicestudio.local.json`，内容例如 `{"port":3900,"timeout":1800,"revision":"1"}`。需要本机密钥时用环境变量 `MYCUT_VOICESTUDIO_KEY` 或该文件的 `api_key` 字段。优先使用环境变量。配置文件中的密钥是明文。不要将密钥写入任务或命令行。服务停止或模型不可用时，不自动切换到云端。

## 登记参考与单独试听

准备一段自己有权使用的 2 至 25 秒清晰干声和逐字对应的文字。登记会在本地 VoiceStudio 保存音色，重复运行会新建音色。使用返回的 ID 代替下面的 `PROFILE_ID`。07 是 MyCut 试听编号，使用同一份参考录音也不保证输出音色与自适应 07 完全相同。

```powershell
.\mycut.cmd voicestudio register voices\reference.wav --name MyVoice --text "这段文字应与录音逐字一致。"
.\mycut.cmd voicestudio convert voices\source.wav --profile PROFILE_ID --out jobs\试听\直接换声.wav
.\mycut.cmd voicestudio sample --profile PROFILE_ID --text "请听这段中文配音。" --out jobs\试听\参考音色.wav
.\mycut.cmd voicestudio sample --instruct "female, young adult, high pitch" --seed 42 --text "请听这段中文配音。" --out jobs\试听\设计音色.wav
```

`convert` 用于 0.5 至 90 秒的干声。正式任务会先分离原片人声。`sample` 使用 OmniVoice GGUF。两者只写新的 WAV，在终端打印音频时长、实际耗时与耗时除以音频时长的比值 RTF。默认语言为中文，英文加 `--lang en`。首次请求可能包含模型加载时间。VoiceStudio 的本地历史可能另存换声结果，请按需管理磁盘空间。

## 在 edit.json 中使用

沿用正常的 `run`、编辑、`lint`、`resume` 流程。下列均为需要合并进剪辑稿的字段片段。标题、原片哈希、保留区间和删减仍按 [README](README.md) 填写。旧交付保留。

### CosyVoice 3 直接换声

```json
{"language":"zh","voice_engine":"voicestudio_vc","vs_profile":"PROFILE_ID"}
```

不写 `speaker`、`speed`、`lines`、`vc_style`、`vc_adaptive`。画面和声音默认共享原片毫秒区间 `span`，可按原规则指定 `audio_span`。使用经校订的原片时间轴 `vc.srt`，缺失时读取 `source.srt`。背景床可用 `music`、`force_music`、`mute`。MyCut 只转换保留的区间，按原时间轴回填 48 kHz 人声，校验服务返回的引擎和时长。直接换声不翻译台词。

双人或多人有两种工作方式。

- 已核准说话人时保留根部的 `vs_profile`，在另一人说话的 segment 内单独指定 `"vs_profile":"SECOND_ID"`。在换人处划段，按原声时间检查交接点。
- 自动识别时将根部的 `vs_profile` 换为 `"vs_speakers":["FIRST_ID","SECOND_ID"]`，按首次发言顺序指定 2 至 8 个音色。不要同时逐段指定音色。先在 VoiceStudio 安装本地 ASR 和分人模型。此模式把整条分离后的原人声交给本机分人接口，保留词级时间和说话人边界用于分配音色，仍以校对过的字幕为准。说话人数无法对上、标签缺失或检测出明显重叠时停止，请改用核对过的分段。单声道混音中的重叠发言无法保证独立分离。

对有明显停顿、轮流讲话的素材，还可以同时指定 `"vs_splitter":"campplus"` 和 `vs_speakers`。此方式使用本地 Whisper 配套的语音活动检测和独立部署的 CosyVoice 3 所带的 CAMPPlus 声纹模型，无需 pyannote。它按停顿划分发言，再把相近的声音归在一起。应先确认实际说话人数，检查极短发言、没停顿就换人或多人抢话的部分，必要时手动指定。它无法拆开重叠声音，也不能从声纹确定真实身份。

### OmniVoice GGUF 配音

```json
{"language":"zh","voice_engine":"voicestudio","vs_profile":"PROFILE_ID","seed":42}
```

设计声音时省略 `vs_profile`，使用 `"instruct":"male, elderly, low pitch"` 等支持的标签。短句按语义组织进同一个 segment 的 `lines`，每段最多 600 字，不设 `speed`。沿用 MyCut 词典、作品词库与逐句读法。字幕写原字，纠音只写入 `say`，例如 `{"text":"打折出售","say":"打ZHE2出售"}`。专名和中英混读需试听确认。MOSS 专属回转写与漏读修复不会自动应用到 OmniVoice。

## 慢速设备试听

使用独立源码环境时，可用 `mycut.cmd voicestudio serve --gguf-backend cpu` 为本次进程选择 CPU，适合与集成显卡的自动选择做对比。不会修改系统或其他项目的设置。

在 `sample` 命令加 `--steps 8` 可快速试听。正式配音可以用 `"vs_steps":16` 选择 GGUF 的迭代步数，允许 1 至 64，省略时沿用上游默认。降低步数可能影响发音，需重新试听。部分驻留式运行版本会忽略步数，实际以服务日志为准。直接换声不使用此参数，长录音在较安静的位置切分，每个请求最多 16 秒，已完成的小段可续用。

## 复核与续跑

- `status.json` 和 `progress.log` 记录耗时和进度。换声任务的 `voicestudio` 子目录存放区间、分人边界、分块校验与已转换音频。交付的验收记录保留声音和画面时间映射。
- 中断后运行 `mycut.cmd resume 任务目录`。已校验的音频可复用。修改同一 ID 的参考录音、更换模型权重、精度或分人设置后，更新本机配置中的 `revision` 再续跑，以免复用旧音频。
- 抽听快速语句、气声、发言交接和首尾句。尤其要留意人声分离对轻声的损失。若出现音色漂移、漏读或识别错误，保留原稿并修正后重新校验。
