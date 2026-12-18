from __future__ import annotations

import sys
from datetime import datetime
from typing import TextIO

from .app import DONE, ERROR, FATAL, SOURCE, STATUS, TRANSLATION, TRANSLATION_ERROR, UiEvent


class ConsoleRenderer:
    """把流水线事件渲染成适合终端阅读的原文/译文。"""

    def __init__(self, out: TextIO | None = None, err: TextIO | None = None) -> None:
        self._out = out or sys.stdout
        self._err = err or sys.stderr
        self._pending: dict[int, dict[str, str | None]] = {}

    def handle(self, event: UiEvent) -> None:
        if event.kind == STATUS:
            self._status(event.text)
        elif event.kind == SOURCE and event.caption_id is not None:
            self._pending[event.caption_id] = {
                "source": event.text,
                "translation": None,
                "error": None,
            }
        elif event.kind == TRANSLATION and event.caption_id is not None:
            pending = self._pending.get(event.caption_id)
            if pending is not None:
                pending["translation"] = event.text
        elif event.kind == TRANSLATION_ERROR and event.caption_id is not None:
            pending = self._pending.get(event.caption_id)
            if pending is not None:
                pending["error"] = event.text
        elif event.kind == DONE and event.caption_id is not None:
            pending = self._pending.pop(event.caption_id, None)
            if pending is not None:
                self._print_caption(pending)
        elif event.kind == ERROR:
            self._error(event.text)
        elif event.kind == FATAL:
            self._error(event.text)

    def note(self, message: str) -> None:
        self._status(message)

    def _status(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self._err.write(f"[{stamp}] {message}\n")
        self._err.flush()

    def _error(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self._err.write(f"[{stamp}] 错误：{message}\n")
        self._err.flush()

    def _print_caption(self, pending: dict[str, str | None]) -> None:
        source = pending.get("source") or ""
        translation = pending.get("translation")
        error = pending.get("error")
        self._out.write("\n")
        self._out.write(f"原文  {source}\n")
        if translation:
            self._out.write(f"译文  {translation}\n")
        elif error:
            self._out.write(f"      {error}\n")
        self._out.flush()

