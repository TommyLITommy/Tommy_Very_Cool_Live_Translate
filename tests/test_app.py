from __future__ import annotations

import queue
import time
import unittest
import logging

import numpy as np

from live_translate.app import (
    DONE,
    FATAL,
    PARTIAL,
    SOURCE,
    TRANSLATION,
    TRANSLATION_DELTA,
    LiveApp,
)
from live_translate.config import Config
from live_translate.segmenter import SpeechSegmenter
from live_translate.streaming_asr import StreamingUpdate
from tests.support import FIXTURES, read_wav_16k


class FixtureSource:
    """测试用音频源：把一段 WAV 当作系统输出喂给流水线，然后保持静默等待退出。"""

    def __init__(self, path) -> None:
        self._audio = read_wav_16k(path)

    def run(self, on_block, stop_event, on_status) -> None:
        on_status("正在监听：测试音频")
        for offset in range(0, self._audio.size, 1600):
            if stop_event.is_set():
                return
            on_block(self._audio[offset : offset + 1600])
        # 多喂一点静音，让最后一句触发 VAD 的静音结束条件。
        for _ in range(10):
            if stop_event.is_set():
                return
            on_block(np.zeros(1600, dtype=np.float32))
            time.sleep(0.01)
        stop_event.wait(10)


class FakeASR:
    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, pcm: np.ndarray) -> str:
        self.calls += 1
        return f"Sentence {self.calls}."


class FakeTranslator:
    def __init__(self) -> None:
        self.histories: list[list[tuple[str, str]]] = []

    def translate(self, text: str, history=()) -> str:
        self.histories.append(list(history))
        number = text.split()[1].rstrip(".")
        return f"句子{number}。"


class FakeStreamingASR:
    def __init__(self) -> None:
        self.calls = 0
        self.resets = 0

    def feed(self, block: np.ndarray) -> list[StreamingUpdate]:
        self.calls += 1
        if self.calls == 1:
            return [StreamingUpdate("Hello", False)]
        if self.calls == 2:
            return [StreamingUpdate("Hello world", False)]
        if self.calls == 3:
            return [StreamingUpdate("Hello world.", True)]
        return []

    def reset(self) -> None:
        self.resets += 1


class FakeStreamingTranslator:
    def __init__(self) -> None:
        self.histories: list[list[tuple[str, str]]] = []

    def translate(self, text: str, history=()) -> str:
        raise AssertionError("streaming translator should use translate_stream")

    def translate_stream(self, text: str, history=()):
        self.histories.append(list(history))
        number = text.split()[1].rstrip(".")
        yield "句子"
        yield f"{number}。"


class ShortSource:
    """测试流式路径用：只喂几块静音，由假流式识别器产生文本。"""

    def __init__(self, blocks: int = 4) -> None:
        self._blocks = blocks

    def run(self, on_block, stop_event, on_status) -> None:
        on_status("正在监听：测试流")
        for _ in range(self._blocks):
            if stop_event.is_set():
                return
            on_block(np.zeros(1600, dtype=np.float32))
            time.sleep(0.01)
        stop_event.wait(10)


def parse_metadata(audio: np.ndarray) -> int:
    segmenter = SpeechSegmenter()
    segments = []
    for offset in range(0, audio.size, 1600):
        segments.extend(segmenter.feed(audio[offset : offset + 1600]))
    segments.extend(segmenter.flush())
    return len(segments)


class LiveAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        logging.getLogger("live_translate").setLevel(logging.CRITICAL)

    def _collect(self, app: LiveApp, done_count: int):
        events = []
        fatal = None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                event = app.events.get(timeout=0.2)
            except queue.Empty:
                continue
            events.append(event)
            if event.kind == FATAL:
                fatal = event.text
                break
            if sum(item.kind == DONE for item in events) >= done_count:
                break
        app.stop()
        return events, fatal

    def test_pipeline_pairs_sources_with_translations(self) -> None:
        config = Config(
            deepseek_api_key="test", translate=True, asr_backend="local"
        )
        expected = parse_metadata(read_wav_16k(FIXTURES / "loopback_capture.wav"))
        self.assertGreater(expected, 0)
        app = LiveApp(
            config,
            source=FixtureSource(FIXTURES / "loopback_capture.wav"),
            asr_factory=lambda _config: FakeASR(),
            translator_factory=lambda _config: FakeTranslator(),
        )

        app.start()
        events, fatal = self._collect(app, expected)

        self.assertIsNone(fatal)
        sources = [event for event in events if event.kind == SOURCE]
        translations = [event for event in events if event.kind == TRANSLATION]
        done = [event for event in events if event.kind == DONE]
        self.assertEqual(len(sources), expected)
        self.assertEqual(len(translations), expected)
        self.assertEqual(len(done), expected)
        self.assertEqual(
            {item.caption_id: item.text for item in sources},
            {index: f"Sentence {index}." for index in range(1, expected + 1)},
        )
        self.assertEqual(
            {item.caption_id: item.text for item in translations},
            {index: f"句子{index}。" for index in range(1, expected + 1)},
        )

    def test_asr_initialization_failure_is_reported_as_fatal(self) -> None:
        def failing_factory(_config):
            raise RuntimeError("模型加载失败")

        app = LiveApp(
            Config(
                deepseek_api_key="test",
                translate=False,
                asr_backend="local",
            ),
            source=FixtureSource(FIXTURES / "loopback_capture.wav"),
            asr_factory=failing_factory,
            translator_factory=lambda _config: FakeTranslator(),
        )
        app.start()
        try:
            event = app.events.get(timeout=5)
            while event.kind != FATAL:
                event = app.events.get(timeout=5)
            self.assertIn("模型加载失败", event.text)
            self.assertIsNotNone(app.fatal_error)
        finally:
            app.stop()

    def test_translation_deltas_are_streamed_before_final_text(self) -> None:
        config = Config(
            deepseek_api_key="test", translate=True, asr_backend="local"
        )
        expected = parse_metadata(read_wav_16k(FIXTURES / "loopback_capture.wav"))
        app = LiveApp(
            config,
            source=FixtureSource(FIXTURES / "loopback_capture.wav"),
            asr_factory=lambda _config: FakeASR(),
            translator_factory=lambda _config: FakeStreamingTranslator(),
        )

        app.start()
        events, fatal = self._collect(app, expected)

        self.assertIsNone(fatal)
        deltas = [event for event in events if event.kind == TRANSLATION_DELTA]
        translations = [event for event in events if event.kind == TRANSLATION]
        self.assertGreaterEqual(len(deltas), expected * 2)
        self.assertEqual(
            {event.caption_id: event.text for event in translations},
            {index: f"句子{index}。" for index in range(1, expected + 1)},
        )

    def test_streaming_asr_emits_partials_then_final_source(self) -> None:
        config = Config(
            deepseek_api_key="",
            translate=False,
            asr_backend="streaming",
        )
        app = LiveApp(
            config,
            source=ShortSource(),
            asr_factory=lambda _config: FakeStreamingASR(),
            translator_factory=lambda _config: FakeTranslator(),
        )

        app.start()
        events, fatal = self._collect(app, done_count=1)

        self.assertIsNone(fatal)
        partials = [event.text for event in events if event.kind == PARTIAL]
        self.assertEqual(partials, ["Hello", "Hello world", ""])
        sources = [event for event in events if event.kind == SOURCE]
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0].text, "Hello world.")
        self.assertEqual(sum(event.kind == DONE for event in events), 1)


if __name__ == "__main__":
    unittest.main()
