from __future__ import annotations

import unittest

from live_translate.config import Config, ConfigError
from main import apply_cli_overrides, build_parser


class ConfigTests(unittest.TestCase):
    def test_streaming_and_no_translation_are_defaults(self) -> None:
        config = Config()

        self.assertEqual(config.asr_backend, "streaming")
        self.assertEqual(config.asr_model, "x-asr-160ms-punct-int8")
        self.assertEqual(config.stream_num_threads, 1)
        self.assertFalse(config.translate)
        config.validate()

    def test_streaming_with_translation_requires_key(self) -> None:
        config = Config(translate=True, deepseek_api_key="")

        with self.assertRaises(ConfigError):
            config.validate()

    def test_deepseek_backend_requires_key_even_without_translation(self) -> None:
        config = Config(asr_backend="deepseek", translate=False)

        with self.assertRaises(ConfigError):
            config.validate()

    def test_local_backend_without_translation_needs_no_key(self) -> None:
        config = Config(
            asr_backend="local",
            translate=False,
            deepseek_api_key="",
        )

        config.validate()

    def test_api_backend_requires_asr_key(self) -> None:
        config = Config(
            asr_backend="api",
            translate=False,
            asr_api_key="",
        )

        with self.assertRaises(ConfigError):
            config.validate()

    def test_cli_translate_flags(self) -> None:
        parser = build_parser()

        args = parser.parse_args(["--translate"])
        config = Config()
        apply_cli_overrides(config, args)
        self.assertTrue(config.translate)

        args = parser.parse_args(["--no-translate"])
        config = Config(translate=True)
        apply_cli_overrides(config, args)
        self.assertFalse(config.translate)

        args = parser.parse_args([])
        self.assertIsNone(args.translate)


if __name__ == "__main__":
    unittest.main()
