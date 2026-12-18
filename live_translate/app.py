from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from .asr import create_asr
from .audio import AudioSource, LoopbackSource
from .config import Config
from .segmenter import SpeechSegmenter
from .translator import DeepSeekTranslator

logger = logging.getLogger(__name__)

# 供界面消费的事件类型
STATUS = "status"
PARTIAL = "partial"
SOURCE = "source"
TRANSLATION = "translation"
TRANSLATION_DELTA = "translation_delta"
TRANSLATION_ERROR = "translation_error"
DONE = "done"
ERROR = "error"
FATAL = "fatal"


@dataclass(frozen=True, slots=True)
class UiEvent:
    kind: str
    text: str = ""
    caption_id: int | None = None


@dataclass(frozen=True, slots=True)
class _Caption:
    id: int
    source: str


class Translator(Protocol):
    def translate(
        self, text: str, history: Sequence[tuple[str, str]] = ()
    ) -> str: ...


ASRFactory = Callable[[Config], Any]
TranslatorFactory = Callable[[Config], Translator]


def _short_error(exc: BaseException, limit: int = 180) -> str:
    text = str(exc).strip().replace("\r", " ").replace("\n", " ")
    if not text:
        text = exc.__class__.__name__
    return text[:limit]


class LiveApp:
    """采集 → 流式识别或 VAD 识别 → LLM 翻译的后台流水线。"""

    def __init__(
        self,
        config: Config,
        *,
        source: AudioSource | None = None,
        asr_factory: ASRFactory = create_asr,
        translator_factory: TranslatorFactory = DeepSeekTranslator,
    ) -> None:
        self.config = config
        self.events: queue.Queue[UiEvent] = queue.Queue()
        self._source = source or LoopbackSource(config.source_device)
        self._asr_factory = asr_factory
        self._translator_factory = translator_factory

        self._segments: queue.Queue[np.ndarray] = queue.Queue()
        self._captions: queue.Queue[_Caption] = queue.Queue()
        self._stop = threading.Event()
        self._asr_ready = threading.Event()
        self._threads: list[threading.Thread] = []
        self._ids = itertools.count(1)
        self._started = False
        self._fatal_error: str | None = None
        self._fatal_lock = threading.Lock()
        self._is_streaming = config.asr_backend == "streaming"

    @property
    def fatal_error(self) -> str | None:
        return self._fatal_error

    def start(self) -> None:
        if self._started:
            return
        self._started = True

        workers = [
            threading.Thread(
                target=self._capture_worker, name="live-capture", daemon=True
            ),
            threading.Thread(target=self._asr_worker, name="live-asr", daemon=True),
        ]
        if self.config.translate:
            workers.append(
                threading.Thread(
                    target=self._translation_worker,
                    name="live-translation",
                    daemon=True,
                )
            )
        self._threads = workers
        for worker in workers:
            worker.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._segments.put(np.empty(0, dtype=np.float32))
        self._captions.put(_Caption(id=-1, source=""))
        deadline = time.monotonic() + timeout
        for worker in self._threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            worker.join(timeout=remaining)

    # ------------------------------------------------------------------ workers
    def _capture_worker(self) -> None:
        while not self._stop.is_set():
            if self._asr_ready.wait(timeout=0.1):
                break
        if self._stop.is_set():
            return

        try:
            if self._is_streaming:

                def on_block(block: np.ndarray) -> None:
                    self._segments.put(block)

            else:
                segmenter = SpeechSegmenter(
                    aggressiveness=self.config.vad_aggressiveness,
                    silence_ms=self.config.vad_silence_ms,
                    min_speech_ms=self.config.vad_min_speech_ms,
                    max_segment_seconds=self.config.max_segment_seconds,
                    pre_roll_ms=self.config.vad_pre_roll_ms,
                )

                def on_block(block: np.ndarray) -> None:
                    for segment in segmenter.feed(block):
                        self._segments.put(segment)

            self._source.run(
                on_block,
                self._stop,
                lambda message: self._emit(UiEvent(STATUS, text=message)),
            )
        except Exception as exc:
            if not self._stop.is_set():
                logger.exception("音频采集线程异常退出")
                self._fatal(f"音频采集失败：{_short_error(exc)}")
            return

        if not self._stop.is_set():
            self._fatal("音频采集意外停止。")

    def _asr_worker(self) -> None:
        if self._is_streaming:
            loading_message = (
                "正在加载流式语音识别模型（首次使用需下载约 134 MB，请稍候）…"
            )
        elif self.config.asr_backend == "deepseek":
            loading_message = "正在初始化 DeepSeek 语音识别…"
        elif self.config.asr_backend == "api":
            loading_message = f"正在加载语音识别模型：云端接口 {self.config.asr_model}…"
        else:
            loading_message = f"正在加载语音识别模型：{self.config.asr_model}…"
        self._emit(UiEvent(STATUS, text=loading_message))
        try:
            asr = self._asr_factory(self.config)
        except Exception as exc:
            logger.exception("语音识别初始化失败")
            self._fatal(f"语音识别初始化失败：{_short_error(exc)}")
            return

        self._emit(UiEvent(STATUS, text="语音识别已就绪，正在打开音频输出…"))
        self._asr_ready.set()

        if self._is_streaming:
            self._streaming_asr_loop(asr)
        else:
            self._batch_asr_loop(asr)

    def _batch_asr_loop(self, asr: Any) -> None:
        while not self._stop.is_set():
            try:
                pcm = self._segments.get(timeout=0.1)
            except queue.Empty:
                continue
            if pcm is None or pcm.size == 0:
                break

            try:
                text = asr.transcribe(pcm)
            except Exception as exc:
                logger.exception("语音识别失败")
                self._emit(UiEvent(ERROR, text=f"识别失败：{_short_error(exc)}"))
                continue
            if self._stop.is_set():
                break

            self._publish_text(text)

    def _streaming_asr_loop(self, asr: Any) -> None:
        partial_text = ""
        while not self._stop.is_set():
            try:
                block = self._segments.get(timeout=0.1)
            except queue.Empty:
                continue
            if block is None or block.size == 0:
                break

            try:
                updates = asr.feed(block)
            except Exception as exc:
                logger.exception("流式语音识别失败")
                self._emit(UiEvent(ERROR, text=f"识别失败：{_short_error(exc)}"))
                reset = getattr(asr, "reset", None)
                if callable(reset):
                    try:
                        reset()
                    except Exception as reset_exc:
                        logger.exception("重置流式语音识别失败")
                        self._fatal(f"流式语音识别无法恢复：{_short_error(reset_exc)}")
                        return
                if partial_text:
                    partial_text = ""
                    self._emit(UiEvent(PARTIAL, text=""))
                continue
            if self._stop.is_set():
                break

            for update in updates or []:
                text = str(getattr(update, "text", "") or "").strip()
                if getattr(update, "final", False):
                    if partial_text:
                        partial_text = ""
                        self._emit(UiEvent(PARTIAL, text=""))
                    self._publish_text(text)
                elif text != partial_text:
                    partial_text = text
                    self._emit(UiEvent(PARTIAL, text=partial_text))

    def _publish_text(self, text: str) -> None:
        text = str(text or "").strip()
        if not text or not any(character.isalnum() for character in text):
            return
        if self._stop.is_set():
            return

        caption_id = next(self._ids)
        self._emit(UiEvent(SOURCE, text=text, caption_id=caption_id))
        if self.config.translate:
            self._captions.put(_Caption(id=caption_id, source=text))
        else:
            self._emit(UiEvent(DONE, caption_id=caption_id))

    def _translation_worker(self) -> None:
        try:
            translator = self._translator_factory(self.config)
        except Exception as exc:
            logger.exception("翻译器初始化失败")
            self._fatal(f"翻译器初始化失败：{_short_error(exc)}")
            return

        history: deque[tuple[str, str]] = deque(maxlen=self.config.translation_history)
        stream_translate = getattr(translator, "translate_stream", None)
        use_stream = bool(
            self.config.translation_stream and callable(stream_translate)
        )
        while not self._stop.is_set():
            try:
                caption = self._captions.get(timeout=0.1)
            except queue.Empty:
                continue
            if caption is None or caption.id < 0:
                break

            try:
                if use_stream:
                    pieces: list[str] = []
                    for piece in stream_translate(
                        caption.source, history=list(history)
                    ):
                        if not piece:
                            continue
                        pieces.append(piece)
                        if not self._stop.is_set():
                            self._emit(
                                UiEvent(
                                    TRANSLATION_DELTA,
                                    text=piece,
                                    caption_id=caption.id,
                                )
                            )
                    translation = "".join(pieces).strip()
                else:
                    translation = str(
                        translator.translate(caption.source, history=list(history))
                    ).strip()
            except Exception as exc:
                logger.error("字幕翻译失败：%s", exc)
                self._emit(
                    UiEvent(
                        TRANSLATION_ERROR,
                        text=f"翻译失败：{_short_error(exc)}",
                        caption_id=caption.id,
                    )
                )
                self._emit(UiEvent(DONE, caption_id=caption.id))
                continue

            if not translation:
                self._emit(
                    UiEvent(
                        TRANSLATION_ERROR,
                        text="翻译接口返回了空内容。",
                        caption_id=caption.id,
                    )
                )
                self._emit(UiEvent(DONE, caption_id=caption.id))
                continue

            history.append((caption.source, translation))
            if not self._stop.is_set():
                self._emit(
                    UiEvent(
                        TRANSLATION,
                        text=translation,
                        caption_id=caption.id,
                    )
                )
                self._emit(UiEvent(DONE, caption_id=caption.id))

    # ------------------------------------------------------------------ helpers
    def _emit(self, event: UiEvent) -> None:
        self.events.put(event)

    def _fatal(self, message: str) -> None:
        with self._fatal_lock:
            if self._fatal_error is not None:
                return
            self._fatal_error = message
        self._emit(UiEvent(FATAL, text=message))
        self._stop.set()
