# MyCut 0.5 · Windows 本地剪辑与配音

## 在新设备上恢复默认译配

在 Windows x64 上安装 Python 3.12 x64，确认 `python --version` 后，在仓库根目录用 PowerShell 运行以下命令。首次安装需联网下载依赖、FFmpeg 和模型。多语 Whisper small 用于日语识别和原语抽检，需提前下载到运行 MyCut 的用户账户。

```powershell
.\setup.cmd audio
.\.venv\Scripts\python.exe -c "from faster_whisper.utils import download_model; download_model('small')"
.\mycut.cmd doctor
```

原版 10 女声和 C 版配乐不需要 VoiceStudio、云端密钥或参考录音。制作中文封面需 Windows 自带的 .NET Framework 64 位 C# 编译器和对应中文字体。使用 `start` 或 `auto` 还需在本机安装并登录 Codex CLI。

同语种中文 08 换声另运行 `.\setup.cmd cosy08`，英译中 MOSS 男声另运行 `.\setup.cmd moss`。使用 07 或暮声音色时，分别将有权使用的参考录音放在 `voices/zh-female-07.flac` 和 `voices/zh-male-musheng04.wav`。参考录音、私有配置、模型、任务、个人词条和缓存均留在本机。跨设备续跑需另行迁移任务和对应素材。

## 生成和迁移私人参考音色

只做日译中、英译中的默认 10 号女声时，可以跳过本节。**要在另一台设备上保留同一副声音，优先复制原参考文件。** 重新合成会受模型版本、断句和语气影响。下表中的时长是原样本实测值，生成新样本时不用强行拉伸到相同时长。

| 用途 | 仓库根目录下的文件 | 原样本格式 |
|---|---|---|
| 中文女声 08 高质量换声、自适应 07 快速换声 | `voices/zh-female-07.flac` | 24 kHz 单声道，16 位 FLAC，约 4.8 秒 |
| MOSS 中文男声 04 暮声·惊恐 | `voices/zh-male-musheng04.wav` | 24 kHz 单声道，16 位 PCM WAV，约 9 秒 |

### 07 女声 · 本地生成

运行 `.\setup.cmd audio` 后，在仓库根目录的 PowerShell 执行下面的示例。07 是试听编号，底声用 `female07.SPEAKER` 指定的 Kokoro 49。下面的台词和语速用于重建接近原版的样本。保留干净人声即可，不要预先叠加配乐、混响或自适应 07 的后处理。

```powershell
$script = @'
from pathlib import Path
import soundfile as sf
from female07 import SPEAKER
from local_audio import kokoro

dest = Path('voices/zh-female-07.flac')
dest.parent.mkdir(parents=True, exist_ok=True)
if dest.exists():
    raise SystemExit('参考文件已存在，请先备份并移走旧文件。')
speak = kokoro('zh', SPEAKER, threads=2, speed=1.0)
audio, rate = speak('今年的投票结果，最让我意外的是纯爱组。')
if rate != 24000 or not rate <= len(audio) <= 30 * rate:
    raise SystemExit('请检查采样率或台词长度，08 需要 1 至 30 秒。')
sf.write(dest, audio, rate, format='FLAC', subtype='PCM_16')
print(sf.info(dest))
'@
.\.venv\Scripts\python.exe -X utf8 -c $script
```

### 04 暮声·惊恐 · 从试听生成参考文件

MOSS 读取参考录音来确定音色。只有文字指令时无法还原原来的定制男声。已有授权的 04 试听 WAV 可直接从第 3 步开始。

1. 如需重新生成，使用有权调用原定制音色的百炼账户。运行 `.\Qwen31-Preview.cmd`，先选择「暮声（定制男声） · 云端 3.1 Plus」，再填写北京地域的工作空间和密钥。这个选项仅在本机 `%LOCALAPPDATA%\MyCut\qwen31-fushu-design.json` 中已有匹配的 `model`（`qwen-audio-3.1-tts-plus`）和 `voice_id` 时出现。工具不会自动创建该音色。若没有原音色，可自行录制一段获授权的单人干声，或在 MOSS 中选择 `Weiguo`、`Junhao`，音色会不同。
2. 试听台词用「末日近了。我听见门外有动静。好像有个又大又滑的东西，正一下下撞着门！」。语气填「先绝望地低声说，突然听到动静，变得紧张，惊恐地颤抖着，语速加快。」。点击「发送并生成」会向百炼发送试音文本、语气和音色参数，可能产生费用。到 `jobs/Qwen31试听/` 复听生成的 WAV，选择吐字完整、无配乐和杂音的一条。
3. 在仓库根目录运行下面的命令，按提示粘贴选中录音的路径。它会在本机转成单声道 WAV，遇到同名文件时停止。之后 `.\setup.cmd moss` 安装的 MOSS 可直接在本地使用该录音。

```powershell
$source = (Read-Host '请输入参考录音的完整路径').Trim('"')
New-Item -ItemType Directory -Force -Path .\voices | Out-Null
$ffmpeg = .\.venv\Scripts\python.exe -c "from mycut import configure_tools; import shutil; configure_tools(); print(shutil.which('ffmpeg'))"
& $ffmpeg -n -i $source -vn -ac 1 -ar 24000 -c:a pcm_s16le .\voices\zh-male-musheng04.wav
```

### 验证与迁移

运行 `.\mycut.cmd doctor` 检查所需模型和参考文件，再用一小段台词试听。跨设备时只需通过私有渠道复制需要的音频到相同相对路径。可在两台机器上分别运行 `Get-FileHash .\voices\zh-*` 比对 SHA-256。使用已有参考录音做本地换声或 MOSS 译配无需迁移百炼凭据。请勿将参考录音、定制音色配置和密钥提交到 Git。

## 默认混音

新建日译中、英译中任务使用原版 10 女声时默认采用 C 版混音。按自然语速生成旁白，字幕随配音计时。普通 `music` 段在本机合成轻键盘伴奏，按单声道测量的目标响度分别为旁白 −17 LUFS、伴奏 −34 LUFS，输出 AAC 256 kb/s。每章变化和弦起点和音型。保留源配乐时在 edit.json 顶层写 `"anime10_mix":"source"`。指定 `force_music`、`original`、`mute` 和连续原配乐的区间按原要求处理。旧任务保留原方案，可用 `"anime10_mix":"keys"` 显式启用 C 版。

### 日语、英语译配中文女声

新任务要求中文女声时，未指定原语会尝试从音轨抽样识别。编辑时仍需复听，日语用 `--lang ja`，英语用 `--lang en`。日语使用多语 Whisper small。英文字幕可能是机器翻译，应结合原声核对。

在 edit.json 中使用 `"language":"zh","voice_gender":"female","voice_engine":"auto"`，按原语填 `source_language` 为 `ja` 或 `en`，在各段 `lines` 填中文。日英译中默认用本地 Kokoro 39 和 Praat 调音的原版 10 元气女主（`anime10`），不加 MIDI 效果。升级环境运行 `setup.cmd audio`。可用 `translation_voice` 选择 `clear`（01 清亮解说）、`lively`（02 轻快俏皮）或 `steady`（03 平稳叙述）。试听编号和 speaker 编号分开管理。旧任务续跑保持原设置。

中文配音和烧录字幕共用译稿与时间轴。源片有硬字幕时按位置选择 `replace_caption_px` 或 `caption_box`，复核两行字幕、画面转场和角色头像。准备本地素材时会匹配同名 JPG、JPEG、PNG 或 WebP。由当前编辑会话逐处翻译图片文字，保留原字效并另存原尺寸 `cover.zh.png`。程序校验原图、文件尺寸及是否直接复制了原图，文字和字效仍需逐一复核。成片 `full.mp4` 与中文图 `full.png` 一起交付。

#### 本地封面排版

用 `mycut.cmd cover "原图.jpg" "任务目录\cover.zh.txt" "任务目录\cover.zh.png"` 生成新文件。这个命令只读取图片和排版稿，不调用外部服务。先在当前会话核对原图，逐处翻译文案并量取范围。排版稿使用 UTF-8，坐标相对原图左上角，单位为像素。

```text
mask 8 6 240 84 12
yellow 20 17 216 62 看哭了
```

`mask` 后面依次写原字区域的左边、顶部、宽、高及圆角半径。文字行依次写样式、左边、顶部、宽、高和译文。先修复原字所在区域，再绘制全部译文。遮罩应尽量贴合原字以保留画面细节。样式有 yellow（金黄渐变）、red（红字黑边）、inverse（红字白边）、white（白字黑边）、notice（提示）、serif 和 serifRed。需要本机 .NET Framework 4.x 及 Noto Sans SC Black、Noto Serif SC Black 字体。对超出这些样式的图片，按原图另做本地排版。复核笔画、边缘、箭头及文字间距后再交付。

### 中文女声换声

新任务只说“换成中文女声”就默认使用 **08 高质量模式**。本机 CPU 运行 CosyVoice 3 ONNX，Flow 使用 INT8 量化和 4 步推理，沿用 07 参考音色。说“中文女声快速模式”或“自适应 07”可使用原来的 OpenVoice V2。两种模式都先分离旁白，保留原说话节奏，按原声时间轴使用校订过的 `vc.srt` 或 `source.srt`。

| 同语种换声 | edit.json 设置 |
| --- | --- |
| 默认 08 | `"source_language":"zh","language":"zh","voice_engine":"auto","voice_gender":"female"` |
| 快速 07 | 在上面的设置中加 `"vc_mode":"fast"` |
| 旧任务主动切换到 08 | 使用第一行设置并加 `"vc_mode":"quality"`，移除旧的 `vc_style`、`vc_adaptive` |

直接换声省略 `lines`、`speaker`、`speed`。也可直接指定 `"voice_engine":"cosy08"` 并省略 `vc_mode`。旧任务原样续跑保留原选择。翻译或改写台词时照常填写 `lines`，走文字配音。

新机器先运行 `setup.cmd audio` 安装分离和快速模式所需模型，再运行 `setup.cmd cosy08`。将本机已授权的 07 参考录音放在 `voices/zh-female-07.flac`（24 kHz 单声道，1 至 30 秒），用 `mycut.cmd doctor` 检查。模型和录音不随 Git 仓库分发。08 直接在 MyCut 内运行，无需启动 VoiceStudio。缺少文件时会提示检查，保留用户选定的模式。

安装器校验 [CosyVoice 3](https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512) 和 [ONNX 导出](https://huggingface.co/Lourdle/Fun-CosyVoice3-0.5B-2512_ONNX) 的指定版本，在本机生成四步量化模型。`cosy08_filters.npz` 仅含固定滤波器和窗函数，可用 `setup_cosy08.build_filters` 复现。换声按保留的 `audio_span` 分块缓存，长段优先在低音量处分块。任务的 `status.json` 里可查看 `cosy08_timing`，验收记录列出引擎、参考音色和步数。

### 可选的本地 VoiceStudio

使用 [VoiceStudio 接入指南](VOICESTUDIO.md) 配置 CosyVoice 3 直接换声、多人分声和 OmniVoice GGUF 文字配音。用 `mycut.cmd voicestudio status` 检查本机服务，用 `mycut.cmd voicestudio profiles` 确认音色。只有明确选用时才走这些配音路径。英译中男声仍默认本地 MOSS 暮声 04。

仓库只分发工作流和代码。模型、用户参考录音、任务、缓存和本机配置不随程序分发。使用有权使用的音色，按所选引擎的条款处理生成内容。

## 0.5 整轨与快速语音

### 默认按最小范围删减与定格

色情类按以下标准处理，范围包括直接暴露女性乳头或男女外生殖器的画面，以及口头或文字（含画内字幕）直接点名敏感部位或性器官的部分。所有暗示均保留，包括亲属关系暗示、双关、比喻、联想、普通身材描述和暗示性音效。不得仅凭暗示剪除或定格。混合出现时只处理直接命中的最小区间，保留前后正常内容。按实际可见画面判断，低胸、露肩、服装、角色扮演、亲密互动和场景本身都不能作为裸露证据。作品编号另按推广标识处理，仅遮住编号的实际显示区域和时段，保留正常对话。

另按用户确认的画面样例执行定格。参考图在 jobs/zh07-recut/双人对谈原片截图，编号仅对应这批截图。35 张中仅 01-1、02-1、03-1、10-2、15-1 需要定格，其余 30 张保留。01-1、02-1、03-1 对应游戏立绘和真人仿装的上身特写，10-2 对应四人围桌的真人镜头，15-1 对应带标志的演员宣传图卡。样例属于用户的画面偏好，不据此推定裸露。

只定格与确认样例相符的连续画面，保留正常声音和字幕。逐镜核对起止，画面恢复即结束，不把一个样例扩展到整段。第 10 段保留 10-1、10-3、10-4，第 13 段保留全部样例，作品编号仍单独遮挡。其他视频对照正反例判断，不因单独出现露肩、聚餐、角色扮演、人物肖像或同一演员而定格。仅有暗示或证据不足时保留。

所有时长的视频都按声音、语言、字幕和画面分别检查色情、过于血腥、政治、过于针对儿童的内容。允许局部不连贯。语义编辑阶段结合原音、字幕与抽帧定位，渲染器执行标记。保留相邻正常内容，不自动把这类删减延长两秒。独立广告及片头片尾沿用原规则。

- 声音、台词或字幕（包括画内字幕）命中时，按实际起止拆开保留段，音画同步剪除，在 `removed` 记录时间与原因，并同步移除对应字幕、VC 原声和配音稿。若画面命中范围更大，其余部分只定格。
- 仅画面命中时保留原区间，在 `edit.json` 根部加 `"freeze_spans":[{"span":[12500,14320],"reason":"仅画面过于血腥"}]`。使用原视频毫秒，起点包含首个应遮掉的帧，终点为首个正常帧。按时间排序，不重叠，不得覆盖已删除的片段。无需手工变速或切开旁白。
- 画面沿用切入前最后一帧正常画面，到下一正常帧恢复。章首没有前帧时向后取首个正常帧，章尾没有后帧时定格到章末。每章至少保留一个正常画面。后加字幕继续按声音更新，源视频自带的字幕随画面静止。需保持画内字更新时，另行核对重排字幕。
- `lint` 校验区间。用 `resume` 制作并核对切点，定格会写入章节与剪辑说明及验收记录。

### 中译英默认配音

新任务将中文原声译配成英文时默认使用试听 D13（阿里云百炼 Qwen 3.1 Flash，`Brian_v3.1`）。青年美式男声，惊恐不安，带颤音、哭腔和急促换气。使用已保存的北京地域配置，仅发送英文配音稿与合成参数，按 Token 计费。音色与语气一起参与缓存匹配。旧任务续跑保留原选择。只翻译字幕时保留原声。

用 `--lang zh` 标明中文原声，或在核对后给 edit.json 填写 `"source_language":"zh"`。使用 `"language":"en","voice_engine":"auto"`，省略 speaker、speed、instruct、seed 和 voice_preset。D13 是试听编号，不能填成 speaker 13。每段 lines 按英文空格衔接，保留分条字幕，合计不超过 600 个字符。可在自然停顿处分段。

旧任务主动切换 D13 时指定 `"voice_engine":"qwen_cloud"` 并标明中文原声及英文目标语。需要修改语气时同样显式选择 qwen_cloud，用 instruct 覆盖默认表演。要求完全本地时指定 qwen_cpu 或 kokoro。

### 指定英译中男声

新任务把英文原声译配成中文男声时，默认使用 **本地 MOSS-TTS-Nano ONNX + 04 暮声·惊恐**。模型在 CPU 上合成，使用 `voices/zh-male-musheng04.wav` 作为参考。音频和译文留在本机。旧任务续跑使用任务创建时保存的默认选项。仅翻译字幕时保留原声。

用 `--lang en` 标记英文原声，或在核对原片后给 edit.json 填写 `"source_language":"en"`。目标设为 `"language":"zh","voice_engine":"auto"`，省略 speaker、instruct、speed、seed 和 voice_preset。按完整语义段组织 lines，每段最多 600 个字符。段内台词连读，字幕保留分条。结尾多次呼喊、专名和停顿需要复听，发现漏读时按句拆段后续跑。

显式选择使用 `"voice_engine":"moss"`，speaker 可填 `musheng04`（暮声·惊恐）、`Weiguo`（说书）或 `Junhao`。旧任务主动切换到本地 MOSS 时也使用此写法。若明确要使用百炼，指定 `"voice_engine":"qwen_cloud"` 和 `"speaker":"musheng04"` 或 `"speaker":"Arthur"`。04 是试听编号。

合成只启动一个本地进程，复用模型和参考音色。模型、音色、参考录音和台词一起决定缓存是否可复用。运行 `mycut.cmd doctor` 可检查模型和参考录音。新工作台可用 `setup.cmd moss` 安装固定版本的模型和运行依赖，并将经授权的暮声参考录音放在上述路径。缺少模型或默认参考时，校验会提示具体缺项。

英译中使用 MOSS 时自动逐段回转写，包括显式选择的 Weiguo 和 Junhao。这条流程按本工作台的实测结果使用 2 个合成线程，其他 MOSS 任务仍用 4 个。首次核验需要本地多语 Whisper small，英文 base.en 不能代替。可在装好 faster-whisper 的环境中用 `.\.venv\Scripts\python.exe -c "from faster_whisper.utils import download_model; download_model('small')"` 预备模型。实际剪辑阶段只读本地模型。

核验以实际发音稿为准，忽略标点和部分数字写法差异。遇明显漏读、重复、无有效人声或合成未收尾时，优先按句末标点、其次按分句拆开，最多递归三层。各子段重新核验后按顺序拼回同一画面区间，不修改译文或原片剪点。仍有异常会停止，按提示检查失败记录、修改该处稿件后再运行 lint 和 resume。短词、同音字和专名仍需抽听。

编码前按变速后的旁白检查字幕落点。静音或不足 480 毫秒的字幕优先与同段短邻句合并，超长时尝试重分时间。原稿与交付字幕的分行可能不同。交付仍执行整片核验。任务目录 `moss-review.json` 包含每段转写、差异、修复和缓存统计，`status.json` 的 `caption_fixes` 记录章内毫秒位置，`moss_review` 记录本次合成与回转写耗时。配音进度包含回转写，分章制作可能在等待配音，阶段时间有重叠。相同音色、模型、稿件和检查版本可复用校验过的语音。

### 可选的本地 Qwen3-TTS 配音

本机已配置 Qwen3-TTS 1.7B CustomVoice CPU INT4。运行 `mycut.cmd doctor` 时应看到 `Qwen3 CPU INT4 available`。另列的 `qwen_tts` 仅用于 PyTorch 版本。指定 qwen_cpu 时配音在本地完成。

使用时在 edit.json 顶层设置下列字段，省略 speed 和 voice_preset。语速与情绪可通过 instruct 描述。中文男声默认使用 uncle_fu，女声可指定 vivian。整份稿件共用一个指令，需连贯表演的短句可以放在一条台词中，例如“窗户！……窗户！”。单独重复的相同台词在相同设置下会复用音频。

~~~json
{
  "language": "zh",
  "voice_engine": "qwen_cpu",
  "speaker": "uncle_fu",
  "instruct": "先压低声音，听到门外的动静后逐渐惊恐，最后大声呼喊。",
  "seed": 955
}
~~~

配音进程只加载一次模型，内部最多使用五个计算线程。情绪指令、语种、音色和随机种子都会参与缓存匹配。使用原有 audio 命令时可指定 `--qwen local` 和 `--instruct "低声讲述"`。模型生成的停顿和重音可能变化，需要复听。若没有生成结束标记，流程会报错，避免把不完整的音频存入缓存。

在新工作台准备模型时，将 [ONNX 导出](https://huggingface.co/onnx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice/tree/b7c9117ef8ef762236b304723fd1980ee4369cf8/cpu_int4) 的六个推理文件放到模型源目录的 cpu_int4 子目录，其中包含 code_predictor.onnx，无需 tok_encoder.onnx。将[上游模型](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice)的 config.json、vocab.json 和 merges.txt 放在模型源目录。用可导入 onnx 和 ml_dtypes 的 Python 环境执行 `python setup_qwen.py 模型源目录`。转换器核对文件摘要，将加速模型另存到 tools/qwen3-custom-int4，不覆盖已有安装。推理环境需要 onnxruntime、tokenizers、numpy 和 soundfile。

### 成片与素材

新任务保存在 jobs 下的 cut05 目录。设置与模型均在项目内。旧版任务用 resume 继续时保留原配音选择和 0.4 分轨路径。已有交付不会被覆盖。

新建的 `run`、`run --session` 和 `auto` 任务默认输出 720p。16:9 高清横屏成片为 1280×720，竖屏按 720×1280 范围等比例缩小，其他比例保持原画幅，低清原片不放大。中文字幕默认压在画内，覆盖旧字幕时仍按原片像素填写 `replace_caption_px`，导出时会按比例换算。分章与合集使用相同尺寸。旧任务用 `resume` 保持原有设置。

下载仍优先 1080p，`--max-height` 仅限制下载画质。单次要换成片档位可用 `--output-height 1080`，也可在 `edit.json` 顶层设置 `"output_height": 1080`。可选 720、1080、1440、2160，以实际片源为上限。制作时可在 `status.json` 的 `output_size` 查看成片尺寸。

在当前会话中，run 加 --session 可等待当前编辑审片、写入 brief.md 和 edit.json 并执行 lint。校验通过自动接着生产，无需再运行 resume。等待时间上限一小时，超时后仍能续跑。此模式不会重开 Codex。外部 auto 使用同一套制作流程。

~~~powershell
.\mycut.cmd run "视频链接" "去掉广告，中文男声，保留原配乐并输出中文字幕" --lang en --session
~~~

运行 setup.cmd audio 会按 models05.json 指定的版本和哈希校验项目模型。[英文 base.en](https://huggingface.co/Systran/faster-whisper-base.en) 用于指定 --lang en 的批量识别。其他语言或缺少英文模型时用 small。默认 --asr fast 采用单束搜索、批量推理和词级时间码。需要更保守的转写可以选 --asr small。不同任务中，只有原片、语言、模型和识别版本匹配时才复用转写。

其他中文新稿默认使用[本地 VITS 中文模型](https://huggingface.co/csukuangfj/sherpa-onnx-vits-zh-ll)的 4 号男声。显式指定原有 speaker、包含未转写的英文或缺少快速模型时沿用 Kokoro。可在 edit.json 指定 "voice_engine": "kokoro" 和 "speaker": 58，或 "voice_engine": "vits" 和 "speaker": 4。两种声音的缓存独立。

新任务只要有 music 或 force_music 配音段就检查整条音轨，记录音乐、游戏音效、说话概率。无配乐时跳过分离，force_music 可保留漏判的配乐。立体声使用声道差异抑制居中旁白，单声道含人声时回退 UVR。分析时在内存中分窗，磁盘保存整轨。连续重复需经过响度和波形复核，只保留一轮，不自动续播。没有确认循环时保持原有乐段的自然顺序。

任务目录 music.json 记录检测范围、压低残音的区间、去重区间与 tag。tracks 对应目录下 music-full.wav 为去除重复之前的配乐，score.wav 为去重配乐，effects.wav 是分离出的音效候选。配音只回混配乐，原声转场用 original，可保留同期音效和演唱。声源分离有损，强打击乐可能被归入音效，音乐与人声在同一位置时也可能一起变轻。单独听轨道和检查最终混音都很重要。

如果全片使用同一段配乐，且所有保留段都选用 music，可在 0.5 任务的 edit.json 顶层设置 "continuous_music": true。配乐从首个保留镜头的原片时间开始，跨剪点和章节按原速接着播放，原曲用完即停。仅适用于单一音乐区间覆盖全部保留镜头且没有检出重复循环的任务。默认关闭，保留每个镜头对应的原配乐时间。

连续回混时，如果完整的重配旁白比剩余配乐长，可在 edit.json 中加 music_tempo，将分离后的原曲一次性变速并保持音高。用剩余配乐时长除以目标时长估算，默认 1，允许 0.5 至 2。不会循环配乐，也不改变说话速度。

在 C:\kaifa\mycut 根目录使用 PowerShell，环境为 Python 3.12 x64。源文件只读，每次输出使用新目录。

## 日常用法

YouTube 下载优先选择 M4A 音轨，服务器正常响应时直接获取。已有同一视频的纯画面预缓存 `jobs/_cache/<视频ID>-visual-review/visual.mp4` 且符合下载尺寸时，MyCut 单独下载音轨，校验视频 ID、音画流和时长后合并为 `source.mp4`。缓存时长与音轨不符时重新下载匹配的音画组合。同一任务续跑可复用已准备好的本地原片。

画面已下载而音轨返回 HTTP 403 时，MyCut 用 Node.js 重新解析一次公开链接并重试音轨。`youtube.json` 记录画面复用、音轨格式和成功的 403 重试。若平台仍拒绝访问，可提供本地原片或独立旁白轨。需要同语种中文女声的任务按原规则复核广告、首尾句界和画面删减，然后分离旁白，默认用 08 换声，快速模式用自适应 07，导出 720p。外部下载仅用于可获取的素材，不从外部取得受保护的音乐。

YouTube 下载及续跑会尝试保存官方原封面 thumbnail.jpg，优先 maxresdefault，缺失时尝试其他尺寸。原文件随新版成片单独交付。

### OpenVoice 快速模式与其他音色

同语言单人换声支持本地 [OpenVoice V2](https://huggingface.co/Miyauel/openvoice-v2-onnx)，运行 setup.cmd audio 安装模型。语义编辑选择 "voice_engine": "openvoice" 并指定原声语言 zh 或 en，不填写 speaker、speed 和台词。任务内 vc-reference.wav 用作音色参考。缺省时用本地合成的中高音女声示例，用户指定其他声线时使用有授权的干声。分离人声后按原片时间轴转换，在章节间共用同一段转换结果。字幕按原片时间使用校订过的 vc.srt，缺失时使用 source.srt。多人、演唱和有噪声的片段需要另行试听。

OpenVoice 中文女声默认使用试听 07「明亮鼻腔共鸣」。新任务中文 OpenVoice 在没有指定参考录音和其他风格时自动选用 07，本机参考音色位于 voices/zh-female-07.flac，独立于试听目录。07 沿用 49 号合成参考音色、共鸣均衡、并行饱和、轻微叠声和停顿降噪。旧任务有 vc-reference.wav 时继续使用原参考录音。显式设置 "vc_style":"07" 可切换到 07。clear 和 spark 仍可单独选用。

新建任务的中文 OpenVoice 07 默认开启自适应音色转换。只在保留的解说时段估计分离原声与初步换声的基频，参考试听目标约 240 Hz，为整条人声选择一次统一移调（最低降 3 个半音，最高升 2 个半音），根据原声及转换后音高调整中高频和并行饱和度。整条使用同一组参数以保留句内语调和各章一致性。可用语音不足时回退到原版固定升调 1.3 个半音。验收记录的 vc_adaptation 包含实测值、调整量和回退状态。音高相近并不保证不同说话者的音色完全相同。

新任务在 edit.json 加入 "vc_adaptive":false 可用固定版。旧任务沿用原处理方式，显式指定 "vc_style":"07","vc_adaptive":true 即可升级。此开关仅用于同语种中文 OpenVoice 07，文本合成、英译中和其他参考声线保持原设置。

中文女声译配或改写文稿使用 "language":"zh","voice_gender":"female","voice_engine":"auto" 和 lines，省略 speaker。此时使用同一底音与 07 调音处理，语气来自合成文稿。显式指定的 speaker 优先。未要求女声的中文文字配音仍保留原有默认选择。原声、英文和配乐不随中文女声预设改变。

默认每段 span 同时控制声音和画面裁切。仅删除画面而保留其旁白时，可为每段另设 audio_span，均为原片毫秒。声音区间必须顺序排列且不重叠。需要删除广告音频时也要从声音区间排除它。连续配乐用 continuous_music，检测到多个独立乐段时使用分段回混。

MyCut 按原片总时长判断。原片不足 20 分钟时默认保留完整讲解和属于正文的首尾互动，换声、翻译、分章不会精简正文。明显非正片的首尾、默认频道口播、用户明确指定的删减和必须排除的内容仍要处理。镜头删减与解说保留分开判断。原片达到 20 分钟时按原有流程处理。run 与 auto 共用规则，status.json 中的 editing_guidance 会显示本次默认要求。resume 沿用已保存的剪辑稿。

### 首尾按完整句裁切

新任务默认清理明显非正片的首尾。剪去正文前的频道介绍、惯例问候、募资和片头，以及正文后的署名、入会提示、导流和尾卡。主题引入和正文总结保留完整。复核画面和原音，在正文第一句完整话前接入，最后一句完整话说完后结束。口播的前后各 2 秒和相邻首尾删减一起处理。“超级感谢”、小额赞助、入会等转写命中会写入 ads.json，画面上的入会提示和尾卡也需要抽帧确认。中段可疑口播结合文案和画面判断，字幕词命中只作为复核线索。

指定开场或片尾剪掉几秒时，以原片时间计算最低裁切量。开场的剪点落在句中时，向后移到下一句完整话的句首。片尾的剪点落在句中时，向前收在上一句说完的停顿。剪点已经在句间时保留指定时间。结合原音、词级时间和画内字幕核对句界，字幕换行的位置仅供参考。广告口播仍按完整短语前后各扩 2 秒，和首尾删减重叠时合并后再核对句界。用户明确要求精确卡点时按当次要求。

在 brief.md 记录指定时长、复核依据和实际剪点。比如原片长 12:26.405，要求剪去开场 5 秒和片尾 22 秒，复核后把首个保留点定在 00:07.250、最后一个保留点定在 12:03.750。edit.json 顶层填写 `"end_trims":{"head":{"requested_ms":5000,"cut_ms":7250},"tail":{"requested_ms":22000,"cut_ms":723750}}`。只要求一端时只填该端。requested_ms 是指定的裁切量，cut_ms 是复核后在原片上的绝对剪点。lint 和制作前会核对最低裁切量及音画剪点，首尾的字幕和配音稿也应同步校订。无可靠字幕时复核原音，无法确认时记录局限。旧稿和未指定首尾裁切的任务可省略此字段。

### 默认删除频道口播

全片检查所有含“肥宅”的短语，包括问答里的称呼、开场和片尾署名。与是否有社区标记无关。优先按逐词时间定位，其次用字幕时间，支持相邻字幕拆开的名字。只在有称呼语境时检查“菲仔”等同音词，频道名匹配时默认删除，否则提示复听。仅有频道名不会触发删除。

在 `ads.json` 中查看 `source=channel_phrase` 的证据。`phrase_span` 是短语原片毫秒范围，`span` 在两端各加 2000 毫秒并限制在原片内。`action=remove` 默认删除，`action=review` 需先复听，特别是缺少逐词时间的长字幕。语义编辑按实际整句向外调整剪点，合并相邻推广，核对跨剪点字幕与配音，试听衔接。即使短片也执行。合并后的普通赞助线索仍逐条判断。

`run` 和 `auto` 共用检测与编辑要求。`lint` 和制作前会检查默认删除区间是否仍出现在画面或 VC 音轨。误报、时间戳偏差或用户明确要求保留时，在 `edit.json` 顶层用 `"channel_exceptions":[{"phrase_span":[5000,6100],"reason":"原音复核为同名人物"}]` 记录，时间取自对应证据，附上实际复核理由。仅修正时间时仍按实际口播两端各扩 2 秒。旧版 `prepare` 也生成候选。快速预查 `ads` 只查视频元数据和社区，附加 `--srt 字幕路径` 可同时扫描字幕。

在该项目的 Codex 会话里发送视频链接或本地文件路径和剪辑需求即可。比如「去广告和重复说明，保留代码演示、反例和练习，按章导出，中文男声、中文字幕、保留音乐，同时给我精简合集」。当前会话负责审读、翻译和剪辑决策，程序完成下载、配音、分轨、同步、渲染及验收。受限视频、缺少字幕且无法转写、复杂多人重叠等情况会明确报告。安装环境用 setup.cmd audio。

在项目外的独立 PowerShell 中也可以使用已登录的 Codex CLI。先切到项目目录，执行一条命令。

~~~powershell
.\mycut.cmd auto "https://youtu.be/替换为视频ID" "按主题精简，中文男声配音，保留音乐，分章和合集"
~~~

auto 将本地剪辑任务交给一次 codex exec 语义编辑，再接续生产。需要可用的账号、额度和工作区写权限。字幕及抽帧会由所用 Codex 服务处理。会话内禁止递归调用 auto。在当前会话中，以下流程全部由 Codex 操作。

~~~powershell
.\mycut.cmd run "链接或本地路径" "剪辑需求"
# 使用命令打印的任务目录。awaiting_edit 时由本会话生成 brief.md 和 edit.json。
.\mycut.cmd lint jobs\cut04-xxxx
.\mycut.cmd resume jobs\cut04-xxxx
.\mycut.cmd status jobs\cut04-xxxx
~~~

同一组输入自动定位同一任务。可用 --job 指定独立新目录。run 优先使用 --srt，其次尝试 YouTube 原语种自动字幕和中英人工字幕，失败时回退本地 Faster Whisper。可传 --lang en 或 zh 指定原声、--max-height 720 或 --asr small。广告候选仅用于审阅。status.json 保存最近一次运行的阶段计时、处理数量、缓存命中及交付路径，progress.log 和 runs.jsonl 保留历史。配音与分轨、编码有重叠，阶段用时不能相加。外部会话写稿时间不计入单次 resume，auto 的语义阶段单独计时。

## 红果短剧

支持粘贴红果 App 的分享文案、novelquickapp.com 短链和 hongguoduanju.com 剧集页。MyCut 使用 [jackotom/hongguo-drama 的官网组件](https://github.com/jackotom/hongguo-drama/tree/8c40ca796c785e27a46a3eef562c43309f5e39f8)，只使用公开网页片源。无需登录，不启动桌面客户端。官网目录可见的集数和允许公开下载的集数会变化。只处理有权下载的内容。

红果默认优先 720p。指定 --max-height 720 时按横竖屏短边限制下载，官网只有更低画质时允许回落。每集记录服务标注、视频实际宽高、短边和解码检查结果。缩放输出尺寸不会提高下载清晰度。

在 MyCut 会话中粘贴分享文案，并写明“下载第1至3集并合并”“下载第1、3、5集”或“下载全集”。用命令行时建议通过 PowerShell 直接读取剪贴板，避免分享文案被命令行解释。

~~~powershell
$share = Get-Clipboard -Raw
.\mycut.ps1 download $share jobs\hg01 --episodes "1,3-5" --merge
.\mycut.ps1 download $share jobs\hg02 --episodes all --merge --max-height 720
.\mycut.ps1 run $share "下载第1至3集，合并后去广告，保留原声" --lang zh
.\mycut.cmd merge jobs\hg-local jobs\local\01.mp4 jobs\local\02.mp4
~~~

download 将去重后的选集按集号保存在 episodes 目录，单集或指定 --merge 时另存 source.mp4。run 与外部 auto 按选集自动合并并保留章节时间。未指定集数时尝试定位分享集，剧集首页默认为第 1 集。无法对应分享集编号时应指定 --episodes。下载不完整时在 hongguo-progress.json 记录缺集原因，过短文件单列在 previews，不会作为正片参与合并。相同命令续跑会校验已下载的完整分集。merge 按输入顺序合并本地 MP4，优先复制原码流，参数不一致时转码并补齐缺失音轨。

当全集总数无法确认或仍有缺集时，不会生成全集。再次执行相同命令会重新读取公开目录，保留已验证的分集并尝试补齐。可用 merge 单独合并已连续下载的分集。若要重新下载更高画质，使用新的任务目录。

本机已安装。新工作台需要 Node.js 22.12 或更新版本、npm、Git 和 MyCut 的 FFmpeg 环境。仅首次在不存在 tools\jackotom-hongguo 时执行以下命令。安装脚本仅在项目目录内准备官网模块和依赖。

~~~powershell
.\.venv\Scripts\python.exe -X utf8 setup_hongguo.py
.\mycut.cmd doctor
~~~

## 抖音与 B 站

通过 [yt-dlp](https://github.com/yt-dlp/yt-dlp) 下载，使用项目已有依赖。抖音由 MyCut 先读取公开手机分享页的播放信息，保留平台发布的原始视频及其水印。B 站使用 yt-dlp 的 BiliBili 提取器。只支持有权处理的公开视频，访问权限和清晰度以平台实际提供为准。没有读取浏览器 Cookie、扫码登录、去水印或第三方解析服务。直播、付费内容、图集和批量抓取未接入。

在项目会话中直接粘贴单条抖音分享文案或 B 站视频地址，并另写剪辑要求。仅下载时可用以下命令。PowerShell 下使用单引号和 ps1 入口传递完整的分享文案与 URL，避免 cmd 对 & 等符号再次解释。

~~~powershell
.\mycut.ps1 download '复制此链接 https://v.douyin.com/替换为分享码/ 打开抖音' jobs\dy01
.\mycut.ps1 download 'https://www.bilibili.com/video/BV1bK411W797/?p=2&spm_id_from=test' jobs\bl01
~~~

download 要求新目录，生成 source.mp4 及平台 JSON。接受抖音视频长链、v.douyin.com、B 站 BV 或 av 单稿、b23.tv 短链。B 站仅下载指定分 P，省略 p 取第一 P。需要全流程时将链接交给 run 或在独立终端使用 auto，无需先 download。抖音和 B 站优先 --srt，否则使用本地 Whisper，广告候选来自字幕并由编辑复核。没有语音的素材可单独下载。

## 领域双语词典

提供视频链接或本地路径和剪辑需求即可。run、auto 和 resume 在字幕就绪后按标题、剪辑需求、章节名和字幕匹配作品。任务中的 terminology.json 列出命中依据、可用译名和待核实候选。编辑先核对译名，再生成字幕和配音。无法判断作品时保留通用发音规则。查询列依次为领域、中文、英文、别名、中文读法和英文读法。

现有四部作品词库、Galgame、日本成人动漫、公开艺名及原有动漫、游戏、中国文化通用库。详见[词库索引、来源与审核规则](glossaries/README.md)。edit.json 根部的 glossaries 追加选用词库，设置 "auto_glossaries": false 可关掉自动匹配。章节内的 glossaries 完整指定本章词库，空数组表示本章不用领域词库。不同作品里同一专名的译法不同时按章节指定。

~~~powershell
.\mycut.cmd glossary NPC
.\mycut.cmd glossary "西游记"
.\mycut.cmd glossary --domain anime
.\mycut.cmd glossary --domain genshin
.\mycut.cmd terms pending
.\mycut.cmd terms approved
~~~

每条词条含 zh 和 en，可附 aliases 数组、zh_say 及 en_say。例子如下。

~~~json
{"zh":"非玩家角色","en":"non-player character","aliases":["NPC"],"en_say":"N P C"}
~~~

编辑时使用译名表统一术语，配音程序对台词做单次最长匹配。字幕原文保持不变。指定不同的 say 优先，英文缩写区分大小写，标识符中的子串不替换。词条不能代替整句翻译或专名核实。原声模式不改声音。独立 audio 命令使用本地 Kokoro 或 Qwen 时可重复追加 --glossary games --glossary culture。更改词条后可 resume 以更新受影响的台词。

## 0.4 下载、音乐与发音

- 默认优先 1080p，视频与音频分开选择并合并。显式 --max-height 设定硬上限。以 source.json 的 video_size 为准，不放大低清片源。0.4 默认使用独立的 cut04- 任务目录，旧结果保留。
- setup.cmd audio 安装并校验 [YAMNet ONNX](https://huggingface.co/mydubber-org/yamnet-onnx)。本地以 16 kHz 扫描，music-detection.json 存每 480 毫秒音乐评分。短音效和弱音乐可能误判。music.json 记录实际分轨区间、块数、每段原始和保留采样数。只保留和配音段相交的音乐，连续轨在 tracks 下存储，先按响度周期筛选，再按波形验证。可靠重复段只存一轮并按输出长度续播；非循环乐段按原速顺序播放至结束。画面变速后在对应音乐区间混回。未检测到音乐时跳过分离和回混。原声转场单独保留。
- pronunciation.json 中 terms 按完整英文标识符匹配，phrases 用中文上下文选读音。只修改中文合成输入，字幕不变。指定独立 say 时优先。pronunciations.json 记录实际替换，修改后 resume 会用新读音键重新合成受影响台词。
- 旧版任务的手动 resume 使用当前版本引擎，建议保留旧交付，0.4 新测试使用独立目录。

## 0.4 剪辑稿

先读 source.json、source.srt 和 ads.json，结合画面将知识点、示例、例外及其时间写入 brief.md。edit.json 的 sha256 来自 source.json。以下示例原片长 15 秒，所有区间按原片毫秒，左闭右开。segments 与 removed 必须完整覆盖原片，无重叠、无空洞，保持顺序。每处删除须有原因。

~~~json
{
  "sha256": "替换为原片散列",
  "title": "编程入门",
  "language": "zh",
  "speaker": 58,
  "speed": 1.04,
  "burn": true,
  "chapters": [
    {"title": "第一次运行", "max_speed": 1.4, "segments": [
      {"span": [0, 2000], "bed": "original"},
      {"span": [2000, 8000], "bed": "music", "lines": ["先打开编辑器。", {"text": "运行 app.py。", "say": "运行 app 点派。"}]},
      {"span": [10000, 15000], "bed": "mute", "lines": ["终端会显示程序输出。"]}
    ]}
  ],
  "removed": [{"span": [8000, 10000], "reason": "独立广告"}]
}
~~~

- language 默认为 original，保留原声时只写 span，不写 lines，原字幕自动按时间映射。zh 和 en 使用本地 Kokoro，默认音色分别为 58 和 2。lines 每个元素生成一条字幕和一段配音，重写时控制句长。text 和 say 分别用于屏幕和发音。burn 默认开启底部字幕栏，关闭后仍输出 SRT。
- 原片有压在画面里的旧字幕时，可在抽帧确认位置后加上 "replace_caption_px": 160。该值指定从画面底部覆盖多少像素，须为至少 24 的偶数，最多为画面高度的四分之一。启用后保持画幅，用新字幕栏覆盖这一带的所有内容，包括游戏界面。默认不覆盖。
- 若已分离的立体声背景中仍有明显的居中原声，可在试听后加 "reduce_music_center": true，压低中间声道。居中的音乐也会变轻，单声道背景请勿启用。保持其他设置不变时可复用首版视频并重新混音。
- 配音区间默认 music，可配置全片 bed 并逐段覆盖。music 先用本地 YAMNet 检测，再对保留区间与音乐交集涉及的 30 秒块做 UVR 和残留人声抑制。确认漏检时将对应段改为 force_music。原片中无音乐的纯口播用 mute。无对白转场保留 original。无台词时显式指定 bed。gain 为背景音量系数。分轨有损，需试听。按台词长度分段调整画速并同步背景音、字幕和章节。max_speed 默认 1.82，操作密集时可降低。
- --workers 1 到 8 控制配音进程，默认最多 4 个单线程进程。--encoder auto 在新配音并行时优先实测 Quick Sync，可选 qsv 或 x264。硬编失败后统一回退 x264。输出为 24 fps H.264 和 48 kHz 立体声 AAC。中断后运行 resume，沿用已选参数。
- 语音按模型文件、音色、语言、语速和读音跨任务复用。分轨、章节与交付按输入和参数在任务内复用。完成标记带 SHA-256 校验，损坏、未完成或变更的部分重做。原片变更请用新任务。缓存和源素材在 jobs 内，仅供本机使用。
- 交付目录包含 full.mp4、full.srt、分章、课程导航.html、章节与剪辑说明.md、edit.json 和验收记录.json。双击导航可搜索字幕、跳转和播放分章。全集视频流直接复用分章，音频重新连续编码。检查时间映射、字幕、配音响度、章节元数据、分章和合集视频流一致性及整片解码。技术验收不能证明知识点无遗漏，仍需会话核对。

## 环境与测试

~~~powershell
Set-Location C:\kaifa\mycut
.\mycut.cmd doctor
.\mycut.cmd test
~~~

测试会生成带音轨的三段彩色视频，去掉中间两秒，输出合并版和两个章节，核对时长、音轨存在性、中文字幕时间及源文件校验。测试目录自动清理。Windows 原生模式利用系统媒体组件和 .NET Framework 的 csc.exe，无需网络。需要系统支持对应解码器和 H.264 编码。首次处理会临时复制源片，需要足够的临时磁盘空间。

## 用自然语言工作

已有本地 MP4 和 SRT 时可直接启动。新机器运行 .\setup.cmd 安装基础工具，或运行 .\setup.cmd audio 一次安装基础工具、UVR 和 Kokoro。模型文件下载到 tools，Faster-Whisper 在首次使用时下载到用户缓存。检测到 Node 时会显式启用 yt-dlp 的 Node 支持。若已有 FFmpeg 和 FFprobe，可将两个程序放在 tools 或系统 PATH 中。

~~~powershell
.\mycut.cmd start
~~~

start 启动交互式 Codex CLI，使用项目 AGENTS.md。start 和 auto 均在启动 Codex 时显式指定 GPT-6.2 Sol 和 High 推理强度。设置仅对这两种启动方式生效，不修改全局配置或已经打开的会话。账号需有该模型的使用权限。

> 读取 D:\素材\访谈.mp4 和同名 SRT。去掉独立赞助、口播优惠码和重复段落，保留实测与反例。尽可能缩到原长 70%，按主题分章，输出合集和各章。先保留原声，再生成一份英语配音版，保留背景音乐。请列出不确定是否为广告的段落。

模型判断和翻译发生在当前 Codex 会话内。发给会话的字幕、文本及抽帧会由所选模型处理。本地 ASR 与本地语音合成不需要另开 OpenAI API。没有默认上传到 ElevenLabs 的步骤。Codex 未自动加载项目规则时请明确要求先读本目录 AGENTS.md。

## 处理步骤

~~~powershell
.\mycut.cmd --native prepare "D:\素材\访谈.mp4" jobs\a --srt "D:\素材\访谈.srt"
# 无字幕可改用下列命令，项目名换成新名字
.\mycut.cmd prepare "D:\素材\访谈.mp4" jobs\b --asr small --lang zh
# 只预查章节和广告候选，随后按需下载。示例链接请替换为自己的素材
.\mycut.cmd ads "https://youtu.be/替换为视频ID"
.\mycut.cmd prepare "https://www.youtube.com/watch?v=替换为视频ID" jobs\c --asr small --lang en --max-height 720
~~~

使用有权处理的素材。--asr 默认在 CPU 上以 int8 运行 Faster Whisper。没有提供 SRT 或 ASR 时只支持按已知时间段裁剪。省略 --max-height 时优先获取 1080p，允许回退到可用档位。YouTube 单条视频由 yt-dlp 获取，保留原始时间轴。youtube.json 保存标题、作者、许可及章节等可用字段。source.json 的 markers 为原视频章节，单位为秒。

prepare 在 ads.json 中写入广告候选，span 是原片毫秒区间。SponsorBlock 查询使用视频 ID 的 SHA-256 前四位前缀，限 sponsor 和 selfpromo。字幕规则标记中英文赞助、促销和优惠码，重叠证据归入同一候选并保留原区间。ok 表示有命中，no_matches 表示没有社区记录，unavailable 表示查询失败，duration_mismatch 表示跳过了时长不符的记录，not_requested 用于本地素材。transcript_checked 为 false 时未扫描字幕。候选不会自动写入 removed。由当前会话通读字幕，核实软广、试用体验、实测和反例。

prepare 生成保留全片的 plan.json。由 Codex 阅读字幕和检查画面后修改。也可以手工编辑。下例适用于时长恰好为 60000 毫秒的原片，请保留实际 sha256 并使用真实 duration_ms。

~~~json
{
  "sha256": "保留实际值",
  "chapters": [
    {"title": "提出问题", "keep": [[0, 15000]]},
    {"title": "实验与结论", "keep": [[25000, 60000]]}
  ],
  "removed": [{"span": [15000, 25000], "reason": "独立优惠码推广"}]
}
~~~

~~~powershell
.\mycut.cmd check jobs\a
.\mycut.cmd render jobs\a --version v1
~~~

输出 jobs\a\v1\full.mp4、多个 chapter_NN.mp4、对应 SRT 和 report.json。字幕跨剪点会截取时间但保留整条文字，检查 check_subtitles_at_ms 并手工断句，避免残留已删内容。纯时间检查不能证明论证完整。原生模式优先用于本地小样，--native 放在子命令之前。安装 FFmpeg 后默认采用 FFmpeg，按第一视频和第一音频流输出。每段重新编码，其他音轨和内嵌字幕不自动复制。任务文件夹含原片路径、转写和可能的下载元数据，不要公开提交。

## 原声、换声和中英互译

先对剪后视频操作。若已有剪后同步的干声和背景轨，可跳过分离。单一混音的分离有损，可能残留原声。多人重叠时需人工提供单独的主播轨和含嘉宾的背景轨。

~~~powershell
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\stems --separate
~~~

本地分轨使用 UVR_MDXNET_9482，每 30 秒分块，两侧各取最多 2 秒上下文。结果是 vocals.wav 和 instrumental.wav。让当前会话逐条翻译剪后的 full.srt 为 full.en.srt 或 full.zh.srt，保持时间码。配音命令使用已译好的 SRT，不会自行翻译。未指定 --bg 时会自动分轨到本次输出目录的 stems 子目录。多次试音可复用同一剪后视频的分轨。

~~~powershell
# CPU 离线配音，英译中和中译英各用对应的译文。示例使用自动分轨
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\zh --kokoro --srt jobs\a\v1\full.zh.srt --lang zh --speaker 58
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\english --kokoro --srt jobs\a\v1\full.en.srt --lang en

# 同语言换预设音色，使用核对过的原文字幕，示例为英文
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\preset --kokoro --srt jobs\a\v1\full.srt --lang en --speaker 2 --bg jobs\a\stems\instrumental.wav

# 保留原话与语速，只将人声降三个半音，复用原背景轨
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\lower --shift -3 --vocals jobs\a\stems\vocals.wav --bg jobs\a\stems\instrumental.wav

# 可选 Qwen3-TTS 需要另装 .\setup.cmd qwen
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\en --bg jobs\a\stems\instrumental.wav --qwen Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice --srt jobs\a\v1\full.en.srt --lang en

# 同语种换声。需要另装 RVC 源码、对应虚拟环境和可信且有权使用的音色模型
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\vc --bg jobs\a\stems\instrumental.wav --rvc D:\RVC --vocals jobs\a\stems\vocals.wav --model D:\voices\host.pth

# 已自备对齐后的整段配音
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\mix --bg jobs\a\stems\instrumental.wav --recorded D:\audio\host.wav

# 可选 pyVideoTrans 源码版。此例将译文交给在线 Edge TTS，仅在同意外发时使用
.\mycut.cmd audio jobs\a\v1\full.mp4 jobs\a\online --bg jobs\a\stems\instrumental.wav --pyvt D:\pyVideoTrans --srt jobs\a\v1\full.en.srt --lang en --allow-online-tts
~~~

Kokoro 的 --speaker 是 0 到 102 的预设编号，英文默认 2，中文默认 58。重配音依赖字幕准确，原声变调 --shift 接受 −8 到 8 之间的非零半音数。RVC 需要指定的授权模型。外接程序使用各自目录下 .venv\Scripts\python.exe，可用 --python 指定外部解释器。RVC 对应含 infer/cli.py 的版本，pyVideoTrans 对应含 cli.py 和 --output-dir 的版本。

Kokoro 和 Qwen 按字幕逐句对齐，禁止时间重叠。超过 1.22 倍语速仍无法放入时间窗时，先缩短译文。timings.json 记录各句实际起止和调速倍数。输出 dub.mp4、可用字幕和 report.json。配音版按视频分别操作，不改变人物嘴型。试听时检查背景声、重叠讲话、同步和专名。

## 当前验证范围

联网测试分别检查了公开 YouTube 视频下载及有赞助记录的视频预查。离线测试使用合成口播和旋律，包含广告候选、剪辑、分轨、双向配音和音轨替换。运行以下命令复测，任务目录必须是新路径。

~~~powershell
.\.venv\Scripts\python.exe -X utf8 smoke_audio.py jobs\audio-test
~~~

0.3 已在本机用 Python 教程复用 502 句语音并重新渲染和核验 19 章，另从 YouTube 重新下载，获取字幕和广告候选，使用新生成的中文男声及 Quick Sync 导出两章片头。外部 auto 的真实 Codex 登录调用、重叠访谈、指定声线 RVC、Qwen 与在线 TTS 仍需单独验收。分轨可能残留人声或误分音乐，字幕规则也可能遗漏软性植入。
