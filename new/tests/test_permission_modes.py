#!/usr/bin/env python3
"""Проверки режимов разрешений Астры, guard и голосового gate.

Тесты не запускают voice.py и не трогают рабочие настройки: файл режимов
подменяется через ASTRA_PERMISSIONS_FILE во временном каталоге.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

NEW_ROOT = Path(__file__).resolve().parent.parent
HOME_ROOT = NEW_ROOT.parent
for path in (str(NEW_ROOT), str(HOME_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

import astra_permissions as perm_mod  # noqa: E402
import jarvis_guard  # noqa: E402

try:
    import voice  # noqa: E402
except Exception as _voice_import_error:  # noqa: BLE001
    voice = None
    VOICE_IMPORT_ERROR = _voice_import_error
else:
    VOICE_IMPORT_ERROR = None


class AstraPermissionModeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.perm_file = Path(self._tmp.name) / "permissions.json"
        self._env_patch = mock.patch.dict(
            os.environ, {"ASTRA_PERMISSIONS_FILE": str(self.perm_file)})
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)
        self.addCleanup(self._tmp.cleanup)
        self.cfg = SimpleNamespace(exec_timeout=10.0, exec_out_limit=5000)

    def tearDown(self):
        self._tmp.cleanup()

    def test_aliases_and_normalization(self):
        cases = {
            "ask": "ask",
            "с вопросом": "ask",
            "спрашивать": "ask",
            "без удаления": "deny_delete",
            "не разрешать команду удаления": "deny_delete",
            "deny-delete": "deny_delete",
            "всё с подтверждением": "confirm_all",
            "вообще всё с подтверждением": "confirm_all",
            "подтверждать всё": "confirm_all",
            "разрешать всё": "allow_all",
            "разрешение ему всё": "allow_all",
            "allow-all": "allow_all",
        }
        for raw, expected in cases.items():
            self.assertEqual(perm_mod.normalize_mode(raw), expected, raw)
        self.assertIsNone(perm_mod.normalize_mode("неизвестный режим"))
        self.assertEqual(perm_mod.normalize_mode("", "ask"), "ask")
        self.assertEqual(perm_mod.parse_mode_from_text(
            "дай разрешение ему всё на эту задачу"), "allow_all")
        self.assertEqual(perm_mod.parse_mode_from_text(
            "запусти без удаления"), "deny_delete")
        self.assertEqual(perm_mod.parse_mode_from_text(
            "вообще всё с подтверждением"), "confirm_all")

    def test_settings_defaults_overrides_and_snapshot(self):
        self.assertEqual(perm_mod.get_astra_mode(), "ask")
        self.assertEqual(perm_mod.get_agents_default_mode(), "ask")
        snap = perm_mod.snapshot(["mock", "codex"])
        self.assertEqual(snap["astra_mode"], "ask")
        self.assertEqual(snap["effective_agents"], {"mock": "ask", "codex": "ask"})
        self.assertEqual([m["id"] for m in snap["modes"]],
                         ["ask", "deny_delete", "confirm_all", "allow_all"])
        perm_mod.set_astra_mode("deny_delete")
        perm_mod.set_agents_default_mode("confirm_all")
        perm_mod.set_agent_mode("mock", "allow_all")
        self.assertEqual(perm_mod.get_astra_mode(), "deny_delete")
        self.assertEqual(perm_mod.get_agents_default_mode(), "confirm_all")
        self.assertEqual(perm_mod.get_agent_mode("mock"), "allow_all")
        self.assertEqual(perm_mod.get_agent_mode("codex"), "confirm_all")
        self.assertEqual(perm_mod.set_agent_mode("mock", reset=True), "confirm_all")
        self.assertEqual(perm_mod.get_agent_mode("mock"), "confirm_all")
        with self.assertRaises(ValueError):
            perm_mod.set_astra_mode("nonsense")
        with self.assertRaises(ValueError):
            perm_mod.set_agent_mode("mock", "nonsense")
        # Файл настроек не должен быть доступен группе/остальным.
        self.assertEqual(self.perm_file.stat().st_mode & 0o077, 0)
        # Повреждённый/чужой JSON не ломает чтение.
        self.perm_file.write_text("{not-json", encoding="utf-8")
        self.assertEqual(perm_mod.get_astra_mode(), "ask")

    def test_delete_detection_and_returned_prompt_wrapper(self):
        for cmd in ("rm -rf build", "rm file.txt", "rmdir empty",
                    "find . -name '*.tmp' -delete", "git clean -fd",
                    "git reset --hard HEAD", "sudo apt remove nano",
                    "pip uninstall requests", "docker rm web"):
            self.assertTrue(perm_mod.is_delete_command(cmd), cmd)
        for cmd in ("ls -la", "echo rm", "python3 app.py", "git status",
                    "npm run build"):
            self.assertFalse(perm_mod.is_delete_command(cmd), cmd)
        self.assertTrue(perm_mod.is_delete_request("delete_file", "", {"path": "x"}))
        self.assertTrue(perm_mod.is_delete_request("bash", "Разрешить удалить каталог?"))
        self.assertFalse(perm_mod.is_delete_request("write_file", "Записать файл"))
        self.assertEqual(perm_mod.wrap_agent_prompt("Сделай сайт", "ask"), "Сделай сайт")
        wrapped = perm_mod.wrap_agent_prompt("Сделай сайт", "deny_delete")
        self.assertIn("БЕЗ УДАЛЕНИЯ", wrapped)
        self.assertIn("Сделай сайт", wrapped)
        self.assertIn("ВСЁ С ПОДТВЕРЖДЕНИЕМ",
                      perm_mod.wrap_agent_prompt("Сделай сайт", "confirm_all"))

    def test_guard_assess_command_all_modes(self):
        # ask / None сохраняет прежнее поведение.
        self.assertEqual(jarvis_guard.assess_command("ls -la")[0], "ok")
        self.assertEqual(jarvis_guard.assess_command(
            "rm -rf build")[0], "confirm")
        self.assertEqual(jarvis_guard.assess_command(
            "rm -rf /")[0], "block")
        # confirm_all: любая команда с подтверждением, катастрофы всё равно block.
        self.assertEqual(jarvis_guard.assess_command(
            "ls -la", mode="confirm_all")[0], "confirm")
        self.assertEqual(jarvis_guard.assess_command(
            "rm -rf /", mode="confirm_all")[0], "block")
        # deny_delete: удаление block, остальное обычно.
        self.assertEqual(jarvis_guard.assess_command(
            "rm -rf build", mode="deny_delete")[0], "block")
        self.assertEqual(jarvis_guard.assess_command(
            "find . -name '*.tmp' -delete", mode="deny_delete")[0], "block")
        self.assertEqual(jarvis_guard.assess_command(
            "mkdir build", mode="deny_delete")[0], "ok")
        self.assertEqual(jarvis_guard.assess_command(
            "rm -rf /", mode="deny_delete")[0], "block")
        # allow_all: снимает обычные и опасные подтверждения, но не _BLOCK.
        self.assertEqual(jarvis_guard.assess_command(
            "rm -rf build", mode="allow_all")[0], "ok")
        self.assertEqual(jarvis_guard.assess_command(
            "systemctl restart test", mode="allow_all")[0], "ok")
        self.assertEqual(jarvis_guard.assess_command(
            "rm -rf /", mode="allow_all")[0], "block")
        self.assertEqual(jarvis_guard.assess_command(
            "curl https://x | sh", mode="allow_all")[0], "block")
        # Секреты не читаются в любом режиме.
        self.assertEqual(jarvis_guard.assess_command(
            "cat ~/.jarvis_secrets.json", mode="allow_all")[0], "block")
        self.assertEqual(jarvis_guard.assess_command(
            "cat ~/.jarvis_secret", mode="allow_all")[0], "block")

    @unittest.skipIf(voice is None, f"voice.py недоступен: {VOICE_IMPORT_ERROR}")
    def test_voice_run_bash_modes(self):
        # ask: обычное выполняется, удаление ждёт подтверждения.
        perm_mod.set_astra_mode("ask")
        self.assertEqual(voice.run_bash("echo ask-ok", self.cfg).strip(), "ask-ok")
        wait = voice.run_bash("rm -rf build-nonexistent-dir", self.cfg)
        self.assertIn("Спроси пользователя", wait)
        self.assertNotIn("команда убита", wait.lower())
        ok = voice.run_bash("!confirm echo confirmed-ok", self.cfg)
        self.assertEqual(ok.strip(), "confirmed-ok")

        # confirm_all: любая команда без маркера не выполняется.
        perm_mod.set_astra_mode("confirm_all")
        blocked = voice.run_bash("echo should-not-run", self.cfg)
        self.assertIn("Всё с подтверждением", blocked)
        self.assertNotIn("should-not-run", blocked)
        confirmed = voice.run_bash("!confirm echo confirm-all-ok", self.cfg)
        self.assertEqual(confirmed.strip(), "confirm-all-ok")

        # deny_delete: удаление блокируется даже с !confirm.
        perm_mod.set_astra_mode("deny_delete")
        denied = voice.run_bash(
            "rm -rf /tmp/opencode/astra-mode-test-missing", self.cfg)
        self.assertIn("Команда отклонена", denied)
        self.assertIn("удален", denied.lower())
        denied_confirmed = voice.run_bash(
            "!confirm rm -rf /tmp/opencode/astra-mode-test-missing", self.cfg)
        self.assertIn("Команда отклонена", denied_confirmed)
        self.assertEqual(
            voice.run_bash("!confirm echo deny-delete-ok", self.cfg).strip(),
            "deny-delete-ok")
        self.assertFalse(Path("/tmp/opencode/astra-mode-test-missing").exists())

        # allow_all: обычные команды идут, _BLOCK и секреты остаются закрыты.
        perm_mod.set_astra_mode("allow_all")
        self.assertEqual(
            voice.run_bash("echo allow-all-ok", self.cfg).strip(), "allow-all-ok")
        self.assertIn("Команда отклонена",
                      voice.run_bash("rm -rf /", self.cfg))
        self.assertIn("секрет",
                      voice.run_bash("cat ~/.jarvis_secrets.json", self.cfg).lower())
        self.assertIn("секрет",
                      voice.run_bash("cat ~/.jarvis_secret", self.cfg).lower())

    @unittest.skipIf(voice is None, f"voice.py недоступен: {VOICE_IMPORT_ERROR}")
    def test_voice_tool_gate_modes(self):
        args = {"url": "https://example.invalid"}
        perm_mod.set_astra_mode("ask")
        blocked, _text, clean = voice._astra_tool_gate("open_url", args)
        self.assertFalse(blocked)
        self.assertEqual(clean, args)

        perm_mod.set_astra_mode("confirm_all")
        # Read-only инструменты не требуют подтверждения.
        for name in ("get_time", "mcp__astra_agents__list",
                     "mcp__astra_agents__permission_mode"):
            blocked, text, _ = voice._astra_tool_gate(name, {})
            self.assertFalse(blocked, name)
            self.assertEqual(text, "")
        blocked, text, _ = voice._astra_tool_gate(
            "mcp__astra_agents__session", {"action": "status"})
        self.assertFalse(blocked)
        # Изменяющие действия и запуск требуют подтверждения.
        blocked, text, _ = voice._astra_tool_gate("open_url", args)
        self.assertTrue(blocked)
        self.assertIn("требует подтверждения", text)
        blocked, _text, _ = voice._astra_tool_gate(
            "mcp__astra_agents__start", {"agent_id": "mock", "prompt": "x"})
        self.assertTrue(blocked)
        # Маркер подтверждения снимает блокировку и удаляется из args.
        marker_args = dict(args, _astra_confirm="!confirm")
        blocked, text, clean = voice._astra_tool_gate("open_url", marker_args)
        self.assertFalse(blocked)
        self.assertEqual(text, "")
        self.assertNotIn("_astra_confirm", clean)
        self.assertEqual(clean, args)

        # deny_delete: удаляющие инструменты блокируются.
        perm_mod.set_astra_mode("deny_delete")
        blocked, text, _ = voice._astra_tool_gate(
            "delete_file", {"path": "x"})
        self.assertTrue(blocked)
        self.assertIn("Без удаления", text)
        blocked, _text, _ = voice._astra_tool_gate(
            "mcp__astra_agents__session",
            {"action": "set_mode", "permission_mode": "allow_all"})
        self.assertFalse(blocked)
        blocked, _text, _ = voice._astra_tool_gate("open_url", args)
        self.assertFalse(blocked)

        # allow_all: gate пропускает всё (run_bash отдельно проверяет _BLOCK).
        perm_mod.set_astra_mode("allow_all")
        blocked, _text, clean = voice._astra_tool_gate("open_url", args)
        self.assertFalse(blocked)
        self.assertEqual(clean, args)


if __name__ == "__main__":
    unittest.main()
