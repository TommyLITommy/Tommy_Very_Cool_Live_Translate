# 实现方式说明

本文档对应 `live-translate` 0.3.0，说明当前代码的**实际实现**。重点回答：

- 音频从哪里抓取、怎样进入模型？
- 什么时候才把音频或文本发给云端？
- 为什么现在能“边说边出英文”，而中文仍要等句子结束？
- 流式识别、整段识别、翻译、界面之间如何协作？
- 延迟从哪里来，怎样调优？

> 0.3.0 的关键变化：默认后端从“VAD 断句 + DeepSeek 整段识别”改成了**本机 sherpa-onnx 流式识别**，并增加了 DeepSeek SSE 流式翻译。

> 只想看本次流式改造的精简说明，可直接阅读 [STREAMING_IMPLEMENTATION.md](STREAMING_IMPLEMENTATION.md)。

> 翻译默认关闭。默认启动只做本机识别、不发送数据；需要中文时加 `--translate`（或配置 `TRANSLATE=1`）。

> CPU、内存和 GPU 的本机实测见 [RESOURCE_USAGE.md](RESOURCE_USAGE.md)。

## 1. 先给结论

当前共有四种识别后端：

| `ASR_BACKEND` | 识别位置 | 是否流式 | 识别音频是否上传 | 什么时候出现英文 | 是否需要 DeepSeek ASR Key |
| --- | --- | --- | --- | --- | --- |
| `streaming`（默认） | 本机 sherpa-onnx | **是** | 否 | 说话过程中持续出现，持续修正 | 否 |
| `deepseek` | DeepSeek 云端 | 否 | 是 | 一段音频结束后 | 是 |
| `local` | 本机 faster-whisper | 否 | 否 | 一段音频结束后 | 否 |
| `api` | OpenAI 兼容云端 | 否 | 是 | 一段音频结束后 | 该接口自己的 Key |

因此，之前“只有触发 VAD 才把音频发给 AI”的结论**只适用于后半三种整段模式**。在默认的 `streaming` 模式下：

- 回环采集到的音频会连续送入本机流式模型，不需要等 VAD；
- 英文 partial 文本在说话过程中不断更新；
- 默认只识别、不翻译，也不向任何远端接口发送数据；
- 启用翻译后，只把 final 识别文本和最近上下文发给 DeepSeek 做翻译，音频本身不上传；
- 启用翻译时，中文仍要等一句话确认（默认停顿 400 ms）后才发起请求，并由 DeepSeek 流式返回。

## 2. 总体架构

### 2.1 默认流式路径

```text
Windows 最终混音（WASAPI Loopback）
        │  16 kHz / 单声道 / 100ms 一块
        ▼
本机音频块队列
        │
        ▼
sherpa-onnx OnlineRecognizer（X-ASR 流式模型）
        │
        ├── partial 文本 ──► PARTIAL 事件 ──► 悬浮窗斜体临时行
        │
        └── 停顿/最长句长 ──► final 文本 ──► SOURCE 事件
                                                │
                                                ▼
                                  DeepSeek Chat SSE（流式翻译）
                                                │
                              ┌─────────────────┴─────────────────┐
                              ▼                                   ▼
                    TRANSLATION_DELTA                   TRANSLATION / DONE
                              │                                   │
                              └──────────────► 悬浮窗逐段中文 ◄───┘
```

### 2.2 整段路径（非 streaming 后端）

```text
Windows 最终混音
        │
        ▼
WebRTC VAD 断句（30ms 帧）
        │  完整语音片段（含预缓冲和尾静音）
        ▼
DeepSeek 整段识别 / 本地 faster-whisper / OpenAI 兼容识别
        │
        ▼
DeepSeek Chat 翻译（普通请求或 SSE 流式）
```

## 3. 音频采集

### 3.1 WASAPI 回环而不是麦克风

程序使用 `soundcard` 的 WASAPI loopback，采集 Windows 输出端点的最终混音：

- 不需要麦克风权限；
- 不需要 Stereo Mix；
- 不需要虚拟声卡；
- 普通扬声器、有线耳机、蓝牙耳机/音箱的播放端点都可以使用；
- 捕获实现位于 [`audio.py`](../live_translate/audio.py) 的 `LoopbackSource`。

每次从 WASAPI 读取 1600 个采样点，即 100 ms、16 kHz、单声道 float32 音频。设备采样率转换和声道混合由 WASAPI 完成。

### 3.2 设备选择与跟随

- 不指定设备：跟随 Windows 当前默认输出，约每秒检查一次；切换扬声器/蓝牙后会关闭旧回环并重新打开新设备。
- 指定设备：`--device` 或 `.env` 的 `SOURCE_DEVICE`，支持设备序号、名称片段或设备 ID。
- 启动时会先校验设备；明确指定的设备不存在会直接报错。
- 采集中断时显示“音频采集中断，正在重试”，每秒重试。
- 每个采集线程先调用 `CoInitializeEx`；`soundcard` 只在导入它的线程初始化 COM，新线程不初始化会报 `0x800401f0`。

### 3.3 蓝牙注意事项

蓝牙耳机通常同时有“立体声/音乐”和“免提/通话”两个端点。本工具应选择立体声端点。若其他软件占用蓝牙麦克风，Windows 可能切到免提端点，音质和设备标识会变化；默认跟随逻辑会适配新的默认输出。

## 4. 默认流式识别

实现位于 [`streaming_asr.py`](../live_translate/streaming_asr.py)。

### 4.1 模型与推理

- 使用 `sherpa-onnx.OnlineRecognizer.from_transducer`。
- 默认模型：`x-asr-160ms-punct-int8`，中英双语、带标点，模型分块 160 ms。
- 可选模型：`x-asr-480ms-punct-int8`，分块 480 ms，更新频率稍低。
- 模型输入：16 kHz、单声道、float32。
- 采集线程把 100 ms 音频块放入队列；识别线程按块调用 `stream.accept_waveform()`，然后尽可能调用 `decode_stream()`。
- 推理在本机 CPU 上运行，不需要 GPU；默认 1 个解码线程，可用 `STREAM_NUM_THREADS` 配置。多线程会增加 CPU 消耗，详见 [RESOURCE_USAGE.md](RESOURCE_USAGE.md)。

### 4.2 为什么能边说边出英文

流式模型在音频到达时不断解码，输出的是当前整句的临时文本。程序会把同一句话的临时文本更新成：

```text
Hello
Hello and
Hello and welcome.
Hello and welcome. This is
Hello and welcome. This is a test of ...
```

这些更新以 `PARTIAL` 事件发送到界面临时区域（当前在悬浮窗中显示）。临时文本可能被修正，最终以 endpoint 时的 final 文本为准。

### 4.3 一句话怎样结束

使用 sherpa-onnx 的 endpoint detection：

```python
enable_endpoint_detection=True
rule1_min_trailing_silence=2.4
rule2_min_trailing_silence=STREAM_SILENCE_MS / 1000
rule3_min_utterance_length=STREAM_MAX_SEGMENT_SECONDS
```

- `rule2`：检测到语音后，尾部静音达到 `STREAM_SILENCE_MS`（默认 400 ms）即确认一句话结束；
- `rule3`：连续说话达到 `STREAM_MAX_SEGMENT_SECONDS`（默认 12 秒）强制结束；
- `rule1` 用于处理长时间的前导静音，避免一直保留无用状态。

一句话结束时：

1. 识别器检测到 endpoint，随后调用 `recognizer.reset(stream)` 清空状态；
2. 返回 final 文本；
3. 程序发出 `PARTIAL` 空文本以清除悬浮窗临时行；
4. 发出 `SOURCE` 事件，正式原文进入翻译队列。

### 4.4 模型下载与缓存

模型不在源码仓库里，首次使用自动从 GitHub Releases 下载：

- 160ms 版本压缩包约 134 MB；
- 解压并缓存到 `%LOCALAPPDATA%\live-translate\models\`；
- 下载完成后删除压缩包；
- 已存在完整模型目录时直接加载，不重复下载；
- `ASR_MODEL` 也可以直接指向已下载的模型目录。

当前自动下载的别名：

- `x-asr-160ms-punct-int8`
- `x-asr-480ms-punct-int8`

模型目录里需要至少包含 `tokens.txt`、`encoder*.onnx`、`decoder*.onnx`、`joiner*.onnx`。缺少时会报错。

### 4.5 启动顺序

采集线程先等待 `_asr_ready` 事件；识别器初始化失败时不会开始采集。因此：

- 模型首次下载/加载期间不会抓取音频；
- 看到字幕窗的“正在监听：设备名”后才开始进入识别流程；
- 下载较慢时界面会停留在“正在加载流式语音识别模型”，但没有百分比进度条。

## 5. 翻译与流式显示（可选）

实现位于 [`translator.py`](../live_translate/translator.py)。

只有通过 `--translate` 或配置 `TRANSLATE=1` 明确开启翻译，并且 `DEEPSEEK_API_KEY` 已配置时，程序才会创建翻译线程并发起 DeepSeek 请求。默认纯识别不调用该模块的网络接口。

### 5.1 模型和请求

- 默认模型：`deepseek-flash`；
- 默认温度：`0.2`；
- 显式传入 `thinking: {"type": "disabled"}`，关闭思考模式；
- 只输出译文，不输出原文、解释或前缀；
- 每次请求携带最近 `TRANSLATION_HISTORY`（默认 2）条成功译文作为上下文；
- 翻译接口返回空内容、超时或错误时，该条显示错误，不阻塞后续字幕。

### 5.2 流式翻译

`DeepSeekTranslator.translate_stream()` 使用：

```text
POST /chat/completions  stream=true
```

具体过程：

1. 识别线程在句子 final 后发出原文事件；如果启用了翻译，把 `{id, source}` 放入翻译队列；
2. 翻译线程检查翻译器是否提供 `translate_stream`，且 `TRANSLATION_STREAM=1`；
3. 对每个 SSE chunk 提取 `delta.content`；
4. 每收到一段文本就发出 `TRANSLATION_DELTA(caption_id, text)`；
5. 流结束后再发出一次 `TRANSLATION(caption_id, 完整译文)` 和 `DONE(caption_id)`。

界面收到 `TRANSLATION_DELTA` 时就追加显示中文，因此不必等待整个译文生成完。单个句子的中文首 token 仍受网络和模型首 token 时间影响。

### 5.3 为什么不对 partial 英文直接翻译

partial 文本还会被模型修正，比如：

```text
Hello and we
→ Hello and welcome.
```

如果每个 partial 都调用翻译：

- API 调用量成倍增加；
- 译文会经常闪烁和回改；
- 某些 partial 会被翻译成不同意思，造成字幕重复。

因此当前策略是：**英文 partial 本地实时显示；中文等 final 后翻译**。如果愿意接受额外请求和回改，可以在此基础上增加“partial 预览翻译”，但默认不开启。

## 6. 整段识别与 VAD（可选后端）

核心代码在 [`segmenter.py`](../live_translate/segmenter.py)。只有 `ASR_BACKEND` 为 `deepseek`、`local` 或 `api` 时才使用 VAD 分段。

### 6.1 参数与帧粒度

| 参数 | 默认值 | 实际帧数（30 ms/帧） | 说明 |
| --- | --- | --- | --- |
| WebRTC VAD 帧长 | 30 ms | 1 帧 | 固定 |
| `VAD_PRE_ROLL_MS` | 400 ms | 最多 14 帧，约 420 ms | 语音开始前保留的预缓冲 |
| `VAD_MIN_SPEECH_MS` | 350 ms | 至少 12 个语音帧，约 360 ms | 不足则丢弃 |
| `VAD_SILENCE_MS` | 600 ms | 20 帧 | 连续静音达到该长度即结束 |
| `MAX_SEGMENT_SECONDS` | 12 s | 400 帧 | 片段总长上限，含预缓冲 |
| 尾部保留 | 150 ms | 最多 5 帧 | 结束时只保留短尾静音 |

### 6.2 状态机

1. **空闲且是静音**：只进入预缓冲队列，不产生识别请求。
2. **空闲且是语音**：进入收集状态，把预缓冲放到片段开头。
3. **收集且是语音**：继续追加。
4. **收集且是静音**：追加并计数；达到静音阈值或片段长度上限时结束。
5. **结束**：裁掉多余尾静音；语音帧数不足最小时长则丢弃；否则输出完整片段。
6. **最长片段截断**：不携带上一段音频继续，避免同一句被识别两遍，代价是可能从句子中间切开。

预缓冲中可能包含语音开始前约 0.4 秒的静音；这部分会随片段一起送去识别。

### 6.3 什么时候发给 AI

整段模式下：

- 纯静音不发送；
- 语音开始后，要等一段结束才发送；
- 发送的是整段 WAV，不是流式音频；
- 不满足最小时长的片段丢弃；
- 背景音乐可能触发 VAD。

DeepSeek 整段识别接口是 `POST https://api.deepseek.com/v1/tools/asr`，自动检测语种，没有语言或提示词参数，单请求最长 120 秒、最大 8 MiB。当前片段默认最长 12 秒，满足限制。官方文档：<https://api-docs.deepseek.com/zh-cn/guides/asr/>。

## 7. 线程模型、队列与事件

编排逻辑在 [`app.py`](../live_translate/app.py) 的 `LiveApp`。

### 7.1 线程

| 线程 | 作用 |
| --- | --- |
| `live-capture` | 等待识别器就绪；运行 `AudioSource.run()`；流式模式直接转发音频块，整段模式交给 VAD |
| `live-asr` | 初始化识别器；流式模式下持续 `feed()`，整段模式下 `transcribe()`；发出 partial/source；把 final 文本放入翻译队列 |
| `live-translation`（仅启用翻译时） | 初始化翻译器；逐条翻译；流式时发出 `TRANSLATION_DELTA`，最终发出 `TRANSLATION` 和 `DONE` |
| 主线程/UI 线程 | Tkinter 事件循环或终端事件循环；更新界面 |

工作线程均为 daemon 线程。`LiveApp.stop()` 设置停止事件、投放哨兵并尝试 join。

### 7.2 队列

```text
采集线程 ── 原始音频/已断句片段队列 _segments ──► 识别线程
识别线程 ── 待翻译字幕队列 _captions ────────────► 翻译线程
识别线程 ── 事件队列 events ──────────────────────► 界面线程
翻译线程 ── 事件队列 events ──────────────────────► 界面线程
```

工作队列都是无界的 `queue.Queue`。如果识别或翻译持续慢于播放速度，延迟会累积，程序不会主动丢字幕。

### 7.3 事件

| 事件 | 含义 |
| --- | --- |
| `status` | 加载、监听、设备切换、重试等状态 |
| `partial` | 当前正在识别中的英文临时文本；空字符串表示清除临时行 |
| `source` | 一段 final 英文识别完成 |
| `translation_delta` | 流式译文增量 |
| `translation` | 该条字幕的完整译文 |
| `translation_error` | 该条翻译失败 |
| `done` | 该条字幕处理结束 |
| `error` | 非致命运行错误，例如单段识别失败 |
| `fatal` | 初始化或采集的致命错误，随后停止工作线程 |

`source`、`translation`、`done` 都带 `caption_id`；`partial` 不属于某条正式字幕。识别线程和翻译线程并发，所以不同字幕的事件可能交错，但同一 `caption_id` 的事件会配对。

`translation_delta`、`translation`、`translation_error` 只有在启用翻译时才会出现；默认纯识别只产生识别相关事件。

### 7.4 错误恢复

- 识别单段失败：记录日志，发布 `error`，继续处理后续片段；流式模式会尝试 `reset()` 流状态。
- 翻译单段失败：该条字幕保留原文，显示翻译错误，继续下一条；已经显示的流式译文会被清空，避免留下半句。
- 识别器或翻译器初始化失败：发布 `fatal`，设置停止事件。
- 手机/蓝牙输出设备失败：采集线程重连；明确指定的设备在启动前错误校验。

## 8. 界面实现

### 8.1 悬浮字幕

实现位于 [`overlay.py`](../live_translate/overlay.py)。

- Tkinter 无边框窗口，置顶；
- 默认透明度 0.88，可配置；
- 自动适配 Windows 高 DPI；
- 顶部状态栏显示监听设备、加载状态和错误状态；
- 按住标题栏拖动；右键菜单支持复制最新字幕、清空和退出；右上角 `×` 或 `Esc` 关闭；
- 显示最近 `SUBTITLE_HISTORY` 条正式字幕；
- 流式模式额外在底部显示斜体英文临时行；
- 默认纯识别只显示原文；启用翻译后，正式字幕先显示原文和“翻译中…”，再随着 `translation_delta` 更新中文；
- 窗口高度随内容自动调整，并受屏幕高度上限约束；超出部分自动滚动到最新字幕；
- 每 40 ms 从事件队列取事件，所有 Tk 控件操作都在主线程完成。

窗口会拦截其矩形区域内的鼠标点击，因此覆盖播放器控制区时可能影响鼠标操作。

### 8.2 终端模式

- 默认只把原文输出到 stdout；启用翻译后输出原文/译文对；
- 状态和错误输出到 stderr；
- 正式字幕暂存，等该条完成后输出；启用翻译时等译文结束后一起输出原文和译文；
- 流式临时英文行和翻译增量不会在终端刷新（仅悬浮窗显示）；这保证重定向到文件时输出仍可读；
- `Ctrl+C` 停止。

## 9. 延迟从哪里来

默认流式模式的时间线：

```text
说话
  → 英文 partial 约每个模型分块（默认 160ms）更新一次
  → 尾部静音达到 STREAM_SILENCE_MS（默认 400ms）或句长上限
  → final 英文
  ├─ 默认：结束
  └─ 启用翻译：DeepSeek 请求首 token → 中文随着 SSE 逐段显示
```

英文识别不再是瓶颈：开发机上 X-ASR 160ms 模型处理约 9.5 秒测试音频耗时约 1 秒（近似实时系数 0.11）；临时英文在音频播放过程中就出现。默认纯识别在 final 后没有网络等待；启用翻译后，中文仍需等句子确认，并受 DeepSeek 首 token 延迟影响；`TRANSLATION_STREAM` 只减少“整段译文生成完再显示”的等待，不减少首 token 时间。

整段模式的时间线则包含：

```text
说话结束 → VAD_SILENCE_MS（默认 600ms）→ 整段上传/本地识别
→ （启用翻译时）DeepSeek 翻译请求 → 完整译文
```

连续说话且没有停顿时，整段模式会等到 `MAX_SEGMENT_SECONDS=12` 才发送；相比之下，流式模式会立即显示 partial 英文。

### 为什么与浏览器 Web Speech 工具速度不同

一些在线语音转文字工具（例如 CodeKeet、PublicSoftTools 的页面）使用浏览器 Web Speech API：

- 输入是**麦克风**，不是系统混音；
- 浏览器持续进行流式识别，并显示 interim 文本；
- 通常只做英文识别；
- 音频由浏览器内置的云端服务处理。

本工具面对系统音频输出；启用翻译时还要额外完成翻译。此前版本使用“VAD 等整句 + 整段 DeepSeek 识别”，所以英文也只能等句子结束才出现，自然比这些工具慢。0.3.0 的流式识别就是针对这个差距的改造。

## 10. 调优参数

配置文件为 `.env`，模板见 [`.env.example`](../.env.example)。默认流式模式相关：

| 变量 | 默认 | 调整效果 |
| --- | --- | --- |
| `TRANSLATE` | 0 | 设为 1 或启动时加 `--translate` 才启用翻译 |
| `STREAM_SILENCE_MS` | 400 | 调低正式字幕/中文更早出现，但句子更容易被切碎；调高出字更稳但更慢 |
| `STREAM_MAX_SEGMENT_SECONDS` | 12 | 调低可限制连续说话时的等待；可能截断句子 |
| `STREAM_NUM_THREADS` | 1 | 解码线程数；默认 1 最省 CPU；多线程会增加 CPU 消耗 |
| `TRANSLATION_STREAM` | 1 | 设为 0 后等待整句译文，不显示增量 |
| `ASR_MODEL` | 空 | 留空自动选 160ms 模型；可改为 `x-asr-480ms-punct-int8` 或本地目录 |
| `TRANSLATION_HISTORY` | 2 | 带给翻译的最近字幕数；减少可略降 token 数 |

整段模式相关：

| 变量 | 默认 | 调整效果 |
| --- | --- | --- |
| `VAD_AGGRESSIVENESS` | 2 | 调到 3 更保守，减少音乐/噪声误触发，但可能漏掉轻声 |
| `VAD_SILENCE_MS` | 600 | 调低更快但更容易切碎；调高出字更慢但句子更完整 |
| `VAD_MIN_SPEECH_MS` | 350 | 调高可过滤短噪声，但更可能漏掉短词 |
| `MAX_SEGMENT_SECONDS` | 12 | 连续说话时最长分段 |
| `VAD_PRE_ROLL_MS` | 400 | 调高更不容易切掉首字，但会增加每段送出的静音 |

## 11. 隐私

- **默认模式（纯识别）**：音频只在本机送入 sherpa-onnx；不向任何远端接口发送数据。
- **启用翻译后**：只把识别文本和最近上下文发给 DeepSeek Chat，不上传音频。
- **DeepSeek 整段识别**：每段语音上传到 DeepSeek ASR；识别文本也会发给 DeepSeek Chat。
- **本地 Whisper**：音频只在本机处理；启用翻译时只上传识别文本。
- **OpenAI 兼容识别**：每段语音发送给对应服务商。
- 本工具不把捕获音频写入磁盘，也不保存字幕日志（除非用户重定向终端输出）。
- API Key 只从 `.env` 或环境变量读取，不写入日志。

## 12. 测试与验证

```bat
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

当前 17 个测试覆盖：

- VAD 断句、静音过滤和长片段切分（整段模式）；
- 流式识别 partial → final 事件流水线；
- 流式翻译增量和最终译文；
- 识别器初始化失败与错误路径；
- DeepSeek ASR 的 multipart 请求格式；
- DeepSeek Chat 普通请求与 SSE 流式请求（含关闭思考模式）；
- OpenAI 兼容转写请求；
- 配置校验、后端选择，以及命令行 `--translate` / `--no-translate` 覆盖配置。

开发过程中还做过以下手动验证：

- 使用 sherpa-onnx X-ASR 160ms 模型对真实测试音频流式识别，partial 英文随音频持续出现，停顿后产生 final；
- 自动下载/解压模型的缓存流程；
- 使用本地 Mock DeepSeek 服务验证“流式识别 → final 英文 → SSE 翻译 → 最终译文”的前后端事件；
- 悬浮字幕窗显示临时英文行、正式原文、流式译文，自动高度、拖动和关闭；
- Windows 默认蓝牙输出的回环采集与本地 Whisper 整段识别。

真实 DeepSeek API 调用依赖用户自己的 Key；自动化测试使用本地 Mock，不依赖外网。

## 13. 已知限制

1. 英文是临时 partial 结果，会回改；final 才算稳定。
2. 启用翻译时，中文仍需等一句话通过 endpoint 后才能开始，不是边说中文边显示；默认不翻译。
3. 背景音乐、掌声或噪声可能被流式模型或 VAD 误判为语音。
4. 连续说话且没有停顿时，按 `STREAM_MAX_SEGMENT_SECONDS` 截断；可能切开句子。
5. 没有做说话人分离。
6. WASAPI 独占模式、部分受保护音频可能无法回环采集。
7. 悬浮窗无法覆盖某些独占全屏窗口，且会拦截鼠标操作。
8. 默认流式模型在中英双语上工作，但翻译目标默认为简体中文；其他语言需调整模型和后端。
9. 模型下载依赖 GitHub Releases；若网络不可达，需要手动放置模型目录或换后端。
10. 队列无界，识别或翻译持续落后于实时速度时延误会积累。

## 14. 若要做更极致的实时体验

- 降低 `STREAM_SILENCE_MS`（例如 250 ms）以更早生成正式字幕/开始翻译；
- 使用 160ms 模型而不是 480ms 模型；
- 在 DeepSeek 可用区域选择更低网络延迟的节点或代理；
- 如果接受更高的 API 调用成本，可以在 partial 稳定后发起“预览翻译”，并合并连续一致的译文；
- 使用支持流式输出的其他 ASR/翻译服务，或自托管模型；
- 默认即是英文实时字幕；需要翻译时才加 `--translate`。

## 15. 文件索引

| 文件 | 作用 |
| --- | --- |
| [`main.py`](../main.py) | 入口、命令行参数、终端/界面模式切换 |
| [`live_translate/config.py`](../live_translate/config.py) | `.env` 读取和配置校验 |
| [`live_translate/audio.py`](../live_translate/audio.py) | WASAPI 回环、设备解析、默认设备跟随与重连 |
| [`live_translate/streaming_asr.py`](../live_translate/streaming_asr.py) | sherpa-onnx 流式识别、模型下载/缓存 |
| [`live_translate/segmenter.py`](../live_translate/segmenter.py) | WebRTC VAD 断句（整段模式） |
| [`live_translate/asr.py`](../live_translate/asr.py) | DeepSeek / 本地 Whisper / OpenAI 兼容整段识别 |
| [`live_translate/translator.py`](../live_translate/translator.py) | DeepSeek 翻译（普通和 SSE 流式） |
| [`live_translate/app.py`](../live_translate/app.py) | 线程、队列、事件与编排 |
| [`live_translate/overlay.py`](../live_translate/overlay.py) | 悬浮字幕窗口 |
| [`live_translate/console_ui.py`](../live_translate/console_ui.py) | 终端渲染 |
| [`README.md`](../README.md) | 使用说明、配置表和故障排查 |
