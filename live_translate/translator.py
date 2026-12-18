from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence

from .config import Config

logger = logging.getLogger(__name__)

TranslationPair = tuple[str, str]


def _build_system_prompt(target_language: str) -> str:
    return f"""你是一位专业的视频字幕译者。请把用户当前提供的一条字幕翻译成{target_language}，用于实时显示在视频画面上。

要求：
1. 只输出译文，不要输出原文、解释、注释、引号、音标或“翻译：”之类的前缀。
2. 译文自然、简洁、口语化，长度适合作为单行/双行字幕。
3. 准确保留人名、地名、品牌、数字、缩写和专有名词；不确定的专有名词可保留原文。
4. 如果原文是不完整的句子或语气词，用同样不完整的语气翻译，不要补写原文没有的信息。
5. 之前的对话只是上文语境，用来理解代词和术语；不要复述、总结或翻译之前的内容。"""


class DeepSeekTranslator:
    def __init__(self, config: Config) -> None:
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "未安装 openai，请先运行：pip install -r requirements.txt"
            ) from exc

        self._client = OpenAI(
            api_key=config.deepseek_api_key,
            base_url=config.deepseek_base_url or None,
            timeout=config.translation_timeout,
            max_retries=1,
        )
        self._model = config.deepseek_model
        self._temperature = config.translation_temperature
        self._system_prompt = _build_system_prompt(config.target_language)

    def translate(
        self,
        text: str,
        history: Sequence[TranslationPair] = (),
    ) -> str:
        messages = self._messages(text, history)
        response = self._client.chat.completions.create(
            **self._request_args(messages, stream=False)
        )

        try:
            content = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            raise RuntimeError("翻译接口返回了无法解析的响应。") from exc
        content = _content_to_text(content).strip()
        if not content:
            raise RuntimeError("翻译接口返回了空内容。")
        return content

    def translate_stream(
        self,
        text: str,
        history: Sequence[TranslationPair] = (),
    ) -> Iterator[str]:
        """DeepSeek SSE 流式翻译；逐段产出增量文本，适合实时字幕。"""
        messages = self._messages(text, history)
        response = self._client.chat.completions.create(
            **self._request_args(messages, stream=True)
        )
        for chunk in response:
            try:
                content = chunk.choices[0].delta.content
            except (AttributeError, IndexError, TypeError):
                continue
            text_piece = _content_to_text(content)
            if text_piece:
                yield text_piece

    def _messages(
        self,
        text: str,
        history: Sequence[TranslationPair],
    ) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = [
            {"role": "system", "content": self._system_prompt}
        ]
        for source, translation in history:
            messages.append({"role": "user", "content": source})
            messages.append({"role": "assistant", "content": translation})
        messages.append({"role": "user", "content": text})
        return messages

    def _request_args(
        self,
        messages: list[dict[str, str]],
        *,
        stream: bool,
    ) -> dict:
        return {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
            "max_tokens": 1024,
            "stream": stream,
            # DeepSeek 默认可能开启思考模式；实时字幕翻译要尽快出结果，显式关闭。
            "extra_body": {"thinking": {"type": "disabled"}},
        }


def _content_to_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, list):
        return "".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part)
            for part in content
        )
    return str(content)
