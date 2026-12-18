# 流式识别与流式翻译实现说明（0.3.0）

本文档专门说明 0.3.0 的“本地流式识别（默认）”和“可选的 DeepSeek 流式翻译”改造。
完整的多后端架构、VAD 细节和线程模型见 [IMPLEMENTATION.md](IMPLEMENTATION.md)。

## 1. 改造目标与结果

| 项目 | 改造前（0.2.0） | 改造后（0.3.0） |
| --- | --- | --- |
| 英文识别触发 | VAD 检测语音，等一段结束 | 系统音频持续送入本地流式模型 |
| 英文出现时机 | 一段音频全部识别完后才显示 | 说话过程中持续显示，持续修正 |
| 识别音频 | 上传 DeepSeek ASR | 只在本机处理，不上传 |
| 翻译触发 | 收到完整英文后（若启用） | 收到 final 英文后；默认不触发，加 `--translate` 才触发 |
| 翻译显示 | 等整段译文生成完 | 启用翻译时用 SSE 流式显示译文增量 |
| 默认依赖 | `faster-whisper`（如选本地）/ DeepSeek ASR | `sherpa-onnx` + X-ASR 模型 |
| 首次启动 | 下载 Whisper 模型（如选本地） | 下载 X-ASR 模型（约 134 MB） |

核心结论：

- **英文可以边说边出**：说话过程中以斜体临时字幕显示 partial 文本。
- **默认纯识别**：只在本机处理音频，不向任何远端接口发送数据，也不需要 API Key。
- **中文按需开启**：加 `--translate` 后，句子确认才会调用 DeepSeek，译文通过 SSE 逐段显示。
- **启用翻译时不上传音频**：只有 final 英文和最近上下文发给 DeepSeek 翻译。

## 2. 运行时结构

```text
Windows 最终混音（WASAPI Loopback，16 kHz 单声道）
        │
        │ 100 ms 音频块，连续不断
        ▼
[采集线程] ──► _segments 队列
                    │
                    ▼
[识别线程] sherpa-onnx 流式识别
        │
        ├─ partial ──► PARTIAL 事件 ──► [界面线程] 斜体临时英文行
        │
        └─ final ──► SOURCE 事件 ──► [界面线程] 正式原文
                    │
                    ├─ 默认：到此结束，不调用远端服务
                    │
                    └─ 启动时加 --translate
                              │
                              ▼
                     _captions 队列
                              │
                              ▼
                    [翻译线程] DeepSeek Chat SSE
                              │
                              ├─ TRANSLATION_DELTA ─► 逐段中文
                              └─ TRANSLATION / DONE ─► 完成
```

音频块、字幕和事件都不落盘。界面线程只消费事件队列，不直接操作工作线程的数据结构。

## 3. 音频采集

实现位于 [`live_translate/audio.py`](../live_translate/audio.py)。

- 使用 `soundcard` 的 WASAPI loopback 抓取 Windows 输出端点的最终混音，不经过麦克风。
- 每次读取 1600 个采样点 = 100 ms = 16 kHz 单声道 float32。
- 支持扬声器、有线耳机、蓝牙耳机/音箱的播放端点。
- 不指定设备时跟随 Windows 默认输出，约每秒检查一次并自动切换。
- 采集异常显示“音频采集中断，正在重试”；启动时指定不存在的设备直接报错。
- 每个采集线程都会调用 `CoInitializeEx`，避免 `soundcard` 在子线程报 `0x800401f0`。
- 采集线程启动前会等待识别器完成初始化；模型下载/加载期间不会开始抓音频。

## 4. 本地流式识别

实现位于 [`live_translate/streaming_asr.py`](../live_translate/streaming_asr.py)。

### 4.1 模型

- 使用 `sherpa-onnx.OnlineRecognizer.from_transducer()`。
- 默认模型：`x-asr-160ms-punct-int8`。
  - 中英双语；
  - 带标点；
  - 音频分块约 160 ms；
  - 模型来自 X-ASR 的 sherpa-onnx 导出。
- 可选模型：`x-asr-480ms-punct-int8`，分块 480 ms，更新更慢但通常更稳。
- 输入：16 kHz、单声道、float32 音频。
- CPU 推理，默认 1 个解码线程（`STREAM_NUM_THREADS` 可配置），不要求 GPU。本机资源实测见 [RESOURCE_USAGE.md](RESOURCE_USAGE.md)。
- 识别器只初始化一次，之后对所有音频块复用同一个 stream。

### 4.2 模型下载与缓存

- 首次使用自动下载模型压缩包，约 134 MB，解压后放在：

  ```text
  %LOCALAPPDATA%\live-translate\models\
  ```

- 如果目标目录里已经有完整的模型文件，则跳过下载。
- 下载先写 `.part` 临时文件，校验字节数后再改名；解压时支持 `tarfile` 数据过滤（兼容旧版 Python 的降级处理）。
- 解压成功后删除压缩包。
- 识别模型目录只包含缓存数据，不影响源码；可以手动复制到另一台机器，并把 `ASR_MODEL` 设为该目录。
- `ASR_MODEL` 接受模型别名或本地目录；未知别名会提示可用的自动下载模型。

模型别名与下载地址定义在 `streaming_asr.py` 的 `_MODEL_SPECS` 中。X-ASR 模型文档：<https://k2-fsa.github.io/sherpa/onnx/x-asr/index.html>。

### 4.3 音频怎样进入模型

识别线程循环执行：

```python
samples = np.asarray(block, dtype=np.float32).reshape(-1)
stream.accept_waveform(16000, samples)
while recognizer.is_ready(stream):
    recognizer.decode_stream(stream)
text = recognizer.get_result(stream)
is_endpoint = recognizer.is_endpoint(stream)
```

- 采集线程不做 VAD 断句，音频块在排队后持续送入。
- 流式模型内部按自己的分块（默认 160 ms）逐步输出；界面看到的是当前整句的 partial 文本。
- partial 文本可能多次修正，例如 `Hello and we` → `Hello and welcome.`。
- 识别最终文本的时机由 endpoint detection 决定，而不是由 VAD 决定。

### 4.4 句子结束条件

初始化识别器时配置：

```python
enable_endpoint_detection=True
rule1_min_trailing_silence=2.4
rule2_min_trailing_silence=STREAM_SILENCE_MS / 1000
rule3_min_utterance_length=STREAM_MAX_SEGMENT_SECONDS
```

- `rule2`：检测到语音后，尾部静音达到 `STREAM_SILENCE_MS`（默认 400 ms）即认为句子结束。
- `rule3`：连续说话达到 `STREAM_MAX_SEGMENT_SECONDS`（默认 12 秒）强制结束。
- `rule1`：处理长时间前导静音的情况；它不是主要的中文出字延迟来源。

句子结束后：

1. 识别器返回 final 文本；
2. 调用 `recognizer.reset(stream)` 清空该句状态；
3. 工作线程发出 `PARTIAL(text="")`，让界面清除临时行；
4. 发出 `SOURCE` 事件；
5. 如果启用翻译，把 final 文本放入翻译队列。

### 4.5 为什么能降低英文延迟

旧方案需要同时等待：

```text
语音结束 → VAD 静音确认 → 上传整段 WAV → 云端识别完成 → 显示英文
```

流式方案只需等待：

```text
首个模型分块解码完成 → 显示当前 partial 英文
```

使用默认 160 ms 模型时，用户在说话过程中就会看到文字逐步出现。句子确认的 400 ms 静音影响“正式字幕”的出现时间，启用翻译时也影响中文翻译的开始时间，但不影响临时英文字幕。

## 5. 流式翻译（可选，`--translate`）

实现位于 [`live_translate/translator.py`](../live_translate/translator.py)。

翻译默认关闭；只有启动时加 `--translate` 或配置 `TRANSLATE=1`，并且配置了 `DEEPSEEK_API_KEY` 时，翻译线程才会被创建并调用 DeepSeek。默认纯识别不会运行本节所述的网络流程。

### 5.1 请求配置

- 模型：`deepseek-flash`。
- 温度：`0.2`。
- 显式关闭思考模式：`extra_body={"thinking": {"type": "disabled"}}`。
- `max_tokens=1024`。
- 携带最近 2 条已成功翻译的字幕作为上下文（`TRANSLATION_HISTORY`）。
- 系统提示要求只输出译文，不解释、不加前缀、保留专有名词。

DeepSeek Chat 文档：<https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/>。

### 5.2 SSE 流式输出

`DeepSeekTranslator.translate_stream()` 使用 `stream=True` 调用 `/chat/completions`，从每个 chunk 的 `delta.content` 提取新增文本并 `yield`。

启用翻译后，翻译线程对每条字幕：

1. 获取 final 英文；
2. 若 `TRANSLATION_STREAM=1` 且翻译器提供 `translate_stream`，消费流；
3. 每收到一段文本立即发出 `TRANSLATION_DELTA(caption_id, text)`；
4. 流结束后发出 `TRANSLATION(caption_id, 完整译文)` 和 `DONE(caption_id)`；
5. 把成功的一组 `(英文, 译文)` 加入历史上下文。

### 5.3 为什么不逐块翻译 partial 英文

如果每次 partial 更新都调用翻译 API：

- API 调用量成倍增加；
- 译文会随着英文修正不断闪烁、回改；
- 一个句子的前几个词可能被翻译成完全不同的句子；
- 用户在屏幕上看到的中文会缺乏稳定性。

当前策略是：

```text
英语 partial：只在本机实时显示
中文：等 final 英文确认后，DeepSeek 流式翻译
```

如果接受额外费用和回改，可以在此基础上增加“partial 预览翻译”，当前默认不启用。

## 6. 界面事件和显示

事件定义位于 [`live_translate/app.py`](../live_translate/app.py)。

| 事件 | 触发 | 界面处理 |
| --- | --- | --- |
| `status` | 加载、监听、设备切换、重试 | 顶部状态栏 |
| `partial` | 流式模型产生临时英文 | 更新斜体临时行；空文本则清除 |
| `source` | 句子 final | 创建正式字幕；清除临时行 |
| `translation_delta` | 翻译流增量 | 追加到该字幕中文部分 |
| `translation` | 翻译结束 | 用最终完整译文替换增量文本 |
| `translation_error` | 翻译失败 | 保留原文，显示错误 |
| `done` | 一条字幕处理结束 | 标记完成；终端模式此时输出整条 |
| `error` | 非致命识别/翻译运行时错误 | 顶部短时错误提示 |
| `fatal` | 初始化/采集不可恢复错误 | 显示错误并停止工作线程 |

`translation_delta`、`translation`、`translation_error` 只有在启用翻译时才会出现；默认纯识别只会产生识别相关的 `partial`、`source` 和 `done` 等事件。

### 6.1 悬浮窗

实现位于 [`live_translate/overlay.py`](../live_translate/overlay.py)。

- 顶部状态栏显示“正在监听：设备名”等状态。
- 正式字幕区域显示已完成识别的原文；启用翻译时同时显示中文译文。
- 流式英文以斜体独立显示在底部临时行中。
- 启用翻译时，中文译文随着 `translation_delta` 逐段出现，不会等整段译完。
- 窗口自动调整高度；超出最大高度时滚动到最新内容。
- 每 40 ms 轮询事件队列；所有 Tk 操作在主线程完成。
- 已处理高 DPI，拖动、右键菜单、清空、复制最新字幕、`Esc` 关闭均保留。

### 6.2 终端模式

- 默认只把正式原文输出到 stdout；启用翻译后输出原文/译文对。
- 临时英文和翻译增量不显示在终端，避免破坏日志和重定向；终端模式看到的是正式字幕。
- 流式识别仍然照常工作，只是终端渲染器不输出临时英文；启用翻译时翻译仍照常工作，终端只输出最终结果。

## 7. 线程和队列

| 线程 | 工作 |
| --- | --- |
| `live-capture` | WASAPI 回环采集；流式模式下把原始音频块放入 `_segments`；整段模式下先经过 VAD |
| `live-asr` | 初始化识别器；流式模式调用 `feed()`；整段模式调用 `transcribe()`；发出 `partial/source` |
| `live-translation`（仅启用翻译时） | 取 final 字幕；调用普通翻译或 SSE 翻译；发增量/最终译文 |
| 主线程 / UI 线程 | 消费 `events` 并刷新 Tkinter 或终端 |

关键点：

- 工作线程均为 daemon 线程。
- `LiveApp.stop()` 设置事件、写入哨兵并尝试 join。
- `_segments`、`_captions` 和 `events` 都是无界的 `queue.Queue`；如果模型或网络长期慢于实时速度，延迟会积累。
- `_asr_ready` 在识别器初始化完成后设置；采集线程必须等它。
- 识别的 `caption_id` 在 final 时由识别线程分配并按顺序递增。
- 错误恢复：识别单段失败仅发 `error` 并继续；翻译单段失败发 `translation_error` + `done`；初始化失败发 `fatal`。

## 8. 配置项

当前 `streaming` 模式的核心配置：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ASR_BACKEND` | `streaming` | 使用本地流式识别 |
| `ASR_MODEL` | 空 | 留空选择 `x-asr-160ms-punct-int8`；也可填 `x-asr-480ms-punct-int8` 或本地模型目录 |
| `STREAM_SILENCE_MS` | `400` | 句子尾部静音达到该值后 final；启用翻译时开始翻译 |
| `STREAM_MAX_SEGMENT_SECONDS` | `12` | 连续说话时的最长片段；达到后强制 final |
| `STREAM_NUM_THREADS` | `1` | 解码线程数；默认 1 最省 CPU，多线程通常收益有限但会显著增加 CPU 消耗 |
| `TRANSLATION_STREAM` | `1` | 使用 DeepSeek SSE 流式译文 |
| `TRANSLATE` | `0` | 默认只识别；设为 1 或加 `--translate` 才启用翻译 |
| `DEEPSEEK_API_KEY` | 空 | 翻译用 Key |
| `DEEPSEEK_MODEL` | `deepseek-flash` | 翻译模型 |
| `TRANSLATION_HISTORY` | `2` | 最近多少条成功译文作为上下文 |

运行：

```bat
run.bat
run.bat --console
run.bat --translate
run.bat --console --translate
```

## 9. 性能与延迟

默认流式模式的组成：

```text
英文临时结果：模型分块解码延迟（约 160ms 模型块）+ CPU 解码耗时
final 英文：  尾部静音达到 STREAM_SILENCE_MS
中文首段：    （仅启用翻译）final 后 DeepSeek 首 token 网络/模型时间
中文后续：    （仅启用翻译）SSE chunk 到达速度
```

本机开发测试中的观察：

- X-ASR 160ms 模型处理约 9.5 秒测试音频，纯推理耗时约 1.0 秒（近似实时系数 0.11）。
- 英文 partial 文本在音频播放过程中持续出现。
- 停止说话后约 400 ms 静音触发 final。
- 启用翻译时，中文的首个 token 取决于当前网络、DeepSeek 服务状态和上下文长度；自动化测试使用本地 mock，无法代表真实网络延迟。
- 默认纯识别在 final 后没有网络等待，也不需要 DeepSeek Key。

与 [CodeKeet](https://www.codekeet.com/tools/speech-to-text)、[PublicSoftTools](https://www.publicsofttools.com/tools/speech-to-text) 这类页面相比：

- 它们使用浏览器 Web Speech API，麦克风输入，英文流式 interim，不做翻译；
- 本工具输入是系统混音；启用翻译时还需要额外进行翻译；
- 流式识别让英文的呈现方式接近这类工具；启用翻译后，中文必须等句子边界和翻译首 token。

## 10. 验证

自动化测试：

```bat
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

当前 17 个测试通过，覆盖：

- 配置默认值（含默认不翻译）、后端选择和 Key 约束；
- 命令行 `--translate` / `--no-translate` 覆盖配置；
- 流式识别事件（partial → final）流水线；
- 流式翻译增量事件与最终译文；
- 普通识别/翻译流水线；
- DeepSeek SSE Chat 请求；
- DeepSeek ASR、OpenAI 兼容 ASR 的请求格式；
- VAD 断句和最长片段切分。

手动/端到端验证：

- 使用真实 X-ASR 160ms 模型处理测试音频，partial 和 final 文本正确；
- 使用本地 mock DeepSeek 服务验证“真实流式 ASR → final → SSE 翻译”的事件链；
- 在真实 Tkinter 悬浮窗中配合流式模型验证临时英文行、正式字幕、流式译文和自动高度；
- 验证流式模型自动下载、解压和缓存；
- Windows 默认蓝牙输出的 WASAPI 回环采集验证。

真实 DeepSeek API 调用仍需要用户自己的 Key；自动化测试不依赖外网。

## 11. 已知限制与后续方向

- 启用翻译时，中文不是边说边翻；如需进一步降低中文等待，可降低 `STREAM_SILENCE_MS` 或实现 partial 预览翻译（会增加调用和回改）。
- 背景音乐、噪声可能被流式模型识别为文字；当前没有单独的 VAD 门控。
- 没有做说话人分离。
- 悬浮窗会拦截矩形区域内的鼠标点击，尚未支持点击穿透或全局热键。
- 流式模型不可用时，可以切换 `ASR_BACKEND=local`、`deepseek` 或 `api`，代价是失去实时英文 partial。
- SSE 翻译首 token 仍受 DeepSeek 服务与网络影响；默认纯识别已经是完全本地、无网络请求的英文实时字幕。

## 12. 关键文件

| 文件 | 职责 |
| --- | --- |
| [`live_translate/streaming_asr.py`](../live_translate/streaming_asr.py) | 模型下载/缓存、sherpa-onnx 初始化、`feed()`、endpoint 处理 |
| [`live_translate/translator.py`](../live_translate/translator.py) | DeepSeek 普通翻译与 SSE 流式翻译 |
| [`live_translate/app.py`](../live_translate/app.py) | 线程、队列、事件、流式/整段模式选择 |
| [`live_translate/overlay.py`](../live_translate/overlay.py) | 悬浮窗：临时英文行、正式字幕、流式译文 |
| [`live_translate/audio.py`](../live_translate/audio.py) | WASAPI 回环、设备跟随、重连 |
| [`live_translate/config.py`](../live_translate/config.py) | 配置默认值与校验 |
| [`README.md`](../README.md) | 使用、配置、调优与故障排查 |
| [`IMPLEMENTATION.md`](IMPLEMENTATION.md) | 完整多后端架构、VAD 与线程模型 |
