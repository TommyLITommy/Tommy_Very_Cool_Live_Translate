from __future__ import annotations

import math
from collections import deque

import numpy as np
import webrtcvad

SAMPLE_RATE = 16000
FRAME_MS = 30
TAIL_KEEP_MS = 150


class SpeechSegmenter:
    """用 WebRTC VAD 把连续的 16 kHz 单声道音频切成一句话一句话的片段。

    feed() 接受任意长度的 float32 音频块，返回若干已完成的 float32 语音片段。
    未被 VAD 判定为语音的静音不会送入识别模型。
    """

    def __init__(
        self,
        *,
        aggressiveness: int = 2,
        silence_ms: int = 600,
        min_speech_ms: int = 350,
        max_segment_seconds: float = 12.0,
        pre_roll_ms: int = 400,
    ) -> None:
        self._vad = webrtcvad.Vad(aggressiveness)
        self._frame_samples = SAMPLE_RATE * FRAME_MS // 1000
        self._silence_frames_needed = max(1, math.ceil(silence_ms / FRAME_MS))
        self._min_speech_frames = max(1, math.ceil(min_speech_ms / FRAME_MS))
        self._max_segment_frames = max(
            self._min_speech_frames,
            math.ceil(max_segment_seconds * 1000 / FRAME_MS),
        )
        self._tail_keep_frames = max(1, math.ceil(TAIL_KEEP_MS / FRAME_MS))
        self._pre_roll: deque[np.ndarray] = deque(
            maxlen=max(0, math.ceil(pre_roll_ms / FRAME_MS))
        )
        self._pending = np.empty(0, dtype=np.float32)

        self._active = False
        self._frames: list[np.ndarray] = []
        self._speech_frames = 0
        self._silence_frames = 0

    def feed(self, samples: np.ndarray) -> list[np.ndarray]:
        if samples is None or samples.size == 0:
            return []
        block = np.asarray(samples, dtype=np.float32).reshape(-1)
        if self._pending.size:
            self._pending = np.concatenate((self._pending, block))
        else:
            self._pending = block.copy()

        completed: list[np.ndarray] = []
        frame_size = self._frame_samples
        offset = 0
        available = self._pending.size
        while available - offset >= frame_size:
            frame = self._pending[offset : offset + frame_size]
            offset += frame_size
            self._process_frame(frame, completed)

        if offset:
            self._pending = self._pending[offset:].copy()
        return completed

    def flush(self) -> list[np.ndarray]:
        """音频源结束时，把尚未因静音而结束的片段也吐出来。"""
        completed: list[np.ndarray] = []
        if self._active:
            self._finish_segment(completed)
        self._pending = np.empty(0, dtype=np.float32)
        return completed

    def _process_frame(self, frame: np.ndarray, completed: list[np.ndarray]) -> None:
        is_speech = self._is_speech(frame)

        if not self._active:
            if not is_speech:
                self._pre_roll.append(frame.copy())
                return
            self._active = True
            self._frames = list(self._pre_roll)
            self._frames.append(frame.copy())
            self._pre_roll.clear()
            self._speech_frames = 1
            self._silence_frames = 0
        else:
            self._frames.append(frame.copy())
            if is_speech:
                self._speech_frames += 1
                self._silence_frames = 0
            else:
                self._silence_frames += 1

        if (
            self._silence_frames >= self._silence_frames_needed
            or len(self._frames) >= self._max_segment_frames
        ):
            self._finish_segment(completed)

    def _is_speech(self, frame: np.ndarray) -> bool:
        pcm16 = np.clip(frame * 32768.0, -32768.0, 32767.0).astype("<i2")
        return bool(self._vad.is_speech(pcm16.tobytes(), SAMPLE_RATE))

    def _finish_segment(self, completed: list[np.ndarray]) -> None:
        frames = self._frames
        speech_frames = self._speech_frames
        silence_frames = self._silence_frames

        if frames and silence_frames > self._tail_keep_frames:
            drop = silence_frames - self._tail_keep_frames
            frames = frames[:-drop]

        if frames and speech_frames >= self._min_speech_frames:
            completed.append(np.concatenate(frames).astype(np.float32, copy=False))

        self._active = False
        self._frames = []
        self._speech_frames = 0
        self._silence_frames = 0
        # 不在句子之间保留重叠音频，避免下一段识别出重复的词。
        self._pre_roll.clear()
