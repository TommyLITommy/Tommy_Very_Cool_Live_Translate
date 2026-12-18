from __future__ import annotations

import ctypes
import logging
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

import numpy as np
import soundcard as sc

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
# 每次向 WASAPI 取 100 ms 音频，再交给 VAD 按 30 ms 分帧。
BLOCK_FRAMES = SAMPLE_RATE // 10

BlockCallback = Callable[[np.ndarray], None]
StatusCallback = Callable[[str], None]


class SourceError(RuntimeError):
    """无法开始采集（例如没有可用的输出设备）。"""


def _ensure_com_initialized() -> None:
    """soundcard 只在导入它的线程里初始化 COM；新线程必须各自再初始化一次。"""
    if sys.platform != "win32":
        return
    try:
        # COINIT_MULTITHREADED = 0。S_OK / S_FALSE / RPC_E_CHANGED_MODE 都说明
        # 当前线程已经可以使用 COM（最后一种表示线程已用另一套模型初始化过）。
        ctypes.windll.ole32.CoInitializeEx(None, 0)
    except Exception:
        logger.debug("CoInitializeEx 失败", exc_info=True)


@dataclass(frozen=True)
class OutputDevice:
    index: int
    name: str
    id: str
    is_default: bool


class AudioSource(Protocol):
    def run(
        self,
        on_block: BlockCallback,
        stop_event: threading.Event,
        on_status: StatusCallback,
    ) -> None:
        """持续把 16 kHz 单声道 float32 音频块交给 on_block，直到 stop_event 被设置。"""


def clean_device_name(name: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", str(name)).strip()


def list_output_devices() -> list[OutputDevice]:
    """列出 Windows 的音频输出（播放）设备，顺序就是 --device 可用的序号。"""
    _ensure_com_initialized()
    speakers = list(sc.all_speakers())
    try:
        default = sc.default_speaker()
        default_id = str(default.id) if default is not None else None
    except Exception:
        default_id = None
    return [
        OutputDevice(
            index=index,
            name=clean_device_name(speaker.name),
            id=str(speaker.id),
            is_default=str(speaker.id) == default_id,
        )
        for index, speaker in enumerate(speakers)
    ]


def resolve_output_device(
    query: str | None,
    speakers: list | None = None,
    default=None,
):
    """把序号 / 名称片段 / 设备 ID 解析成 (序号, soundcard Speaker 对象)。"""
    if speakers is None:
        speakers = list(sc.all_speakers())
    if not speakers:
        raise SourceError(
            "未找到任何音频输出设备。请确认电脑有可用的扬声器/耳机，并在 Windows 声音设置中启用。"
        )

    text = (query or "").strip()
    if not text:
        if default is None:
            try:
                default = sc.default_speaker()
            except Exception as exc:
                raise SourceError(f"无法获取 Windows 默认输出设备：{exc}") from exc
        if default is None:
            raise SourceError("Windows 当前没有默认音频输出设备。")
        index = next(
            (i for i, speaker in enumerate(speakers) if str(speaker.id) == str(default.id)),
            -1,
        )
        return index, default

    if text.isdigit():
        index = int(text)
        if 0 <= index < len(speakers):
            return index, speakers[index]
        raise SourceError(
            f"设备序号 {index} 超出范围，可用序号为 0~{len(speakers) - 1}。"
        )

    folded = text.casefold()
    matches = [
        speaker
        for speaker in speakers
        if folded in clean_device_name(speaker.name).casefold()
        or text == str(speaker.id)
    ]
    if not matches:
        available = "；".join(
            f"[{i}] {clean_device_name(speaker.name)}"
            for i, speaker in enumerate(speakers)
        )
        raise SourceError(f"找不到匹配“{text}”的输出设备。可用设备：{available}")
    if len(matches) > 1:
        exact = [
            speaker for speaker in matches if clean_device_name(speaker.name).casefold() == folded
        ]
        if len(exact) == 1:
            matches = exact
        else:
            available = "；".join(
                f"[{i}] {clean_device_name(speaker.name)}"
                for i, speaker in enumerate(speakers)
                if speaker in matches
            )
            raise SourceError(f"“{text}”匹配到多个输出设备，请改用序号：{available}")
    chosen = matches[0]
    index = next(i for i, speaker in enumerate(speakers) if str(speaker.id) == str(chosen.id))
    return index, chosen


def validate_output_device(device_query: str | None = None) -> None:
    """在加载模型前尽早发现设备不存在等问题。"""
    _ensure_com_initialized()
    speakers = list(sc.all_speakers())
    if not speakers:
        raise SourceError(
            "未找到任何音频输出设备。请确认电脑有可用的扬声器/耳机，并在 Windows 声音设置中启用。"
        )
    if device_query:
        resolve_output_device(device_query, speakers=speakers)
        return
    try:
        default = sc.default_speaker()
    except Exception as exc:
        raise SourceError(f"无法获取 Windows 默认输出设备：{exc}") from exc
    if default is None:
        raise SourceError("Windows 当前没有默认音频输出设备。")


class LoopbackSource:
    """用 WASAPI loopback 抓取某个输出设备的最终混音。无需麦克风，也无需虚拟声卡。

    device_query 为空时跟随 Windows 默认输出设备；切换蓝牙/扬声器后会自动重连。
    """

    def __init__(self, device_query: str | None = None) -> None:
        self._query = (device_query or "").strip() or None

    def run(
        self,
        on_block: BlockCallback,
        stop_event: threading.Event,
        on_status: StatusCallback,
    ) -> None:
        _ensure_com_initialized()
        self._validate_initial()
        explicit = self._query is not None
        last_status = ""

        def report(message: str) -> None:
            nonlocal last_status
            if message != last_status:
                last_status = message
                on_status(message)

        while not stop_event.is_set():
            callback_error: BaseException | None = None
            try:
                if explicit:
                    _, speaker = resolve_output_device(self._query)
                else:
                    speaker = sc.default_speaker()
                    if speaker is None:
                        raise SourceError("Windows 当前没有默认音频输出设备。")
                name = clean_device_name(speaker.name)
                loopback = sc.get_microphone(id=str(speaker.id), include_loopback=True)
                if loopback is None:
                    raise SourceError(f"无法为输出设备“{name}”创建回环采集。")

                report(f"正在监听：{name}")
                with loopback.recorder(samplerate=SAMPLE_RATE, channels=1) as recorder:
                    next_default_check = time.monotonic() + 1.0
                    while not stop_event.is_set():
                        if not explicit and time.monotonic() >= next_default_check:
                            next_default_check = time.monotonic() + 1.0
                            try:
                                current = sc.default_speaker()
                            except Exception as exc:
                                logger.debug("检查默认输出设备失败：%s", exc)
                                current = None
                            if current is not None and str(current.id) != str(speaker.id):
                                report("检测到 Windows 输出设备切换，正在重新连接…")
                                break

                        data = recorder.record(numframes=BLOCK_FRAMES)
                        block = np.asarray(data, dtype=np.float32)
                        if block.ndim > 1:
                            block = block.mean(axis=1)
                        block = block.reshape(-1)
                        if block.size:
                            try:
                                on_block(block)
                            except Exception as exc:
                                # 回调里的程序错误不属于音频后端故障，不能进入重连循环。
                                callback_error = exc
                                raise
            except Exception as exc:
                if callback_error is not None:
                    raise
                if stop_event.is_set():
                    break
                logger.warning("音频回环采集中断：%s", exc)
                report(f"音频采集中断，正在重试：{_one_line(exc)}")
                stop_event.wait(1.0)

    def _validate_initial(self) -> None:
        # 启动时设备不存在直接报错，避免用户面对一个永远沉默的窗口。
        validate_output_device(self._query)


def _one_line(exc: BaseException, limit: int = 160) -> str:
    text = str(exc).strip().replace("\r", " ").replace("\n", " ")
    if not text:
        text = exc.__class__.__name__
    return text[:limit]
