#!/usr/bin/env python3
"""Запуск JARVIS из ярлыка: читает ~/.jarvis_gui.json и запускает voice.py.

Если скрипт запущен без терминала (например, из меню приложений), он
сначала открывает терминал по умолчанию, а уже в нём — ассистента.
Если запущен внутри терминала, сразу переходит к voice.py.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HOME = Path.home()
sys.path.insert(0, str(HOME))

import jarvis_gui as gui


def _ensure_terminal() -> None:
    """Из ярлыка без TTY перезапустить себя в терминале по умолчанию."""
    if sys.stdin.isatty() and sys.stdout.isatty():
        return
    terminal = gui.default_terminal()
    if not terminal:
        raise SystemExit("не найден терминал: задайте $TERMINAL")
    argv = gui.terminal_argv(
        terminal, [sys.executable, str(Path(__file__).resolve())])
    os.chdir(HOME)
    os.execvp(argv[0], argv)


_ensure_terminal()
args = gui.build_launch_args(gui.load_profile())
os.chdir(HOME)
os.execvp(args[0], args)
