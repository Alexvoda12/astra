#!/usr/bin/env python3
"""Небольшой защитный слой JARVIS.

Модуль намеренно не зависит от voice.py: его можно тестировать отдельно и
подключать к пульту. Он не пытается «понять» shell до конца — это невозможно.
Задача скромнее: не дать ассистенту случайно выполнить заведомо разрушительную
команду, не дать прочитать файл с паролями и вычистить секреты из вывода.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

try:
    import astra_permissions as perm_mod
except ImportError:  # запуск из другого каталога
    _here = str(Path(__file__).resolve().parent)
    if _here not in sys.path:
        sys.path.insert(0, _here)
    import astra_permissions as perm_mod

HOME = Path.home()
SECRETS_FILE = HOME / ".jarvis_secrets.json"
SECRET_ENV = {
    "OLLAMA_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
    "HF_TOKEN", "HUGGINGFACE_TOKEN",
}

# Команды, которые не выполняются даже после «!confirm»: цена ошибки слишком
# высока, а сделать это голосом всё равно нельзя безопасно.
_BLOCK = [
    (r"\brm\s+-[^\s]*[rf][^\s]*\s+/(?:\s|$|\*)", "удаление корня"),
    (r"\brm\s+-[^\s]*[rf][^\s]*\s+~(?:/)?(?:\s|$|\*)", "удаление дома"),
    (r"\brm\s+-[^\s]*[rf][^\s]*\s+\$HOME(?:/)?(?:\s|$|\*)", "удаление дома"),
    (r"\brm\s+-[^\s]*[rf][^\s]*\s+/home/[^/\s]+/?(?:\s|$|\*)", "удаление домашнего каталога"),
    (r"\bmkfs(?:\.\w+)?\b", "форматирование раздела"),
    (r"\bwipefs\b", "стирание таблицы разделов"),
    (r"\bdd\b[^|;]*\bof\s*=\s*/dev/(?:sd|nvme|hd|mmcblk)", "запись на диск"),
    (r">\s*/dev/(?:sd|nvme|hd|mmcblk)", "запись на диск"),
    (r":\s*\(\s*\)\s*\{", "fork-бомба"),
    (r"\bkill(?:all)?\s+-9\s+-1\b", "убийство всех процессов"),
    (r"\bchmod\s+-R\s+777\s+/\s*$", "открытие прав на весь корень"),
    (r"\bchown\s+-R\s+\S+\s+/\s*$", "смена владельца всего корня"),
    (r"\b(?:curl|wget)\b[^|;]*\|\s*(?:ba|z|k)?sh\b",
     "выполнение скачанного кода"),
]

# Потенциально разрушительные, но иногда нужные команды: выполняются только
# после явного «да» и префикса «!confirm ».
_CONFIRM = [
    (r"\brm\s+-[a-z]*[rf]", "удаление файлов"),
    (r"\bfind\b[^|;]*\s-delete\b", "удаление найденных файлов"),
    (r"\btruncate\b", "обрезка файла"),
    (r"\bshred\b", "безвозвратное удаление"),
    (r"\bgit\s+(?:clean\s+-[a-z]*[fdx]|reset\s+--hard)\b",
     "потеря незакоммиченных изменений"),
    (r"\bgit\s+push\s+--force\b", "принудительная отправка"),
    (r"\b(?:mv|cp)\b[^|;]*\s+/(?:etc|usr|boot|opt|var)\b",
     "изменение системных каталогов"),
    (r"\bsystemctl\s+(?:stop|restart|disable|enable|mask|unmask|daemon-reload)\b",
     "изменение службы"),
    (r"\b(?:shutdown|poweroff|halt|reboot)\b", "управление питанием"),
    (r"\bsystemctl\s+(?:poweroff|reboot|halt|suspend|hibernate)\b",
     "управление питанием"),
    (r"\bservice\s+\S+\s+(?:stop|restart)\b", "изменение службы"),
    (r"\b(?:mount|umount|swapoff)\b", "монтирование/размонтирование"),
    (r"\b(?:iptables|nft|ufw)\b", "изменение сетевых правил"),
    (r"\b(?:pacman\s+-R|apt(?:-get)?\s+(?:remove|purge|autoremove)|"
     r"dnf\s+remove|zypper\s+(?:remove|rm)|apk\s+del)\b", "удаление пакета"),
    (r"\b(?:pip3?|npm|cargo)\s+(?:uninstall|remove)\b",
     "удаление библиотеки"),
    (r"\b(?:flatpak\s+uninstall|snap\s+remove)\b", "удаление приложения"),
    (r"\b(?:docker|podman)\s+(?:system\s+prune|rm|rmi|volume\s+rm|"
     r"network\s+rm)\b", "удаление контейнеров/образов"),
    (r"\b(?:kubectl\s+delete|helm\s+uninstall|terraform\s+destroy)\b",
     "удаление инфраструктуры"),
    (r"\b(?:crontab\s+-r|atrm)\b", "удаление заданий"),
    (r"\b(?:kill|pkill|killall)\s+(?!-0\b)", "завершение процессов"),
    (r"\b(?:chmod|chown)\s+-R\b", "рекурсивная смена прав/владельца"),
]

_BLOCK_RX = [(re.compile(rx, re.I), why) for rx, why in _BLOCK]
_CONFIRM_RX = [(re.compile(rx, re.I), why) for rx, why in _CONFIRM]


def is_secret_path(path: str | os.PathLike) -> bool:
    """Похож ли путь на файл с локальными секретами."""
    try:
        p = Path(path).expanduser()
        if p.resolve() == SECRETS_FILE.resolve():
            return True
    except Exception:                            # noqa: BLE001
        pass
    s = str(path).lower()
    return ("jarvis_secret" in s or "/.jarvis_secrets" in s
            or s.rstrip("/").endswith("/secrets.json"))


def get_astra_mode() -> str:
    """Текущий режим разрешений самой Астры (читается из файла на каждое действие)."""
    try:
        return perm_mod.get_astra_mode()
    except Exception:                            # noqa: BLE001
        return perm_mod.DEFAULT_MODE


def is_delete_command(command: str) -> bool:
    return perm_mod.is_delete_command(command)


def assess_command(command: str, mode: str | None = None) -> tuple[str, str]:
    """('block'|'confirm'|'ok', причина) для команды bash.

    mode=None сохраняет прежнее поведение «с вопросом» для прямых вызовов
    и тестов; voice.py передаёт текущий режим Астры явно.
    """
    cmd = (command or "").strip()
    effective = perm_mod.normalize_mode(mode, "ask") or "ask"
    if is_secret_path(cmd):
        return "block", "доступ к файлу секретов"
    for rx, why in _BLOCK_RX:
        if rx.search(cmd):
            return "block", why
    if effective == "deny_delete" and perm_mod.is_delete_command(cmd):
        return "block", "удаление запрещено режимом «Без удаления»"
    if effective == "allow_all":
        return "ok", ""
    if effective == "confirm_all":
        return "confirm", "режим «Всё с подтверждением»: подтвердите любое действие"
    for rx, why in _CONFIRM_RX:
        if rx.search(cmd):
            return "confirm", why
    return "ok", ""


def read_secrets() -> dict:
    try:
        data = json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:                            # noqa: BLE001
        return {}


def redact(text: str, extra: tuple[str, ...] = ()) -> str:
    """Убрать из текста значения секретов и похожие на ключи строки."""
    out = str(text or "")
    values = [str(v) for v in read_secrets().values() if v]
    values.extend(str(v) for v in extra if v)
    # самые длинные значения первыми, чтобы не оставить хвост
    for value in sorted(set(values), key=len, reverse=True):
        if len(value) >= 4:
            out = out.replace(value, "***")
    # на случай нестандартного ключа: длинные токены вида xxxxx.yyyyy
    out = re.sub(r"\b[A-Za-z0-9_-]{24,}\.[A-Za-z0-9_-]{8,}\b",
                 "***", out)
    return out


def clean_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Окружение для пользовательских команд без известных ключей."""
    src = dict(os.environ if env is None else env)
    for key in list(src):
        if key.upper() in SECRET_ENV:
            src.pop(key, None)
    return src


def secrets_health() -> tuple[bool, str]:
    """Проверка файла секретов без раскрытия содержимого."""
    if not SECRETS_FILE.is_file():
        return False, f"нет файла {SECRETS_FILE}"
    try:
        mode = SECRETS_FILE.stat().st_mode & 0o777
    except OSError as e:
        return False, f"не читается: {e}"
    if mode & 0o077:
        return False, f"права {mode:o}, нужно 600"
    data = read_secrets()
    if not any(str(v).strip() for v in data.values()):
        return False, "файл пуст"
    return True, f"есть, права {mode:o}"
