"""Measure local CPU/memory of the default streaming recognition path.

This script only measures the local recognition pipeline. It does not call
DeepSeek or any other network API. The model may be downloaded on first use.

Examples:
    .\\.venv\\Scripts\\python.exe tools\\measure_resources.py silence
    .\\.venv\\Scripts\\python.exe tools\\measure_resources.py speech
"""

from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import psutil

from live_translate.app import FATAL, SOURCE, LiveApp
from live_translate.config import Config
from tests.support import FIXTURES, read_wav_16k

SAMPLE_RATE = 16000
BLOCK_SAMPLES = 1600  # 100 ms


class TriggeredPacedSource:
    """Feed audio in real time only after start_event is set."""

    def __init__(
        self,
        audio: np.ndarray,
        ready_event: threading.Event,
        start_event: threading.Event,
        started_event: threading.Event,
        done_event: threading.Event,
    ) -> None:
        self._audio = audio
        self._ready = ready_event
        self._start = start_event
        self._started = started_event
        self._done = done_event

    def run(self, on_block, stop_event, on_status) -> None:
        on_status("正在监听：资源测试")
        self._ready.set()
        while not stop_event.is_set() and not self._start.wait(0.05):
            pass
        if stop_event.is_set():
            return

        self._started.set()
        next_time = time.monotonic()
        for offset in range(0, self._audio.size, BLOCK_SAMPLES):
            if stop_event.is_set():
                return
            on_block(self._audio[offset : offset + BLOCK_SAMPLES])
            next_time += BLOCK_SAMPLES / SAMPLE_RATE
            delay = next_time - time.monotonic()
            if delay > 0:
                stop_event.wait(delay)
        self._done.set()
        stop_event.wait(30)


def _cpu_seconds(process: psutil.Process) -> float:
    times = process.cpu_times()
    return float(times.user + times.system)


def run_measurement(scenario: str, silence_seconds: float) -> dict:
    process = psutil.Process()
    rss_at_start = process.memory_info().rss

    if scenario == "silence":
        audio = np.zeros(int(SAMPLE_RATE * silence_seconds), dtype=np.float32)
    else:
        audio = np.concatenate(
            [
                read_wav_16k(FIXTURES / "loopback_capture.wav"),
                np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            ]
        )

    ready = threading.Event()
    start = threading.Event()
    started = threading.Event()
    done = threading.Event()
    final_seen = threading.Event()
    fatal: list[str] = []
    statuses: list[str] = []
    event_counts: dict[str, int] = {}

    config = Config(translate=False, asr_backend="streaming")
    source = TriggeredPacedSource(audio, ready, start, started, done)
    app = LiveApp(config, source=source)

    def consume_events() -> None:
        while True:
            try:
                event = app.events.get(timeout=0.1)
            except queue.Empty:
                continue
            event_counts[event.kind] = event_counts.get(event.kind, 0) + 1
            if event.kind == SOURCE:
                final_seen.set()
            elif event.kind == "status":
                statuses.append(event.text)
            elif event.kind == FATAL:
                fatal.append(event.text)
                return

    consumer = threading.Thread(target=consume_events, name="metrics-events", daemon=True)
    consumer.start()

    load_cpu_start = _cpu_seconds(process)
    load_started = time.monotonic()
    app.start()
    if not ready.wait(timeout=180):
        app.stop()
        raise RuntimeError("识别模型没有在 180 秒内就绪。")
    load_wall = time.monotonic() - load_started
    load_cpu = _cpu_seconds(process) - load_cpu_start
    if fatal:
        app.stop()
        raise RuntimeError(fatal[0])

    time.sleep(1.0)
    memory_after_model = process.memory_full_info()
    idle_cpu_start = _cpu_seconds(process)
    idle_wall_start = time.monotonic()
    time.sleep(2.0)
    idle_cpu = _cpu_seconds(process) - idle_cpu_start
    idle_wall = time.monotonic() - idle_wall_start

    active_cpu_start = _cpu_seconds(process)
    active_wall_start = time.monotonic()
    start.set()
    started.wait(timeout=5)

    deadline = time.monotonic() + audio.size / SAMPLE_RATE + 5.0
    peak_rss = process.memory_info().rss
    while not done.is_set() and time.monotonic() < deadline:
        peak_rss = max(peak_rss, process.memory_info().rss)
        time.sleep(0.1)
    if not done.is_set():
        app.stop()
        raise RuntimeError("测试音频没有播放完成。")

    if scenario == "speech":
        final_seen.wait(timeout=5.0)
    peak_rss = max(peak_rss, process.memory_info().rss)
    time.sleep(0.6)
    peak_rss = max(peak_rss, process.memory_info().rss)
    active_cpu = _cpu_seconds(process) - active_cpu_start
    active_wall = time.monotonic() - active_wall_start
    memory_active = process.memory_full_info()

    app.stop()

    if fatal:
        raise RuntimeError(fatal[0])

    total_cores = psutil.cpu_count(logical=True) or 1
    return {
        "scenario": scenario,
        "audio_seconds": round(audio.size / SAMPLE_RATE, 2),
        "cpu_count_logical": total_cores,
        "process_rss_mb_at_start": round(rss_at_start / 1e6, 1),
        "model_load_seconds": round(load_wall, 2),
        "model_load_cpu_seconds": round(load_cpu, 2),
        "memory_after_model_mb": {
            "rss": round(memory_after_model.rss / 1e6, 1),
            "private": round(memory_after_model.private / 1e6, 1),
            "peak_wset": round(memory_after_model.peak_wset / 1e6, 1),
        },
        "idle_after_model": {
            "cpu_seconds": round(idle_cpu, 3),
            "wall_seconds": round(idle_wall, 2),
            "average_cores": round(idle_cpu / idle_wall, 3),
        },
        "active": {
            "cpu_seconds": round(active_cpu, 3),
            "wall_seconds": round(active_wall, 2),
            "average_cores": round(active_cpu / active_wall, 3),
            "percent_of_one_core": round(active_cpu / active_wall * 100, 1),
            "percent_of_all_cores": round(active_cpu / active_wall / total_cores * 100, 2),
            "peak_rss_mb": round(peak_rss / 1e6, 1),
            "rss_mb_after": round(memory_active.rss / 1e6, 1),
            "private_mb_after": round(memory_active.private / 1e6, 1),
            "peak_wset_mb": round(memory_active.peak_wset / 1e6, 1),
        },
        "events": event_counts,
        "final_source_seen": final_seen.is_set(),
        "status_events": statuses,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "scenario",
        choices=("silence", "speech"),
        help="silence: 持续送入静音；speech: 按实时速度送入测试语音和尾部静音",
    )
    parser.add_argument(
        "--silence-seconds",
        type=float,
        default=5.0,
        help="silence 场景发送的静音长度（秒）",
    )
    args = parser.parse_args()
    result = run_measurement(args.scenario, args.silence_seconds)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
