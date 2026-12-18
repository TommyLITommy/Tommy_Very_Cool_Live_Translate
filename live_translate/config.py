from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    """配置项不合法或缺失时抛出。"""


def _load_env() -> None:
    env_file = PROJECT_ROOT / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)


def _env_str(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


def _env_bool(name: str, default: bool) -> bool:
    value = _env_str(name)
    if not value:
        return default
    lowered = value.lower()
    if lowered in {"1", "true", "yes", "on", "y"}:
        return True
    if lowered in {"0", "false", "no", "off", "n"}:
        return False
    raise ConfigError(f"{name} 必须是 0/1 或 true/false，当前值：{value!r}")


def _env_int(name: str, default: int) -> int:
    value = _env_str(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是整数，当前值：{value!r}") from exc


def _env_float(name: str, default: float) -> float:
    value = _env_str(name)
    if not value:
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是数字，当前值：{value!r}") from exc


@dataclass
class Config:
    # 翻译
    deepseek_api_key: str = field(default="", repr=False)
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_asr_url: str = "https://api.deepseek.com/v1/tools/asr"
    deepseek_model: str = "deepseek-flash"
    translate: bool = False
    target_language: str = "简体中文"
    translation_temperature: float = 0.2
    translation_timeout: float = 30.0
    translation_history: int = 2
    translation_stream: bool = True

    # 语音识别
    asr_backend: str = "streaming"
    asr_model: str = "x-asr-160ms-punct-int8"
    asr_device: str = "cpu"
    asr_compute_type: str = "int8"
    asr_language: str = "en"
    asr_beam_size: int = 5
    asr_initial_prompt: str = ""
    asr_base_url: str = ""
    asr_api_key: str = field(default="", repr=False)
    asr_timeout: float = 60.0

    # 采集
    source_device: str | None = None

    # VAD / 分段
    vad_aggressiveness: int = 2
    vad_silence_ms: int = 600
    vad_min_speech_ms: int = 350
    max_segment_seconds: float = 12.0
    vad_pre_roll_ms: int = 400
    stream_silence_ms: int = 400
    stream_max_segment_seconds: float = 12.0
    stream_num_threads: int = 1

    # 悬浮字幕
    subtitle_history: int = 2
    subtitle_width: int = 0
    subtitle_bottom_margin: int = 80
    subtitle_opacity: float = 0.88

    @classmethod
    def from_env(cls) -> "Config":
        _load_env()
        backend = _env_str("ASR_BACKEND", "streaming").lower()
        if backend == "streaming":
            default_model = "x-asr-160ms-punct-int8"
        elif backend == "api":
            default_model = "whisper-1"
        else:
            default_model = "small.en"
        asr_api_key = _env_str("ASR_API_KEY") or _env_str("OPENAI_API_KEY")
        source_device = _env_str("SOURCE_DEVICE") or None

        return cls(
            deepseek_api_key=_env_str("DEEPSEEK_API_KEY"),
            deepseek_base_url=_env_str("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            deepseek_asr_url=_env_str(
                "DEEPSEEK_ASR_URL", "https://api.deepseek.com/v1/tools/asr"
            ),
            deepseek_model=_env_str("DEEPSEEK_MODEL", "deepseek-flash"),
            translate=_env_bool("TRANSLATE", False),
            target_language=_env_str("TARGET_LANGUAGE", "简体中文"),
            translation_temperature=_env_float("TRANSLATION_TEMPERATURE", 0.2),
            translation_timeout=_env_float("TRANSLATION_TIMEOUT", 30.0),
            translation_history=_env_int("TRANSLATION_HISTORY", 2),
            translation_stream=_env_bool("TRANSLATION_STREAM", True),
            asr_backend=backend,
            asr_model=_env_str("ASR_MODEL", default_model),
            asr_device=_env_str("ASR_DEVICE", "cpu").lower(),
            asr_compute_type=_env_str("ASR_COMPUTE_TYPE", "int8").lower(),
            asr_language=_env_str("ASR_LANGUAGE", "en").lower(),
            asr_beam_size=_env_int("ASR_BEAM_SIZE", 5),
            asr_initial_prompt=_env_str("ASR_INITIAL_PROMPT"),
            asr_base_url=_env_str("ASR_BASE_URL"),
            asr_api_key=asr_api_key,
            asr_timeout=_env_float("ASR_TIMEOUT", 60.0),
            source_device=source_device,
            vad_aggressiveness=_env_int("VAD_AGGRESSIVENESS", 2),
            vad_silence_ms=_env_int("VAD_SILENCE_MS", 600),
            vad_min_speech_ms=_env_int("VAD_MIN_SPEECH_MS", 350),
            max_segment_seconds=_env_float("MAX_SEGMENT_SECONDS", 12.0),
            vad_pre_roll_ms=_env_int("VAD_PRE_ROLL_MS", 400),
            stream_silence_ms=_env_int("STREAM_SILENCE_MS", 400),
            stream_max_segment_seconds=_env_float("STREAM_MAX_SEGMENT_SECONDS", 12.0),
            stream_num_threads=_env_int("STREAM_NUM_THREADS", 1),
            subtitle_history=_env_int("SUBTITLE_HISTORY", 2),
            subtitle_width=_env_int("SUBTITLE_WIDTH", 0),
            subtitle_bottom_margin=_env_int("SUBTITLE_BOTTOM_MARGIN", 80),
            subtitle_opacity=_env_float("SUBTITLE_OPACITY", 0.88),
        )

    def validate(self) -> None:
        if self.asr_backend not in {"streaming", "deepseek", "local", "api"}:
            raise ConfigError(
                "ASR_BACKEND 只能是 streaming、deepseek、local 或 api，"
                f"当前值：{self.asr_backend!r}"
            )
        if self.asr_backend == "deepseek" and not self.deepseek_api_key:
            raise ConfigError(
                "当前 ASR_BACKEND=deepseek，DeepSeek 语音识别和翻译共用 "
                "DEEPSEEK_API_KEY。请复制 .env.example 为 .env 并填入 Key；"
                "若想离线且不翻译，请设置 ASR_BACKEND=streaming 或 local，"
                "并设置 TRANSLATE=0。"
            )
        if self.asr_backend == "api" and not self.asr_api_key:
            raise ConfigError(
                "ASR_BACKEND=api 时需要设置 ASR_API_KEY（或 OPENAI_API_KEY）。"
            )
        if self.translate and not self.deepseek_api_key:
            raise ConfigError(
                "已启用翻译但未设置 DEEPSEEK_API_KEY。请复制 .env.example 为 .env "
                "并填入 DeepSeek API Key；若只想看识别结果，可设置 TRANSLATE=0"
                "或不要传 --translate（使用 deepseek/api 识别后端时仍需要对应 Key）。"
            )
        if self.asr_backend == "deepseek" and not self.deepseek_asr_url:
            raise ConfigError("ASR_BACKEND=deepseek 时 DEEPSEEK_ASR_URL 不能为空。")
        if not self.target_language:
            raise ConfigError("TARGET_LANGUAGE 不能为空。")
        if not self.asr_model:
            raise ConfigError("ASR_MODEL 不能为空。")
        if self.asr_backend == "local" and self.asr_device not in {"cpu", "cuda"}:
            raise ConfigError(
                f"ASR_DEVICE 只能是 cpu 或 cuda，当前值：{self.asr_device!r}"
            )
        if self.asr_backend == "local" and not 1 <= self.asr_beam_size <= 10:
            raise ConfigError("ASR_BEAM_SIZE 必须在 1~10 之间。")
        if not 0 <= self.vad_aggressiveness <= 3:
            raise ConfigError("VAD_AGGRESSIVENESS 必须在 0~3 之间。")
        if self.vad_silence_ms < 200:
            raise ConfigError("VAD_SILENCE_MS 不能小于 200 毫秒。")
        if self.vad_min_speech_ms < 100:
            raise ConfigError("VAD_MIN_SPEECH_MS 不能小于 100 毫秒。")
        if not 2.0 <= self.max_segment_seconds <= 30.0:
            raise ConfigError("MAX_SEGMENT_SECONDS 必须在 2~30 秒之间。")
        if self.vad_min_speech_ms > self.max_segment_seconds * 1000:
            raise ConfigError("VAD_MIN_SPEECH_MS 不能大于最大分段时长。")
        if self.vad_pre_roll_ms < 0:
            raise ConfigError("VAD_PRE_ROLL_MS 不能为负数。")
        if self.stream_silence_ms < 150:
            raise ConfigError("STREAM_SILENCE_MS 不能小于 150 毫秒。")
        if not 2.0 <= self.stream_max_segment_seconds <= 30.0:
            raise ConfigError("STREAM_MAX_SEGMENT_SECONDS 必须在 2~30 秒之间。")
        if not 1 <= self.stream_num_threads <= 32:
            raise ConfigError("STREAM_NUM_THREADS 必须在 1~32 之间。")
        if not 0.0 <= self.translation_temperature <= 2.0:
            raise ConfigError("TRANSLATION_TEMPERATURE 必须在 0.0~2.0 之间。")
        if self.translation_timeout <= 0:
            raise ConfigError("TRANSLATION_TIMEOUT 必须大于 0。")
        if not 0 <= self.translation_history <= 6:
            raise ConfigError("TRANSLATION_HISTORY 必须在 0~6 之间。")
        if not 1 <= self.subtitle_history <= 4:
            raise ConfigError("SUBTITLE_HISTORY 必须在 1~4 之间。")
        if self.subtitle_width != 0 and self.subtitle_width < 400:
            raise ConfigError("SUBTITLE_WIDTH 为 0（自动）或至少 400 像素。")
        if not 0.2 <= self.subtitle_opacity <= 1.0:
            raise ConfigError("SUBTITLE_OPACITY 必须在 0.2~1.0 之间。")
        if self.subtitle_bottom_margin < 0:
            raise ConfigError("SUBTITLE_BOTTOM_MARGIN 不能为负数。")
