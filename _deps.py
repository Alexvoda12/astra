#!/usr/bin/env python3
"""Общая установка зависимостей в изолированное окружение.

Системный Python (PEP 668) запрещает глобальные pip-установки,
поэтому все скрипты живут в ~/.venvs/tts. Если пакетов нет —
создаём venv, ставим их и перезапускаем текущий скрипт уже внутри venv.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

VENV = Path.home() / ".venvs" / "tts"


def ensure(deps: dict[str, str], script: str | None = None) -> None:
    """Проверить пакеты, при нехватке — поставить и перезапустить скрипт.

    deps: {имя_модуля: имя_пакета_для_pip}
    script: путь к текущему скрипту (передаётся как __file__) —
            он нужен для перезапуска внутри venv.
    """
    missing = [pkg for mod, pkg in deps.items()
               if importlib.util.find_spec(mod) is None]
    if not missing:
        return

    py = VENV / "bin" / "python"

    if VENV.exists():                       # venv есть, не хватает пакетов
        subprocess.run([py, "-m", "pip", "install", "-q", *missing], check=True)
    else:                                   # первый запуск
        print(f"Ставлю {', '.join(missing)} в {VENV} ...", file=sys.stderr)
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
        subprocess.run([py, "-m", "pip", "install", "-q",
                        *sorted(set(deps.values()))], check=True)

    if script and Path(sys.prefix) != VENV:
        target = str(Path(script).resolve())
        os.execv(str(py), [str(py), target, *sys.argv[1:]])
