from __future__ import annotations

import unittest

import numpy as np

from live_translate.segmenter import SpeechSegmenter
from tests.support import FIXTURES, read_wav_16k


class SpeechSegmenterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.audio = read_wav_16k(FIXTURES / "loopback_capture.wav")

    def _run(self, segmenter: SpeechSegmenter, audio: np.ndarray) -> list[np.ndarray]:
        segments: list[np.ndarray] = []
        for offset in range(0, audio.size, 1600):
            segments.extend(segmenter.feed(audio[offset : offset + 1600]))
        segments.extend(segmenter.flush())
        return segments

    def test_speech_is_split_into_sentences(self) -> None:
        segments = self._run(SpeechSegmenter(), self.audio)

        self.assertEqual(len(segments), 2)
        durations = [segment.size / 16000 for segment in segments]
        self.assertGreater(durations[0], 0.5)
        self.assertGreater(durations[1], 1.0)
        self.assertLess(sum(durations), self.audio.size / 16000)

    def test_silence_produces_no_segments(self) -> None:
        segments = self._run(
            SpeechSegmenter(),
            np.zeros(16000 * 3, dtype=np.float32),
        )

        self.assertEqual(segments, [])

    def test_continuous_speech_is_cut_at_max_length(self) -> None:
        segmenter = SpeechSegmenter(
            silence_ms=5000,
            max_segment_seconds=2.0,
        )
        segments = self._run(segmenter, self.audio)

        self.assertGreaterEqual(len(segments), 3)
        for segment in segments:
            self.assertLessEqual(segment.size / 16000, 2.05)


if __name__ == "__main__":
    unittest.main()

