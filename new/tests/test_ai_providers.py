#!/usr/bin/env python3
"""Тесты блока «ИИ-запрос»: выбор любого доступного ИИ-провайдера."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

NEW_ROOT = Path(__file__).resolve().parent.parent
if str(NEW_ROOT) not in sys.path:
    sys.path.insert(0, str(NEW_ROOT))

import ai_providers
import command_engine as ce


class MockLLMServer:
    """Локальный HTTP-сервер, изображающий облачные и локальные API."""

    def __init__(self):
        self.requests: list[dict] = []
        self.responder = self._default_responder
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                headers = {key.lower(): value for key, value in self.headers.items()}
                outer.requests.append({
                    "method": self.command,
                    "path": self.path,
                    "headers": headers,
                    "body": raw.decode("utf-8", "replace"),
                })
                try:
                    status, payload = outer.responder(
                        self.command, self.path, headers, raw)
                except Exception as exc:  # noqa: BLE001
                    status, payload = 500, {"error": {"message": str(exc)}}
                if isinstance(payload, (dict, list)):
                    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                elif isinstance(payload, str):
                    data = payload.encode("utf-8")
                else:
                    data = bytes(payload)
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _handle
            do_POST = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def _default_responder(self, method, path, headers, raw):
        if path == "/local/api/tags":
            return 200, {"models": [
                {"name": "qwen3:4b-instruct"},
                {"name": "beam:cloud"},
            ]}
        if path == "/local/api/chat":
            data = json.loads(raw.decode("utf-8"))
            return 200, {"message": {
                "role": "assistant",
                "content": f"Локальный ответ на: {data['messages'][-1]['content']}",
            }}
        if path == "/lm/v1/models":
            return 503, {"error": {"message": "LM Studio не запущен"}}
        if path == "/ollama/api/tags":
            return 200, {"models": [{"name": "beam:cloud"}]}
        if path == "/ollama/api/chat":
            data = json.loads(raw.decode("utf-8"))
            return 200, {"message": {
                "role": "assistant",
                "content": f"Ollama Cloud ответ: {data['model']}",
            }}
        if path == "/groq/v1/models":
            return 200, {"data": [
                {"id": "openai/gpt-oss-20b"},
                {"id": "llama-3.3-70b-versatile"},
            ]}
        if path == "/openrouter/api/v1/models":
            return 200, {"data": [
                {"id": "openai/gpt-4o-mini"},
                {"id": "openai/gpt-oss-20b"},
            ]}
        if path == "/groq/v1/chat/completions":
            data = json.loads(raw.decode("utf-8"))
            return 200, {"choices": [{"message": {
                "role": "assistant",
                "content": f"Groq ответ ({data['model']}): {data['messages'][-1]['content']}",
            }}]}
        if path == "/openrouter/api/v1/chat/completions":
            data = json.loads(raw.decode("utf-8"))
            return 200, {"choices": [{"message": {
                "role": "assistant",
                "content": f"OpenRouter ответ ({data['model']}): {data['messages'][-1]['content']}",
            }}]}
        return 404, {"error": {"message": f"нет маршрута {path}"}}


class AIProvidersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai_providers_test_", dir="/tmp/opencode")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.profile = os.path.join(self.tmp, "profile.json")
        self.secrets = os.path.join(self.tmp, "secrets.json")
        self.write_profile({"llm_provider": "groq", "llm_model": "openai/gpt-oss-20b"})
        self.write_secrets({
            "groq_api_key": "groq-test-secret",
            "openrouter_api_key": "or-test-secret",
            "ollama_api_key": "ollama-test-secret",
        })
        self.server = MockLLMServer()
        self.addCleanup(self.server.close)
        self.env = {
            "ASTRA_GUI_PROFILE": self.profile,
            "ASTRA_SECRETS_FILE": self.secrets,
            "GROQ_BASE_URL": self.server.url + "/groq/v1",
            "OPENROUTER_BASE_URL": self.server.url + "/openrouter/api/v1",
            "OLLAMA_BASE_URL": self.server.url + "/ollama",
            "OLLAMA_LOCAL_BASE_URL": self.server.url + "/local",
            "LMSTUDIO_BASE_URL": self.server.url + "/lm/v1",
            "GROQ_API_KEY": "groq-test-secret",
            "OPENROUTER_API_KEY": "or-test-secret",
            "OLLAMA_API_KEY": "ollama-test-secret",
        }
        patch = mock.patch.dict(os.environ, self.env)
        patch.start()
        self.addCleanup(patch.stop)
        ai_providers.clear_cache()
        self.addCleanup(ai_providers.clear_cache)

    def write_profile(self, data):
        Path(self.profile).write_text(json.dumps(data), encoding="utf-8")

    def write_secrets(self, data):
        Path(self.secrets).write_text(json.dumps(data), encoding="utf-8")

    def test_active_selection_and_aliases(self):
        self.assertEqual(
            ai_providers.active_selection(),
            ("groq", "openai/gpt-oss-20b"),
        )
        cases = {
            "": "",
            "auto": "",
            "Groq API": "groq",
            "грок": "groq",
            "OpenRouter": "openrouter",
            "ollama_local": "ollama_local",
            "локальная ollama": "ollama_local",
            "LM Studio": "lmstudio",
            "Ollama Cloud": "ollama",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(ai_providers.normalize_provider(raw), expected)
        with self.assertRaises(ai_providers.AIProviderError):
            ai_providers.normalize_provider("несуществующий провайдер")

    def test_complete_groq_auto_uses_profile_and_system_prompt(self):
        result = ai_providers.complete("Привет", system="Отвечай кратко")
        self.assertTrue(result["ok"])
        self.assertEqual(result["provider"], "groq")
        self.assertEqual(result["provider_label"], "Groq API")
        self.assertEqual(result["model"], "openai/gpt-oss-20b")
        self.assertIn("Groq ответ", result["answer"])
        self.assertNotIn("groq-test-secret", json.dumps(result, ensure_ascii=False))
        posts = [r for r in self.server.requests if r["method"] == "POST"]
        self.assertEqual(len(posts), 1)
        req = posts[0]
        self.assertEqual(req["path"], "/groq/v1/chat/completions")
        self.assertEqual(req["headers"].get("authorization"), "Bearer groq-test-secret")
        body = json.loads(req["body"])
        self.assertEqual(body["model"], "openai/gpt-oss-20b")
        self.assertFalse(body["stream"])
        self.assertEqual(body["messages"], [
            {"role": "system", "content": "Отвечай кратко"},
            {"role": "user", "content": "Привет"},
        ])

    def test_complete_openrouter_alias(self):
        result = ai_providers.complete(
            "Вопрос", provider="опенроутер", model="openai/gpt-4o-mini")
        self.assertEqual(result["provider"], "openrouter")
        self.assertEqual(result["provider_label"], "OpenRouter")
        self.assertIn("OpenRouter ответ", result["answer"])
        posts = [r for r in self.server.requests if r["method"] == "POST"]
        self.assertEqual(posts[-1]["path"], "/openrouter/api/v1/chat/completions")
        self.assertEqual(posts[-1]["headers"].get("authorization"), "Bearer or-test-secret")
        self.assertEqual(json.loads(posts[-1]["body"])["model"], "openai/gpt-4o-mini")

    def test_complete_ollama_local_and_cloud(self):
        local = ai_providers.complete(
            "Локальный вопрос", provider="Ollama (локально)",
            model="qwen3:4b-instruct")
        self.assertEqual(local["provider"], "ollama_local")
        self.assertIn("Локальный ответ", local["answer"])
        local_posts = [
            r for r in self.server.requests
            if r["method"] == "POST" and r["path"] == "/local/api/chat"
        ]
        self.assertEqual(len(local_posts), 1)
        self.assertNotIn("authorization", local_posts[0]["headers"])
        self.assertEqual(json.loads(local_posts[0]["body"])["model"], "qwen3:4b-instruct")

        cloud = ai_providers.complete("Облачный вопрос", provider="ollama")
        self.assertEqual(cloud["provider"], "ollama")
        self.assertEqual(cloud["model"], "beam:cloud")
        self.assertIn("Ollama Cloud ответ", cloud["answer"])
        cloud_posts = [
            r for r in self.server.requests
            if r["method"] == "POST" and r["path"] == "/ollama/api/chat"
        ]
        self.assertEqual(len(cloud_posts), 1)
        self.assertEqual(
            cloud_posts[0]["headers"].get("authorization"),
            "Bearer ollama-test-secret",
        )

    def test_complete_local_blank_model_picks_available_model(self):
        result = ai_providers.complete("Без модели", provider="ollama_local")
        self.assertEqual(result["model"], "qwen3:4b-instruct")
        posts = [
            r for r in self.server.requests
            if r["method"] == "POST" and r["path"] == "/local/api/chat"
        ]
        self.assertEqual(json.loads(posts[-1]["body"])["model"], "qwen3:4b-instruct")

    def test_complete_missing_key_message(self):
        self.write_secrets({"openrouter_api_key": "or-test-secret"})
        os.environ["GROQ_API_KEY"] = ""
        with self.assertRaises(ai_providers.AIProviderError) as ctx:
            ai_providers.complete("Проверка")
        text = str(ctx.exception)
        self.assertIn("Groq API", text)
        self.assertIn("нет ключа", text)
        self.assertNotIn("groq-test-secret", text)

    def test_complete_http_errors_are_friendly_and_redact_key(self):
        def unauthorized(method, path, headers, raw):
            if path == "/groq/v1/chat/completions":
                return 401, {"error": {
                    "message": "Incorrect API key provided: groq-test-secret"}}
            return self.server._default_responder(method, path, headers, raw)

        self.server.responder = unauthorized
        with self.assertRaises(ai_providers.AIProviderError) as ctx:
            ai_providers.complete("Проверка")
        text = str(ctx.exception)
        self.assertIn("HTTP 401", text)
        self.assertIn("проверь ключ", text)
        self.assertIn("***", text)
        self.assertNotIn("groq-test-secret", text)

        self.server.responder = lambda m, p, h, r: (
            (429, {"error": {"message": "rate limit"}})
            if p == "/groq/v1/chat/completions"
            else self.server._default_responder(m, p, h, r)
        )
        with self.assertRaises(ai_providers.AIProviderError) as ctx:
            ai_providers.complete("Проверка")
        self.assertIn("HTTP 429", str(ctx.exception))
        self.assertIn("лимит запросов", str(ctx.exception))

    def test_list_providers_reports_availability_models_without_secrets(self):
        data = ai_providers.list_providers(force=True)
        self.assertTrue(data["ok"])
        self.assertEqual(data["active"]["provider"], "groq")
        by_id = {item["id"]: item for item in data["providers"]}
        self.assertEqual(
            [item["id"] for item in data["providers"]],
            ["ollama", "groq", "openrouter", "ollama_local", "lmstudio"],
        )
        self.assertTrue(by_id["groq"]["available"])
        self.assertIn("openai/gpt-oss-20b", by_id["groq"]["models"])
        self.assertTrue(by_id["openrouter"]["available"])
        self.assertIn("openai/gpt-4o-mini", by_id["openrouter"]["models"])
        self.assertTrue(by_id["ollama"]["available"])
        self.assertTrue(by_id["ollama_local"]["available"])
        self.assertIn("qwen3:4b-instruct", by_id["ollama_local"]["models"])
        self.assertNotIn("beam:cloud", by_id["ollama_local"]["models"])
        self.assertFalse(by_id["lmstudio"]["available"])
        self.assertTrue(by_id["lmstudio"]["reason"])
        raw = json.dumps(data, ensure_ascii=False)
        for secret in ("groq-test-secret", "or-test-secret", "ollama-test-secret"):
            self.assertNotIn(secret, raw)

    def test_list_providers_marks_missing_keys(self):
        self.write_secrets({})
        for key in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_API_KEY"):
            os.environ[key] = ""
        ai_providers.clear_cache()
        data = ai_providers.list_providers(force=True)
        by_id = {item["id"]: item for item in data["providers"]}
        for pid in ("groq", "openrouter", "ollama"):
            with self.subTest(provider=pid):
                self.assertFalse(by_id[pid]["available"])
                self.assertEqual(by_id[pid]["reason"], "нет ключа")

    def _command(self, node_config):
        return {
            "id": "cmd_ai_prompt_test",
            "name": "ИИ-запрос тест",
            "enabled": True,
            "nodes": [
                {"id": "start", "type": "start",
                 "config": {"phrases": "спроси ии {query}"}},
                {"id": "ask", "type": "ai_prompt", "config": node_config},
            ],
            "edges": [ce._edge("start", "out", "ask")],
        }

    def test_command_engine_ai_prompt_uses_chosen_provider_and_vars(self):
        result = ce.execute_command(self._command({
            "provider": "openrouter",
            "model": "openai/gpt-4o-mini",
            "system": "Ты помощник",
            "prompt": "Сделай {{query}}",
            "timeout": "20",
            "var": "answer",
        }), args={"query": "сайт"})
        self.assertTrue(result["ok"], result.get("error"))
        self.assertIn("OpenRouter ответ", result["reply"])
        self.assertIn("OpenRouter ответ", result["vars"]["answer"])
        self.assertEqual(result["vars"]["ai_provider"], "openrouter")
        self.assertEqual(result["vars"]["ai_provider_label"], "OpenRouter")
        self.assertEqual(result["vars"]["ai_model"], "openai/gpt-4o-mini")
        self.assertEqual(result["steps"][-1]["title"], "ИИ-запрос")
        posts = [r for r in self.server.requests if r["method"] == "POST"]
        self.assertEqual(posts[-1]["path"], "/openrouter/api/v1/chat/completions")
        body = json.loads(posts[-1]["body"])
        self.assertEqual(body["messages"], [
            {"role": "system", "content": "Ты помощник"},
            {"role": "user", "content": "Сделай сайт"},
        ])

    def test_command_engine_ai_prompt_auto_and_legacy(self):
        # Новый блок с пустым provider берёт настройки ассистента (Groq).
        result = ce.execute_command(self._command({
            "provider": "", "model": "", "system": "", "prompt": "Привет",
            "timeout": "20", "var": "ai",
        }))
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["vars"]["ai_provider"], "groq")
        self.assertEqual(result["vars"]["ai_model"], "openai/gpt-oss-20b")
        posts = [r for r in self.server.requests if r["method"] == "POST"]
        self.assertEqual(posts[-1]["path"], "/groq/v1/chat/completions")

        # Старый блок без поля provider продолжает спрашивать локальную Ollama.
        self.server.requests.clear()
        legacy_config = {
            "model": "qwen3:4b-instruct", "system": "",
            "prompt": "Старый запрос", "var": "old_ai",
        }
        result = ce.execute_command(self._command(legacy_config))
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["vars"]["ai_provider"], "ollama_local")
        self.assertIn("Локальный ответ", result["vars"]["old_ai"])
        posts = [r for r in self.server.requests if r["method"] == "POST"]
        self.assertEqual(posts[-1]["path"], "/local/api/chat")

    def test_command_engine_ai_prompt_errors(self):
        self.write_secrets({})
        for key in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_API_KEY"):
            os.environ[key] = ""
        result = ce.execute_command(self._command({
            "provider": "", "model": "", "system": "", "prompt": "Привет",
            "var": "ai",
        }))
        self.assertFalse(result["ok"])
        self.assertIn("нет ключа", result["error"])
        self.assertEqual(result["steps"][-1]["status"], "error")

        result = ce.execute_command(self._command({
            "provider": "groq", "model": "", "system": "", "prompt": "  ",
            "var": "ai",
        }))
        self.assertFalse(result["ok"])
        self.assertIn("не указан запрос к ИИ", result["error"])


if __name__ == "__main__":
    unittest.main()
