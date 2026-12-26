#!/usr/bin/env python3
"""Проверки подсказок распознавателю речи (имена команд и ассистента)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

NEW_ROOT = Path(__file__).resolve().parent.parent
HOME_ROOT = NEW_ROOT.parent
for path in (str(NEW_ROOT), str(HOME_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

try:
    import voice  # noqa: E402
except Exception as _voice_import_error:  # noqa: BLE001
    voice = None
    VOICE_IMPORT_ERROR = _voice_import_error
else:
    VOICE_IMPORT_ERROR = None


@unittest.skipIf(voice is None, f"voice недоступен: {VOICE_IMPORT_ERROR}")
class VoiceSttHintTests(unittest.TestCase):
    class FakeEngine:
        def __init__(self, commands):
            self._commands = commands

        def load_commands(self):
            return self._commands

    def test_hotwords_include_assistant_and_command_names_and_triggers(self):
        engine = self.FakeEngine([
            {
                "enabled": True,
                "name": "Протокол вечер",
                "triggers": ["протокол уютный вечер"],
                "nodes": [{
                    "type": "start",
                    "config": {"phrases": "протокол уютный вечер\nнайди {query}"},
                }],
            },
            {
                "enabled": True,
                "name": "Музыка",
                "triggers": ["лучшая музыка"],
                "nodes": [{"type": "start", "config": {"phrases": "лучшая музыка"}}],
            },
            {
                "enabled": False,
                "name": "Выключенная команда",
                "triggers": ["не должна попасть"],
                "nodes": [],
            },
        ])
        cfg = SimpleNamespace(wake_words=["астра", "Astra"])
        with mock.patch.object(voice, "_user_commands_engine", return_value=engine):
            hints = voice.stt_hotwords(cfg)
        self.assertIsNotNone(hints)
        self.assertIn("Астра", hints)
        self.assertIn("Протокол вечер", hints)
        self.assertIn("протокол уютный вечер", hints)
        self.assertIn("Музыка", hints)
        self.assertIn("лучшая музыка", hints)
        self.assertNotIn("не должна попасть", hints)
        self.assertNotIn("Выключенная команда", hints)
        self.assertNotIn("{query}", hints)
        self.assertEqual(hints.count("Астра"), 1)

    def test_hotwords_empty_without_name_and_commands(self):
        cfg = SimpleNamespace(wake_words=[])
        with mock.patch.object(voice, "_user_commands_engine", return_value=None):
            self.assertIsNone(voice.stt_hotwords(cfg))

    def test_command_with_assistant_name_is_not_treated_as_hotword_echo(self):
        hints = "Астра, Протокол вечер, протокол уютный вечер"
        engine = mock.Mock()

        def match(text):
            if "протокол уютный вечер" in text.lower() and "протокол вечер" not in text.lower():
                return {"phrase": "протокол уютный вечер"}
            return None

        engine.match_command.side_effect = match
        with mock.patch.object(voice, "_user_commands_engine", return_value=engine):
            self.assertFalse(voice._is_context_echo(
                "Астра, протокол уютный вечер", hints))
            self.assertTrue(voice._is_context_echo(
                "Астра, Протокол вечер, протокол уютный вечер", hints))
            self.assertTrue(voice._is_context_echo(
                "Астра, Протокол вечер", hints))

    def test_transcribe_passes_hotwords_and_no_initial_prompt(self):
        cfg = SimpleNamespace(
            stt_engine="whisper", beam=5, stt_vad=False, lang="ru",
            fast=False, stt_fast_model="small",
        )
        audio = voice.np.zeros(int(voice.SAMPLE * 0.5), dtype=voice.np.float32)
        info = SimpleNamespace(language="ru", language_probability=0.99)
        calls = []

        def fake_decode(model, audio_, cfg_, **kwargs):
            calls.append(kwargs)
            return "открой стим", -0.2, info, False

        with mock.patch.object(voice, "stt_hotwords",
                               return_value="Астра, Протокол вечер, протокол уютный вечер"), \
                mock.patch.object(voice, "_whisper_decode", side_effect=fake_decode):
            out = voice.transcribe(object(), audio, cfg)
        self.assertEqual(out, "открой стим")
        self.assertTrue(calls)
        self.assertIsNone(calls[0]["prompt"])
        self.assertEqual(
            calls[0]["hotwords"],
            "Астра, Протокол вечер, протокол уютный вечер",
        )


if __name__ == "__main__":
    unittest.main()
