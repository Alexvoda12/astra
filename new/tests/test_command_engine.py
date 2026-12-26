#!/usr/bin/env python3
"""Тесты сопоставления офлайн-триггеров пользовательских команд Астры."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import command_engine as ce


class TriggerMatchingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.commands_path = Path(self.tmp.name) / "commands.json"
        self.commands_path.write_text(json.dumps({
            "version": 1,
            "commands": [
                {
                    "id": "cmd_evening",
                    "name": "Новая команда",
                    "enabled": True,
                    "nodes": [{
                        "id": "n_start",
                        "type": "start",
                        "config": {"phrases": "протокол уютный вечер"},
                    }],
                    "edges": [],
                    "triggers": ["протокол уютный вечер"],
                },
                {
                    "id": "cmd_slot",
                    "name": "Найти музыку",
                    "enabled": True,
                    "nodes": [{
                        "id": "n_start_slot",
                        "type": "start",
                        "config": {"phrases": "найди музыку {query}"},
                    }],
                    "edges": [],
                    "triggers": ["найди музыку {query}"],
                },
            ],
        }, ensure_ascii=False), encoding="utf-8")
        self.patch = mock.patch.object(ce, "COMMANDS_FILE", str(self.commands_path))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_stt_wake_remnant_and_over_80_percent_variants_match(self):
        for text in (
            "Астроп. Протокол уютный вечер.",
            "Протокол юной вечер.",
            "Протокол «Уютный вечер».",
            "Астра, протокол уютный вечер",
            "ПРОТОКОЛ УЮТНЫЙ ВЕЧЕР!",
            "Протокол, уютный, вечер",
            "Протокол уютный вечир.",
            "Протокол уюный вечер.",
            "  протокол   уютный   вечер  ",
            "Запусти протокол уютный вечер",
        ):
            with self.subTest(text=text):
                match = ce.match_command(text)
                self.assertIsNotNone(match)
                self.assertEqual(match["command"]["id"], "cmd_evening")

        fuzzy = ce.match_command("Протокол юной вечер.")
        self.assertTrue(fuzzy.get("fuzzy"))
        self.assertGreater(fuzzy.get("similarity", 0), 0.80)

    def test_similarity_threshold_is_strictly_more_than_80_percent(self):
        # 2 замены в 10-символьной строке дают ровно 80 % — этого мало.
        self.assertAlmostEqual(ce._phrase_similarity(
            "абвгдежзий", "абвгдежзкк"), 0.8, places=3)
        with mock.patch.object(ce, "load_commands", return_value=[{
            "id": "cmd_exact80", "name": "Тест", "enabled": True,
            "nodes": [{"id": "n", "type": "start",
                       "config": {"phrases": "абвгдежзий"}}],
        }]):
            self.assertIsNone(ce.match_command("абвгдежзкк"))
            self.assertIsNotNone(ce.match_command("абвгдежзик"))

    def test_unrelated_and_radically_different_phrases_do_not_match(self):
        for text in (
            "просто поговорим",
            "Протокол ужасный утро",
            "Протокол закрыть вечер",
            "не запускай протокол уютный вечер",
            "не протокол уютный вечер",
            "совсем другая команда",
        ):
            with self.subTest(text=text):
                self.assertIsNone(ce.match_command(text))

    def test_slot_triggers_keep_exact_matching(self):
        match = ce.match_command("найди музыку джаз")
        self.assertIsNotNone(match)
        self.assertEqual(match["command"]["id"], "cmd_slot")
        self.assertEqual(match["args"].get("query"), "джаз")
        self.assertIsNone(ce.match_command("найди музык джаз"))


if __name__ == "__main__":
    unittest.main()
