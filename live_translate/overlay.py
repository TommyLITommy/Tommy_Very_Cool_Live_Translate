from __future__ import annotations

import ctypes
import logging
import queue
import sys
import time
import tkinter as tk
import tkinter.font as tkfont

from .app import (
    DONE,
    ERROR,
    FATAL,
    PARTIAL,
    SOURCE,
    STATUS,
    TRANSLATION,
    TRANSLATION_DELTA,
    TRANSLATION_ERROR,
    LiveApp,
    UiEvent,
)
from .config import Config

logger = logging.getLogger(__name__)

BG = "#091120"
HEADER_BG = "#0e1a2d"
BORDER = "#24334b"
TEXT_COLOR = "#f4f7fb"
SOURCE_COLOR = "#9eb0c8"
MUTED_COLOR = "#7f90a8"
INTERIM_COLOR = "#d7e6f8"
ERROR_COLOR = "#fca5a5"
ACCENT_COLOR = "#7dd3fc"
GREEN = "#34d399"
AMBER = "#fbbf24"
RED = "#f87171"

HEADER_HEIGHT = 30
TEXT_PAD_X = 26
TEXT_PAD_TOP = 8
TEXT_PAD_BOTTOM = 12


def _enable_windows_dpi_awareness() -> None:
    """让窗口按真实像素渲染，避免高分屏上 Tk 被 Windows 放大成模糊位图。"""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class SubtitleOverlay:
    """置顶、无边框、可拖动的字幕悬浮窗。"""

    def __init__(self, app: LiveApp, config: Config) -> None:
        self.app = app
        self.config = config
        _enable_windows_dpi_awareness()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("实时字幕")
        self.root.configure(bg=BG)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", config.subtitle_opacity)

        self._closed = False
        self._dirty = True
        self._captions: dict[int, dict] = {}
        self._order: list[int] = []
        self._interim_text = ""
        self._base_status = "正在启动…"
        self._transient_error: str | None = None
        self._transient_until = 0.0
        self._fatal_error: str | None = None
        self._drag_offset: tuple[int, int] | None = None
        self._window_height = 0
        self._ui_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self._header_height = int(round(HEADER_HEIGHT * self._ui_scale))
        self._text_pad_x = int(round(TEXT_PAD_X * self._ui_scale))
        self._text_pad_top = int(round(TEXT_PAD_TOP * self._ui_scale))
        self._text_pad_bottom = int(round(TEXT_PAD_BOTTOM * self._ui_scale))
        self._dot_size = max(8, int(round(12 * self._ui_scale)))

        self._pick_fonts()

        self._screen_w = self.root.winfo_screenwidth()
        self._screen_h = self.root.winfo_screenheight()
        if config.subtitle_width > 0:
            width = min(
                int(round(config.subtitle_width * self._ui_scale)),
                self._screen_w - 24,
            )
        else:
            width = int(self._screen_w * 0.76)
            width = min(width, self._screen_w - 24)
        self._width = max(420, width)
        self._min_height = int(round(140 * self._ui_scale))
        self._max_height = max(self._min_height, int(self._screen_h * 0.34))
        self._bottom_margin = int(
            round(max(0, config.subtitle_bottom_margin) * self._ui_scale)
        )

        self._build_widgets()
        self._bind_events()

        initial_height = self._min_height
        x = max(8, (self._screen_w - self._width) // 2)
        y = max(8, self._screen_h - self._bottom_margin - initial_height)
        self._window_height = initial_height
        self.root.geometry(f"{self._width}x{initial_height}+{x}+{y}")
        self.root.update_idletasks()

    def _pick_fonts(self) -> None:
        available = set(tkfont.families(self.root))

        def first(candidates: list[str], fallback: str) -> str:
            for name in candidates:
                if name in available:
                    return name
            return fallback

        self._zh_family = first(
            ["Microsoft YaHei UI", "Microsoft YaHei", "SimHei", "Arial"], "TkDefaultFont"
        )
        self._en_family = first(
            ["Segoe UI", "Arial", "Microsoft YaHei UI"], self._zh_family
        )
        self._ui_family = first(
            ["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial"],
            self._zh_family,
        )
        self._zh_font = tkfont.Font(root=self.root, family=self._zh_family, size=20)
        self._en_font = tkfont.Font(root=self.root, family=self._en_family, size=12)
        self._interim_font = tkfont.Font(
            root=self.root, family=self._en_family, size=15, slant="italic"
        )
        self._muted_font = tkfont.Font(root=self.root, family=self._zh_family, size=16)
        self._error_font = tkfont.Font(root=self.root, family=self._zh_family, size=16)
        self._ui_font = tkfont.Font(root=self.root, family=self._ui_family, size=9)
        self._brand_font = tkfont.Font(root=self.root, family=self._ui_family, size=10, weight="bold")
        self._close_font = tkfont.Font(root=self.root, family=self._ui_family, size=13)
        self._line_height = max(
            self._zh_font.metrics("linespace"),
            self._en_font.metrics("linespace"),
        ) + int(round(4 * self._ui_scale))

    def _build_widgets(self) -> None:
        self._outer = tk.Frame(
            self.root,
            bg=BG,
            highlightbackground=BORDER,
            highlightcolor=BORDER,
            highlightthickness=1,
        )
        self._outer.pack(fill="both", expand=True)

        self._header = tk.Frame(self._outer, bg=HEADER_BG, height=self._header_height)
        self._header.pack(fill="x", side="top")
        self._header.pack_propagate(False)

        self._close_label = tk.Label(
            self._header,
            text="×",
            bg=HEADER_BG,
            fg="#94a3b8",
            font=self._close_font,
            width=3,
            cursor="hand2",
        )
        self._close_label.pack(side="right", fill="y")
        self._close_label.bind("<Button-1>", lambda _event: self.close())
        self._close_label.bind(
            "<Enter>", lambda _event: self._close_label.configure(fg=TEXT_COLOR)
        )
        self._close_label.bind(
            "<Leave>", lambda _event: self._close_label.configure(fg="#94a3b8")
        )

        self._brand_label = tk.Label(
            self._header,
            text="实时字幕",
            bg=HEADER_BG,
            fg=ACCENT_COLOR,
            font=self._brand_font,
            padx=0,
        )
        self._brand_label.pack(
            side="left",
            padx=(
                int(round(14 * self._ui_scale)),
                int(round(10 * self._ui_scale)),
            ),
            fill="y",
        )

        self._dot = tk.Canvas(
            self._header,
            width=self._dot_size,
            height=self._dot_size,
            bg=HEADER_BG,
            highlightthickness=0,
        )
        self._dot.pack(side="left")
        inset_one = max(1, int(round(3 * self._ui_scale)))
        inset_two = max(inset_one + 2, int(round(9 * self._ui_scale)))
        self._dot_id = self._dot.create_oval(
            inset_one, inset_one, inset_two, inset_two, fill=AMBER, outline=""
        )

        self._status_label = tk.Label(
            self._header,
            text="",
            bg=HEADER_BG,
            fg=MUTED_COLOR,
            font=self._ui_font,
            anchor="w",
        )
        self._status_label.pack(
            side="left",
            padx=(
                int(round(7 * self._ui_scale)),
                int(round(8 * self._ui_scale)),
            ),
            fill="x",
            expand=True,
        )

        self._text = tk.Text(
            self._outer,
            bg=BG,
            fg=TEXT_COLOR,
            font=self._zh_font,
            wrap="word",
            bd=0,
            relief="flat",
            highlightthickness=0,
            insertwidth=0,
            cursor="arrow",
            padx=0,
            pady=0,
            state="disabled",
        )
        self._text.pack(
            fill="both",
            expand=True,
            padx=self._text_pad_x,
            pady=(self._text_pad_top, self._text_pad_bottom),
        )
        self._text.tag_configure("source", font=self._en_font, foreground=SOURCE_COLOR)
        self._text.tag_configure(
            "interim", font=self._interim_font, foreground=INTERIM_COLOR
        )
        self._text.tag_configure(
            "translation", font=self._zh_font, foreground=TEXT_COLOR
        )
        self._text.tag_configure("muted", font=self._muted_font, foreground=MUTED_COLOR)
        self._text.tag_configure("error", font=self._error_font, foreground=ERROR_COLOR)
        self._text.tag_configure(
            "empty", font=self._muted_font, foreground=MUTED_COLOR
        )

        self._menu = tk.Menu(
            self.root,
            tearoff=0,
            bg="#111d31",
            fg="#e2e8f0",
            activebackground="#263a57",
            activeforeground="#ffffff",
            bd=0,
        )
        self._menu.add_command(label="复制最新字幕", command=self._copy_latest)
        self._menu.add_command(label="清空字幕", command=self._clear_captions)
        self._menu.add_separator()
        self._menu.add_command(label="退出", command=self.close)

    def _bind_events(self) -> None:
        for widget in (self._header, self._brand_label, self._status_label):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)
            widget.bind("<ButtonRelease-1>", self._stop_drag)
        for widget in (
            self.root,
            self._outer,
            self._header,
            self._brand_label,
            self._status_label,
            self._dot,
            self._text,
        ):
            widget.bind("<Button-3>", self._show_menu)
        self.root.bind_all("<Escape>", lambda _event: self.close())

    # ------------------------------------------------------------------ geometry
    def _start_drag(self, event: tk.Event) -> None:
        self._drag_offset = (
            event.x_root - self.root.winfo_x(),
            event.y_root - self.root.winfo_y(),
        )

    def _on_drag(self, event: tk.Event) -> None:
        if self._drag_offset is None:
            return
        offset_x, offset_y = self._drag_offset
        x = event.x_root - offset_x
        y = event.y_root - offset_y
        self.root.geometry(f"+{x}+{y}")

    def _stop_drag(self, _event: tk.Event) -> None:
        self._drag_offset = None

    def _show_menu(self, event: tk.Event) -> None:
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    def _resize_to_content(self) -> None:
        self.root.update_idletasks()
        line_count = 1
        try:
            # 用 "end" 而不是 "end-1c"：Tk 的 displaylines 只统计到索引所在行之前。
            counted = self._text.count("1.0", "end", "displaylines")
            if counted is not None:
                if isinstance(counted, (tuple, list)):
                    line_count = int(counted[0] or 0)
                else:
                    line_count = int(counted)
        except (tk.TclError, TypeError, ValueError):
            logger.debug("计算字幕行数失败，使用默认值", exc_info=True)

        line_count = max(1, line_count)
        needed = (
            self._header_height
            + int(round(2 * self._ui_scale))
            + self._text_pad_top
            + self._text_pad_bottom
            + line_count * self._line_height
            + int(round(4 * self._ui_scale))
        )
        height = min(self._max_height, max(self._min_height, needed))

        x = self.root.winfo_x()
        current_bottom = self.root.winfo_y() + max(
            self._window_height, self.root.winfo_height()
        )
        y = current_bottom - height
        x = min(max(8, x), max(8, self._screen_w - self._width - 8))
        y = min(max(8, y), max(8, self._screen_h - height - 8))
        if height == self._window_height:
            return
        self._window_height = height
        self.root.geometry(f"{self._width}x{height}+{x}+{y}")

    # ------------------------------------------------------------------ events
    def run(self) -> None:
        self.root.deiconify()
        self.root.update_idletasks()
        self.root.after(40, self._poll)
        self.root.mainloop()

    def _poll(self) -> None:
        if self._closed:
            return
        try:
            try:
                while True:
                    self._handle_event(self.app.events.get_nowait())
            except queue.Empty:
                pass

            if self._transient_error and time.monotonic() >= self._transient_until:
                self._transient_error = None
                self._dirty = True

            if self._dirty:
                self._render()
        except Exception:
            # 单次界面刷新失败不应让整个轮询链消失。
            logger.exception("刷新悬浮字幕窗口失败")
        finally:
            if not self._closed:
                self.root.after(40, self._poll)

    def _handle_event(self, event: UiEvent) -> None:
        self._dirty = True
        if event.kind == STATUS:
            self._base_status = event.text or "正在监听"
            self._transient_error = None
        elif event.kind == PARTIAL:
            self._interim_text = event.text or ""
        elif event.kind == SOURCE and event.caption_id is not None:
            self._interim_text = ""
            if event.caption_id not in self._captions:
                self._order.append(event.caption_id)
            max_keep = max(12, self.config.subtitle_history * 4)
            while len(self._order) > max_keep:
                expired = self._order.pop(0)
                self._captions.pop(expired, None)
            self._captions[event.caption_id] = {
                "source": event.text,
                "translation": None,
                "error": None,
                "done": False,
            }
        elif event.kind == TRANSLATION and event.caption_id is not None:
            caption = self._captions.get(event.caption_id)
            if caption is not None:
                caption["translation"] = event.text
                caption["error"] = None
        elif event.kind == TRANSLATION_DELTA and event.caption_id is not None:
            caption = self._captions.get(event.caption_id)
            if caption is not None:
                current = caption.get("translation") or ""
                caption["translation"] = current + event.text
                caption["error"] = None
        elif event.kind == TRANSLATION_ERROR and event.caption_id is not None:
            caption = self._captions.get(event.caption_id)
            if caption is not None:
                caption["error"] = event.text
                # 流式翻译可能已经显示了半句；失败时改为明确显示错误。
                caption["translation"] = None
        elif event.kind == DONE and event.caption_id is not None:
            caption = self._captions.get(event.caption_id)
            if caption is not None:
                caption["done"] = True
        elif event.kind == ERROR:
            self._transient_error = event.text or "出现错误"
            self._transient_until = time.monotonic() + 6.0
        elif event.kind == FATAL:
            self._fatal_error = event.text or "出现未知错误"
            self._interim_text = ""
            self._base_status = "已停止"
            self._transient_error = None

    def _render(self) -> None:
        self._dirty = False
        status, color = self._header_state()
        self._status_label.configure(text=status, fg=color)
        self._dot.itemconfigure(self._dot_id, fill=self._indicator_color())

        self._text.configure(state="normal")
        self._text.delete("1.0", "end")

        if self._fatal_error:
            self._text.insert("end", "出错了\n", ("error",))
            self._text.insert("end", self._fatal_error, ("error",))
        else:
            visible = [
                caption_id
                for caption_id in self._order
                if caption_id in self._captions
            ][-self.config.subtitle_history :]
            if not visible and not self._interim_text:
                if self._base_status.startswith("正在监听"):
                    tip = "正在等待英文语音…"
                    if not self.config.translate:
                        tip = "正在等待英文语音…（仅识别，不翻译）"
                else:
                    tip = "正在准备实时字幕，请稍候…"
                self._text.insert("end", tip, ("empty",))
            else:
                for position, caption_id in enumerate(visible):
                    caption = self._captions[caption_id]
                    source = caption.get("source") or ""
                    self._text.insert("end", source, ("source",))
                    self._text.insert("end", "\n")
                    translation = caption.get("translation")
                    error = caption.get("error")
                    if translation:
                        self._text.insert("end", translation, ("translation",))
                    elif error:
                        self._text.insert("end", error, ("error",))
                    elif not caption.get("done") and self.config.translate:
                        self._text.insert("end", "翻译中…", ("muted",))
                    if position != len(visible) - 1:
                        self._text.insert("end", "\n\n")
                if self._interim_text:
                    if visible:
                        self._text.insert("end", "\n\n")
                    self._text.insert("end", self._interim_text, ("interim",))

        self._text.configure(state="disabled")
        self._text.see("end")
        self._resize_to_content()

    def _header_state(self) -> tuple[str, str]:
        if self._fatal_error:
            return self._base_status, RED
        if self._transient_error:
            return self._transient_error, RED
        return self._base_status, MUTED_COLOR

    def _indicator_color(self) -> str:
        if self._fatal_error or self._transient_error:
            return RED
        status = self._base_status
        if status.startswith("正在监听"):
            return GREEN
        if any(
            keyword in status
            for keyword in ("加载", "打开", "重试", "中断", "重新连接", "切换", "启动", "准备")
        ):
            return AMBER
        if "正在" in status:
            return AMBER
        return AMBER

    # ------------------------------------------------------------------ menu actions
    def _copy_latest(self) -> None:
        if not self._order:
            return
        caption = self._captions.get(self._order[-1])
        if not caption:
            return
        parts = [caption.get("source") or ""]
        if caption.get("translation"):
            parts.append(caption["translation"])
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(parts))

    def _clear_captions(self) -> None:
        self._captions.clear()
        self._order.clear()
        self._interim_text = ""
        self._dirty = True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.root.destroy()
        except tk.TclError:
            pass
