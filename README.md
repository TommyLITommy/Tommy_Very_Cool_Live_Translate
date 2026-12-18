# Live Translate — Windows 系统音频实时字幕

在 Windows 上直接抓取**系统最终混音后的输出**（扬声器、耳机或蓝牙耳机），实时识别英文；需要时再启用 DeepSeek 翻译成中文字幕。

默认只在本机做 **sherpa-onnx 流式英文识别**，不调用任何远端识别或翻译服务：

- 说话过程中英文就持续出现，不再等一句话说完才上传识别；
- 识别音频和识别文本都不离开本机；
- 需要中文时加 `--translate`，再由 DeepSeek 流式翻译；此时只发送最终英文文本和最近上下文，不上传音频；
- 纯识别不需要任何 API Key。

![悬浮字幕示意](docs/overlay_preview.png)

> 上图为悬浮字幕示意：斜体英文是边说边出的临时识别结果；已确认的字幕会保留原文。图中中文是在启动时加 `--translate` 后的效果。默认背景不透明度为 0.88，可在 `.env` 中调整。
>
> 更完整的实现说明（流式识别、VAD、线程模型、延迟来源和扩展方向）见 [docs/IMPLEMENTATION.md](docs/IMPLEMENTATION.md)；本次“流式识别 + 流式翻译”改造的专门说明见 [docs/STREAMING_IMPLEMENTATION.md](docs/STREAMING_IMPLEMENTATION.md)；本机 CPU/内存/GPU 实测见 [docs/RESOURCE_USAGE.md](docs/RESOURCE_USAGE.md)。

## 两种工作方式

### 流式模式（默认）

```text
Windows 最终混音
  │  16 kHz 单声道音频流
  ▼
sherpa-onnx X-ASR 本地流式模型（160ms 分块）
  │
  ├─ 说话过程中 ──► partial 英文（斜体实时显示，会不断修正）
  │
  └─ 停顿达到 STREAM_SILENCE_MS 或达到最长句长
         │
         ▼
      final 英文（作为正式字幕）
         │
         ├─ 默认：到这里结束，不调用远端服务
         │
         └─ 启动时加 --translate
                  │
                  ▼
        DeepSeek Chat（SSE 流式返回译文，关闭思考模式）
                  │
                  ▼
               中文逐段显示
```

### 整段模式（可选）

`ASR_BACKEND=deepseek`、`local` 或 `api` 时使用原来的整段识别流程：

```text
Windows 最终混音 → WebRTC VAD 按停顿切句 → 整段 WAV → 识别 → 翻译
```

这种方式会等待整句静音结束再发送音频；如果要做真正的“边说边出字”，请使用默认的 `streaming` 后端。

## 与在线 Web Speech 工具的速度差异

一些在线 Speech-to-Text 工具（例如使用浏览器 Web Speech API 的页面）看起来非常快，因为它们通常：

- 从浏览器麦克风直接取得音频；
- 持续流式识别，并显示灰色的 interim 文本；
- 只做英文识别，不做翻译；
- 将音频交给浏览器内置的云端识别服务。

本项目面对的是**系统混音输出**。为了接近这些工具的出字速度，当前版本改为本地流式 ASR：英文在说话过程中持续出现。启用翻译时，还需要在句子确认后调用 DeepSeek；中文无法在句子尚未说完时稳定翻译，否则会产生大量重复和回改。

## 功能

- 抓取 Windows 默认输出设备，自动跟随运行中的设备切换
- 支持普通扬声器、有线耳机、蓝牙耳机/蓝牙音箱的播放端点
- 流式识别：本地 sherpa-onnx X-ASR，160ms 分块，边说边出英文
- 可选流式翻译：加 `--translate` 后用 DeepSeek Chat SSE 逐段显示中文
- 可选后端：DeepSeek 整段识别 / 本地 faster-whisper / OpenAI 兼容识别接口
- 回环采集异常自动重连；指定设备不存在时启动前报错
- 置顶、可拖动、自动调整高度的悬浮字幕窗；也支持终端模式
- 识别或翻译失败的句子会标记错误并继续处理后续字幕
- 音频不落盘（本工具不保存捕获到的声音）

## 环境要求

- Windows 10 / 11
- Python 3.10 或更高版本（已在 3.14.7 上测试）
- DeepSeek API Key：只有加 `--translate`（或配置 `TRANSLATE=1`）时必需；默认纯识别不需要
- 首次使用流式识别时需要联网下载 X-ASR 模型（压缩包约 134 MB，解压后约 150 MB）
- 首次使用本地 faster-whisper 时需要下载 Whisper 模型（`small.en` 约 460 MB）
- 首次使用某个 sherpa-onnx/faster-whisper 模型需要网络；此后可离线运行识别

## 快速开始

### 1. 启动

双击 `run.bat`，或在项目目录中执行：

```bat
run.bat
```

`run.bat` 会在第一次运行时自动完成：

1. 创建 `.venv` 虚拟环境；
2. 安装 `requirements.txt` 中的依赖（首次可能需要几分钟）；
3. 如果不存在 `.env`，从 `.env.example` 复制一份（不会强制填写 Key）。

默认模式只做识别。等待字幕窗口出现 **“正在监听：……”**；首次使用流式识别时程序会先下载模型，加载完成后才开始抓取音频。

需要中文时，先在 `.env` 中填入 `DEEPSEEK_API_KEY=`，然后用 `run.bat --translate` 启动。

> 从旧版本升级：如果已经存在旧版 `.env`，需要把 `ASR_BACKEND` 改为 `streaming`；旧配置里的 `TRANSLATE=1` 会让翻译默认开启，想让翻译继续作为可选项则改为 `TRANSLATE=0`。

### 2. 手动安装（可选）

```bat
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
rem 只识别
.\.venv\Scripts\python.exe main.py
rem 识别 + 翻译（需先填 Key）
.\.venv\Scripts\python.exe main.py --translate
```

### 3. 默认就是纯识别

```bat
run.bat
```

不需要任何 API Key。默认流式识别会在本机完成，不调用任何云端识别或翻译接口。

### 4. 需要中文翻译时

在 `.env` 中填入：

```dotenv
DEEPSEEK_API_KEY=sk-...
```

然后启动：

```bat
run.bat --translate
```

也可以把 `.env` 的 `TRANSLATE=1` 作为持久默认值；`--no-translate` 用于临时关闭翻译。`--translate` 和 `--no-translate` 不能同时使用。

## 使用

### 界面模式（默认）

```bat
run.bat
```

- 默认只显示英文识别结果，不显示中文，也不调用 DeepSeek。
- 需要中文时用 `run.bat --translate` 启动（前提是 `.env` 已配置 `DEEPSEEK_API_KEY`）。
- 字幕会显示在屏幕底部居中位置，始终置顶。
- 说话时，悬浮窗底部会显示**斜体英文临时识别结果**，并随着语音不断修正。
- 一句话确认后，临时行消失，成为正式字幕；启用翻译时在原文下方显示中文。
- 启用翻译时，中文会随着 DeepSeek 返回的内容逐段更新。
- **拖动**：按住顶部标题栏拖动窗口。
- **关闭**：点击右上角 `×`，或右键菜单退出。
- **右键菜单**：复制最新字幕 / 清空字幕 / 退出。
- 窗口会拦截其矩形区域内的鼠标点击，如影响播放器操作，可把窗口拖到不遮挡的位置，或使用 `--console`。

如果全屏视频中看不到字幕，请把播放器切到**无边框窗口化全屏**或窗口模式。独占全屏（尤其部分游戏/播放器）可能盖住任何置顶窗口。

### 终端模式

```bat
run.bat --console
```

终端模式会输出正式的原文/译文对；默认只输出原文，启用翻译后等一句话翻译完成再一起输出原文和译文。**临时英文识别结果只在悬浮窗中显示**，不会在终端中刷新。在终端窗口按 `Ctrl+C` 结束。

### 选择音频输出设备

```bat
run.bat --list-devices
```

输出示例：

```text
Windows 音频输出设备：
  [0]    扬声器 (Realtek(R) Audio)
  [1]  * 耳机 (MOVA TPEAK Clip Pro)

  * = Windows 当前默认输出设备
```

不指定设备时，程序跟随 Windows 默认输出设备。如需锁定某个设备：

```bat
run.bat --device 1
run.bat --device "MOVA"
run.bat --device "耳机"
```

设备序号和名称片段来自 `--list-devices`。也可以在 `.env` 中设置 `SOURCE_DEVICE=`。

> 蓝牙耳机通常同时暴露“立体声/音乐”和“免提/通话”两个端点。优先选择立体声（Stereo）端点，音质更好。若其他软件同时占用了蓝牙耳机的麦克风，Windows 可能切换到免提端点，输出设备也可能变化；保持默认跟随通常可以自动适配。

### 运行中切换设备

未指定 `--device` 时，每秒检查一次 Windows 默认输出。切换蓝牙/扬声器后，程序会自动关闭旧回环并监听新设备。指定了 `--device` 时不会跟随系统默认变化。

## 配置

所有配置都在项目根目录的 `.env` 中，完整说明见 [.env.example](.env.example)。常用项：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | DeepSeek API Key；加 `--translate`（或 `TRANSLATE=1`）时必填；`ASR_BACKEND=deepseek` 时也用于识别 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | DeepSeek Chat 接口 |
| `DEEPSEEK_MODEL` | `deepseek-flash` | 翻译模型；也可换 `deepseek-v4-pro`（更慢） |
| `TRANSLATE` | `0` | 默认关闭翻译；设为 `1` 或启动时加 `--translate` 才启用 |
| `TRANSLATION_STREAM` | `1` | 设为 `1` 用 SSE 逐段显示译文；设为 `0` 等整句译文 |
| `TARGET_LANGUAGE` | `简体中文` | 译文语言 |
| `TRANSLATION_HISTORY` | `2` | 带给翻译模型的最近字幕条数，帮助理解上下文 |
| `ASR_BACKEND` | `streaming` | `streaming`（默认）、`deepseek`、`local` 或 `api` |
| `ASR_MODEL` | 空 | 留空时：streaming 用 `x-asr-160ms-punct-int8`；local 用 `small.en`；api 用 `whisper-1`；deepseek 不使用 |
| `STREAM_SILENCE_MS` | `400` | 流式识别：停顿多久确认一句话结束并开始翻译 |
| `STREAM_MAX_SEGMENT_SECONDS` | `12` | 流式识别：连续说话时的最长一段 |
| `STREAM_NUM_THREADS` | `1` | 流式识别解码线程数；默认 1 最省 CPU，CPU 很慢时再尝试 2~4 |
| `ASR_DEVICE` | `cpu` | 仅 local：`cpu` 或 `cuda` |
| `ASR_COMPUTE_TYPE` | `int8` | 仅 local：CPU 推荐 `int8`；CUDA 可尝试 `float16` |
| `ASR_LANGUAGE` | `en` | 仅 local/api：源语言；自动检测用 `auto` |
| `ASR_INITIAL_PROMPT` | 空 | 仅 local/api：领域词提示（人名、术语、课程名等） |
| `SOURCE_DEVICE` | 空 | 留空跟随默认输出；也可填序号或名称片段 |
| `VAD_SILENCE_MS` | `600` | 仅整段模式：静音多久后断句 |
| `MAX_SEGMENT_SECONDS` | `12` | 仅整段模式：连续语音最长分段 |
| `VAD_AGGRESSIVENESS` | `2` | 仅整段模式：VAD 激进程度 0~3 |
| `SUBTITLE_HISTORY` | `2` | 同屏显示最近几条正式字幕 |
| `SUBTITLE_BOTTOM_MARGIN` | `80` | 字幕距屏幕底部距离（按 100% 缩放时的像素） |
| `SUBTITLE_OPACITY` | `0.88` | 悬浮窗不透明度，`1.0` 为完全不透明 |

> DeepSeek Chat 当前可选模型为 `deepseek-flash` 与 `deepseek-v4-pro`。翻译默认使用更适合实时字幕的 `deepseek-flash`，并在请求中关闭思考模式；如官方后续调整模型名，修改 `DEEPSEEK_MODEL` 即可。

### 流式识别（默认）

默认配置：

```dotenv
ASR_BACKEND=streaming
ASR_MODEL=
STREAM_SILENCE_MS=400
STREAM_MAX_SEGMENT_SECONDS=12
STREAM_NUM_THREADS=1
```

- 使用 sherpa-onnx 的 X-ASR 中英双语流式模型，160ms 分块。它会在说话过程中给出带标点的 partial 英文；停顿达到 `STREAM_SILENCE_MS` 或达到最长句长时给出 final 文本。
- 默认使用 1 个解码线程以减少 CPU 占用；CPU 很慢时可以尝试 `STREAM_NUM_THREADS=2`（多线程在本机上会明显增加 CPU 消耗，收益有限，详见[资源实测](docs/RESOURCE_USAGE.md)）。
- 默认模型 ID：`x-asr-160ms-punct-int8`；可以改为 `x-asr-480ms-punct-int8`，后者分块更大、更新稍慢，但通常更稳。
- `ASR_MODEL` 也可以是一个已下载的 sherpa-onnx 流式模型目录。
- 首次使用会自动从 GitHub Releases 下载模型，压缩包约 134 MB；解压并缓存到：
  `%LOCALAPPDATA%\live-translate\models\`
- 如果 GitHub 下载失败，可以手动下载并解压模型，然后把解压后的目录路径填到 `ASR_MODEL`；或者切换到 `ASR_BACKEND=local` / `deepseek`。
- 流式识别完全在本机运行，不需要 DeepSeek Key；只有翻译才需要。
- 临时英文结果会不断被更正，这是流式识别的正常现象。正式的原文（以及启用翻译时的译文）在句子确认后才固定下来。

模型下载地址（160ms 版本）：

```text
https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-x-asr-160ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2
```

### DeepSeek 识别（可选，整段）

```dotenv
ASR_BACKEND=deepseek
```

- 调用 `POST https://api.deepseek.com/v1/tools/asr`，与翻译共用 `DEEPSEEK_API_KEY`。
- 自动检测语种，不传语言代码或提示词；因此 `ASR_LANGUAGE`、`ASR_INITIAL_PROMPT` 在该模式下无效。
- 一次请求发送完整音频，同步返回文本，不支持流式；单次最长 120 秒、最大 8 MiB。
- 需要先经过 VAD 静音断句，因此延迟高于默认流式模式。
- 每段音频会发送到 DeepSeek；如果不想上传音频，请改用默认的本地流式识别或本地 Whisper。
- 详见 [DeepSeek 语音识别官方文档](https://api-docs.deepseek.com/zh-cn/guides/asr/)。

### 本地 faster-whisper（可选，整段）

将 `.env` 改为：

```dotenv
ASR_BACKEND=local
ASR_MODEL=small.en
ASR_DEVICE=cpu
ASR_COMPUTE_TYPE=int8
ASR_LANGUAGE=en
```

- `small.en` 是只针对英语的模型，在速度和准确率之间比较均衡。
- 更高准确率可换成 `medium.en`（更慢、占用更多内存）。
- 需要识别其他语言时，换成多语言模型，例如 `small`、`medium` 或 `large-v3`，并相应修改 `ASR_LANGUAGE`。
- 第一次使用某个模型会自动下载到用户目录的 Hugging Face 缓存。国内网络下载困难时，在 `.env` 中取消注释：

  ```dotenv
  HF_ENDPOINT=https://hf-mirror.com
  ```

- 使用 CUDA 需设置：

  ```dotenv
  ASR_DEVICE=cuda
  ASR_COMPUTE_TYPE=float16
  ```

  还需系统中有 CTranslate2 能加载的 CUDA/cuBLAS/cuDNN 动态库；如果启动时报 `cublas64_12.dll` 等错误，改回 `cpu` + `int8` 即可。

### OpenAI 兼容云端识别（可选，整段）

设置 `ASR_BACKEND=api`，调用 OpenAI 兼容的 `/audio/transcriptions`：

```dotenv
ASR_BACKEND=api
ASR_MODEL=whisper-1
ASR_BASE_URL=
ASR_API_KEY=sk-...
```

| 提供方示例 | `ASR_BASE_URL` | `ASR_MODEL` 示例 |
| --- | --- | --- |
| OpenAI | 留空 | `whisper-1` 或 `gpt-4o-mini-transcribe` |
| Groq | `https://api.groq.com/openai/v1` | `whisper-large-v3-turbo` |
| 其他 OpenAI 兼容接口 | 按提供方文档填写 | 按提供方文档填写 |

未填写 `ASR_API_KEY` 时会回退读取 `OPENAI_API_KEY`。云端识别会把每段语音上传给对应服务商，而默认流式与本地 Whisper 模式都不会上传音频。

## 延迟与调优

默认流式模式下的时间线：

```text
说话 ──► 英文 partial 持续显示（每约 160ms 更新一次）
              │
              ▼
      静音达到 STREAM_SILENCE_MS ──► final 英文
                                      ├─ 默认：结束，不调用远端服务
                                      │
                                      └─ --translate：DeepSeek 首个中文 token
                                                       │
                                                       ▼
                                               中文逐段显示
```

- 英文是边说边出，不需要等一句话说完。
- 句子确认需要等待 `STREAM_SILENCE_MS`（默认 400 ms）的静音；这段时间有利于避免把句子切碎。默认模式下它决定正式英文字幕何时出现；启用翻译时也影响中文开始出现的时机。
- 启用翻译时，中文翻译要在句子确认后调用 DeepSeek，并受网络和模型首 token 时间影响；翻译流式显示不会降低首 token 延迟，但会让后续文字更快出现。默认纯识别没有这段网络等待。
- 连续说话时，每段最多 `STREAM_MAX_SEGMENT_SECONDS` 秒；达到上限会强制切分并生成正式字幕，启用翻译时同时开始翻译。
- 开发机上 X-ASR 160ms 模型处理约 9.5 秒测试音频耗时约 1.0 秒（近似实时系数约 0.11），临时英文结果会在说话过程中持续出现。

常用调节：

- `STREAM_SILENCE_MS=250`：正式字幕和中文翻译更早开始，但句子更容易被切碎；过小会使翻译上下文变差。
- `STREAM_SILENCE_MS=600`：句子更完整，正式字幕和中文出现更晚。
- `STREAM_MAX_SEGMENT_SECONDS=8`：连续说话时更早完成分段和翻译，但可能从句子中间截断。
- `ASR_MODEL=x-asr-480ms-punct-int8`：更新频率更低、通常更稳定；需要重新下载一个 134 MB 模型。
- `TRANSLATION_STREAM=0`：关闭流式译文，等待整句翻译完成后一次显示（通常更慢但更平稳）。
- 整段模式下的 `VAD_SILENCE_MS`、`VAD_AGGRESSIVENESS` 等参数只影响 `deepseek` / `local` / `api` 后端。

## 故障排查

| 现象 | 检查 |
| --- | --- |
| 一直显示“正在加载流式语音识别模型” | 首次正在从 GitHub 下载约 134 MB 模型；确认网络，可用 `--verbose` 查看下载进度。失败时可手动下载模型并把目录填到 `ASR_MODEL`，或换 `ASR_BACKEND=local` / `deepseek` |
| 英文临时结果反复变化 | 这是流式识别的正常行为；等 final 文本（临时行消失后）再作为正式字幕使用 |
| 没有临时英文、一直显示“正在监听” | 确认视频确实从所选设备播放；用 `--list-devices` 重新选择；确认播放器没有使用 WASAPI 独占模式/bit-perfect 输出 |
| 只有英文，没有中文 | 默认就不翻译；确认 `.env` 已设置 `DEEPSEEK_API_KEY`，并使用 `run.bat --translate` 启动（或 `TRANSLATE=1`） |
| 中文出现得比英文晚 | 翻译要等一句话静音确认后再发起 DeepSeek 请求；可以调低 `STREAM_SILENCE_MS` |
| 没有这个设备/设备被拔掉 | 重新连接后在 Windows 声音设置中启用，并重新运行或选默认跟随 |
| 字幕窗口挡住播放器鼠标操作 | 拖动窗口到别处；或运行 `--console`；或提高 `SUBTITLE_BOTTOM_MARGIN` |
| 全屏播放时看不到悬浮字幕 | 改用无边框窗口化全屏；独占全屏可能覆盖置顶窗口 |
| 显示“翻译失败：401/402/429 …” | 检查 API Key、账户余额/额度、并发限制、网络；确认 `DEEPSEEK_BASE_URL` |
| 翻译失败提示 `Model Not Exist` | 检查 `DEEPSEEK_MODEL` 是否为官方文档列出的模型名（当前为 `deepseek-flash` / `deepseek-v4-pro`） |
| 程序启动即提示配置错误 | 如果传了 `--translate`，检查 `.env` 中 `DEEPSEEK_API_KEY` 是否为空；默认纯识别不需要 Key。`ASR_BACKEND=deepseek/api` 仍需要各自的识别 Key |
| 启动报 CUDA / `cublas*.dll` 找不到 | 仅本地 Whisper 相关：将 `ASR_DEVICE=cpu`、`ASR_COMPUTE_TYPE=int8` |
| 蓝牙音质变差、设备自己变了 | Windows 把蓝牙切到了免提端点；关闭占用该设备麦克风的应用，重新选择立体声端点 |

## 命令行选项

```text
python main.py [--device DEVICE] [--console] [--translate | --no-translate] [--list-devices] [--verbose]
```

- `--device DEVICE`：设备序号或名称片段，覆盖 `.env` 中的 `SOURCE_DEVICE`
- `--console`：终端模式，不创建悬浮窗；输出正式字幕（原文，启用翻译时带译文）
- `--translate`：启用 DeepSeek 翻译，需要已配置的 Key 和网络
- `--no-translate`：关闭翻译，即使 `.env` 中设置了 `TRANSLATE=1`
- `--list-devices`：列出输出设备后退出
- `--verbose`：输出调试日志

## 项目结构

```text
main.py                      入口、参数解析、终端/悬浮窗选择
run.bat                      Windows 一键启动
live_translate/
  config.py                  .env 与配置校验
  audio.py                   WASAPI 回环采集、设备列表与切换重连
  streaming_asr.py           sherpa-onnx 本地流式识别、模型下载与缓存
  segmenter.py               WebRTC VAD 断句（整段模式使用）
  asr.py                     DeepSeek / 本地 faster-whisper / OpenAI 兼容识别
  translator.py              DeepSeek 翻译（普通与 SSE 流式）
  app.py                     采集→流式/整段识别→翻译线程流水线与事件
  overlay.py                 Tkinter 置顶字幕窗口（含临时英文行）
  console_ui.py              终端渲染
tests/                       单元/集成测试与测试音频
tools/measure_resources.py   CPU/内存资源测量脚本
docs/overlay_preview.png     字幕窗口示意图
docs/IMPLEMENTATION.md       实现方式与架构说明
docs/STREAMING_IMPLEMENTATION.md  流式识别与流式翻译改造说明
docs/RESOURCE_USAGE.md       CPU/内存/GPU 资源占用实测报告
```

## 测试

```bat
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

当前 17 个测试覆盖：

- VAD 断句、静音过滤和最长片段切分（整段模式）
- 流式识别事件（partial → final）的线程流水线
- 流式翻译增量事件与最终译文
- 识别器初始化失败、翻译失败等错误路径
- DeepSeek ASR 的 multipart 请求格式
- DeepSeek Chat 普通请求与 SSE 流式请求（含关闭思考模式）
- OpenAI 兼容转写接口请求格式
- 配置校验及后端选择
- 命令行 `--translate` / `--no-translate` 覆盖配置

测试用本地 HTTP mock 验证云端接口，不需要真实 API Key。真实 DeepSeek API 以及通过系统回环采集配合流式模型的完整手动验证需要在本机运行。

## 隐私说明

- **默认模式（纯识别）**：音频只在本机送入 sherpa-onnx；不发送任何数据，不调用远端接口。
- **启用翻译后**：只把识别文本和最近上下文发送给 DeepSeek Chat，不上传音频。
- **DeepSeek 识别模式**：每段语音会上传到 DeepSeek ASR；识别文本也会发送给 DeepSeek Chat。
- **本地 Whisper / OpenAI 兼容模式**：遵循各自后端的音频处理方式；本地 Whisper 不上传音频。
- 本工具不把捕获音频写入磁盘，也不保存字幕日志（除非用户重定向终端输出）。
- API Key 只从 `.env` 或环境变量读取，不写入日志。

## 已知限制

1. 英文是流式临时结果，会不断修正；只有 final 文本才是稳定字幕。
2. 启用翻译时，中文仍需等一句话确认后才开始，不能在句子尚未说完时稳定翻译；默认不翻译。
3. 背景音乐、掌声或噪声可能被流式模型或 VAD 误判，产生多余片段；可尝试调整静音阈值或更换后端。
4. 没有做说话人分离。
5. WASAPI 独占模式、部分受保护音频可能无法回环采集。
6. 悬浮窗置顶无法覆盖某些独占全屏窗口。
7. 悬浮窗会拦截鼠标操作，目前没有点击穿透或全局热键。
8. 各类队列无界；如果识别或翻译长期慢于实时速度，延迟会积累。
9. 本地流式模型的准确率与模型版本、CPU 性能和背景噪声有关；离线模型不会自动更新。
10. 翻译目标默认简体中文；默认识别模型支持中英双语，其他语种请选用合适的识别后端和模型。
# Tommy_Very_Cool_Live_Translate
