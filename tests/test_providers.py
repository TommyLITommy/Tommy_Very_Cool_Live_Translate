from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from live_translate.asr import DeepSeekASR, OpenAICompatibleASR
from live_translate.config import Config
from live_translate.translator import DeepSeekTranslator


class _MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:  # noqa: D401 - 测试中保持安静
        return

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.requests.append(
            {
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
            }
        )

        if self.path.endswith("/chat/completions"):
            payload = json.loads(body.decode("utf-8"))
            messages = payload["messages"]
            if payload.get("stream"):
                self._sse(
                    [
                        "你好，",
                        "世界。",
                    ]
                )
                return
            self._json(
                200,
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": payload.get("model", "deepseek-flash"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": f"译文：{messages[-1]['content']}",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                    },
                },
            )
            return
        if self.path.endswith("/audio/transcriptions"):
            self._json(200, {"text": "cloud transcript"})
            return
        if self.path.endswith("/v1/tools/asr"):
            self._json(
                200,
                {
                    "request_id": "asr-test-request",
                    "text": "deepseek transcript",
                    "duration_ms": 100,
                },
            )
            return
        self._json(404, {"error": {"message": "not found"}})

    def _json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _sse(self, pieces: list[str]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        for piece in pieces:
            chunk = {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "deepseek-flash",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": piece},
                        "finish_reason": None,
                    }
                ],
            }
            self.wfile.write(
                ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8")
            )
            self.wfile.flush()
        final_chunk = {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "deepseek-flash",
            "choices": [
                {"index": 0, "delta": {}, "finish_reason": "stop"}
            ],
        }
        self.wfile.write(
            ("data: " + json.dumps(final_chunk, ensure_ascii=False) + "\n\n").encode(
                "utf-8"
            )
        )
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


class ProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        cls.server.daemon_threads = True
        cls.server.requests = []
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_root = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.base_url = f"{cls.base_root}/v1"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        self.server.requests.clear()

    def test_deepseek_translation_request_and_context(self) -> None:
        config = Config(
            deepseek_api_key="test-key",
            deepseek_base_url=self.base_url,
            deepseek_model="deepseek-flash",
            asr_backend="local",
            asr_model="small.en",
        )
        config.validate()
        translator = DeepSeekTranslator(config)

        result = translator.translate(
            "Hello, world.",
            history=[("Hi", "嗨")],
        )

        self.assertEqual(result, "译文：Hello, world.")
        request = next(
            item for item in self.server.requests if item["path"].endswith("/chat/completions")
        )
        self.assertEqual(request["headers"].get("authorization"), "Bearer test-key")
        payload = json.loads(request["body"].decode("utf-8"))
        messages = payload["messages"]
        self.assertEqual([message["role"] for message in messages],
                         ["system", "user", "assistant", "user"])
        self.assertEqual(messages[1]["content"], "Hi")
        self.assertEqual(messages[2]["content"], "嗨")
        self.assertEqual(messages[3]["content"], "Hello, world.")
        self.assertEqual(payload["temperature"], 0.2)
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "disabled"})

    def test_deepseek_streaming_translation(self) -> None:
        config = Config(
            deepseek_api_key="test-key",
            deepseek_base_url=self.base_url,
            deepseek_model="deepseek-flash",
            asr_backend="streaming",
            translate=True,
        )
        config.validate()
        translator = DeepSeekTranslator(config)

        pieces = list(translator.translate_stream("Hello, world."))

        self.assertEqual("".join(pieces), "你好，世界。")
        request = next(
            item for item in self.server.requests if item["path"].endswith("/chat/completions")
        )
        payload = json.loads(request["body"].decode("utf-8"))
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "disabled"})

    def test_openai_compatible_transcription_request(self) -> None:
        config = Config(
            deepseek_api_key="unused",
            translate=False,
            asr_backend="api",
            asr_model="whisper-1",
            asr_language="en",
            asr_initial_prompt="DeepSeek",
            asr_base_url=self.base_url,
            asr_api_key="asr-key",
        )
        config.validate()
        asr = OpenAICompatibleASR(config)

        text = asr.transcribe(np.full(1600, 0.01, dtype=np.float32))

        self.assertEqual(text, "cloud transcript")
        request = next(
            item
            for item in self.server.requests
            if item["path"].endswith("/audio/transcriptions")
        )
        self.assertEqual(request["headers"].get("authorization"), "Bearer asr-key")
        self.assertIn(b'name="model"', request["body"])
        self.assertIn(b"whisper-1", request["body"])
        self.assertIn(b'name="language"', request["body"])
        self.assertIn(b'name="prompt"', request["body"])
        self.assertIn(b"DeepSeek", request["body"])
        self.assertIn(b'filename="segment.wav"', request["body"])

    def test_deepseek_asr_request(self) -> None:
        config = Config(
            deepseek_api_key="deepseek-key",
            translate=False,
            asr_backend="deepseek",
            deepseek_asr_url=f"{self.base_root}/v1/tools/asr",
        )
        config.validate()
        asr = DeepSeekASR(config)

        text = asr.transcribe(np.full(1600, 0.01, dtype=np.float32))

        self.assertEqual(text, "deepseek transcript")
        request = next(
            item
            for item in self.server.requests
            if item["path"].endswith("/v1/tools/asr")
        )
        self.assertEqual(request["headers"].get("authorization"), "Bearer deepseek-key")
        self.assertIn(b'name="file"', request["body"])
        self.assertIn(b'filename="segment.wav"', request["body"])
        self.assertIn(b"RIFF", request["body"])
        self.assertIn(b"WAVE", request["body"])


if __name__ == "__main__":
    unittest.main()
