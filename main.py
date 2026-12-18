from __future__ import annotations

import argparse
import logging
import queue
import sys

from live_translate import __version__
from live_translate.app import FATAL, LiveApp
from live_translate.audio import (
    SourceError,
    list_output_devices,
    validate_output_device,
)
from live_translate.config import Config, ConfigError
from live_translate.console_ui import ConsoleRenderer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="live-translate",
        description="实时抓取 Windows 系统正在播放的音频并识别英文；加 --translate 时翻译成中文字幕。",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="列出可用的音频输出设备后退出（序号可用于 --device）。",
    )
    parser.add_argument(
        "--device",
        metavar="DEVICE",
        help="指定音频输出设备：--list-devices 中的序号或名称片段；不填则跟随系统默认输出。",
    )
    parser.add_argument(
        "--console",
        action="store_true",
        help="不使用悬浮字幕窗口，直接在终端打印识别结果（--translate 时附带译文）。",
    )
    translation_group = parser.add_mutually_exclusive_group()
    translation_group.add_argument(
        "--translate",
        dest="translate",
        action="store_true",
        help="启用英文到中文翻译（默认关闭；需要配置 DEEPSEEK_API_KEY）。",
    )
    translation_group.add_argument(
        "--no-translate",
        dest="translate",
        action="store_false",
        help="关闭翻译；用于覆盖配置文件中可能开启的 TRANSLATE。",
    )
    parser.set_defaults(translate=None)
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="输出调试日志。",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def apply_cli_overrides(config: Config, args: argparse.Namespace) -> None:
    """把命令行参数覆盖到已从 .env 加载的配置上。"""
    if args.device is not None:
        config.source_device = args.device.strip() or None
    if args.translate is not None:
        config.translate = args.translate


def print_devices() -> int:
    try:
        devices = list_output_devices()
    except Exception as exc:
        print(f"无法列举音频设备：{exc}", file=sys.stderr)
        return 2
    if not devices:
        print("未找到任何音频输出设备。", file=sys.stderr)
        return 2
    print("Windows 音频输出设备：")
    for device in devices:
        marker = " *" if device.is_default else "  "
        print(f"  [{device.index}]{marker} {device.name}")
    print()
    print("  * = Windows 当前默认输出设备")
    print("不指定 --device 时会自动跟随默认输出设备，并处理运行中的设备切换。")
    print('示例：python main.py --device 1   或   python main.py --device "耳机"')
    return 0


def console_mode(config: Config) -> int:
    # 终端代码页未必能表示识别结果里的每个字符，避免因此中断字幕线程。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    app = LiveApp(config)
    renderer = ConsoleRenderer()
    fatal = False
    app.start()
    try:
        while True:
            try:
                event = app.events.get(timeout=0.25)
            except queue.Empty:
                continue
            renderer.handle(event)
            if event.kind == FATAL:
                fatal = True
                break
    except KeyboardInterrupt:
        renderer.note("收到中断，正在停止…")
    finally:
        app.stop()
    return 2 if fatal else 0


def overlay_mode(config: Config) -> int:
    app = LiveApp(config)
    try:
        from live_translate.overlay import SubtitleOverlay

        overlay = SubtitleOverlay(app, config)
    except Exception as exc:
        print(
            f"无法创建悬浮字幕窗口：{exc}\n"
            "可以改用命令行模式：python main.py --console",
            file=sys.stderr,
        )
        return 2

    app.start()
    try:
        overlay.run()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
    return 2 if app.fatal_error else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list_devices:
        print_devices()
        return 0

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    if sys.platform != "win32":
        print(
            "此工具依赖 Windows WASAPI 回环采集，目前只能在 Windows 上运行。",
            file=sys.stderr,
        )
        return 2

    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    apply_cli_overrides(config, args)

    try:
        config.validate()
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2

    try:
        validate_output_device(config.source_device)
    except SourceError as exc:
        print(f"音频设备错误：{exc}", file=sys.stderr)
        return 2

    if args.console:
        return console_mode(config)
    return overlay_mode(config)


if __name__ == "__main__":
    raise SystemExit(main())
