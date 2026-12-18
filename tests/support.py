from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def read_wav_16k(path: Path | str) -> np.ndarray:
    path = Path(path)
    with wave.open(str(path), "rb") as wav_file:
        if (
            wav_file.getnchannels() != 1
            or wav_file.getsampwidth() != 2
            or wav_file.getframerate() != 16000
        ):
            raise ValueError(f"{path} 不是 16 kHz / 单声道 / 16-bit PCM WAV")
        raw = wav_file.readframes(wav_file.getnframes())
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0

