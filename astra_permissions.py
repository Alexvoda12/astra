#!/usr/bin/env python3
"""Общие режимы разрешений для Астры и внешних CLI-агентов.

Файл настроек: ~/.astra_permissions.json (можно переопределить
ASTRA_PERMISSIONS_FILE для тестов). Модуль не зависит от voice.py, поэтому
его используют и сервер Agent Manager, и защитный слой jarvis_guard.

Режимы:
  ask          — «С вопросом»: опасные действия и запросы разрешений ждут ответа.
  deny_delete  — «Без удаления»: обычные действия разрешены, удаление запрещено.
  confirm_all  — «Всё с подтверждением»: каждое действие требует подтверждения.
  allow_all    — «Разрешать всё»: полный доступ без подтверждений (опасно).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

MODE_ORDER = ("ask", "deny_delete", "confirm_all", "allow_all")
DEFAULT_MODE = "ask"
SETTINGS_VERSION = 1

MODE_DEFS = {
    "ask": {
        "id": "ask",
        "label": "С вопросом",
        "short": "спрашивать",
        "description": "Опасные действия и запросы разрешений ждут явного подтверждения.",
        "risk": "normal",
    },
    "deny_delete": {
        "id": "deny_delete",
        "label": "Без удаления",
        "short": "без удаления",
        "description": "Обычные действия разрешены, но удаление файлов и команд удаления запрещено.",
        "risk": "elevated",
    },
    "confirm_all": {
        "id": "confirm_all",
        "label": "Всё с подтверждением",
        "short": "подтверждать всё",
        "description": "Каждое действие или запрос разрешения требует подтверждения пользователя.",
        "risk": "safe",
    },
    "allow_all": {
        "id": "allow_all",
        "label": "Разрешать всё",
        "short": "разрешить всё",
        "description": "Полный доступ без подтверждений. Опасно: только по явной команде пользователя.",
        "risk": "danger",
    },
}

MODE_ALIASES = {
    "ask": (
        "ask", "спрашивать", "спрашивай", "с вопросом", "вопрос",
        "уточнять", "ask_mode", "по умолчанию",
    ),
    "deny_delete": (
        "deny_delete", "deny-delete", "no_delete", "no-delete", "без удаления",
        "не разрешать удаление", "не разрешать команду удаления",
        "запретить удаление", "запрет удаления", "без удаления файлов",
        "no delete", "delete denied",
    ),
    "confirm_all": (
        "confirm_all", "confirm-all", "всё с подтверждением",
        "все с подтверждением", "вообще всё с подтверждением",
        "подтверждать всё", "только с подтверждением", "спрашивать всё",
        "full confirm", "confirm everything",
    ),
    "allow_all": (
        "allow_all", "allow-all", "разрешать всё", "разрешить всё",
        "разрешение всё", "разрешение ему всё", "разреши ему всё",
        "разреши всё", "всё можно", "все можно", "полный доступ",
        "без подтверждений", "unrestricted", "yolo", "danger full access",
    ),
}

MODE_PROMPT_INSTRUCTIONS = {
    "deny_delete": (
        "Режим разрешений: БЕЗ УДАЛЕНИЯ. Запрещено удалять файлы и каталоги "
        "(rm, rmdir, del, unlink, find -delete, git clean, git reset --hard, "
        "truncate, shred, Remove-Item, удаление пакетов/контейнеров). Если для "
        "задачи нужно что-то удалить — остановись и объясни пользователю, что "
        "именно требуется удалить."
    ),
    "confirm_all": (
        "Режим разрешений: ВСЁ С ПОДТВЕРЖДЕНИЕМ. Перед каждым изменяющим "
        "действием (запись/изменение файлов, запуск команд, установка, "
        "сетевые изменения) сначала остановись, опиши действие и запроси "
        "подтверждение пользователя. Не выполняй действие без явного «да»."
    ),
}

# Команды, которые считаются удалением (для режима «Без удаления» и
# авто-отклонения запросов разрешений).
DELETE_COMMAND_PATTERNS = (
    r"(?i)(?:^|[;&|()\s])rm\s+(?:-[^\s]+\s+)*[^\s]",
    r"(?i)(?:^|[;&|()\s])rm\s",
    r"(?i)\brmdir\b",
    r"(?i)(?:^|[;&|()\s])rd\s+/s\b",
    r"(?i)(?:^|[;&|()\s])del\s+(?:/[a-z]\s+)*[^\s]",
    r"(?i)\berase\b",
    r"(?i)\bunlink\b",
    r"(?i)\bshred\b",
    r"(?i)\btruncate\b",
    r"(?i)\bfind\b[^|;]*\s-delete\b",
    r"(?i)\bgit\s+(?:clean\b|reset\s+--hard\b|rm\b)",
    r"(?i)\bRemove-Item\b",
    r"(?i)\b(?:shutil\.)?rmtree\b",
    r"(?i)\bos\.remove\b",
    r"(?i)\.unlink\s*\(",
    r"(?i)\b(?:pacman\s+-R|apt(?:-get)?\s+(?:remove|purge|autoremove)|"
    r"dnf\s+remove|zypper\s+(?:remove|rm)|apk\s+del)\b",
    r"(?i)\b(?:pip3?|npm|cargo)\s+(?:uninstall|remove)\b",
    r"(?i)\b(?:flatpak\s+uninstall|snap\s+remove)\b",
    r"(?i)\b(?:docker|podman)\s+(?:system\s+prune|rm|rmi|volume\s+rm|network\s+rm)\b",
    r"(?i)\b(?:kubectl\s+delete|helm\s+uninstall|terraform\s+destroy)\b",
)
_DELETE_COMMAND_RX = [re.compile(rx) for rx in DELETE_COMMAND_PATTERNS]

# Признаки запроса разрешения на удаление (учитывает tool/description/input).
_DELETE_REQUEST_RX = [
    re.compile(r"(?i)\b(?:rm|rmdir|unlink|shred|truncate|del|erase|remove_item|rmtree)\b"),
    re.compile(r"(?i)\b(?:delete|remove|destroy)[ _-]?(?:file|files|dir|directory|path|folder)?\b"),
    re.compile(r"(?i)\bfile[ _-]?(?:delete|remove)\b"),
    re.compile(r"(?i)\b(?:удал(?:ить|ение|ения|яй|и|яет|ять)|стереть|стирание)\b"),
    re.compile(r"(?i)\b(?:rm\s+-|find\b[^|;]*\s-delete|git\s+(?:clean|reset\s+--hard|rm))\b"),
    re.compile(r"(?i)\b(?:os\.remove|rmtree|unlink\s*\()\b"),
]
_DELETE_REQUEST_SEP_RX = [
    re.compile(r"(?i)\b(?:delete|remove|clean|purge|destroy|wipe|erase)\b"),
]

_SETTINGS_LOCK = threading.RLock()


def permissions_file() -> Path:
    raw = os.environ.get("ASTRA_PERMISSIONS_FILE")
    if raw and raw.strip():
        return Path(raw).expanduser()
    return Path.home() / ".astra_permissions.json"


def _norm(value) -> str:
    text = str(value if value is not None else "").strip().lower().replace("ё", "е")
    text = re.sub(r"\s+", " ", text)
    return text.strip(" .,!?;:«»\"'`")


def normalize_mode(value, default=None):
    """Вернуть канонический режим или default/None для неизвестного значения."""
    if value is None:
        return default
    if isinstance(value, dict):
        value = value.get("mode") or value.get("id")
    text = _norm(value)
    if not text:
        return default
    if text in MODE_DEFS:
        return text
    compact = re.sub(r"[\s_-]+", "_", text)
    if compact in MODE_DEFS:
        return compact
    for mode, aliases in MODE_ALIASES.items():
        for alias in aliases:
            if text == _norm(alias) or compact == re.sub(r"[\s_-]+", "_", _norm(alias)):
                return mode
    return default


def parse_mode_from_text(text):
    """Найти режим по естественной фразе (для подсказок/тестов)."""
    low = _norm(text)
    if not low:
        return None
    # Сначала длинные алиасы, чтобы «всё с подтверждением» не стало «вопросом».
    aliases = []
    for mode, values in MODE_ALIASES.items():
        for alias in values:
            aliases.append((len(_norm(alias)), _norm(alias), mode))
    for _ln, alias, mode in sorted(aliases, reverse=True):
        if alias and alias in low:
            return mode
    return None


def mode_info(mode) -> dict:
    m = normalize_mode(mode, DEFAULT_MODE) or DEFAULT_MODE
    return dict(MODE_DEFS[m])


def mode_label(mode) -> str:
    return mode_info(mode).get("label") or DEFAULT_MODE


def modes_info() -> list[dict]:
    return [dict(MODE_DEFS[m]) for m in MODE_ORDER]


def is_delete_command(command) -> bool:
    cmd = str(command or "").strip()
    if not cmd:
        return False
    return any(rx.search(cmd) for rx in _DELETE_COMMAND_RX)


def is_delete_request(tool="", description="", input_data=None) -> bool:
    parts = [str(tool or ""), str(description or "")]
    if input_data is not None:
        try:
            parts.append(json.dumps(input_data, ensure_ascii=False, default=str))
        except Exception:
            parts.append(str(input_data))
    raw = " ".join(parts).strip()
    if not raw:
        return False
    low = raw.lower().replace("ё", "е")
    if any(rx.search(low) for rx in _DELETE_REQUEST_RX):
        return True
    # Проверяем и вариант с дефисами/подчёркиваниями как разделителями
    # (delete_file, file-remove и т.п.).
    sep = re.sub(r"[_\-/]+", " ", low)
    if any(rx.search(sep) for rx in _DELETE_REQUEST_SEP_RX):
        # Слово remove/delete в описании разрешения почти всегда относится к
        # удалению; для безопасности считаем такой запрос опасным.
        return True
    return False


def _default_settings() -> dict:
    return {
        "version": SETTINGS_VERSION,
        "astra_mode": DEFAULT_MODE,
        "agents_default_mode": DEFAULT_MODE,
        "agents": {},
        "updated_at": 0.0,
    }


def _clean_settings(raw) -> dict:
    base = _default_settings()
    if not isinstance(raw, dict):
        return base
    amode = normalize_mode(raw.get("astra_mode"), None)
    if amode:
        base["astra_mode"] = amode
    dmode = normalize_mode(raw.get("agents_default_mode"), None)
    if dmode:
        base["agents_default_mode"] = dmode
    agents_raw = raw.get("agents")
    if isinstance(agents_raw, dict):
        for aid, item in agents_raw.items():
            key = str(aid or "").strip()
            if not key or len(key) > 80:
                continue
            val = item.get("mode") if isinstance(item, dict) else item
            mode = normalize_mode(val, None)
            if mode:
                base["agents"][key] = mode
    try:
        base["updated_at"] = float(raw.get("updated_at") or 0.0)
    except Exception:
        base["updated_at"] = 0.0
    return base


def load_settings() -> dict:
    path = permissions_file()
    try:
        with _SETTINGS_LOCK:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        return _clean_settings(raw)
    except Exception:
        return _default_settings()


def save_settings(settings: dict) -> dict:
    cleaned = _clean_settings(settings)
    cleaned["version"] = SETTINGS_VERSION
    cleaned["updated_at"] = time.time()
    path = permissions_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    tmp = str(path) + f".tmp.{os.getpid()}"
    with _SETTINGS_LOCK:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cleaned, fh, ensure_ascii=False, indent=1)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except Exception:
                pass
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, path)
    return cleaned


def get_astra_mode() -> str:
    return load_settings().get("astra_mode") or DEFAULT_MODE


def set_astra_mode(mode) -> str:
    m = normalize_mode(mode, None)
    if not m:
        raise ValueError(f"Неизвестный режим разрешений: {mode!r}")
    settings = load_settings()
    settings["astra_mode"] = m
    save_settings(settings)
    return m


def get_agents_default_mode() -> str:
    return load_settings().get("agents_default_mode") or DEFAULT_MODE


def set_agents_default_mode(mode) -> str:
    m = normalize_mode(mode, None)
    if not m:
        raise ValueError(f"Неизвестный режим разрешений: {mode!r}")
    settings = load_settings()
    settings["agents_default_mode"] = m
    save_settings(settings)
    return m


def get_agent_mode(agent_id, adapter_default=None) -> str:
    settings = load_settings()
    aid = str(agent_id or "").strip()
    mode = settings.get("agents", {}).get(aid)
    if mode:
        return mode
    mode = settings.get("agents_default_mode")
    if mode:
        return mode
    return normalize_mode(adapter_default, DEFAULT_MODE) or DEFAULT_MODE


def set_agent_mode(agent_id, mode=None, reset=False) -> str:
    aid = str(agent_id or "").strip()
    if not aid:
        raise ValueError("Не указан агент")
    settings = load_settings()
    if reset:
        settings.get("agents", {}).pop(aid, None)
        save_settings(settings)
        return get_agent_mode(aid)
    m = normalize_mode(mode, None)
    if not m:
        raise ValueError(f"Неизвестный режим разрешений: {mode!r}")
    settings.setdefault("agents", {})[aid] = m
    save_settings(settings)
    return m


def wrap_agent_prompt(prompt: str, mode) -> str:
    m = normalize_mode(mode, DEFAULT_MODE) or DEFAULT_MODE
    instruction = MODE_PROMPT_INSTRUCTIONS.get(m)
    if not instruction:
        return prompt
    return (f"[Режим разрешений Astra · {mode_label(m)}]\n"
            f"{instruction}\n\nЗадача:\n{prompt}")


def snapshot(agent_ids=()) -> dict:
    settings = load_settings()
    agents = {str(k): v for k, v in settings.get("agents", {}).items()}
    effective = {str(aid): get_agent_mode(aid) for aid in agent_ids}
    return {
        "version": SETTINGS_VERSION,
        "astra_mode": settings.get("astra_mode") or DEFAULT_MODE,
        "astra_label": mode_label(settings.get("astra_mode")),
        "agents_default_mode": settings.get("agents_default_mode") or DEFAULT_MODE,
        "agents_default_label": mode_label(settings.get("agents_default_mode")),
        "agents": agents,
        "effective_agents": effective,
        "modes": modes_info(),
        "updated_at": settings.get("updated_at") or 0.0,
    }
