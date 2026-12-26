#!/usr/bin/env python3
"""Проверки блока команд «Дать задачу агенту»."""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

NEW_ROOT = Path(__file__).resolve().parent.parent
if str(NEW_ROOT) not in sys.path:
    sys.path.insert(0, str(NEW_ROOT))

import command_engine as ce


class AgentTaskBlockTests(unittest.TestCase):
    def tearDown(self):
        ce.set_agent_task_invoker(None)

    def _command(self, **config):
        node_config = {
            "agent": "opencode",
            "prompt": "Сделай сайт {{query}}",
            "cwd": "~/AstraSandbox/site",
            "create_cwd": "1",
            "provider": "opencode",
            "model": "deepseek-v4.1-flash-free",
            "permission_mode": "deny_delete",
            "var": "my_session",
        }
        node_config.update(config)
        return {
            "id": "cmd_agent_task",
            "name": "Задача агенту",
            "enabled": True,
            "nodes": [
                {"id": "start", "type": "start",
                 "config": {"phrases": "сделай сайт {query}"}},
                {"id": "task", "type": "agent_task", "config": node_config},
            ],
            "edges": [ce._edge("start", "out", "task")],
        }

    def test_agent_task_passes_configuration_and_stores_session(self):
        captured = {}

        def invoker(payload):
            captured.update(payload)
            return {
                "ok": True,
                "session": {
                    "id": "s_test_123",
                    "agent_name": "OpenCode",
                    "status": "running",
                    "provider": "opencode",
                    "model": "deepseek-v4.1-flash-free",
                },
            }

        ce.set_agent_task_invoker(invoker)
        result = ce.execute_command(self._command(), args={"query": "вантусы"})
        self.assertTrue(result["ok"])
        self.assertEqual(captured["agent_id"], "opencode")
        self.assertEqual(captured["prompt"], "Сделай сайт вантусы")
        self.assertEqual(captured["cwd"], "~/AstraSandbox/site")
        self.assertTrue(captured["create_cwd"])
        self.assertEqual(captured["provider"], "opencode")
        self.assertEqual(captured["model"], "deepseek-v4.1-flash-free")
        self.assertEqual(captured["permission_mode"], "deny_delete")
        self.assertEqual(captured["origin"], "chat")
        self.assertEqual(result["vars"]["my_session"], "s_test_123")
        self.assertEqual(result["vars"]["agent_session_id"], "s_test_123")
        self.assertEqual(result["vars"]["agent_session_status"], "running")
        self.assertIn("OpenCode", result["reply"])
        self.assertIn("s_test_123", result["reply"])
        self.assertEqual(result["steps"][1]["title"], "Дать задачу агенту")

    def test_agent_task_reports_manager_error(self):
        ce.set_agent_task_invoker(
            lambda payload: {"ok": False, "error": "Агент недоступен: нет логина"})
        result = ce.execute_command(self._command())
        self.assertFalse(result["ok"])
        self.assertIn("нет логина", result["error"])
        self.assertEqual(result["steps"][-1]["status"], "error")

    def test_agent_task_requires_prompt(self):
        ce.set_agent_task_invoker(
            lambda payload: {"ok": True, "session": {"id": "s_should_not_start"}})
        result = ce.execute_command(self._command(prompt="  "))
        self.assertFalse(result["ok"])
        self.assertIn("не указана задача", result["error"])

    def test_agent_task_http_fallback_posts_to_sessions_api(self):
        ce.set_agent_task_invoker(None)
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _limit=None):
                return json.dumps({
                    "ok": True,
                    "session": {"id": "s_http_456", "agent_name": "Mock"},
                }).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse()

        payload = {
            "agent_id": "mock", "prompt": "Проверь задачу",
            "cwd": "~/AstraSandbox", "create_cwd": False,
            "provider": None, "model": None,
            "permission_mode": None, "origin": "chat",
        }
        with mock.patch.dict("os.environ", {"ASTRA_SERVER_URL": "http://127.0.0.1:7777"}), \
                mock.patch.object(ce.urllib.request, "urlopen", side_effect=fake_urlopen):
            result = ce._start_agent_task(payload)
        self.assertEqual(captured["url"], "http://127.0.0.1:7777/api/agents/sessions")
        self.assertEqual(captured["body"]["agent_id"], "mock")
        self.assertEqual(captured["body"]["prompt"], "Проверь задачу")
        self.assertEqual(result["session"]["id"], "s_http_456")


if __name__ == "__main__":
    unittest.main()
