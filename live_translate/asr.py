from __future__ import annotations

import io
import json
import logging
import urllib.error
import urllib.request
import uuid
import wave
from typing import Protocol

import numpy as np

from .config import Config

logger = logging.getLogger(__name__)


class ASRProvider(Protocol):
    def transcribe(self, pcm: np.ndarray) -> str:
        """输入 16 kHz 单声道 float32 音频，返回识别出的文本。"""


def _pcm_to_wav_bytes(pcm: np.ndarray) -> bytes:
    samples = np.clip(np.round(pcm * 32767.0), -32768, 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(samples.tobytes())
    return buffer.getvalue()


class LocalWhisperASR:
    def __init__(self, config: Config) -> None:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:  # pragma: no cover - 依赖缺失时才会走到
            raise RuntimeError(
                "未安装 faster-whisper，请先运行：pip install -r requirements.txt"
            ) from exc

        logger.info(
            "加载 faster-whisper 模型 %s（device=%s, compute_type=%s）",
            config.asr_model,
            config.asr_device,
            config.asr_compute_type,
        )
        self._model = WhisperModel(
            config.asr_model,
            device=config.asr_device,
            compute_type=config.asr_compute_type,
        )
        self._language = (
            None if config.asr_language in {"", "auto"} else config.asr_language
        )
        self._beam_size = config.asr_beam_size
        self._initial_prompt = config.asr_initial_prompt or None

    def transcribe(self, pcm: np.ndarray) -> str:
        segments, _info = self._model.transcribe(
            pcm,
            language=self._language,
            task="transcribe",
            beam_size=self._beam_size,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
            initial_prompt=self._initial_prompt,
        )
        return " ".join(
            segment.text.strip() for segment in segments if segment.text and segment.text.strip()
        ).strip()


class DeepSeekASR:
    """DeepSeek 语音识别接口：POST /v1/tools/asr，整段 WAV 同步返回文本。

    官方文档：https://api-docs.deepseek.com/zh-cn/guides/asr/
    音频自动检测语种，不提供语言/提示词参数，不支持流式返回。
    """

    def __init__(self, config: Config) -> None:
        self._url = config.deepseek_asr_url
        self._api_key = config.deepseek_api_key
        self._timeout = config.asr_timeout

    def transcribe(self, pcm: np.ndarray) -> str:
        wav_bytes = _pcm_to_wav_bytes(pcm)
        boundary = f"----LiveTranslate{uuid.uuid4().hex}"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="segment.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8")
        body += wav_bytes
        body += f"\r\n--{boundary}--\r\n".encode("ascii")
        request = urllib.request.Request(
            self._url,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Accept": "application/json",
            },
        )

        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = _http_error_detail(exc)
            raise RuntimeError(
                f"DeepSeek 语音识别请求失败（HTTP {exc.code}）{detail}"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"无法连接 DeepSeek 语音识别：{exc.reason}") from exc
        except (TimeoutError, OSError) as exc:
            raise RuntimeError(f"DeepSeek 语音识别请求失败：{exc}") from exc

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("DeepSeek 语音识别返回了无法解析的响应。") from exc
        if not isinstance(payload, dict) or "text" not in payload:
            raise RuntimeError("DeepSeek 语音识别响应缺少 text 字段。")
        return str(payload.get("text") or "").strip()


def _http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read(2048)
    except Exception:
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace").strip().replace("\r", " ").replace("\n", " ")
    if not text:
        return ""
    return f"：{text[:300]}"


class OpenAICompatibleASR:
    """调用 OpenAI 兼容的 /audio/transcriptions 接口（OpenAI、Groq、SiliconFlow 等）。"""

    def __init__(self, config: Config) -> None:
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "未安装 openai，请先运行：pip install -r requirements.txt"
            ) from exc

        self._client = OpenAI(
            api_key=config.asr_api_key,
            base_url=config.asr_base_url or None,
            timeout=config.asr_timeout,
            max_retries=1,
        )
        self._model = config.asr_model
        self._language = (
            None if config.asr_language in {"", "auto"} else config.asr_language
        )
        self._initial_prompt = config.asr_initial_prompt or None

    def transcribe(self, pcm: np.ndarray) -> str:
        request: dict = {
            "model": self._model,
            "file": ("segment.wav", _pcm_to_wav_bytes(pcm), "audio/wav"),
        }
        if self._language:
            request["language"] = self._language
        if self._initial_prompt:
            request["prompt"] = self._initial_prompt

        result = self._client.audio.transcriptions.create(**request)
        if isinstance(result, str):
            return result.strip()
        text = getattr(result, "text", None)
        if text is None and isinstance(result, dict):
            text = result.get("text")
        return str(text or "").strip()


def create_asr(config: Config) -> ASRProvider:
    if config.asr_backend == "streaming":
        from .streaming_asr import create_streaming_asr

        return create_streaming_asr(config)  # type: ignore[return-value]
    if config.asr_backend == "deepseek":
        return DeepSeekASR(config)
    if config.asr_backend == "api":
        return OpenAICompatibleASR(config)
    return LocalWhisperASR(config)
