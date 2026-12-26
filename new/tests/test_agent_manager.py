#!/usr/bin/env python3
"""Unit и интеграционные тесты Agent Manager.

Все интеграционные тесты используют только mock_agent_cli.py: реальные CLI
(Codex / Claude / OpenCode / Gemini) не запускаются и сеть не используется.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_manager as am  # noqa: E402
import agent_chat_tools as act  # noqa: E402
import astra_permissions as perm_mod  # noqa: E402
from agent_manager import (  # noqa: E402
    AgentAdapter, AgentError, AgentEvent, AgentManager, ClaudeCodeAdapter,
    CodexAdapter, GeminiCliAdapter, MockAdapter, OpenCodeAdapter, SecurityPolicy,
)

MOCK = str(ROOT / "mock_agent_cli.py")
PY_KEY = am._cmd_key(sys.executable)
FINAL = {"done", "error", "cancelled"}


def wait_for(predicate, timeout=6.0, interval=0.025, message="условие не выполнилось"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"{message} (timeout={timeout}s, last={last!r})")


def mock_agent(agent_id="mock", mode="demo", **extra):
    cfg = {
        "id": agent_id,
        "name": f"Mock {mode}",
        "adapter": "mock",
        "command": "${python}",
        "args": [MOCK, "--mode", mode],
        "prompt_args": ["{prompt}"],
        "resume_args": [MOCK, "--mode", "echo", "--resume", "{resume_id}", "{prompt}"],
        "continue_args": [MOCK, "--mode", "echo", "{prompt}"],
        "version_args": [MOCK, "--version"],
        "env": {},
        "supports_resume": True,
        "event_format": "ndjson",
        "use_pty": True,
        "install_hint": "Mock входит в комплект Astra.",
    }
    cfg.update(extra)
    return cfg


def base_security(work, data, **overrides):
    sec = {
        "allowed_commands": sorted({PY_KEY, "python", "python3", "python.exe"}),
        "denied_commands": ["rm", "rmdir", "sudo", "cmd", "powershell", "pwsh"],
        "denied_args": ["--dangerously*", "--yolo*", "--full-auto*", "--auto", "--no-sandbox*"],
        "allowed_workdirs": [str(work)],
        "denied_workdirs": [],
        "max_sessions": 8,
    }
    sec.update(overrides)
    return sec


class AdapterUnitTests(unittest.TestCase):
    def test_agent_event_validation(self):
        ev = AgentEvent("output", "s1", {"text": "hi"})
        self.assertEqual(ev.type, "output")
        self.assertEqual(ev.data["text"], "hi")
        with self.assertRaises(ValueError):
            AgentEvent("unknown_type", "s1")

    def test_redaction_patterns(self):
        text = (
            "Authorization: Bearer abcdefghijklmnop "
            "api_key=sk-1234567890abcdefghij "
            "token=supersecretvalue "
            "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
        )
        redacted = am.redact_text(text, ["supersecretvalue"])
        self.assertNotIn("abcdefghijklmnop", redacted)
        self.assertNotIn("sk-1234567890abcdefghij", redacted)
        self.assertNotIn("supersecretvalue", redacted)
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz0123456789", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_codex_command_and_parser(self):
        adapter = CodexAdapter({
            "id": "codex", "name": "Codex", "command": "codex",
            "args": ["exec", "--json", "--skip-git-repo-check", "--sandbox", "workspace-write"],
            "prompt_args": ["{prompt}"],
            "resume_args": ["exec", "resume", "--json", "{resume_id}", "{prompt}"],
            "continue_args": ["exec", "resume", "--json", "--last", "{prompt}"],
            "version_args": ["--version"],
        })
        argv = adapter.build_command("сделай задачу", "/tmp")
        self.assertEqual(argv[0], "codex")
        self.assertIn("exec", argv)
        self.assertIn("--json", argv)
        self.assertEqual(argv[-1], "сделай задачу")
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)
        resume = adapter.build_command("дальше", "/tmp", resume_id="th-123")
        self.assertIn("resume", resume)
        self.assertIn("th-123", resume)
        self.assertEqual(resume[-1], "дальше")
        cont = adapter.build_command("ещё", "/tmp", continue_last=True)
        self.assertIn("--last", cont)
        self.assertEqual(cont[-1], "ещё")
        self.assertIn("codex exec", adapter.preview_command())

        ctx = {}
        ev = adapter.parse_output_line(
            json.dumps({"type": "thread.started", "thread_id": "th-1"}), "s", ctx)
        self.assertEqual(ev, [])
        self.assertEqual(ctx["provider_session_id"], "th-1")
        ev = adapter.parse_output_line(json.dumps({
            "type": "item.completed",
            "item": {"id": "i1", "type": "agent_message", "text": "Готово"},
        }), "s", ctx)
        self.assertEqual([e.type for e in ev], ["output"])
        self.assertEqual(ev[0].data["text"], "Готово")
        ev = adapter.parse_output_line(json.dumps({
            "type": "item.completed",
            "item": {"id": "c1", "type": "command_execution", "command": "ls",
                     "aggregated_output": "file.txt", "exit_code": 0},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "tool_call")
        self.assertEqual(ev[0].data["name"], "shell")
        self.assertEqual(ev[0].data["status"], "completed")
        self.assertEqual(ev[0].data["input"], {"command": "ls"})
        ev = adapter.parse_output_line(json.dumps({
            "type": "item.completed",
            "item": {"id": "f1", "type": "file_change",
                     "changes": [{"path": "a.txt", "kind": "update"}]},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "file_change")
        self.assertEqual(ev[0].data["changes"][0]["path"], "a.txt")
        ev = adapter.parse_output_line(json.dumps({
            "type": "turn.failed", "error": {"message": "boom"},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "error")
        self.assertIn("boom", ev[0].data["message"])

    def test_claude_command_and_parser(self):
        adapter = ClaudeCodeAdapter({
            "id": "claude", "name": "Claude", "command": "claude",
            "args": ["-p", "--output-format", "stream-json", "--verbose"],
            "prompt_args": ["{prompt}"],
            "resume_args": ["-p", "--resume", "{resume_id}", "--output-format",
                            "stream-json", "--verbose", "{prompt}"],
            "continue_args": ["-p", "--continue", "--output-format",
                              "stream-json", "--verbose", "{prompt}"],
        })
        argv = adapter.build_command("привет", "/tmp")
        self.assertEqual(argv[0], "claude")
        self.assertIn("-p", argv)
        self.assertIn("stream-json", argv)
        self.assertEqual(argv[-1], "привет")
        resume = adapter.build_command("дальше", "/tmp", resume_id="cl-1")
        self.assertIn("--resume", resume)
        self.assertIn("cl-1", resume)
        cont = adapter.build_command("ещё", "/tmp", continue_last=True)
        self.assertIn("--continue", cont)

        ctx = {}
        ev = adapter.parse_output_line(json.dumps({
            "type": "system", "subtype": "init", "session_id": "cl-1", "model": "x",
        }), "s", ctx)
        self.assertEqual(ev, [])
        self.assertEqual(ctx["provider_session_id"], "cl-1")
        ev = adapter.parse_output_line(json.dumps({
            "type": "assistant",
            "message": {"content": [
                {"type": "text", "text": "Сейчас проверю"},
                {"type": "tool_use", "id": "tu1", "name": "Bash",
                 "input": {"command": "pwd"}},
            ]},
        }), "s", ctx)
        self.assertEqual([e.type for e in ev], ["output", "tool_call"])
        self.assertEqual(ev[1].data["id"], "tu1")
        self.assertEqual(ev[1].data["status"], "running")
        ev = adapter.parse_output_line(json.dumps({
            "type": "user",
            "message": {"content": [
                {"type": "tool_result", "tool_use_id": "tu1", "content": "/tmp"},
            ]},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "tool_call")
        self.assertEqual(ev[0].data["status"], "completed")
        self.assertEqual(ev[0].data["output"], "/tmp")
        ev = adapter.parse_output_line(json.dumps({
            "type": "control_request", "request_id": "req-1",
            "request": {"subtype": "can_use_tool", "tool_name": "Bash",
                        "input": {"command": "rm -rf x"}},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "permission_request")
        self.assertEqual(ev[0].data["request_id"], "req-1")
        self.assertEqual(ev[0].data["tool"], "Bash")
        ev = adapter.parse_output_line(json.dumps({
            "type": "result", "subtype": "success", "session_id": "cl-1",
            "result": "Итог",
        }), "s", ctx)
        self.assertEqual(ev, [])  # текст уже был в assistant-сообщении
        ctx2 = {}
        ev = adapter.parse_output_line(json.dumps({
            "type": "result", "subtype": "success", "session_id": "cl-2",
            "result": "Итог без assistant",
        }), "s", ctx2)
        self.assertEqual(ev[0].type, "output")
        self.assertEqual(ev[0].data["kind"], "result")
        ctx3 = {}
        ev = adapter.parse_output_line(json.dumps({
            "type": "result", "subtype": "success", "session_id": "cl-3",
            "is_error": True, "api_error": "no_credential",
            "result": "Not logged in · Please run /login",
        }), "s", ctx3)
        self.assertEqual(ev[0].type, "error")
        self.assertEqual(ev[0].data["code"], "no_credential")
        self.assertIn("Not logged in", ev[0].data["message"])

    def test_opencode_command_and_parser(self):
        adapter = OpenCodeAdapter({
            "id": "opencode", "name": "OpenCode", "command": "opencode",
            "args": ["run", "--format", "json"],
            "prompt_args": ["{prompt}"],
            "resume_args": ["run", "--format", "json", "--session", "{resume_id}", "{prompt}"],
            "continue_args": ["run", "--format", "json", "--continue", "{prompt}"],
        })
        argv = adapter.build_command("задача", "/tmp")
        self.assertEqual(argv[0], "opencode")
        self.assertIn("run", argv)
        self.assertIn("json", argv)
        self.assertEqual(argv[-1], "задача")
        resume = adapter.build_command("дальше", "/tmp", resume_id="ses-1")
        self.assertIn("--session", resume)
        self.assertIn("ses-1", resume)
        cont = adapter.build_command("ещё", "/tmp", continue_last=True)
        self.assertIn("--continue", cont)

        ctx = {}
        ev = adapter.parse_output_line(json.dumps({
            "type": "text", "part": {"type": "text", "text": "Привет"},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "output")
        self.assertEqual(ev[0].data["text"], "Привет")
        ev = adapter.parse_output_line(json.dumps({
            "type": "tool",
            "part": {"type": "tool", "tool": "bash", "callID": "call-1",
                     "state": {"status": "completed", "input": {"command": "ls"},
                               "output": "ok"}},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "tool_call")
        self.assertEqual(ev[0].data["id"], "call-1")
        self.assertEqual(ev[0].data["status"], "completed")
        self.assertEqual(ev[0].data["output"], "ok")
        ev = adapter.parse_output_line(json.dumps({
            "type": "permission", "request_id": "p-1", "tool": "bash",
            "description": "Разрешить?",
        }), "s", ctx)
        self.assertEqual(ev[0].type, "permission_request")
        self.assertEqual(ev[0].data["request_id"], "p-1")
        ev = adapter.parse_output_line(json.dumps({
            "type": "error", "error": {"message": "OpenCode boom"},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "error")
        self.assertIn("OpenCode boom", ev[0].data["message"])
        ev = adapter.parse_output_line(json.dumps({
            "type": "error", "sessionID": "ses-quota",
            "error": {"type": "provider.quota", "status": 402,
                      "message": "Add usage credits or subscribe"},
        }), "s", ctx)
        self.assertEqual(ev[0].type, "error")
        self.assertEqual(ev[0].data["provider_error"], "provider.quota")
        self.assertEqual(ev[0].data["status"], 402)
        self.assertEqual(ctx["provider_session_id"], "ses-quota")

    def test_gemini_and_generic_parser(self):
        gemini = GeminiCliAdapter({
            "id": "gemini", "name": "Gemini", "command": "gemini",
            "args": ["--output-format", "json"],
            "prompt_args": ["--prompt", "{prompt}"],
        })
        argv = gemini.build_command("привет", "/tmp")
        self.assertEqual(argv[0], "gemini")
        self.assertEqual(argv[-2:], ["--prompt", "привет"])
        ev = gemini.parse_output_line(json.dumps({"response": "Ответ Gemini"}), "s", {})
        self.assertEqual(ev[0].type, "output")
        self.assertEqual(ev[0].data["kind"], "result")
        ev = gemini.parse_output_line(json.dumps({"error": {"message": "bad"}}), "s", {})
        self.assertEqual(ev[0].type, "error")

        generic = AgentAdapter({
            "id": "custom", "name": "Custom", "command": "my-cli",
            "args": ["--cwd", "{cwd}", "--flag"],
            "prompt_args": ["--prompt", "{prompt}"],
            "env": {},
        })
        argv = generic.build_command("сделай", "/tmp/work")
        self.assertEqual(argv, ["my-cli", "--cwd", "/tmp/work", "--flag", "--prompt", "сделай"])
        self.assertFalse(generic.supports_resume)
        with self.assertRaises(AgentError):
            generic.build_command("x", "/tmp", resume_id="abc")

    def test_raw_heuristics_permission_and_file(self):
        adapter = AgentAdapter({"id": "raw", "name": "Raw", "command": "x",
                                "event_format": "raw", "env": {}})
        ctx = {}
        ev = adapter.parse_output_line("Allow this command? [y/N]", "s", ctx)
        self.assertEqual([e.type for e in ev], ["permission_request", "output"])
        self.assertEqual(ev[0].data["tool"], "cli")
        # Повторная строка с тем же контекстом не создаёт новый запрос.
        ev2 = adapter.parse_output_line("Allow this command? [y/N]", "s", ctx)
        self.assertEqual([e.type for e in ev2], ["output"])
        ctx2 = {}
        ev = adapter.parse_output_line("Wrote file.txt", "s", ctx2)
        self.assertEqual([e.type for e in ev], ["file_change", "output"])
        self.assertEqual(ev[0].data["changes"][0]["path"], "file.txt")
        ev = adapter.parse_output_line("обычный вывод", "s", ctx2)
        self.assertEqual(ev[0].type, "output")
        self.assertEqual(ev[0].data["kind"], "raw")

    def test_failure_classification_real_cli_examples(self):
        code, msg = am.classify_agent_failure(
            "codex", "Codex CLI",
            "Error: Not logged in. Run `codex login` or set CODEX_API_KEY.")
        self.assertEqual(code, "auth_required")
        self.assertIn("Codex CLI", msg)
        self.assertIn("codex login", msg)

        code, msg = am.classify_agent_failure(
            "claude", "Claude Code",
            "api_error=no_credential\nNot logged in · Please run /login")
        self.assertEqual(code, "auth_required")
        self.assertIn("Claude Code", msg)
        self.assertIn("/login", msg)

        code, msg = am.classify_agent_failure(
            "opencode", "OpenCode",
            "provider_error=provider.quota status=402\n"
            "Add usage credits or subscribe and save up to 66%")
        self.assertEqual(code, "quota_exceeded")
        self.assertIn("OpenCode", msg)
        self.assertIn("кредиты", msg)

        code, msg = am.classify_agent_failure(
            "custom", "Custom CLI", "Error: rate limit exceeded (HTTP 429)")
        self.assertEqual(code, "rate_limited")
        self.assertIn("лимит запросов", msg)

        code, msg = am.classify_agent_failure(
            "mock", "Mock error", "Mock failure: тестовая ошибка CLI")
        self.assertIsNone(code)
        self.assertEqual(msg, "")
        code, msg = am.classify_agent_failure("other", "Other", "boom")
        self.assertIsNone(code)

    # ── провайдер / модель ───────────────────────────────────────────
    def test_provider_and_model_selection_flags(self):
        codex = CodexAdapter({
            "id": "codex", "name": "Codex", "command": "codex",
            "args": ["exec", "--json"],
            "prompt_args": ["{prompt}"],
            "resume_args": ["exec", "resume", "--json", "{resume_id}", "{prompt}"],
            "continue_args": ["exec", "resume", "--json", "--last", "{prompt}"],
            "env": {},
        })
        argv = codex.build_command("задача", "/tmp", provider="ollama", model="gpt-oss:20b")
        self.assertEqual(argv[-1], "задача")
        self.assertIn("--oss", argv)
        self.assertEqual(argv[argv.index("--local-provider") + 1], "ollama")
        self.assertEqual(argv[argv.index("--model") + 1], "gpt-oss:20b")
        self.assertLess(argv.index("--model"), len(argv) - 1)
        custom = codex.build_command("задача", "/tmp", provider="corp-proxy", model="m-1")
        self.assertIn("-c", custom)
        self.assertIn("model_provider=corp-proxy", custom)
        resume = codex.build_command("дальше", "/tmp", resume_id="th-1",
                                     provider="ollama", model="gpt-oss:20b")
        self.assertIn("model_provider=ollama", resume)
        self.assertNotIn("--oss", resume)
        self.assertEqual(resume[-1], "дальше")
        default = codex.build_command("задача", "/tmp")
        self.assertNotIn("--model", default)
        self.assertNotIn("--oss", default)

        claude = ClaudeCodeAdapter({
            "id": "claude", "name": "Claude", "command": "claude",
            "args": ["-p", "--output-format", "stream-json", "--verbose"],
            "prompt_args": ["{prompt}"],
            "resume_args": ["-p", "--resume", "{resume_id}", "--output-format",
                            "stream-json", "--verbose", "{prompt}"],
            "continue_args": ["-p", "--continue", "--output-format",
                              "stream-json", "--verbose", "{prompt}"],
            "env": {},
        })
        cargv = claude.build_command("привет", "/tmp", provider="vertex", model="sonnet")
        self.assertEqual(cargv[cargv.index("--model") + 1], "sonnet")
        self.assertEqual(cargv[-1], "привет")
        env, _secrets, keys = claude.build_env(provider="vertex")
        self.assertEqual(env.get("CLAUDE_CODE_USE_VERTEX"), "1")
        self.assertIn("CLAUDE_CODE_USE_VERTEX", keys)
        env, _secrets, keys = claude.build_env(provider="bedrock")
        self.assertEqual(env.get("CLAUDE_CODE_USE_BEDROCK"), "1")
        env, _secrets, keys = claude.build_env(provider="foundry")
        self.assertEqual(env.get("CLAUDE_CODE_USE_FOUNDRY"), "1")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_USE_BEDROCK": "1"}, clear=False):
            env, _secrets, _keys = claude.build_env(provider="anthropic")
            self.assertNotIn("CLAUDE_CODE_USE_BEDROCK", env)
        with self.assertRaises(AgentError) as cm:
            claude.build_command("привет", "/tmp", provider="unknown", model="")
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(AgentError):
            claude.build_env(provider="unknown")

        opencode = OpenCodeAdapter({
            "id": "opencode", "name": "OpenCode", "command": "opencode",
            "args": ["run", "--format", "json"],
            "prompt_args": ["{prompt}"],
            "resume_args": ["run", "--format", "json", "--session", "{resume_id}", "{prompt}"],
            "continue_args": ["run", "--format", "json", "--continue", "{prompt}"],
            "env": {},
        })
        oargv = opencode.build_command("задача", "/tmp", provider="anymodel",
                                       model="cc/claude-opus-5-5")
        self.assertEqual(oargv[oargv.index("--model") + 1], "anymodel/cc/claude-opus-5-5")
        self.assertEqual(oargv[-1], "задача")
        full = opencode.build_command("задача", "/tmp", provider="anymodel",
                                      model="anymodel/cc/claude-opus-5-5")
        self.assertEqual(full[full.index("--model") + 1], "anymodel/cc/claude-opus-5-5")
        full_blank = opencode.build_command("задача", "/tmp", model="anymodel/cc/claude-opus-5-5")
        self.assertEqual(full_blank[full_blank.index("--model") + 1],
                         "anymodel/cc/claude-opus-5-5")
        with self.assertRaises(AgentError) as cm:
            opencode.build_command("задача", "/tmp", provider="anymodel", model="")
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(AgentError):
            opencode.build_command("задача", "/tmp", provider="", model="model-without-provider")
        oresume = opencode.build_command("дальше", "/tmp", resume_id="ses-1",
                                         provider="ollama-cloud",
                                         model="deepseek-v4.1-flash:1214")
        self.assertEqual(oresume[oresume.index("--model") + 1],
                         "ollama-cloud/deepseek-v4.1-flash:1214")
        self.assertEqual(oresume[-1], "дальше")
        self.assertIn("ses-1", oresume)
        self.assertLess(oresume.index("--model"), len(oresume) - 1)

        gemini = GeminiCliAdapter({
            "id": "gemini", "name": "Gemini", "command": "gemini",
            "args": ["--output-format", "json"],
            "prompt_args": ["--prompt", "{prompt}"],
            "env": {},
        })
        gargv = gemini.build_command("привет", "/tmp", provider="vertex",
                                     model="gemini-2.5-pro")
        self.assertEqual(gargv[gargv.index("--model") + 1], "gemini-2.5-pro")
        self.assertEqual(gargv[-2:], ["--prompt", "привет"])
        genv, _secrets, gkeys = gemini.build_env(provider="vertex")
        self.assertEqual(genv.get("GOOGLE_GENAI_USE_VERTEXAI"), "true")
        self.assertIn("GOOGLE_GENAI_USE_VERTEXAI", gkeys)
        genv, _secrets, _keys = gemini.build_env(provider="google")
        self.assertEqual(genv.get("GOOGLE_GENAI_USE_VERTEXAI"), "false")
        with self.assertRaises(AgentError):
            gemini.build_command("привет", "/tmp", provider="unknown", model="")

        generic = AgentAdapter({
            "id": "custom", "name": "Custom", "command": "my-cli",
            "args": ["--flag"], "prompt_args": ["{prompt}"],
            "provider_flag": "--provider", "model_flag": "--model", "env": {},
        })
        ga = generic.build_command("сделай", "/tmp", provider="local", model="m1")
        self.assertEqual(ga, ["my-cli", "--flag", "--provider", "local",
                              "--model", "m1", "сделай"])

    def test_provider_model_validation_rejects_injection(self):
        adapter = AgentAdapter({"id": "x", "name": "X", "command": "x", "env": {}})
        self.assertEqual(
            adapter.validate_selection("ollama-cloud", "anymodel/cc/claude-opus-5-5"),
            ("ollama-cloud", "anymodel/cc/claude-opus-5-5"),
        )
        self.assertEqual(adapter.validate_selection("", ""), ("", ""))
        self.assertEqual(adapter.validate_selection("", "opus[1m]"), ("", "opus[1m]"))
        for bad_provider in ["--yolo", "-x", "bad provider", "foo;rm", "a\nb",
                             "a/b", "$(id)", "x" * 65]:
            with self.assertRaises(AgentError, msg=bad_provider) as cm:
                adapter.validate_selection(bad_provider, "")
            self.assertEqual(cm.exception.status, 400)
        for bad_model in ["--dangerously-bypass", "-m", "bad model", "foo;bar",
                          "a\nb", "$(rm)", "x" * 161, "model=1",
                          "sk-1234567890abcdefghij", "token:abcdef123456"]:
            with self.assertRaises(AgentError, msg=bad_model) as cm:
                adapter.validate_selection("openai", bad_model)
            self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(AgentError):
            adapter.validate_selection("sk-1234567890abcdefghij", "")

    def test_opencode_dynamic_provider_options_discovery(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "list_models.py"
            script.write_text(
                "print('opencode/big-pickle')\n"
                "print('ollama-cloud/deepseek-v4.1-flash:1214')\n"
                "print('anymodel/cc/claude-opus-5-5')\n"
                "print('anymodel/cx/gpt-6-astra')\n"
                "print('openai/model with space')\n"
                "print('-bad/model')\n"
                "print('no-slash-line')\n",
                encoding="utf-8",
            )
            adapter = OpenCodeAdapter({
                "id": "opencode", "name": "OpenCode", "command": "${python}",
                "args": ["run"], "env": {},
                "list_models_args": [str(script)],
                "provider_labels": {"ollama-cloud": "Ollama Cloud", "anymodel": "AnyModel"},
                "provider_options": [
                    {"id": "opencode", "label": "OpenCode (Zen)", "models": ["big-pickle"]},
                ],
            })
            options = adapter.provider_options(include_dynamic=True)
            by_id = {o["id"]: o for o in options}
            self.assertEqual(by_id["opencode"]["label"], "OpenCode (Zen)")
            self.assertEqual(by_id["opencode"]["models"], ["big-pickle"])
            self.assertEqual(by_id["ollama-cloud"]["label"], "Ollama Cloud")
            self.assertEqual(by_id["ollama-cloud"]["models"], ["deepseek-v4.1-flash:1214"])
            self.assertEqual(by_id["anymodel"]["label"], "AnyModel")
            self.assertEqual(by_id["anymodel"]["models"],
                             ["cc/claude-opus-5-5", "cx/gpt-6-astra"])
            self.assertNotIn("openai", by_id)
            self.assertNotIn("-bad", by_id)
            # Копии не разделяют состояние кэша.
            by_id["anymodel"]["models"].append("changed")
            again = {o["id"]: o for o in adapter.provider_options(include_dynamic=True)}
            self.assertNotIn("changed", again["anymodel"]["models"])

            fallback = OpenCodeAdapter({
                "id": "opencode", "name": "OpenCode", "command": "missing-cli-xyz",
                "args": ["run"], "env": {},
                "list_models_args": ["models"],
                "provider_options": [{"id": "local", "label": "Local", "models": ["m1"]}],
            })
            self.assertEqual(fallback.provider_options(include_dynamic=True),
                             [{"id": "local", "label": "Local", "models": ["m1"]}])

    def test_agents_json_provider_metadata(self):
        cfg = json.loads((ROOT / "agents.json").read_text(encoding="utf-8"))
        by_id = {a["id"]: a for a in cfg["agents"]}
        for aid in ("codex", "claude", "opencode", "gemini", "mock"):
            self.assertIn(aid, by_id)
            self.assertIn("default_provider", by_id[aid])
            self.assertIn("default_model", by_id[aid])
            self.assertIsInstance(by_id[aid].get("provider_options"), list)
            self.assertTrue(by_id[aid].get("provider_hint"))
        self.assertEqual(by_id["codex"]["default_provider"], "openai")
        self.assertEqual(by_id["claude"]["default_provider"], "anthropic")
        self.assertEqual(by_id["opencode"]["list_models_args"], ["models"])
        self.assertEqual(by_id["opencode"]["provider_labels"]["ollama-cloud"], "Ollama Cloud")
        self.assertEqual(by_id["gemini"]["default_provider"], "google")


class SecurityUnitTests(unittest.TestCase):
    def test_command_allow_deny_and_args(self):
        policy = SecurityPolicy({
            "allowed_commands": ["codex", "python3"],
            "denied_commands": ["rm", "sudo"],
            "denied_args": ["--dangerously*", "--yolo*", "--full-auto*", "--auto", "--no-sandbox*"],
        })
        policy.check_command("codex")
        policy.check_command("python3", "/usr/bin/python3")
        with self.assertRaises(AgentError) as cm:
            policy.check_command("rm")
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(AgentError) as cm:
            policy.check_command("bash")
        self.assertEqual(cm.exception.status, 403)
        for bad in ("--dangerously-bypass-approvals-and-sandbox", "--yolo",
                    "--full-auto", "--auto", "--auto=high", "--no-sandbox"):
            with self.assertRaises(AgentError, msg=bad) as cm:
                policy.check_args(["codex", "exec", bad])
            self.assertEqual(cm.exception.status, 403)
        # --autocompact не должен блокироваться шаблоном --auto
        policy.check_args(["codex", "exec", "--autocompact"])
        policy.check_args(["codex", "exec", "--sandbox", "workspace-write"])

    def test_workdir_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "work"
            denied = root / "secret"
            data = root / "data"
            for p in (work, denied, data):
                p.mkdir()
            policy = SecurityPolicy({
                "allowed_workdirs": [str(root)],
                "denied_workdirs": [str(denied)],
            }, data_dir=str(data))
            self.assertEqual(policy.validate_cwd(str(work)), os.path.realpath(str(work)))
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd(str(denied))
            self.assertEqual(cm.exception.status, 403)
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd(str(data))
            self.assertEqual(cm.exception.status, 403)
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd("relative/path")
            self.assertEqual(cm.exception.status, 400)
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd(str(root / "missing"))
            self.assertEqual(cm.exception.status, 400)
            narrow = SecurityPolicy({"allowed_workdirs": [str(work)]}, data_dir=str(data))
            with self.assertRaises(AgentError) as cm:
                narrow.validate_cwd(str(root))
            self.assertEqual(cm.exception.status, 403)

    def test_workdir_create_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            allowed = root / "allowed"
            denied = root / "denied"
            data = root / "data"
            for p in (allowed, denied, data):
                p.mkdir()
            policy = SecurityPolicy({
                "allowed_workdirs": [str(allowed)],
                "denied_workdirs": [str(denied)],
            }, data_dir=str(data))
            newdir = allowed / "project" / "site"
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd(str(newdir))
            self.assertEqual(cm.exception.status, 400)
            self.assertFalse(newdir.exists())
            self.assertEqual(policy.validate_cwd(str(newdir), create=True),
                             os.path.realpath(str(newdir)))
            self.assertTrue(newdir.is_dir())
            # Наружу разрешённых и в запрещённые/секретные пути создавать нельзя.
            outside = root / "outside" / "site"
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd(str(outside), create=True)
            self.assertEqual(cm.exception.status, 403)
            self.assertFalse(outside.exists())
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd(str(denied / "new"), create=True)
            self.assertEqual(cm.exception.status, 403)
            self.assertFalse((denied / "new").exists())
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd(str(data / "new"), create=True)
            self.assertEqual(cm.exception.status, 403)
            self.assertFalse((data / "new").exists())
            # Нельзя «создать» каталог поверх существующего файла.
            file_path = allowed / "file.txt"
            file_path.write_text("x", encoding="utf-8")
            with self.assertRaises(AgentError) as cm:
                policy.validate_cwd(str(file_path), create=True)
            self.assertEqual(cm.exception.status, 400)

    def test_normalize_workdir_relative_and_tilde(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            work = home / "work"
            work.mkdir()
            mgr = AgentManager(
                config_path=Path(td) / "agents.json",
                data_dir=str(Path(td) / "data"),
            )
            self.addCleanup(mgr.shutdown)
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                self.assertEqual(mgr.normalize_workdir("project/site"),
                                 os.path.normpath(str(home / "project" / "site")))
                self.assertEqual(mgr.normalize_workdir("~/work"),
                                 str(work))
                self.assertEqual(mgr.normalize_workdir(str(work)), str(work))
                self.assertIsNone(mgr.normalize_workdir("  "))
                self.assertEqual(mgr.resolve_workdir("work"), os.path.realpath(str(work)))


class AgentManagerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.data = self.tmp / "data"
        self.config_path = self.tmp / "agents.json"

    def tearDown(self):
        self._tmp.cleanup()

    def write_config(self, agents, security=None, data_dir=None, path=None, default_cwd=None):
        path = Path(path or self.config_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        cfg = {
            "version": 1,
            "data_dir": str(data_dir or self.data),
            "security": security or base_security(self.work, self.data),
            "agents": agents,
        }
        if default_cwd is not None:
            cfg["default_cwd"] = str(default_cwd)
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        return path

    def new_manager(self, agents=None, security=None, data_dir=None, config_path=None,
                    write=True, default_cwd=None, **kwargs):
        path = Path(config_path or self.config_path)
        if write:
            self.write_config(agents if agents is not None else [mock_agent()],
                              security=security, data_dir=data_dir, path=path,
                              default_cwd=default_cwd)
        mgr = AgentManager(config_path=path, data_dir=str(data_dir or self.data), **kwargs)
        self.addCleanup(mgr.shutdown)
        return mgr

    def wait_pending(self, mgr, sid, timeout=6.0):
        return wait_for(
            lambda: (mgr.session_detail(sid)["session"].get("pending_permissions") or None),
            timeout=timeout, message="не появился запрос разрешения",
        )

    def wait_final(self, mgr, sid, timeout=6.0):
        def done():
            s = mgr.session_detail(sid)["session"]
            return s if (s["status"] in FINAL and not s["active"]) else None
        return wait_for(done, timeout=timeout, message="сессия не завершилась")

    def events(self, mgr, sid, after=0):
        return mgr.session_events(sid, after=after, limit=2000)["events"]

    # ── detection / config ───────────────────────────────────────────
    def test_detection_missing_cli_and_install_hint(self):
        missing = mock_agent("missing", command="astra-cli-which-does-not-exist-xyz",
                             install_hint="Установите: npm install -g example-cli",
                             install_command="npm install -g example-cli",
                             install_url="https://example.invalid/cli")
        sec = base_security(self.work, self.data)
        sec["allowed_commands"].append("astra-cli-which-does-not-exist-xyz")
        mgr = self.new_manager([missing], security=sec)
        info = mgr.list_agents(force=True)
        agent = info["agents"][0]
        self.assertFalse(agent["installed"])
        self.assertFalse(agent["blocked"])
        self.assertIn("не найден", agent["error"])
        self.assertIn("npm install -g example-cli", agent["install_hint"])
        self.assertEqual(agent["install_command"], "npm install -g example-cli")
        self.assertEqual(agent["install_url"], "https://example.invalid/cli")
        self.assertIn("astra-cli-which-does-not-exist-xyz", agent["command_preview"])
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("missing", "задача", cwd=str(self.work))
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("npm install -g example-cli", cm.exception.message)

    def test_detection_mock_and_disabled(self):
        disabled = mock_agent("off", enabled=False)
        mgr = self.new_manager([mock_agent(), disabled])
        info = mgr.list_agents(force=True)
        by_id = {a["id"]: a for a in info["agents"]}
        self.assertTrue(by_id["mock"]["installed"])
        self.assertIn("mock-agent 1.0.0", by_id["mock"]["version"])
        self.assertEqual(os.path.realpath(by_id["mock"]["path"]),
                         os.path.realpath(sys.executable))
        self.assertFalse(by_id["off"]["installed"])
        self.assertIn("выключен", by_id["off"]["error"])
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("off", "задача", cwd=str(self.work))
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("nope", "задача", cwd=str(self.work))
        self.assertEqual(cm.exception.status, 404)

    def test_literal_secret_in_config_blocked(self):
        secret = "sk-literal-secret-1234567890"
        agent = mock_agent("mock", env={"OPENAI_API_KEY": secret})
        mgr = self.new_manager([agent])
        info = mgr.list_agents(force=True)
        a = info["agents"][0]
        self.assertFalse(a["installed"])
        self.assertTrue(a["blocked"])
        self.assertIn("OPENAI_API_KEY", a["error"])
        self.assertNotIn(secret, a["error"])
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("mock", "задача", cwd=str(self.work))
        self.assertEqual(cm.exception.status, 403)
        self.assertNotIn(secret, cm.exception.message)

    def test_command_not_in_allowlist_blocked(self):
        sec = base_security(self.work, self.data)
        sec["allowed_commands"] = ["codex"]  # python отсутствует
        mgr = self.new_manager([mock_agent()], security=sec)
        a = mgr.list_agents(force=True)["agents"][0]
        self.assertFalse(a["installed"])
        self.assertTrue(a["blocked"])
        self.assertIn("allowlist", a["error"])
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("mock", "задача", cwd=str(self.work))
        self.assertEqual(cm.exception.status, 403)

    def test_dangerous_args_and_workdir_rejected(self):
        bad = mock_agent("bad", args=[MOCK, "--mode", "echo",
                                      "--dangerously-bypass-approvals-and-sandbox"])
        mgr = self.new_manager([mock_agent(), bad])
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("bad", "задача", cwd=str(self.work))
        self.assertEqual(cm.exception.status, 403)
        self.assertIn("Опасный аргумент", cm.exception.message)
        # рабочая папка вне allowed_workdirs
        outside = self.tmp / "outside"
        outside.mkdir()
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("mock", "задача", cwd=str(outside))
        self.assertEqual(cm.exception.status, 403)
        # относительный путь и несуществующая папка
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("mock", "задача", cwd="relative")
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("mock", "задача", cwd=str(self.work / "missing"))
        self.assertEqual(cm.exception.status, 400)
        # data_dir запрещён, даже если находится внутри allowed_workdirs
        sec = base_security(self.work, self.data, allowed_workdirs=[str(self.tmp)])
        mgr2 = self.new_manager([mock_agent()], security=sec,
                                config_path=self.tmp / "agents2.json")
        with self.assertRaises(AgentError) as cm:
            mgr2.start_session("mock", "задача", cwd=str(self.data))
        self.assertEqual(cm.exception.status, 403)
        self.assertIn("запрещена", cm.exception.message)

    def test_custom_adapter_overlays(self):
        cfg_dir = self.tmp / "cfg_overlay"
        cfg_dir.mkdir()
        base = self.write_config([mock_agent()], path=cfg_dir / "agents.json")
        (cfg_dir / "agents.local.json").write_text(json.dumps({
            "security": {"max_sessions": 3},
            "agents": [{"id": "mock", "name": "Mock Local"}],
        }, ensure_ascii=False), encoding="utf-8")
        (cfg_dir / "agents.d").mkdir()
        (cfg_dir / "agents.d" / "custom.json").write_text(json.dumps({
            "agents": [{
                "id": "custom", "name": "Custom CLI", "adapter": "generic",
                "command": "${python}", "args": [MOCK, "--mode", "echo"],
                "prompt_args": ["{prompt}"], "version_args": [MOCK, "--version"],
                "env": {}, "event_format": "ndjson", "use_pty": True,
            }],
        }, ensure_ascii=False), encoding="utf-8")
        mgr = self.new_manager(config_path=base, write=False)
        info = mgr.list_agents(force=True)
        by_id = {a["id"]: a for a in info["agents"]}
        self.assertEqual(set(by_id), {"mock", "custom"})
        self.assertEqual(by_id["mock"]["name"], "Mock Local")
        self.assertTrue(by_id["custom"]["installed"])
        self.assertEqual(info["max_sessions"], 3)
        self.assertEqual(info["security"]["allowed_workdirs"], [os.path.realpath(str(self.work))])
        s = mgr.start_session("custom", "кастомная задача", cwd=str(self.work))
        final = self.wait_final(mgr, s["id"])
        self.assertEqual(final["status"], "done")
        texts = [e["data"].get("text") for e in self.events(mgr, s["id"]) if e["type"] == "output"]
        self.assertIn("Mock echo: кастомная задача", texts)

    def test_default_cwd_sandbox_created_and_allowed(self):
        sandbox = self.tmp / "AstraSandboxTest"
        self.assertFalse(sandbox.exists())
        mgr = self.new_manager([mock_agent("mock", mode="echo")], default_cwd=sandbox)
        info = mgr.list_agents(force=True)
        expected = os.path.realpath(str(sandbox))
        self.assertTrue(sandbox.is_dir())
        self.assertEqual(info["default_cwd"], expected)
        self.assertEqual(info["home_dir"], os.path.realpath(os.path.expanduser("~")))
        self.assertEqual(info["agents"][0]["default_cwd"], expected)
        self.assertIn(expected, info["security"]["allowed_workdirs"])
        s = mgr.start_session("mock", "задача в песочнице")
        self.assertEqual(s["cwd"], expected)
        final = self.wait_final(mgr, s["id"])
        self.assertEqual(final["status"], "done")
        texts = [e["data"].get("text") for e in self.events(mgr, s["id"])
                 if e["type"] == "output"]
        self.assertIn("Mock echo: задача в песочнице", texts)

    # ── streaming / permissions ──────────────────────────────────────
    def test_mock_demo_stream_permission_allow(self):
        mgr = self.new_manager([mock_agent()])
        s = mgr.start_session("mock", "Проверка демо", cwd=str(self.work))
        sid = s["id"]
        self.assertEqual(s["status"], "running")
        self.assertTrue(s["active"])
        pending = self.wait_pending(mgr, sid)
        self.assertEqual(pending[0]["request_id"], "perm-demo-1")
        self.assertEqual(pending[0]["tool"], "shell")
        detail = mgr.session_detail(sid)["session"]
        self.assertEqual(detail["status"], "waiting_permission")
        self.assertEqual(detail["pending_permission_count"], 1)
        self.assertEqual(os.path.realpath(detail["command_display"].split()[0]),
                         os.path.realpath(sys.executable))
        self.assertIn("--mode demo", detail["command_display"])

        ev1 = self.events(mgr, sid)
        types = [e["type"] for e in ev1]
        self.assertEqual(types[0], "session_started")
        self.assertIn("output", types)
        self.assertIn("tool_call", types)
        self.assertIn("permission_request", types)
        self.assertIn("session_status_changed", types)
        self.assertEqual([e["seq"] for e in ev1], list(range(1, len(ev1) + 1)))
        cursor = mgr.session_events(sid, after=0)["next_cursor"]
        self.assertEqual(cursor, ev1[-1]["seq"])
        self.assertEqual(self.events(mgr, sid, after=cursor), [])

        res = mgr.respond_permission(sid, "perm-demo-1", "allow")
        self.assertEqual(res["decision"], "allow")
        self.assertEqual(res["session"]["status"], "running")
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["exit_code"], 0)
        self.assertIsNone(final["error"])
        self.assertEqual(final["pending_permissions"], [])

        ev2 = self.events(mgr, sid, after=cursor)
        types2 = [e["type"] for e in ev2]
        self.assertIn("tool_call", types2)
        self.assertIn("file_change", types2)
        self.assertIn("output", types2)
        self.assertIn("session_finished", types2)
        completed = [e for e in ev2 if e["type"] == "tool_call"
                     and e["data"].get("status") == "completed"]
        self.assertEqual(completed[0]["data"]["output"], "demo")
        self.assertEqual(completed[0]["data"]["exit_code"], 0)
        files = [e for e in ev2 if e["type"] == "file_change"]
        self.assertEqual(files[0]["data"]["changes"], [{"path": "demo.txt", "kind": "update"}])
        self.assertEqual(final["event_count"], len(ev1) + len(ev2))
        self.assertEqual(final["raw_log_size"], mgr.raw_log(sid)["size"])
        raw = mgr.raw_log(sid)["raw_log"]
        self.assertIn("Задача принята: Проверка демо", raw)
        self.assertIn("Разрешение получено", raw)
        self.assertTrue((self.data / "sessions" / sid / "raw.log").is_file())
        self.assertTrue((self.data / "sessions" / sid / "events.jsonl").is_file())
        self.assertTrue((self.data / "sessions" / sid / "meta.json").is_file())
        self.assertEqual(mgr.list_sessions()["active_count"], 0)

    def test_mock_demo_permission_deny(self):
        mgr = self.new_manager([mock_agent()])
        sid = mgr.start_session("mock", "Отклонить", cwd=str(self.work))["id"]
        self.wait_pending(mgr, sid)
        res = mgr.respond_permission(sid, "perm-demo-1", "deny")
        self.assertEqual(res["decision"], "deny")
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        events = self.events(mgr, sid)
        cancelled = [e for e in events if e["type"] == "tool_call"
                     and e["data"].get("status") == "cancelled"]
        self.assertEqual(len(cancelled), 1)
        self.assertFalse([e for e in events if e["type"] == "file_change"])
        texts = [e["data"].get("text", "") for e in events if e["type"] == "output"]
        self.assertTrue(any("Разрешение отклонено" in t for t in texts))
        # Повторный ответ на уже обработанный запрос — 404
        with self.assertRaises(AgentError) as cm:
            mgr.respond_permission(sid, "perm-demo-1", "allow")
        self.assertIn(cm.exception.status, (404, 409))

    def test_send_input_stdin(self):
        mgr = self.new_manager([mock_agent()])
        sid = mgr.start_session("mock", "stdin тест", cwd=str(self.work))["id"]
        self.wait_pending(mgr, sid)
        res = mgr.send_input(sid, "y", enter=True)
        self.assertTrue(res["ok"])
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        events = self.events(mgr, sid)
        stdin_events = [e for e in events if e["type"] == "output"
                        and e["data"].get("kind") == "stdin"]
        self.assertEqual(stdin_events[0]["data"]["text"], "y")
        self.assertTrue(any(e["type"] == "file_change" for e in events))
        with self.assertRaises(AgentError) as cm:
            mgr.send_input(sid, "поздно")
        self.assertEqual(cm.exception.status, 409)

    def test_error_exit(self):
        mgr = self.new_manager([mock_agent("mock", mode="error")])
        sid = mgr.start_session("mock", "ошибка", cwd=str(self.work))["id"]
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "error")
        self.assertEqual(final["exit_code"], 2)
        self.assertIn("кодом 2", final["error"])
        events = self.events(mgr, sid)
        errors = [e for e in events if e["type"] == "error"]
        self.assertTrue(any("Mock failure" in e["data"]["message"] for e in errors))
        finished = [e for e in events if e["type"] == "session_finished"]
        self.assertEqual(finished[-1]["data"]["status"], "error")
        self.assertEqual(finished[-1]["data"]["exit_code"], 2)
        raw = mgr.raw_log(sid)["raw_log"]
        self.assertIn("mock stderr: подробности ошибки", raw)
        self.assertIn("Mock failure", final["error"])

    def test_auth_and_quota_errors_are_friendly(self):
        mgr = self.new_manager([mock_agent("mock", mode="auth")],
                               config_path=self.tmp / "agents_auth.json")
        sid = mgr.start_session("mock", "проверка авторизации", cwd=str(self.work))["id"]
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "error")
        self.assertEqual(final["exit_code"], 1)
        self.assertIn("не авторизован", final["error"])
        self.assertNotIn("Процесс завершился с кодом", final["error"])
        errors = [e for e in self.events(mgr, sid) if e["type"] == "error"]
        self.assertEqual(errors[-1]["data"]["code"], "auth_required")
        self.assertEqual(errors[-1]["data"]["message"], final["error"])

        mgr2 = self.new_manager([mock_agent("mock", mode="quota")],
                                config_path=self.tmp / "agents_quota.json")
        sid2 = mgr2.start_session("mock", "проверка квоты", cwd=str(self.work))["id"]
        final2 = self.wait_final(mgr2, sid2)
        self.assertEqual(final2["status"], "error")
        self.assertIn("квота", final2["error"])
        self.assertIn("Add usage credits", final2["error"])
        errors2 = [e for e in self.events(mgr2, sid2) if e["type"] == "error"]
        self.assertEqual(errors2[-1]["data"]["code"], "quota_exceeded")

    def test_hang_stop_no_zombie(self):
        mgr = self.new_manager([mock_agent("mock", mode="hang")])
        mgr.stop_grace = 0.4
        sid = mgr.start_session("mock", "зависнуть", cwd=str(self.work))["id"]
        wait_for(lambda: any(e["type"] == "output" for e in self.events(mgr, sid)),
                 message="нет вывода зависшего процесса")
        detail = mgr.session_detail(sid)["session"]
        pid = detail["pid"]
        self.assertTrue(pid)
        self.assertEqual(detail["status"], "running")
        res = mgr.stop_session(sid)
        self.assertEqual(res["session"]["status"], "cancelled")
        self.assertFalse(res["session"]["active"])
        handle = mgr.sessions[sid].handle
        handle.wait(timeout=4.0)
        self.assertIsNotNone(handle.proc.poll())
        if os.name == "posix":
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                pass
            else:
                stat = Path(f"/proc/{pid}/stat")
                if stat.exists():
                    state = stat.read_text().split(") ", 1)[1].split()[0]
                    self.assertNotEqual(state, "Z", "дочерний процесс остался зомби")
        events = self.events(mgr, sid)
        cancelled = [e for e in events if e["type"] == "session_cancelled"]
        self.assertEqual(cancelled[-1]["data"]["reason"], "user")
        self.assertEqual(mgr.list_sessions()["active_count"], 0)
        # Повторный stop идемпотентен
        again = mgr.stop_session(sid)
        self.assertEqual(again["session"]["status"], "cancelled")

    def test_parallel_sessions_and_limit(self):
        mgr = self.new_manager([mock_agent("mock", mode="slow")])
        s1 = mgr.start_session("mock", "Параллельная A", cwd=str(self.work))
        s2 = mgr.start_session("mock", "Параллельная B", cwd=str(self.work))
        self.assertNotEqual(s1["id"], s2["id"])
        self.assertEqual(mgr.list_sessions()["active_count"], 2)
        f1 = self.wait_final(mgr, s1["id"])
        f2 = self.wait_final(mgr, s2["id"])
        self.assertEqual(f1["status"], "done")
        self.assertEqual(f2["status"], "done")
        for sid, label in ((s1["id"], "Параллельная A"), (s2["id"], "Параллельная B")):
            texts = [e["data"].get("text", "") for e in self.events(mgr, sid)
                     if e["type"] == "output"]
            for i in range(1, 5):
                self.assertIn(f"{label}: шаг {i}", texts)
        self.assertEqual(mgr.list_sessions()["active_count"], 0)

        sec = base_security(self.work, self.data, max_sessions=1)
        mgr2 = self.new_manager([mock_agent("mock", mode="slow")], security=sec,
                                config_path=self.tmp / "agents_limit.json")
        mgr2.stop_grace = 0.4
        first = mgr2.start_session("mock", "лимит", cwd=str(self.work))
        with self.assertRaises(AgentError) as cm:
            mgr2.start_session("mock", "второй", cwd=str(self.work))
        self.assertEqual(cm.exception.status, 429)
        mgr2.stop_session(first["id"])
        wait_for(lambda: mgr2.list_sessions()["active_count"] == 0)
        third = mgr2.start_session("mock", "после остановки", cwd=str(self.work))
        self.assertEqual(self.wait_final(mgr2, third["id"])["status"], "done")

    # ── redaction / env ──────────────────────────────────────────────
    def test_env_secret_and_redaction(self):
        secret = "astra-super-secret-token-987654321"
        agent = mock_agent("mock", mode="secret", env={"ASTRA_TEST_TOKEN": "${env:ASTRA_TEST_TOKEN}"})
        mgr = self.new_manager([agent])
        with mock.patch.dict(os.environ, {"ASTRA_TEST_TOKEN": secret}, clear=False):
            info = mgr.list_agents(force=True)["agents"][0]
            self.assertTrue(info["installed"])
            self.assertEqual(info["env_keys"], ["ASTRA_TEST_TOKEN"])
            sid = mgr.start_session(
                "mock", f"секретный промпт token={secret}", cwd=str(self.work))["id"]
            final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["env_keys"], ["ASTRA_TEST_TOKEN"])
        self.assertNotIn(secret, final["prompt"])
        self.assertIn("[REDACTED]", final["prompt"])
        events = self.events(mgr, sid)
        raw = mgr.raw_log(sid)["raw_log"]
        self.assertNotIn(secret, raw)
        self.assertIn("[REDACTED]", raw)
        for ev in events:
            blob = json.dumps(ev, ensure_ascii=False)
            self.assertNotIn(secret, blob)
        self.assertTrue(any("Authorization: Bearer [REDACTED]" in e["data"].get("text", "")
                            for e in events if e["type"] == "output"))
        self.assertTrue(any("api_key=[REDACTED]" in e["data"].get("text", "")
                            for e in events if e["type"] == "output"))
        for name in ("meta.json", "events.jsonl", "raw.log"):
            content = (self.data / "sessions" / sid / name).read_text(encoding="utf-8")
            self.assertNotIn(secret, content, name)
        # Секрет не должен попасть в список сессий
        self.assertNotIn(secret, json.dumps(mgr.list_sessions(), ensure_ascii=False))

    # ── restart / continue / history ─────────────────────────────────
    def test_continue_and_restart(self):
        mgr = self.new_manager([mock_agent("mock", mode="echo")])
        first = mgr.start_session("mock", "первая задача", cwd=str(self.work))
        f1 = self.wait_final(mgr, first["id"])
        self.assertEqual(f1["status"], "done")
        self.assertTrue(f1["provider_session_id"].startswith("mock-"))
        self.assertTrue(f1["can_continue"])

        cont_res = mgr.continue_session(first["id"], "продолжение задачи")
        cont = cont_res["session"]
        self.assertEqual(cont["parent_id"], first["id"])
        self.assertIn("--resume", cont["command_display"])
        self.assertIn(f1["provider_session_id"], cont["command_display"])
        fc = self.wait_final(mgr, cont["id"])
        self.assertEqual(fc["status"], "done")
        self.assertEqual(fc["parent_id"], first["id"])
        texts = [e["data"].get("text", "") for e in self.events(mgr, cont["id"])
                 if e["type"] == "output"]
        self.assertIn("Mock echo: продолжение задачи", texts)

        restarted = mgr.restart_session(first["id"])["session"]
        self.assertEqual(restarted["parent_id"], first["id"])
        self.assertEqual(restarted["prompt"], "первая задача")
        self.assertNotIn("--resume", restarted["command_display"])
        fr = self.wait_final(mgr, restarted["id"])
        self.assertEqual(fr["status"], "done")
        texts = [e["data"].get("text", "") for e in self.events(mgr, restarted["id"])
                 if e["type"] == "output"]
        self.assertIn("Mock echo: первая задача", texts)

        # Продолжение без нового промпта использует промпт родителя
        cont2 = mgr.continue_session(first["id"])["session"]
        self.assertEqual(cont2["prompt"], "первая задача")
        self.assertEqual(self.wait_final(mgr, cont2["id"])["status"], "done")

        # Агент без resume не поддерживает continue
        generic = {
            "id": "plain", "name": "Plain", "adapter": "generic",
            "command": "${python}", "args": [MOCK, "--mode", "echo"],
            "prompt_args": ["{prompt}"], "version_args": [MOCK, "--version"],
            "env": {}, "event_format": "ndjson", "supports_resume": False,
        }
        mgr2 = self.new_manager([generic], config_path=self.tmp / "agents_plain.json")
        p = mgr2.start_session("plain", "без resume", cwd=str(self.work))
        self.wait_final(mgr2, p["id"])
        self.assertFalse(mgr2.session_detail(p["id"])["session"]["can_continue"])
        with self.assertRaises(AgentError) as cm:
            mgr2.continue_session(p["id"], "нельзя")
        self.assertEqual(cm.exception.status, 400)

    def test_restart_active_session(self):
        mgr = self.new_manager([mock_agent("mock", mode="hang")])
        mgr.stop_grace = 0.4
        sid = mgr.start_session("mock", "перезапуск", cwd=str(self.work))["id"]
        wait_for(lambda: any(e["type"] == "output" for e in self.events(mgr, sid)))
        old_pid = mgr.session_detail(sid)["session"]["pid"]
        res = mgr.restart_session(sid)
        new_id = res["session"]["id"]
        self.assertNotEqual(new_id, sid)
        self.assertEqual(res["session"]["parent_id"], sid)
        self.assertEqual(mgr.session_detail(sid)["session"]["status"], "cancelled")
        wait_for(lambda: any(e["type"] == "output" for e in self.events(mgr, new_id)))
        new_pid = mgr.session_detail(new_id)["session"]["pid"]
        self.assertNotEqual(old_pid, new_pid)
        mgr.stop_session(new_id)
        wait_for(lambda: mgr.list_sessions()["active_count"] == 0)

    def test_history_persisted_and_interrupted_marked(self):
        mgr = self.new_manager([mock_agent("mock", mode="echo")])
        sid = mgr.start_session("mock", "история", cwd=str(self.work))["id"]
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        original_events = self.events(mgr, sid)

        # Новый экземпляр менеджера читает историю с диска
        mgr2 = self.new_manager(config_path=self.config_path, write=False)
        sessions = mgr2.list_sessions()["sessions"]
        self.assertEqual([s["id"] for s in sessions], [sid])
        detail = mgr2.session_detail(sid)["session"]
        self.assertEqual(detail["status"], "done")
        self.assertEqual(detail["prompt"], "история")
        self.assertEqual(detail["event_count"], len(original_events))
        loaded = self.events(mgr2, sid)
        self.assertEqual([e["seq"] for e in loaded], [e["seq"] for e in original_events])
        self.assertEqual([e["type"] for e in loaded], [e["type"] for e in original_events])
        self.assertIn("Mock echo: история", mgr2.raw_log(sid)["raw_log"])

        # Активная сессия, пережившая перезапуск сервера, помечается error
        mgr3 = self.new_manager([mock_agent("mock", mode="hang")],
                                config_path=self.tmp / "agents_hang.json")
        mgr3.stop_grace = 0.4
        hang_id = mgr3.start_session("mock", "зависание", cwd=str(self.work))["id"]
        wait_for(lambda: any(e["type"] == "output" for e in self.events(mgr3, hang_id)))
        mgr4 = self.new_manager(config_path=self.tmp / "agents_hang.json", write=False)
        interrupted = mgr4.session_detail(hang_id)["session"]
        self.assertEqual(interrupted["status"], "error")
        self.assertFalse(interrupted["active"])
        self.assertIn("сервер Astra был перезапущен", interrupted["error"])
        ev = self.events(mgr4, hang_id)
        self.assertTrue(any(e["type"] == "error" and e["data"].get("code") == "server_restart"
                            for e in ev))
        self.assertTrue(any(e["type"] == "session_finished" and e["data"]["status"] == "error"
                            for e in ev))
        mgr3.shutdown()

    def test_pipe_fallback(self):
        mgr = self.new_manager([mock_agent("mock", mode="echo", use_pty=False)])
        sid = mgr.start_session("mock", "pipe режим", cwd=str(self.work))["id"]
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        self.assertEqual(mgr.sessions[sid].handle.mode, "pipe")
        texts = [e["data"].get("text", "") for e in self.events(mgr, sid)
                 if e["type"] == "output"]
        self.assertIn("Mock echo: pipe режим", texts)
        self.assertIn("Mock echo: pipe режим", mgr.raw_log(sid)["raw_log"])

    def test_shutdown_stops_active_sessions(self):
        mgr = self.new_manager([mock_agent("mock", mode="hang")])
        mgr.stop_grace = 0.4
        sid = mgr.start_session("mock", "shutdown", cwd=str(self.work))["id"]
        wait_for(lambda: any(e["type"] == "output" for e in self.events(mgr, sid)))
        handle = mgr.sessions[sid].handle
        mgr.shutdown()
        self.assertIsNotNone(handle.proc.poll())
        self.assertEqual(mgr.session_detail(sid)["session"]["status"], "cancelled")
        self.assertEqual(mgr.list_sessions()["active_count"], 0)
        # повторный вызов безопасен
        mgr.shutdown()

    # ── провайдер / модель ───────────────────────────────────────────
    def test_agent_preferences_saved_validated_and_applied(self):
        agent = mock_agent(
            "mock", mode="echo",
            default_provider="local", default_model="mock-demo",
            provider_options=[{"id": "local", "label": "Локальный Mock",
                               "models": ["mock-demo"]}],
            provider_hint="Подсказка по выбору",
        )
        mgr = self.new_manager([agent])
        info = mgr.list_agents(force=True)["agents"][0]
        self.assertEqual(info["provider"], "local")
        self.assertEqual(info["model"], "mock-demo")
        self.assertEqual(info["default_provider"], "local")
        self.assertEqual(info["default_model"], "mock-demo")
        self.assertEqual(info["provider_options"][0]["id"], "local")
        self.assertEqual(info["provider_hint"], "Подсказка по выбору")
        self.assertIn("--provider local", info["command_preview"])
        self.assertIn("--model mock-demo", info["command_preview"])

        res = mgr.set_agent_preferences("mock", provider="TestProvider",
                                        model="model-1:beta")
        saved_agent = res["agent"]
        self.assertEqual(saved_agent["provider"], "TestProvider")
        self.assertEqual(saved_agent["model"], "model-1:beta")
        self.assertIn("--provider TestProvider", saved_agent["command_preview"])
        self.assertIn("--model model-1:beta", saved_agent["command_preview"])
        prefs_path = self.data / "preferences.json"
        saved = json.loads(prefs_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["agents"]["mock"],
                         {"provider": "TestProvider", "model": "model-1:beta"})

        # Некорректные значения отклоняются до запуска и не затирают сохранённое.
        for provider, model in [("--yolo", "m"), ("bad provider", "m"),
                                ("ok", "bad model"), ("ok", "--model"),
                                ("ok", "sk-1234567890abcdefghij")]:
            with self.assertRaises(AgentError, msg=f"{provider}/{model}") as cm:
                mgr.set_agent_preferences("mock", provider=provider, model=model)
            self.assertEqual(cm.exception.status, 400)
        self.assertEqual(json.loads(prefs_path.read_text(encoding="utf-8"))["agents"]["mock"],
                         {"provider": "TestProvider", "model": "model-1:beta"})
        with self.assertRaises(AgentError) as cm:
            mgr.set_agent_preferences("nope", provider="a", model="b")
        self.assertEqual(cm.exception.status, 404)

        # Новый экземпляр менеджера читает сохранённый выбор с диска.
        mgr2 = self.new_manager(config_path=self.config_path, write=False)
        info2 = mgr2.list_agents(force=True)["agents"][0]
        self.assertEqual(info2["provider"], "TestProvider")
        self.assertEqual(info2["model"], "model-1:beta")

        sid = mgr2.start_session("mock", "задача из prefs", cwd=str(self.work))["id"]
        final = self.wait_final(mgr2, sid)
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["provider"], "TestProvider")
        self.assertEqual(final["model"], "model-1:beta")
        self.assertIn("--provider TestProvider", final["command_display"])
        self.assertIn("--model model-1:beta", final["command_display"])
        started = [e for e in self.events(mgr2, sid) if e["type"] == "session_started"][0]
        self.assertEqual(started["data"]["provider"], "TestProvider")
        self.assertEqual(started["data"]["model"], "model-1:beta")

        # Сброс возвращает значения по умолчанию и очищает preferences.json.
        reset = mgr2.set_agent_preferences("mock", reset=True)["agent"]
        self.assertEqual(reset["provider"], "local")
        self.assertEqual(reset["model"], "mock-demo")
        self.assertIn("--provider local", reset["command_preview"])
        self.assertEqual(json.loads(prefs_path.read_text(encoding="utf-8"))["agents"], {})

        # Явное пустое значение — использовать выбор CLI по умолчанию.
        cleared = mgr2.set_agent_preferences("mock", provider="", model="")["agent"]
        self.assertEqual(cleared["provider"], "")
        self.assertEqual(cleared["model"], "")
        self.assertNotIn("--provider", cleared["command_preview"])
        self.assertNotIn("--model", cleared["command_preview"])
        sid2 = mgr2.start_session("mock", "без модели", cwd=str(self.work),
                                  provider="", model="")["id"]
        final2 = self.wait_final(mgr2, sid2)
        self.assertEqual(final2["status"], "done")
        self.assertEqual(final2["provider"], "")
        self.assertEqual(final2["model"], "")
        self.assertNotIn("--provider", final2["command_display"])
        self.assertNotIn("--model", final2["command_display"])

    def test_restart_and_continue_preserve_provider_model(self):
        agent = mock_agent(
            "mock", mode="echo",
            default_provider="local", default_model="mock-demo",
            provider_options=[{"id": "local", "label": "Local", "models": ["mock-demo"]}],
        )
        mgr = self.new_manager([agent])
        first = mgr.start_session("mock", "первая задача", cwd=str(self.work),
                                  provider="provA", model="model-A")
        self.assertEqual(first["provider"], "provA")
        self.assertEqual(first["model"], "model-A")
        self.assertIn("--provider provA", first["command_display"])
        self.assertIn("--model model-A", first["command_display"])
        f1 = self.wait_final(mgr, first["id"])
        self.assertEqual(f1["status"], "done")

        # Меняем предпочтение агента — старые сессии должны сохранить свой выбор.
        mgr.set_agent_preferences("mock", provider="provB", model="model-B")

        cont = mgr.continue_session(first["id"], "дальше")["session"]
        self.assertEqual(cont["provider"], "provA")
        self.assertEqual(cont["model"], "model-A")
        self.assertEqual(cont["parent_id"], first["id"])
        self.assertIn("--provider provA", cont["command_display"])
        self.assertIn("--model model-A", cont["command_display"])
        self.assertNotIn("provB", cont["command_display"])
        fc = self.wait_final(mgr, cont["id"])
        self.assertEqual(fc["status"], "done")
        texts = [e["data"].get("text", "") for e in self.events(mgr, cont["id"])
                 if e["type"] == "output"]
        self.assertIn("Mock echo: дальше", texts)

        restarted = mgr.restart_session(first["id"])["session"]
        self.assertEqual(restarted["provider"], "provA")
        self.assertEqual(restarted["model"], "model-A")
        self.assertIn("--provider provA", restarted["command_display"])
        self.assertIn("--model model-A", restarted["command_display"])
        self.assertNotIn("provB", restarted["command_display"])
        fr = self.wait_final(mgr, restarted["id"])
        self.assertEqual(fr["status"], "done")
        texts = [e["data"].get("text", "") for e in self.events(mgr, restarted["id"])
                 if e["type"] == "output"]
        self.assertIn("Mock echo: первая задача", texts)

        # Текущее предпочтение агента не перезаписалось restart/continue.
        info = mgr.list_agents(force=True)["agents"][0]
        self.assertEqual(info["provider"], "provB")
        self.assertEqual(info["model"], "model-B")

        mgr2 = self.new_manager(config_path=self.config_path, write=False)
        detail = mgr2.session_detail(first["id"])["session"]
        self.assertEqual(detail["provider"], "provA")
        self.assertEqual(detail["model"], "model-A")
        info2 = mgr2.list_agents(force=True)["agents"][0]
        self.assertEqual(info2["provider"], "provB")
        self.assertEqual(info2["model"], "model-B")

    def test_invalid_provider_model_start_leaves_no_session(self):
        mgr = self.new_manager([mock_agent("mock", mode="echo")])
        for provider, model in [("--yolo", "m"), ("ok", "bad model"),
                                ("ok", "$(id)")]:
            with self.assertRaises(AgentError, msg=f"{provider}/{model}") as cm:
                mgr.start_session("mock", "задача", cwd=str(self.work),
                                  provider=provider, model=model)
            self.assertEqual(cm.exception.status, 400)
        self.assertEqual(mgr.list_sessions()["sessions"], [])
        self.assertFalse((self.data / "preferences.json").exists())
        self.assertEqual(mgr.list_agents(force=True)["agents"][0]["provider"], "")


class PermissionModeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.data = self.tmp / "data"
        self.config_path = self.tmp / "agents.json"
        self.perm_file = self.tmp / "permissions.json"
        self._env_patch = mock.patch.dict(
            os.environ, {"ASTRA_PERMISSIONS_FILE": str(self.perm_file)})
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def write_config(self, agents, security=None, default_cwd=None):
        cfg = {
            "version": 1,
            "data_dir": str(self.data),
            "security": security or base_security(self.work, self.data),
            "agents": agents,
        }
        if default_cwd is not None:
            cfg["default_cwd"] = str(default_cwd)
        self.config_path.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        return self.config_path

    def new_manager(self, agents, security=None, default_cwd=None):
        self.write_config(agents, security=security, default_cwd=default_cwd)
        mgr = AgentManager(config_path=self.config_path, data_dir=str(self.data))
        self.addCleanup(mgr.shutdown)
        return mgr

    def wait_pending(self, mgr, sid, timeout=6.0):
        return wait_for(
            lambda: (mgr.session_detail(sid)["session"].get("pending_permissions") or None),
            timeout=timeout, message="не появился запрос разрешения",
        )

    def wait_final(self, mgr, sid, timeout=6.0):
        def done():
            s = mgr.session_detail(sid)["session"]
            return s if (s["status"] in FINAL and not s["active"]) else None
        return wait_for(done, timeout=timeout, message="сессия не завершилась")

    def events(self, mgr, sid):
        return mgr.session_events(sid, after=0, limit=2000)["events"]

    def test_permission_mode_flags_all_adapters(self):
        codex = CodexAdapter({
            "id": "codex", "name": "Codex", "command": "codex",
            "args": ["exec", "--json", "--sandbox", "workspace-write"],
            "prompt_args": ["{prompt}"],
            "resume_args": ["exec", "resume", "--json", "--sandbox",
                            "workspace-write", "{resume_id}", "{prompt}"],
        })
        argv = codex.build_command("задача", "/tmp", permission_mode="allow_all")
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", argv)
        self.assertNotIn("--sandbox", argv)
        self.assertNotIn("workspace-write", argv)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox",
                         codex.build_command("задача", "/tmp", permission_mode="ask"))
        resume = codex.build_command("ещё", "/tmp", resume_id="th-1",
                                     permission_mode="allow_all")
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", resume)
        self.assertNotIn("--sandbox", resume)
        self.assertIn("exec", resume)
        self.assertIn("resume", resume)

        claude = ClaudeCodeAdapter({
            "id": "claude", "name": "Claude", "command": "claude",
            "args": ["-p", "--permission-mode", "plan", "{prompt}"],
            "prompt_args": [],
        })
        argv = claude.build_command("задача", "/tmp", permission_mode="allow_all")
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertNotIn("--permission-mode", argv)
        self.assertNotIn("plan", argv)
        self.assertNotIn("--dangerously-skip-permissions",
                         claude.build_command("задача", "/tmp", permission_mode="ask"))

        opencode = OpenCodeAdapter({
            "id": "opencode", "name": "OpenCode", "command": "opencode",
            "args": ["run", "--format", "json"],
            "prompt_args": ["{prompt}"],
            "provider_options": [{"id": "opencode", "models": ["m1"]}],
        })
        argv = opencode.build_command("задача", "/tmp", provider="opencode",
                                      model="m1", permission_mode="allow_all")
        self.assertEqual(argv[-1], "--auto")
        self.assertNotIn("--auto", opencode.build_command(
            "задача", "/tmp", provider="opencode", model="m1",
            permission_mode="ask"))

        gemini = GeminiCliAdapter({
            "id": "gemini", "name": "Gemini", "command": "gemini",
            "args": ["--output-format", "json"],
            "prompt_args": ["{prompt}"],
        })
        self.assertIn("--yolo", gemini.build_command(
            "задача", "/tmp", permission_mode="allow_all"))
        self.assertNotIn("--yolo", gemini.build_command(
            "задача", "/tmp", permission_mode="ask"))

    def test_security_checks_base_args_with_allow_all(self):
        sec = SecurityPolicy({
            "allowed_commands": [PY_KEY, "python", "python3"],
            "denied_args": ["--dangerously*", "--yolo*", "--auto"],
            "allowed_workdirs": [str(self.work)],
        }, root=str(self.work))
        argv = [sys.executable, "--dangerously-bypass-approvals-and-sandbox"]
        with self.assertRaises(AgentError) as cm:
            sec.check_args(argv)
        self.assertEqual(cm.exception.status, 403)
        sec.check_args(argv, exempt_flags=["--dangerously-bypass-approvals-and-sandbox"])

        bad = mock_agent("bad", mode="echo",
                         args=[MOCK, "--mode", "echo", "--auto"])
        mgr = self.new_manager([bad])
        with self.assertRaises(AgentError) as cm:
            mgr.start_session("bad", "задача", cwd=str(self.work),
                              permission_mode="allow_all")
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(mgr.list_sessions()["sessions"], [])

    def test_agent_permission_auto_decisions_and_mode_change(self):
        mgr = self.new_manager([mock_agent(mode="delete_permission")])
        # allow_all: запрос удаления разрешается автоматически.
        s = mgr.start_session("mock", "удали demo", cwd=str(self.work),
                              permission_mode="allow_all", origin="chat")
        sid = s["id"]
        self.assertEqual(s["permission_mode"], "allow_all")
        self.assertEqual(s["origin"], "chat")
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        evs = self.events(mgr, sid)
        texts = [e["data"].get("text", "") for e in evs if e["type"] == "output"]
        self.assertIn("Удаление разрешено.", texts)
        decision = [e for e in evs if e["type"] == "session_status_changed"
                    and e["data"].get("permission_request_id")]
        self.assertEqual(decision[-1]["data"]["decision"], "allow")
        self.assertTrue(decision[-1]["data"]["auto"])
        self.assertEqual(decision[-1]["data"]["reason"], "allow_all")
        started = [e for e in evs if e["type"] == "session_started"][0]
        self.assertEqual(started["data"]["permission_mode"], "allow_all")
        self.assertEqual(started["data"]["origin"], "chat")

        # deny_delete: запрос удаления отклоняется автоматически.
        s2 = mgr.start_session("mock", "удали снова", cwd=str(self.work),
                               permission_mode="deny_delete")
        sid2 = s2["id"]
        self.wait_final(mgr, sid2)
        evs2 = self.events(mgr, sid2)
        texts2 = [e["data"].get("text", "") for e in evs2 if e["type"] == "output"]
        self.assertIn("Удаление запрещено.", texts2)
        dec2 = [e for e in evs2 if e["type"] == "session_status_changed"
                and e["data"].get("permission_request_id")][-1]["data"]
        self.assertEqual(dec2["decision"], "deny")
        self.assertTrue(dec2["auto"])
        self.assertEqual(dec2["reason"], "deny_delete")
        prompt2 = s2["prompt"]
        self.assertEqual(prompt2, "удали снова")
        # Агенту передан текстовый запрет удаления в промпте.
        self.assertTrue(any("БЕЗ УДАЛЕНИЯ" in t for t in texts2))

        # ask: ждёт пользователя; respond_permission разрешает.
        s3 = mgr.start_session("mock", "удали вручную", cwd=str(self.work),
                               permission_mode="ask")
        sid3 = s3["id"]
        pending = self.wait_pending(mgr, sid3)
        self.assertEqual(len(pending), 1)
        req_id = pending[0]["request_id"]
        self.assertEqual(mgr.session_detail(sid3)["session"]["status"],
                         "waiting_permission")
        mgr.respond_permission(sid3, req_id, "allow")
        self.wait_final(mgr, sid3)
        evs3 = self.events(mgr, sid3)
        dec3 = [e for e in evs3 if e["type"] == "session_status_changed"
                and e["data"].get("permission_request_id")][-1]["data"]
        self.assertEqual(dec3["decision"], "allow")
        self.assertFalse(dec3.get("auto"))

        # Смена режима активной сессии с ask на allow_all сама разрешает pending.
        s4 = mgr.start_session("mock", "удали после смены", cwd=str(self.work),
                               permission_mode="ask")
        sid4 = s4["id"]
        pending4 = self.wait_pending(mgr, sid4)
        self.assertEqual(len(pending4), 1)
        changed = mgr.set_session_permission_mode(sid4, "allow_all")["session"]
        self.assertEqual(changed["permission_mode"], "allow_all")
        final4 = self.wait_final(mgr, sid4)
        self.assertEqual(final4["status"], "done")
        evs4 = self.events(mgr, sid4)
        self.assertTrue(any(e["type"] == "permission_mode_changed" and
                            e["data"].get("permission_mode") == "allow_all"
                            for e in evs4))
        texts4 = [e["data"].get("text", "") for e in evs4 if e["type"] == "output"]
        self.assertIn("Удаление разрешено.", texts4)

        # confirm_all: запрос ждёт подтверждения, затем можно отклонить.
        s5 = mgr.start_session("mock", "удали с подтверждением", cwd=str(self.work),
                               permission_mode="confirm_all")
        sid5 = s5["id"]
        pending5 = self.wait_pending(mgr, sid5)
        self.assertEqual(len(pending5), 1)
        mgr.respond_permission(sid5, pending5[0]["request_id"], "deny")
        self.wait_final(mgr, sid5)
        texts5 = [e["data"].get("text", "") for e in self.events(mgr, sid5)
                  if e["type"] == "output"]
        self.assertIn("Удаление запрещено.", texts5)
        with self.assertRaises(AgentError) as cm:
            mgr.set_session_permission_mode(sid5, "nonsense")
        self.assertEqual(cm.exception.status, 400)

    def test_restart_continue_preserve_permission_mode_and_origin(self):
        mgr = self.new_manager([mock_agent(mode="echo")])
        first = mgr.start_session("mock", "первая", cwd=str(self.work),
                                  permission_mode="confirm_all", origin="chat")
        sid = first["id"]
        self.wait_final(mgr, sid)
        cont = mgr.continue_session(sid, "дальше")["session"]
        self.assertEqual(cont["permission_mode"], "confirm_all")
        self.assertEqual(cont["origin"], "chat")
        self.wait_final(mgr, cont["id"])
        restarted = mgr.restart_session(sid)["session"]
        self.assertEqual(restarted["permission_mode"], "confirm_all")
        self.assertEqual(restarted["origin"], "chat")
        self.wait_final(mgr, restarted["id"])
        detail = mgr.session_detail(sid)["session"]
        self.assertEqual(detail["permission_mode"], "confirm_all")
        self.assertEqual(detail["origin"], "chat")
        # Тот же config/data: история читается с диска и сохраняет режим/источник.
        mgr3 = AgentManager(config_path=self.config_path, data_dir=str(self.data))
        self.addCleanup(mgr3.shutdown)
        detail3 = mgr3.session_detail(sid)["session"]
        self.assertEqual(detail3["permission_mode"], "confirm_all")
        self.assertEqual(detail3["origin"], "chat")

    def test_chat_tools_list_clarify_start_and_permission_settings(self):
        agent = mock_agent(
            mode="delete_permission",
            provider_options=[
                {"id": "local", "label": "Local", "models": ["mock-demo", "deepseek-v4.1-flash-free"]},
                {"id": "ollama-cloud", "label": "Ollama Cloud", "models": ["deepseek-v4.1-flash:1214"]},
            ],
            default_provider="local", default_model="mock-demo",
        )
        mgr = self.new_manager([agent], default_cwd=str(self.work))
        info = mgr.list_agents(force=True)
        self.assertIn("permission_modes", info)
        self.assertIn("permissions", info)
        self.assertEqual(len(info["agents"][0]["permission_previews"]), 4)
        self.assertEqual(info["agents"][0]["permission_mode"], "ask")

        listed = act.call_tool(mgr, act.TOOL_LIST, {"agent_id": "мок", "query": "дипсик"})
        self.assertTrue(listed["ok"])
        self.assertTrue(listed["data"]["ambiguous"])
        self.assertEqual(len(listed["data"]["matches"]), 2)
        self.assertIn("НЕОДНОЗНАЧНО", listed["text"])
        self.assertIn("deepseek-v4.1-flash-free", listed["text"])
        self.assertIn("deepseek-v4.1-flash:1214", listed["text"])
        self.assertEqual(mgr.list_sessions()["sessions"], [])

        clarify = act.call_tool(mgr, act.TOOL_START, {
            "agent_id": "mock", "prompt": "Сделай сайт для продажи вантусов",
            "query": "дипсик", "cwd": str(self.work),
        })
        self.assertTrue(clarify["ok"])
        self.assertTrue(clarify["need_clarification"])
        self.assertIn("уточнить", clarify["text"].lower())
        self.assertEqual(len(clarify["data"]["matches"]), 2)
        self.assertEqual(mgr.list_sessions()["sessions"], [])

        started = act.call_tool(mgr, act.TOOL_START, {
            "agent_id": "mock", "prompt": "Сделай сайт для продажи вантусов",
            "provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1214",
            "permission_mode": "allow_all", "cwd": str(self.work),
        })
        self.assertTrue(started["ok"], started)
        self.assertEqual(started["data"]["provider"], "ollama-cloud")
        self.assertEqual(started["data"]["model"], "deepseek-v4.1-flash:1214")
        self.assertEqual(started["data"]["permission_mode"], "allow_all")
        self.assertEqual(started["data"]["origin"], "chat")
        self.assertEqual(started["data"]["url"], "/agents")
        sid = started["data"]["session_id"]
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["provider"], "ollama-cloud")
        self.assertEqual(final["model"], "deepseek-v4.1-flash:1214")
        self.assertEqual(final["permission_mode"], "allow_all")
        self.assertEqual(final["origin"], "chat")
        self.assertIn("--provider ollama-cloud", final["command_display"])
        self.assertIn("--model deepseek-v4.1-flash:1214", final["command_display"])
        # Выбор из чата сохранился в preferences.
        prefs = json.loads((self.data / "preferences.json").read_text(encoding="utf-8"))
        self.assertEqual(prefs["agents"]["mock"]["provider"], "ollama-cloud")
        self.assertEqual(prefs["agents"]["mock"]["model"], "deepseek-v4.1-flash:1214")
        # Авто-allow: вывод мока подтверждает, что запрос удаления разрешён.
        texts = [e["data"].get("text", "") for e in self.events(mgr, sid)
                 if e["type"] == "output"]
        self.assertIn("Удаление разрешено.", texts)

        status = act.call_tool(mgr, act.TOOL_SESSION, {
            "action": "status", "session_id": sid})
        self.assertTrue(status["ok"])
        self.assertIn("allow_all", status["text"])
        self.assertEqual(status["data"]["session"]["origin"], "chat")

        # Переключение режимов: сама Астра, новые агенты, конкретный агент.
        r = act.call_tool(mgr, act.TOOL_PERMISSION_MODE, {
            "target": "astra", "mode": "deny_delete"})
        self.assertTrue(r["ok"])
        self.assertEqual(perm_mod.get_astra_mode(), "deny_delete")
        r = act.call_tool(mgr, act.TOOL_PERMISSION_MODE, {
            "target": "agents", "mode": "confirm_all"})
        self.assertTrue(r["ok"])
        self.assertEqual(perm_mod.get_agents_default_mode(), "confirm_all")
        r = act.call_tool(mgr, act.TOOL_PERMISSION_MODE, {
            "target": "agent", "agent_id": "мок", "mode": "allow_all"})
        self.assertTrue(r["ok"])
        self.assertEqual(perm_mod.get_agent_mode("mock"), "allow_all")
        r = act.call_tool(mgr, act.TOOL_PERMISSION_MODE, {
            "target": "astra"})
        self.assertTrue(r["ok"])
        self.assertIn("deny_delete", r["text"])
        # Смена через manager API + текстовая подсказка в start.
        mgr.update_permission_settings("agents", mode="deny_delete")
        fresh = act.call_tool(mgr, act.TOOL_START, {
            "agent_id": "mock", "prompt": "обычная задача",
            "permission_mode": "", "cwd": str(self.work),
        })
        self.assertTrue(fresh["ok"], fresh)
        # У агента персональный override allow_all — он важнее defaults.
        self.assertEqual(fresh["data"]["permission_mode"], "allow_all")
        self.wait_final(mgr, fresh["data"]["session_id"])
        # Сброс override возвращает режим новых агентов по умолчанию.
        reset = act.call_tool(mgr, act.TOOL_PERMISSION_MODE, {
            "target": "agent", "agent_id": "mock", "reset": True})
        self.assertTrue(reset["ok"])
        self.assertEqual(reset["data"]["result"]["permission_mode"], "deny_delete")
        with self.assertRaises(AgentError):
            mgr.update_permission_settings("astra", mode="bad")

    def test_chat_workdir_change_create_and_session_relocation(self):
        mgr = self.new_manager([mock_agent(mode="echo")], default_cwd=str(self.work))

        listed = act.call_tool(mgr, act.TOOL_LIST, {"agent_id": "mock"})
        self.assertTrue(listed["ok"])
        self.assertIn("Рабочие папки запуска", listed["text"])
        self.assertEqual(listed["data"]["default_cwd"], os.path.realpath(str(self.work)))
        self.assertIn(os.path.realpath(str(self.work)), listed["data"]["allowed_workdirs"])
        defs = {d["function"]["name"]: d["function"] for d in act.tool_definitions(mgr)}
        self.assertIn("cwd", defs[act.TOOL_START]["parameters"]["properties"])
        self.assertIn("create_cwd", defs[act.TOOL_START]["parameters"]["properties"])
        self.assertIn("cwd", defs[act.TOOL_SESSION]["parameters"]["properties"])
        self.assertIn("create_cwd", defs[act.TOOL_SESSION]["parameters"]["properties"])

        # Несуществующую папку без create_cwd не создаём и не запускаем.
        missing = self.work / "new-project" / "site"
        res = act.call_tool(mgr, act.TOOL_START, {
            "agent_id": "mock", "prompt": "сделай сайт",
            "cwd": str(missing),
        })
        self.assertFalse(res["ok"])
        self.assertIn("create_cwd", res["error"])
        self.assertFalse(missing.exists())
        self.assertEqual(mgr.list_sessions()["sessions"], [])

        # С create_cwd=true папка создаётся внутри разрешённого корня.
        res = act.call_tool(mgr, act.TOOL_START, {
            "agent_id": "mock", "prompt": "сделай сайт в новой папке",
            "cwd": str(missing), "create_cwd": True,
        })
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["data"]["cwd_created"])
        expected = os.path.realpath(str(missing))
        self.assertEqual(res["data"]["cwd"], expected)
        self.assertTrue(missing.is_dir())
        self.assertIn("создана", res["text"])
        sid = res["data"]["session_id"]
        final = self.wait_final(mgr, sid)
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["cwd"], expected)
        self.assertEqual(final["origin"], "chat")

        # Алиас workdir и путь относительно домашней папки (~/...).
        with mock.patch.dict(os.environ, {"HOME": str(self.work)}):
            res2 = act.call_tool(mgr, act.TOOL_START, {
                "agent_id": "mock", "prompt": "второй проект",
                "workdir": "second-project", "create_cwd": True,
            })
        self.assertTrue(res2["ok"], res2)
        expected2 = os.path.realpath(str(self.work / "second-project"))
        self.assertEqual(res2["data"]["cwd"], expected2)
        self.assertTrue((self.work / "second-project").is_dir())
        self.wait_final(mgr, res2["data"]["session_id"])

        # Вне разрешённых корней создание запрещено.
        outside = self.tmp / "outside" / "site"
        res_out = act.call_tool(mgr, act.TOOL_START, {
            "agent_id": "mock", "prompt": "нельзя",
            "cwd": str(outside), "create_cwd": True,
        })
        self.assertFalse(res_out["ok"])
        self.assertIn("вне разрешённых", res_out["error"])
        self.assertFalse(outside.exists())

        # Restart/continue могут переехать в другую рабочую папку.
        relocated = self.work / "relocated"
        r = act.call_tool(mgr, act.TOOL_SESSION, {
            "action": "restart", "session_id": sid,
            "cwd": str(relocated), "create_cwd": True,
        })
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["data"]["cwd_created"])
        new_sid = r["data"]["new_session_id"]
        self.assertEqual(r["data"]["session"]["cwd"], os.path.realpath(str(relocated)))
        self.assertTrue(relocated.is_dir())
        self.assertIn("Рабочая папка", r["text"])
        self.wait_final(mgr, new_sid)

        continued = self.work / "continued"
        r2 = act.call_tool(mgr, act.TOOL_SESSION, {
            "action": "continue", "session_id": new_sid,
            "prompt": "продолжи в новой папке",
            "cwd": str(continued), "create_cwd": True,
        })
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["data"]["session"]["cwd"], os.path.realpath(str(continued)))
        self.assertTrue(continued.is_dir())
        self.assertEqual(self.wait_final(mgr, r2["data"]["new_session_id"])["status"], "done")


if __name__ == "__main__":
    unittest.main(verbosity=2)
