from __future__ import annotations

import logging
import os
import shutil
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import Config

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
DEFAULT_STREAMING_MODEL = "x-asr-160ms-punct-int8"


@dataclass(frozen=True)
class StreamingUpdate:
    text: str
    final: bool


@dataclass(frozen=True)
class _StreamingModelSpec:
    directory: str
    url: str
    archive_bytes: int


_MODEL_SPECS: dict[str, _StreamingModelSpec] = {
    "x-asr-160ms-punct-int8": _StreamingModelSpec(
        directory=(
            "sherpa-onnx-x-asr-160ms-streaming-zipformer-transducer-"
            "zh-en-punct-int8-2026-06-05"
        ),
        url=(
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
            "sherpa-onnx-x-asr-160ms-streaming-zipformer-transducer-"
            "zh-en-punct-int8-2026-06-05.tar.bz2"
        ),
        archive_bytes=133898007,
    ),
    "x-asr-480ms-punct-int8": _StreamingModelSpec(
        directory=(
            "sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-"
            "zh-en-punct-int8-2026-06-05"
        ),
        url=(
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
            "sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-"
            "zh-en-punct-int8-2026-06-05.tar.bz2"
        ),
        archive_bytes=133895136,
    ),
}
_MODEL_SPECS_BY_DIRECTORY = {spec.directory: spec for spec in _MODEL_SPECS.values()}


def available_streaming_models() -> tuple[str, ...]:
    return tuple(_MODEL_SPECS)


def streaming_models_cache_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "live-translate" / "models"
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    if xdg_cache:
        return Path(xdg_cache) / "live-translate" / "models"
    return Path.home() / ".cache" / "live-translate" / "models"


def _pick_file(directory: Path, preferred: list[str], pattern: str) -> Path:
    for name in preferred:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    matches = sorted(directory.glob(pattern))
    if matches:
        int8_matches = [path for path in matches if ".int8." in path.name]
        return (int8_matches or matches)[0]
    raise RuntimeError(
        f"流式识别模型目录缺少文件 {preferred[0]}（{pattern}）：{directory}"
    )


def _model_files(directory: Path) -> tuple[Path, Path, Path, Path]:
    if not directory.is_dir():
        raise RuntimeError(f"流式识别模型目录不存在：{directory}")
    tokens = _pick_file(directory, ["tokens.txt"], "tokens*.txt")
    encoder = _pick_file(
        directory, ["encoder.int8.onnx", "encoder.onnx"], "encoder*.onnx"
    )
    decoder = _pick_file(directory, ["decoder.onnx"], "decoder*.onnx")
    joiner = _pick_file(
        directory, ["joiner.int8.onnx", "joiner.onnx"], "joiner*.onnx"
    )
    return tokens, encoder, decoder, joiner


def _download_file(url: str, destination: Path, expected_bytes: int) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    if temporary.exists():
        temporary.unlink()

    logger.info("下载流式识别模型：%s", url)
    request = urllib.request.Request(
        url, headers={"User-Agent": "live-translate/0.3"}
    )
    downloaded = 0
    next_logged_percent = 10
    with urllib.request.urlopen(request, timeout=60) as response, temporary.open(
        "wb"
    ) as output:
        while True:
            chunk = response.read(1024 * 256)
            if not chunk:
                break
            output.write(chunk)
            downloaded += len(chunk)
            percent = int(downloaded * 100 / expected_bytes) if expected_bytes else 0
            if percent >= next_logged_percent:
                logger.info("流式识别模型下载进度：%d%%", percent)
                next_logged_percent += 10
    if expected_bytes and temporary.stat().st_size != expected_bytes:
        raise RuntimeError(
            f"流式识别模型下载不完整：期望 {expected_bytes} 字节，"
            f"实际 {temporary.stat().st_size} 字节。请重试。"
        )
    temporary.replace(destination)


def _extract_archive(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:bz2") as tar:
        try:
            tar.extractall(destination, filter="data")
        except TypeError:
            # Python 3.10/3.11 的 tarfile.extractall 没有 filter 参数。
            tar.extractall(destination)


def resolve_streaming_model(config: Config) -> Path:
    """返回已经就绪的本地流式模型目录；缺失时下载并解压。"""
    requested = config.asr_model.strip()
    if not requested:
        requested = DEFAULT_STREAMING_MODEL

    direct = Path(requested).expanduser()
    if direct.is_dir():
        _model_files(direct)
        return direct

    spec = _MODEL_SPECS.get(requested) or _MODEL_SPECS_BY_DIRECTORY.get(requested)
    if spec is None:
        available = "、".join(_MODEL_SPECS)
        raise RuntimeError(
            f"未知的流式识别模型：{requested!r}。"
            f"可用的自动下载模型：{available}；"
            "也可以把 ASR_MODEL 设置为已下载的 sherpa-onnx 流式模型目录。"
        )

    cache_dir = streaming_models_cache_dir()
    model_dir = cache_dir / spec.directory
    try:
        _model_files(model_dir)
        return model_dir
    except RuntimeError:
        pass

    archive = cache_dir / f"{spec.directory}.tar.bz2"
    if not archive.is_file() or archive.stat().st_size != spec.archive_bytes:
        _download_file(spec.url, archive, spec.archive_bytes)

    logger.info("解压流式识别模型到：%s", model_dir)
    staging = cache_dir / f".extracting-{spec.directory}"
    if staging.exists():
        shutil.rmtree(staging)
    _extract_archive(archive, staging)
    extracted = staging / spec.directory
    if not extracted.is_dir():
        # 某些归档可能没有顶层目录，直接就是文件。
        extracted = staging
    _model_files(extracted)
    if model_dir.exists():
        shutil.rmtree(model_dir)
    extracted.replace(model_dir)
    shutil.rmtree(staging, ignore_errors=True)
    try:
        archive.unlink()
    except OSError:
        logger.debug("删除模型压缩包失败：%s", archive)
    return model_dir


class StreamingASR:
    """sherpa-onnx 本地流式识别。输入 16 kHz 单声道 float32 音频块。

    模型在有语音时会不断给出可修正的 partial 文本；停顿达到配置的静音阈值
    （或达到最长句长）时返回一条 final 文本。
    """

    def __init__(self, config: Config) -> None:
        try:
            import sherpa_onnx
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "未安装 sherpa-onnx，请先运行：pip install -r requirements.txt"
            ) from exc

        model_dir = resolve_streaming_model(config)
        tokens, encoder, decoder, joiner = _model_files(model_dir)
        logger.info("加载流式识别模型：%s", model_dir)
        self._recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(tokens),
            encoder=str(encoder),
            decoder=str(decoder),
            joiner=str(joiner),
            num_threads=config.stream_num_threads,
            sample_rate=SAMPLE_RATE,
            feature_dim=80,
            enable_endpoint_detection=True,
            rule1_min_trailing_silence=2.4,
            rule2_min_trailing_silence=max(0.2, config.stream_silence_ms / 1000.0),
            rule3_min_utterance_length=config.stream_max_segment_seconds,
        )
        self._stream = self._recognizer.create_stream()
        self._last_partial = ""

    def feed(self, block: np.ndarray) -> list[StreamingUpdate]:
        samples = np.asarray(block, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return []

        self._stream.accept_waveform(SAMPLE_RATE, samples)
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)

        text = str(self._recognizer.get_result(self._stream) or "").strip()
        if self._recognizer.is_endpoint(self._stream):
            self.reset()
            self._last_partial = ""
            return [StreamingUpdate(text=text, final=True)]
        if text != self._last_partial:
            self._last_partial = text
            return [StreamingUpdate(text=text, final=False)]
        return []

    def reset(self) -> None:
        self._recognizer.reset(self._stream)
        self._last_partial = ""


def create_streaming_asr(config: Config) -> StreamingASR:
    return StreamingASR(config)
