#!/usr/bin/env python3
"""Локальный движок пользовательских команд Астры.

Команды хранятся в ~/.astra_commands.json и выполняются полностью локально:
без облака и без обращения к LLM. Это же API используют редактор команд,
чат/голосовой ассистент (офлайн-триггеры) и инструмент run_command у ИИ.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher

_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)
import ai_providers  # noqa: E402  (прямые ИИ-провайдеры Астры)

COMMANDS_FILE = os.environ.get("ASTRA_COMMANDS_FILE") or os.path.expanduser("~/.astra_commands.json")
VERSION = 1
_lock = threading.RLock()
_MCP_INVOKER = None
_AGENT_TASK_INVOKER = None

NODE_TITLES = {
    "start": "Старт / Триггер",
    "end": "Конец",
    "notify": "Уведомление",
    "log": "Сообщение",
    "delay": "Пауза",
    "condition": "Условие",
    "repeat": "Повторить",
    "set_variable": "Переменная",
    "text_transform": "Преобразовать текст",
    "open_url": "Открыть ссылку",
    "open_app": "Открыть приложение",
    "close_app": "Закрыть окно",
    "focus_window": "Фокус на окне",
    "type_text": "Напечатать текст",
    "key_press": "Нажать клавиши",
    "run_shell": "Команда терминала",
    "run_command": "Вызвать команду",
    "clipboard": "Буфер обмена",
    "volume": "Громкость",
    "media": "Медиа",
    "brightness": "Яркость",
    "screenshot": "Скриншот",
    "workspace": "Рабочий стол",
    "system_action": "Системное действие",
    "system_time": "Системное время",
    "file_read": "Прочитать файл",
    "file_write": "Записать файл",
    "file_append": "Дописать файл",
    "http_request": "HTTP-запрос",
    "ai_prompt": "ИИ-запрос",
    "agent_task": "Дать задачу агенту",
}

ALLOWED_PORTS = {"out", "true", "false", "body", "done"}
_VAR_RE = re.compile(r"\{\{\s*([\w.-]+)((?:\s*\|[^{}]+)?)\s*\}\}")
_SLOT_PHRASE_RE = re.compile(r"\{([A-Za-z_][\w.-]*)\}")


# ── defaults ────────────────────────────────────────────────────────────────
def _node(nid, ntype, x, y, **config):
    return {"id": nid, "type": ntype, "x": x, "y": y, "config": config}


def _edge(src, port, dst):
    return {"id": f"e_{src}_{port}_{dst}", "from": src,
            "fromPort": port, "to": dst, "toPort": "in"}


def default_commands():
    """Стартовый набор: все команды настоящие и запускаются локально."""
    now = int(time.time())
    return [
        {
            "id": "cmd_youtube_search",
            "name": "Открыть YouTube и найти",
            "description": "Открывает поиск YouTube по фразе из команды.",
            "group": "Продуктивность",
            "enabled": True,
            "nodes": [
                _node("start", "start", 70, 190,
                      phrases="открой ютуб и найди {query}\nнайди на ютубе {query}\nоткрой youtube и найди {query}"),
                _node("url", "open_url", 340, 185,
                      url="https://www.youtube.com/results?search_query={{query|urlencode}}"),
                _node("log", "log", 610, 185,
                      text="Открываю поиск: {{query}}"),
                _node("notify", "notify", 870, 185,
                      title="YouTube", text="Открываю поиск: {{query}}"),
            ],
            "edges": [_edge("start", "out", "url"),
                      _edge("url", "out", "log"),
                      _edge("log", "out", "notify")],
            "createdAt": now, "updatedAt": now,
        },
        {
            "id": "cmd_meeting_notes",
            "name": "Заметки со встречи",
            "description": "Дописывает заметку в ~/Documents/Astra/notes.md.",
            "group": "Продуктивность",
            "enabled": True,
            "nodes": [
                _node("start", "start", 70, 180,
                      phrases="запиши заметку {text}\nзаметка {text}\nзаметки со встречи {text}"),
                _node("append", "file_append", 340, 170,
                      path="~/Documents/Astra/notes.md",
                      content="\n## {{date}} {{time}}\n{{text}}\n"),
                _node("log", "log", 590, 170, text="Записала"),
                _node("notify", "notify", 840, 170,
                      title="Заметка сохранена",
                      text="Заметка добавлена в notes.md"),
            ],
            "edges": [_edge("start", "out", "append"),
                      _edge("append", "out", "log"),
                      _edge("log", "out", "notify")],
            "createdAt": now, "updatedAt": now,
        },
        {
            "id": "cmd_focus_mode",
            "name": "Режим фокуса (25 мин)",
            "description": "Ставит медиа на паузу, убавляет громкость и показывает уведомление.",
            "group": "Фокус",
            "enabled": False,
            "nodes": [
                _node("start", "start", 70, 190,
                      phrases="режим фокуса\nвключи режим фокуса"),
                _node("pause", "media", 330, 110, action="pause"),
                _node("vol", "volume", 560, 185, action="set", value="25"),
                _node("log", "log", 790, 185,
                      text="Режим фокуса включён: медиа на паузе, громкость 25%."),
                _node("notify", "notify", 1040, 185,
                      title="Режим фокуса",
                      text="Медиа на паузе, громкость 25%."),
            ],
            "edges": [_edge("start", "out", "pause"),
                      _edge("pause", "out", "vol"),
                      _edge("vol", "out", "log"),
                      _edge("log", "out", "notify")],
            "createdAt": now, "updatedAt": now,
        },
        {
            "id": "cmd_hello",
            "name": "Поздороваться",
            "description": "Показывает приветствие Астры.",
            "group": "Без группы",
            "enabled": True,
            "nodes": [
                _node("start", "start", 80, 180,
                      phrases="поздоровайся\nпривет астра\nпоздоровайся астра"),
                _node("log", "log", 360, 180, text="Привет! Астра на связи."),
                _node("notify", "notify", 650, 180,
                      title="Астра", text="Привет! Астра на связи."),
            ],
            "edges": [_edge("start", "out", "log"),
                      _edge("log", "out", "notify")],
            "createdAt": now, "updatedAt": now,
        },
        {
            "id": "cmd_screenshot",
            "name": "Сделать скриншот",
            "description": "Сохраняет снимок экрана через grim в ~/Pictures/Astra.",
            "group": "Без группы",
            "enabled": False,
            "nodes": [
                _node("start", "start", 80, 180,
                      phrases="сделай скриншот\nсохрани скриншот"),
                _node("shot", "screenshot", 350, 180,
                      path="~/Pictures/Astra/screenshot-{{date}}-{{time}}.png"),
                _node("log", "log", 610, 180,
                      text="Скриншот сохранён: {{screenshot}}"),
                _node("notify", "notify", 880, 180,
                      title="Скриншот", text="Сохранён: {{screenshot}}"),
            ],
            "edges": [_edge("start", "out", "shot"),
                      _edge("shot", "out", "log"),
                      _edge("log", "out", "notify")],
            "createdAt": now, "updatedAt": now,
        },
    ]

# ── normalization / storage ────────────────────────────────────────────────
def _clean_str(value, limit=4000):
    return str(value if value is not None else "")[:limit]


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _trigger_list(raw):
    if isinstance(raw, str):
        items = raw.splitlines()
    elif isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        items = []
    out = []
    for item in items:
        phrase = " ".join(str(item).strip().split())[:240]
        if phrase and phrase not in out:
            out.append(phrase)
    return out


def normalize_command(raw):
    if not isinstance(raw, dict):
        return None
    cid = _clean_str(raw.get("id"), 80).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:-]+", cid or ""):
        cid = f"cmd_{int(time.time() * 1000):x}_{os.urandom(3).hex()}"
    name = " ".join(_clean_str(raw.get("name") or "Без названия", 140).split())
    name = name or "Без названия"
    group = " ".join(_clean_str(raw.get("group") or "Без группы", 80).split())
    group = group or "Без группы"
    nodes = []
    seen_nodes = set()
    for item in raw.get("nodes") or []:
        if not isinstance(item, dict):
            continue
        nid = _clean_str(item.get("id"), 80).strip()
        ntype = _clean_str(item.get("type"), 60).strip()
        if not nid or nid in seen_nodes or not ntype:
            continue
        seen_nodes.add(nid)
        cfg = item.get("config") if isinstance(item.get("config"), dict) else {}
        nodes.append({
            "id": nid,
            "type": ntype,
            "x": round(_num(item.get("x"), 60), 1),
            "y": round(_num(item.get("y"), 60), 1),
            "config": cfg,
        })
    edges = []
    used_ports = set()
    for item in raw.get("edges") or []:
        if not isinstance(item, dict):
            continue
        src = _clean_str(item.get("from"), 80).strip()
        dst = _clean_str(item.get("to"), 80).strip()
        port = _clean_str(item.get("fromPort") or "out", 20).strip()
        if port not in ALLOWED_PORTS:
            port = "out"
        if src not in seen_nodes or dst not in seen_nodes:
            continue
        if (src, port) in used_ports:
            continue
        used_ports.add((src, port))
        edges.append({
            "id": _clean_str(item.get("id"), 120) or f"e_{src}_{port}_{dst}",
            "from": src, "fromPort": port, "to": dst, "toPort": "in",
        })
    command = {
        "id": cid,
        "name": name,
        "description": _clean_str(raw.get("description") or "", 500),
        "group": group,
        "enabled": bool(raw.get("enabled", True)),
        "nodes": nodes,
        "edges": edges,
        "triggers": _triggers_from_nodes(nodes) or _trigger_list(raw.get("triggers")),
        "createdAt": int(_num(raw.get("createdAt"), time.time())),
        "updatedAt": int(_num(raw.get("updatedAt"), time.time())),
    }
    return command


def _triggers_from_nodes(nodes):
    out = []
    for node in nodes:
        if node.get("type") != "start":
            continue
        for phrase in _trigger_list((node.get("config") or {}).get("phrases")):
            if phrase not in out:
                out.append(phrase)
    return out


def _write_commands_locked(commands):
    data = {"version": VERSION, "commands": commands}
    tmp = COMMANDS_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, COMMANDS_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load_locked(seed=True):
    if not os.path.isfile(COMMANDS_FILE):
        commands = default_commands() if seed else []
        _write_commands_locked(commands)
        return commands
    try:
        with open(COMMANDS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return default_commands() if seed else []
    items = raw.get("commands") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        items = []
    commands = []
    seen = set()
    for item in items:
        cmd = normalize_command(item)
        if not cmd or cmd["id"] in seen:
            continue
        seen.add(cmd["id"])
        commands.append(cmd)
    return commands


def load_commands(seed=True):
    with _lock:
        return _load_locked(seed=seed)


def save_commands(commands):
    with _lock:
        clean = []
        seen = set()
        for raw in commands or []:
            cmd = normalize_command(raw)
            if not cmd or cmd["id"] in seen:
                continue
            seen.add(cmd["id"])
            clean.append(cmd)
        _write_commands_locked(clean)
        return clean


def upsert_command(raw):
    with _lock:
        commands = _load_locked()
        cmd = normalize_command(raw)
        if not cmd:
            return None
        cmd["updatedAt"] = int(time.time())
        found = False
        for i, item in enumerate(commands):
            if item["id"] == cmd["id"]:
                cmd["createdAt"] = item.get("createdAt") or cmd["createdAt"]
                commands[i] = cmd
                found = True
                break
        if not found:
            commands.append(cmd)
        _write_commands_locked(commands)
        return cmd


def delete_command(command_id):
    with _lock:
        commands = _load_locked()
        kept = [c for c in commands if c["id"] != command_id]
        if len(kept) == len(commands):
            return False
        _write_commands_locked(kept)
        return True


def import_commands(raw, mode="merge"):
    incoming = raw.get("commands") if isinstance(raw, dict) else raw
    if not isinstance(incoming, list):
        return None
    with _lock:
        clean_in = []
        for item in incoming:
            cmd = normalize_command(item)
            if cmd:
                clean_in.append(cmd)
        if mode == "replace":
            commands = clean_in
        else:
            commands = _load_locked()
            by_id = {c["id"]: i for i, c in enumerate(commands)}
            for cmd in clean_in:
                if cmd["id"] in by_id:
                    commands[by_id[cmd["id"]]] = cmd
                else:
                    by_id[cmd["id"]] = len(commands)
                    commands.append(cmd)
        _write_commands_locked(commands)
        return commands


def command_triggers(cmd):
    triggers = _triggers_from_nodes(cmd.get("nodes") or [])
    for phrase in _trigger_list(cmd.get("triggers")):
        if phrase not in triggers:
            triggers.append(phrase)
    return triggers


# ── глобальные триггеры: горячая клавиша, расписание, старт ────────────────
_HOTKEY_MODS = {
    "ctrl": "CTRL", "control": "CTRL", "ctl": "CTRL",
    "alt": "ALT", "option": "ALT", "opt": "ALT", "mod1": "ALT",
    "shift": "SHIFT",
    "super": "SUPER", "meta": "SUPER", "win": "SUPER", "windows": "SUPER",
    "cmd": "SUPER", "command": "SUPER", "mod4": "SUPER", "logo": "SUPER",
}
_HOTKEY_MOD_ORDER = ("SUPER", "CTRL", "ALT", "SHIFT")
_HOTKEY_KEYS = {
    "enter": "Return", "return": "Return",
    "esc": "Escape", "escape": "Escape",
    "space": "space", "spacebar": "space", " ": "space",
    "tab": "Tab", "backspace": "BackSpace", "bksp": "BackSpace",
    "delete": "Delete", "del": "Delete", "insert": "Insert", "ins": "Insert",
    "home": "Home", "end": "End",
    "pageup": "Page_Up", "pgup": "Page_Up", "prior": "Page_Up",
    "pagedown": "Page_Down", "pgdn": "Page_Down", "next": "Page_Down",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "arrowup": "Up", "arrowdown": "Down", "arrowleft": "Left", "arrowright": "Right",
    "print": "Print", "printscreen": "Print", "prtsc": "Print",
    "menu": "Menu", "apps": "Menu", "contextmenu": "Menu",
    "capslock": "Caps_Lock", "caps": "Caps_Lock",
    "numlock": "Num_Lock", "scrolllock": "Scroll_Lock", "pause": "Pause", "break": "Pause",
    "minus": "minus", "-": "minus",
    "equal": "equal", "=": "equal",
    "comma": "comma", ",": "comma",
    "period": "period", ".": "period",
    "slash": "slash", "/": "slash",
    "backslash": "backslash", "\\": "backslash",
    "semicolon": "semicolon", ";": "semicolon",
    "apostrophe": "apostrophe", "quote": "apostrophe", "'": "apostrophe",
    "grave": "grave", "backtick": "grave", "`": "grave",
    "bracketleft": "bracketleft", "[": "bracketleft",
    "bracketright": "bracketright", "]": "bracketright",
    "kp_add": "KP_Add", "kp_subtract": "KP_Subtract", "kp_multiply": "KP_Multiply",
    "kp_divide": "KP_Divide", "kp_enter": "KP_Enter", "kp_decimal": "KP_Decimal",
}
# Без модификатора нельзя вешать на одиночные печатные/редактирующие клавиши:
# такой глобальный бинд перехватил бы обычный ввод во всех программах.
_HOTKEY_UNSAFE_ALONE = re.compile(
    r"^[A-Za-z0-9]$|^(space|minus|equal|comma|period|slash|backslash|semicolon|"
    r"apostrophe|grave|bracketleft|bracketright|KP_[A-Za-z0-9]+|Escape|Return|Tab|"
    r"BackSpace|Delete|Insert|Home|End|Page_Up|Page_Down|Up|Down|Left|Right)$"
)


def normalize_hotkey(raw):
    """Приводит сочетание к формату Hyprland: «SUPER + CTRL + ALT + SHIFT + KEY».

    Возвращает "" для пустого или некорректного ввода.
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    parts = [p.strip() for p in text.split("+")]
    if any(not p for p in parts) or len(parts) > 5:
        return ""
    mods, key = [], ""
    for part in parts:
        low = part.lower()
        if low in _HOTKEY_MODS:
            mod = _HOTKEY_MODS[low]
            if mod not in mods:
                mods.append(mod)
            continue
        if key:
            return ""
        if low in _HOTKEY_KEYS:
            key = _HOTKEY_KEYS[low]
        elif re.fullmatch(r"[A-Za-z0-9_]+", part):
            key = part.upper() if len(part) == 1 and part.isalpha() else part
        else:
            return ""
    if not key:
        return ""
    if not mods and _HOTKEY_UNSAFE_ALONE.match(key):
        return ""
    ordered = [m for m in _HOTKEY_MOD_ORDER if m in mods]
    return " + ".join(ordered + [key])


def _trigger_nodes(cmd):
    for node in cmd.get("nodes") or []:
        if node.get("type") != "start":
            continue
        cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
        yield node, cfg


def _trigger_flag(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on", "да", "вкл")


def command_hotkeys():
    """[{"id","node","hotkey","name"}] — глобальные хоткеи включённых команд."""
    out, seen = [], set()
    for cmd in load_commands():
        if not cmd.get("enabled", True):
            continue
        for node, cfg in _trigger_nodes(cmd):
            hotkey = normalize_hotkey(cfg.get("hotkey"))
            if not hotkey or hotkey in seen:
                continue
            seen.add(hotkey)
            out.append({"id": cmd.get("id"), "node": node.get("id"),
                        "hotkey": hotkey, "name": cmd.get("name") or ""})
    return out


_TIME_HM_RE = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


def command_schedules():
    """[{"id","node","time","interval"}] — расписания включённых команд."""
    out = []
    for cmd in load_commands():
        if not cmd.get("enabled", True):
            continue
        for node, cfg in _trigger_nodes(cmd):
            raw_time = str(cfg.get("schedule_time") or "").strip()
            time_hm = ""
            if raw_time and _TIME_HM_RE.match(raw_time):
                hh, mm = raw_time.split(":")
                time_hm = f"{int(hh):02d}:{mm}"
            try:
                interval = int(float(str(cfg.get("schedule_interval") or "0").replace(",", ".")))
            except (TypeError, ValueError):
                interval = 0
            interval = max(0, min(interval, 1440))
            if time_hm or interval:
                out.append({"id": cmd.get("id"), "node": node.get("id"),
                            "time": time_hm, "interval": interval})
    return out


def command_startups():
    """[{"id","node"}] — команды, которые запускаются при старте Астры."""
    out = []
    for cmd in load_commands():
        if not cmd.get("enabled", True):
            continue
        for node, cfg in _trigger_nodes(cmd):
            if _trigger_flag(cfg.get("startup")):
                out.append({"id": cmd.get("id"), "node": node.get("id")})
    return out


# ── triggers ────────────────────────────────────────────────────────────────
def _norm(text):
    text = str(text or "").lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def _phrase_pattern(phrase):
    """Шаблон триггера: {query} ловит произвольный фрагмент речи/текста."""
    slots = []

    def mark(match):
        slots.append(match.group(1))
        return f" __slot_{len(slots) - 1}__ "

    marked = _SLOT_PHRASE_RE.sub(mark, str(phrase or ""))
    tokens = _norm(marked).split()
    if not tokens:
        return None, []
    parts = []
    used_names = set()
    for token in tokens:
        m = re.fullmatch(r"__slot_(\d+)__", token)
        if m:
            name = slots[int(m.group(1))]
            if not re.fullmatch(r"[A-Za-z_][\w.-]*", name or "") or name in used_names:
                base = "arg"
                idx = len(used_names) + 1
                while f"{base}{idx}" in used_names:
                    idx += 1
                name = f"{base}{idx}"
            used_names.add(name)
            parts.append(f"(?P<{name}>.*?)")
        else:
            parts.append(re.escape(token))
    pattern = r"^" + r"\s+".join(parts) + r"$"
    try:
        return re.compile(pattern, re.UNICODE), slots
    except re.error:
        return None, []


def _norm_map(raw):
    """Нормализовать текст и запомнить, где каждый символ был в исходнике."""
    lowered = str(raw or "").lower().replace("ё", "е")
    chars = []
    mapping = []
    for match in re.finditer(r"\w+", lowered, flags=re.UNICODE):
        if chars:
            chars.append(" ")
            mapping.append(None)
        start = match.start()
        for offset, ch in enumerate(match.group(0)):
            chars.append(ch)
            mapping.append(start + offset)
    return "".join(chars), mapping


_WAKE_PREFIX_RE = re.compile(
    r"^(?:(?:астра|астроп|астрап|астро|астру|астры|астре|астрой|астр|"
    r"astra|джарвис|jarvis|пожалуйста|слушай(?:те)?)[\s,!.:;-]+)+",
    flags=re.I,
)


def _text_variants(text):
    """[(нормализованный текст, карта индексов в исходный текст)]."""
    raw = str(text or "")
    out = []
    seen = set()

    def add(piece, offset):
        norm, mapping = _norm_map(piece)
        if norm and norm not in seen:
            seen.add(norm)
            out.append((norm, [idx + offset if idx is not None else None for idx in mapping]))

    add(raw, 0)
    stripped = raw.strip()
    lead = raw.find(stripped) if stripped else 0
    # STT иногда склеивает имя пробуждения с первым словом команды:
    # «Астра! Протоку!» → «Астроп. Протокол …». Срезаем такие варианты имени,
    # чтобы команда срабатывала с первого раза.
    match = _WAKE_PREFIX_RE.match(stripped)
    if match:
        add(stripped[match.end():], lead + match.end())
    return out


def _raw_slot(raw_text, mapping, start, end):
    """Вырезать значение слота из исходного текста с сохранением регистра."""
    indexes = [mapping[i] for i in range(start, min(end, len(mapping)))
               if mapping[i] is not None]
    if not indexes:
        return ""
    return raw_text[indexes[0]:indexes[-1] + 1].strip()


PHRASE_MATCH_THRESHOLD = 0.80
_NEGATION_TOKENS = {"не", "нет", "ни", "отмена", "отмени", "отменить", "стоп"}


def _phrase_similarity(trigger_norm, variant_norm):
    """Доля совпадения двух нормализованных фраз (0..1)."""
    if not trigger_norm or not variant_norm:
        return 0.0
    if trigger_norm == variant_norm:
        return 1.0
    return SequenceMatcher(None, trigger_norm, variant_norm).ratio()


def _has_extra_negation(trigger_norm, variant_norm):
    """Не даём похожей фразе с «не/нет/отмена» запустить команду."""
    trigger_tokens = set(trigger_norm.split())
    variant_tokens = set(variant_norm.split())
    return bool((variant_tokens - trigger_tokens) & _NEGATION_TOKENS)


def match_command(text):
    """Найти включённую команду по офлайн-триггеру или прямому названию."""
    variants = _text_variants(text)
    if not variants:
        return None
    best = None
    for cmd in load_commands():
        if not cmd.get("enabled", True):
            continue
        starts = [n for n in cmd.get("nodes") or [] if n.get("type") == "start"]
        for start in starts:
            for phrase in _trigger_list((start.get("config") or {}).get("phrases")):
                rx, _slots = _phrase_pattern(phrase)
                if not rx:
                    continue
                for variant, variant_map in variants:
                    m = rx.fullmatch(variant)
                    if not m:
                        continue
                    args = {
                        k: _raw_slot(str(text or ""), variant_map, m.start(k), m.end(k))
                        for k in m.groupdict()
                    }
                    literal = len(_norm(_SLOT_PHRASE_RE.sub(" ", phrase)))
                    score = (literal, len(args))
                    candidate = {
                        "command": cmd,
                        "start_node_id": start.get("id"),
                        "args": args,
                        "phrase": phrase,
                        "score": score,
                    }
                    if best is None or score > best["score"]:
                        best = candidate
                    break
    if best:
        return best

    # Нечёткое совпадение — только если точного нет ни у одной команды.
    # Сравниваем нормализованные фразы целиком: регистр, пунктуация,
    # кавычки и лишние пробелы уже не влияют, а при одной-двух неверных
    # буквах сходство обычно остаётся выше 80 %.
    fuzzy_best = None
    for cmd in load_commands():
        if not cmd.get("enabled", True):
            continue
        starts = [n for n in cmd.get("nodes") or [] if n.get("type") == "start"]
        for start in starts:
            for phrase in _trigger_list((start.get("config") or {}).get("phrases")):
                if _SLOT_PHRASE_RE.search(str(phrase or "")):
                    continue
                trigger_norm = _norm(phrase)
                if not trigger_norm:
                    continue
                literal = len(_norm(_SLOT_PHRASE_RE.sub(" ", phrase)))
                for variant, _variant_map in variants:
                    if variant == trigger_norm:
                        continue
                    similarity = _phrase_similarity(trigger_norm, variant)
                    if similarity <= PHRASE_MATCH_THRESHOLD:
                        continue
                    if _has_extra_negation(trigger_norm, variant):
                        continue
                    score = (literal, similarity)
                    if fuzzy_best is not None and score <= fuzzy_best["fuzzy_score"]:
                        continue
                    fuzzy_best = {
                        "command": cmd,
                        "start_node_id": start.get("id"),
                        "args": {},
                        "phrase": phrase,
                        "score": score,
                        "fuzzy": True,
                        "similarity": round(similarity, 4),
                        "fuzzy_score": score,
                    }
    if fuzzy_best:
        fuzzy_best.pop("fuzzy_score", None)
        return fuzzy_best
    # Прямое обращение по имени: «запусти команду X» или просто «X».
    name_norm = {}
    for cmd in load_commands():
        if not cmd.get("enabled", True):
            continue
        nn = _norm(cmd.get("name"))
        if nn:
            name_norm.setdefault(nn, cmd)
    for variant, _variant_map in variants:
        m = re.match(r"^(?:запусти|выполни|вызови)\s+команду\s+(.+)$", variant)
        target = m.group(1).strip() if m else variant
        cmd = name_norm.get(target)
        if cmd:
            starts = [n for n in cmd.get("nodes") or [] if n.get("type") == "start"]
            return {
                "command": cmd,
                "start_node_id": starts[0]["id"] if starts else None,
                "args": {},
                "phrase": cmd.get("name") or "",
                "score": (len(target), 0),
            }
    return None


# ── template / conditions ──────────────────────────────────────────────────
def render_template(value, variables):
    text = str(value if value is not None else "")
    for _ in range(3):
        changed = False

        def repl(match):
            nonlocal changed
            changed = True
            name = match.group(1)
            filters = match.group(2) or ""
            val = variables.get(name)
            if val is None:
                val = ""
            if isinstance(val, (dict, list)):
                val = json.dumps(val, ensure_ascii=False)
            val = str(val)
            for flt in filters.split("|")[1:]:
                flt = flt.strip()
                low = flt.lower()
                if low == "urlencode":
                    val = urllib.parse.quote(val, safe="")
                elif low == "upper":
                    val = val.upper()
                elif low == "lower":
                    val = val.lower()
                elif low == "trim":
                    val = val.strip()
                elif low == "json":
                    val = json.dumps(val, ensure_ascii=False)
                elif low.startswith("default:"):
                    if not val:
                        val = flt.split(":", 1)[1]
                elif low.startswith("slice:") or low.startswith("limit:"):
                    try:
                        n = int(flt.split(":", 1)[1])
                        val = val[:max(0, n)]
                    except ValueError:
                        pass
            return val

        text = _VAR_RE.sub(repl, text)
        if not changed:
            break
    return text


_WEEKDAYS_RU = (
    "Понедельник", "Вторник", "Среда", "Четверг",
    "Пятница", "Суббота", "Воскресенье",
)
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_TIME_FORMATS = {
    "%H:%M:%S", "%H:%M", "%d.%m.%Y %H:%M:%S",
    "%Y-%m-%d", "%d.%m.%Y", "%H:%M %d.%m.%Y", "unix",
}


def _now_tuple():
    return time.localtime()


def _time_helper_vars(now=None):
    now = now or _now_tuple()
    hour, minute = now.tm_hour, now.tm_min
    if 5 <= hour < 12:
        period = "утро"
    elif 12 <= hour < 17:
        period = "день"
    elif 17 <= hour < 23:
        period = "вечер"
    else:
        period = "ночь"
    return {
        "time_hour": str(hour),
        "time_minute": str(minute),
        "time_second": str(now.tm_sec),
        "time_minutes": str(hour * 60 + minute),
        "time_seconds": str(hour * 3600 + minute * 60 + now.tm_sec),
        "time_weekday": str(now.tm_wday + 1),
        "time_weekday_name": _WEEKDAYS_RU[now.tm_wday],
        "time_date": time.strftime("%Y-%m-%d", now),
        "time_timestamp": str(int(time.mktime(now))),
        "time_period": period,
    }


def _base_vars(extra=None):
    now = _now_tuple()
    helpers = _time_helper_vars(now)
    out = {
        "now": time.strftime("%d.%m.%Y %H:%M:%S", now),
        "date": helpers["time_date"],
        "time": time.strftime("%H:%M:%S", now),
        "timestamp": helpers["time_timestamp"],
        "home": os.path.expanduser("~"),
    }
    out.update(helpers)
    if extra:
        out.update({str(k): v for k, v in extra.items()})
    return out


def _truthy(value):
    return str(value).strip().lower() not in {"", "0", "false", "нет", "no", "off", "ложь", "nil", "null"}


def _to_float(value):
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _to_time_seconds(value):
    match = _TIME_RE.match(str(value).strip())
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    second = int(match.group(3) or 0)
    if hour > 23 or minute > 59 or second > 59:
        return None
    return hour * 3600 + minute * 60 + second


def eval_condition(cfg, render):
    left = render("left")
    right = render("right")
    op = str(cfg.get("op") or "equals").strip().lower()
    if op in {"empty", "пусто"}:
        ok = left.strip() == ""
    elif op in {"not_empty", "не_пусто"}:
        ok = left.strip() != ""
    elif op in {"truthy", "истина"}:
        ok = _truthy(left)
    elif op in {"equals", "equal", "==", "=", "eq", "равно"}:
        ok = left == right
    elif op in {"not_equals", "!=", "ne", "не_равно"}:
        ok = left != right
    elif op in {"contains", "включает", "содержит"}:
        ok = right in left
    elif op in {"not_contains", "не_содержит"}:
        ok = right not in left
    elif op in {"starts_with", "начинается"}:
        ok = left.startswith(right)
    elif op in {"ends_with", "заканчивается"}:
        ok = left.endswith(right)
    elif op in {"matches", "regex", "regexp"}:
        try:
            ok = re.search(right, left) is not None
        except re.error:
            ok = False
    elif op in {"gt", ">", "больше", "gte", ">=", "lt", "<", "меньше", "lte", "<="}:
        ln, rn = _to_float(left), _to_float(right)
        if ln is not None and rn is not None:
            a, b = ln, rn
        else:
            lt, rt = _to_time_seconds(left), _to_time_seconds(right)
            if lt is not None and rt is not None:
                a, b = lt, rt
            else:
                a, b = left, right
        if op in {"gt", ">", "больше"}:
            ok = a > b
        elif op in {"gte", ">="}:
            ok = a >= b
        elif op in {"lt", "<", "меньше"}:
            ok = a < b
        else:
            ok = a <= b
    else:
        ok = left == right
    return bool(ok), left, right


# ── OS / desktop helpers ───────────────────────────────────────────────────
def _env():
    env = os.environ.copy()
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


def _run(args, timeout=15, input_text=None, cwd=None):
    return subprocess.run(
        args, input=input_text, capture_output=True, text=True,
        timeout=timeout, cwd=cwd, env=_env(),
    )


def _check(out, message=""):
    if out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip()
        raise RuntimeError((message + (": " if message else "") + (detail or f"код {out.returncode}"))[:600])
    return out.stdout.strip()


_SYSTEM_ACTIONS = {
    "lock": {
        "message": "Экран блокируется",
        "command": ["loginctl", "lock-session"],
    },
    "suspend": {
        "message": "Перевожу компьютер в спящий режим",
        "command": ["systemctl", "--no-block", "suspend"],
    },
    "hibernate": {
        "message": "Перевожу компьютер в режим гибернации",
        "command": ["systemctl", "--no-block", "hibernate"],
    },
    "shutdown": {
        "message": "Выключаю компьютер",
        "command": ["systemctl", "--no-block", "poweroff"],
        "fallback": ["shutdown", "-P", "now"],
    },
    "reboot": {
        "message": "Перезагружаю компьютер",
        "command": ["systemctl", "--no-block", "reboot"],
        "fallback": ["shutdown", "-r", "now"],
    },
    "logout": {
        "message": "Выхожу из сеанса",
        "command": ["hyprctl", "dispatch", "exit"],
    },
}


def _system_action_spec(action):
    spec = _SYSTEM_ACTIONS.get(action)
    if not spec:
        raise RuntimeError(f"неизвестное системное действие: {action}")
    spec = dict(spec)
    if action == "logout":
        session_id = str(os.environ.get("XDG_SESSION_ID") or "").strip()
        if not session_id:
            user = str(os.environ.get("USER") or os.environ.get("LOGNAME") or "").strip()
            if user:
                try:
                    out = _run(["loginctl", "show-user", user, "--value", "-p", "Display"], timeout=4)
                    if out.returncode == 0:
                        session_id = (out.stdout or "").strip().splitlines()[0].strip()
                except Exception:
                    session_id = ""
        if session_id:
            spec["fallback"] = ["loginctl", "terminate-session", session_id]
    return spec


def _spawn_detached_chain(command, fallback=None, delay=0.0):
    """Запустить системную команду в фоне, при необходимости отложенно."""
    chain = " ".join(shlex.quote(str(part)) for part in command)
    if fallback:
        chain += " || " + " ".join(shlex.quote(str(part)) for part in fallback)
    if delay > 0:
        script = f"sleep {delay:g}; {chain}"
    else:
        script = chain
    return subprocess.Popen(
        ["bash", "-lc", script],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=_env(), start_new_session=True,
    )


def _hibernate_supported():
    try:
        with open("/sys/power/state", encoding="ascii") as f:
            return "disk" in f.read().split()
    except OSError:
        return True


def _clip(text, limit=4000):
    text = str(text if text is not None else "")
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n… (ещё {len(text) - limit} симв.)"


def _hypr_clients():
    out = _run(["hyprctl", "clients", "-j"], timeout=6)
    data = json.loads(_check(out, "hyprctl clients"))
    return data if isinstance(data, list) else []


def _match_window(query):
    needle = str(query or "").strip().lower()
    if not needle:
        raise RuntimeError("не указано окно")
    for client in _hypr_clients():
        hay = " ".join(str(client.get(k) or "") for k in ("class", "initialClass", "title", "initialTitle")).lower()
        if needle in hay:
            return client
    raise RuntimeError(f"окно «{query}» не найдено")


def _resolve_app(app):
    app = str(app or "").strip()
    aliases = {
        "браузер": "google-chrome-stable",
        "хром": "google-chrome-stable",
        "chrome": "google-chrome-stable",
        "терминал": "foot",
        "проводник": "thunar",
        "файлы": "thunar",
        "калькулятор": "gnome-calculator",
        "телеграм": "telegram-desktop",
        "блокнот": "gnome-text-editor",
    }
    return aliases.get(app.lower(), app)


def set_mcp_invoker(invoker):
    """Подключить вызов MCP из веб-сервера Астры (или сбросить его)."""
    global _MCP_INVOKER
    _MCP_INVOKER = invoker if callable(invoker) else None


def _mcp_call(service, tool, arguments):
    """Вызвать инструмент MCP-сервиса напрямую или через локальный API Астры."""
    if callable(_MCP_INVOKER):
        result = _MCP_INVOKER(service, tool, arguments)
    else:
        # Движок также загружается голосовым процессом отдельно от сервера.
        # В этом случае идём в локальный API, чтобы не поднимать второй runtime.
        base = os.environ.get("ASTRA_SERVER_URL", "http://127.0.0.1:8899").rstrip("/")
        payload = json.dumps({
            "service": service, "tool": tool, "arguments": arguments,
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            base + "/api/mcp/tool", data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"}, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                result = json.loads(resp.read(2_000_000).decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read(200_000).decode("utf-8", "replace")
                parsed = json.loads(body)
                if isinstance(parsed, dict) and parsed.get("error"):
                    body = str(parsed["error"])
            except Exception:
                pass
            raise RuntimeError(f"MCP-сервис недоступен (HTTP {exc.code}): {_clip(body, 300)}") from None
        except Exception as exc:
            raise RuntimeError(f"сервер Астры недоступен для MCP-блока: {exc}") from None
    if not isinstance(result, dict):
        raise RuntimeError("MCP-вызов вернул неожиданный ответ")
    if not result.get("ok"):
        raise RuntimeError(str(result.get("error") or "MCP-вызов не выполнен"))
    return str(result.get("text") or "")


def set_agent_task_invoker(invoker):
    """Подключить запуск задачи Agent Manager из веб-сервера Астры."""
    global _AGENT_TASK_INVOKER
    _AGENT_TASK_INVOKER = invoker if callable(invoker) else None


def _start_agent_task(payload):
    """Запустить задачу внешнему CLI-агенту через Agent Manager."""
    data = dict(payload or {})
    if callable(_AGENT_TASK_INVOKER):
        result = _AGENT_TASK_INVOKER(data)
    else:
        # Движок также загружается голосовым процессом отдельно от сервера.
        # В этом случае идём в локальный API, чтобы сессия жила в общем manager.
        base = os.environ.get("ASTRA_SERVER_URL", "http://127.0.0.1:8899").rstrip("/")
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            base + "/api/agents/sessions", data=body,
            headers={"Content-Type": "application/json; charset=utf-8"}, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read(2_000_000).decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            detail = ""
            parsed_error = ""
            try:
                detail = exc.read(200_000).decode("utf-8", "replace")
                parsed = json.loads(detail)
                if isinstance(parsed, dict) and parsed.get("error"):
                    parsed_error = str(parsed["error"])
            except Exception:
                pass
            if parsed_error:
                raise RuntimeError(parsed_error) from None
            raise RuntimeError(
                f"Agent Manager недоступен (HTTP {exc.code}): {_clip(detail, 300)}"
            ) from None
        except Exception as exc:
            raise RuntimeError(f"сервер Астры недоступен для запуска агента: {exc}") from None
    if not isinstance(result, dict):
        raise RuntimeError("Agent Manager вернул неожиданный ответ")
    if not result.get("ok"):
        raise RuntimeError(str(result.get("error") or "не удалось запустить агента"))
    session = result.get("session")
    if not isinstance(session, dict) or not session.get("id"):
        raise RuntimeError("Agent Manager не вернул сессию агента")
    return result


def _node_title(node):
    ntype = str(node.get("type") or "")
    if ntype in NODE_TITLES:
        return NODE_TITLES[ntype]
    if ntype.startswith("mcp_"):
        cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
        name = str(cfg.get("serviceName") or "").strip()
        if not name:
            service = str(cfg.get("service") or "").strip()
            name = "Свой MCP" if service.startswith("custom-") else (service or "MCP")
        tool = str(cfg.get("tool") or "").strip()
        return f"{name} · {tool}" if tool else f"{name} (MCP)"
    return ntype


# ── node execution ──────────────────────────────────────────────────────────
def _exec_node(node, state):
    ntype = node.get("type") or ""
    cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
    vars_ = state["vars"]

    def render(key, default=""):
        return render_template(cfg.get(key, default), vars_)

    if ntype == "start":
        return {"port": "out", "output": "Запуск"}

    if ntype == "end":
        note = render("note").strip()
        if note:
            state["messages"].append(note)
            state["last_message"] = note
        return {"port": None, "stop": True, "output": note or "Команда завершена"}

    if ntype == "log":
        text = render("text").strip()
        if text:
            state["messages"].append(text)
            state["last_message"] = text
        return {"port": "out", "output": text or "Сообщение пустое"}

    if ntype == "notify":
        title = render("title").strip() or "Астра"
        text = render("text").strip()
        if not text:
            text = title
        out = _run(["notify-send", "-a", "Astra", title, text], timeout=10)
        _check(out, "notify-send")
        # Системное уведомление не является сообщением в чат: в ответ
        # попадают только блоки «Сообщение» и «Конец».
        return {"port": "out", "output": f"Уведомление отправлено: {title}"}

    if ntype == "open_url":
        url = render("url").strip()
        if not url:
            raise RuntimeError("не указана ссылка")
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url) and not url.startswith("mailto:"):
            if "." in url or url.startswith("localhost"):
                url = "https://" + url
        proc = subprocess.Popen(
            ["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=_env(), start_new_session=True,
        )
        time.sleep(0.18)
        rc = proc.poll()
        if rc not in (None, 0):
            raise RuntimeError(f"xdg-open вернул код {rc}")
        state["last_message"] = f"Открыто: {url}"
        return {"port": "out", "output": url}

    if ntype == "open_app":
        app = _resolve_app(render("app"))
        if not app:
            raise RuntimeError("не указано приложение")
        out = _run(["hyprctl", "dispatch", "exec", app], timeout=8)
        if out.returncode != 0:
            proc = subprocess.Popen(
                ["sh", "-lc", app], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=_env(), start_new_session=True,
            )
            time.sleep(0.15)
            if proc.poll() not in (None, 0):
                raise RuntimeError(f"не удалось запустить «{app}»")
        state["last_message"] = f"Открываю: {app}"
        return {"port": "out", "output": app}

    if ntype in {"close_app", "focus_window"}:
        query = render("app" if ntype == "close_app" else "window").strip()
        client = _match_window(query)
        address = client.get("address") or ""
        action = "closewindow" if ntype == "close_app" else "focuswindow"
        out = _run(["hyprctl", "dispatch", action, address], timeout=6)
        _check(out, f"hyprctl {action}")
        title = client.get("title") or client.get("class") or query
        msg = f"Закрыто окно: {title}" if ntype == "close_app" else f"Фокус на окне: {title}"
        state["last_message"] = msg
        return {"port": "out", "output": msg}

    if ntype == "type_text":
        text = render("text")
        if not text:
            raise RuntimeError("не указан текст")
        out = _run(["wtype", "--", text], timeout=20)
        _check(out, "wtype")
        state["last_message"] = "Текст введён"
        return {"port": "out", "output": _clip(text, 300)}

    if ntype == "key_press":
        keys = render("keys").strip()
        if not keys:
            raise RuntimeError("не указаны клавиши")
        parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
        key = parts[-1]
        mods = parts[:-1]
        key_map = {
            "enter": "Return", "return": "Return", "tab": "Tab",
            "esc": "Escape", "escape": "Escape", "space": "space",
            "backspace": "BackSpace", "delete": "Delete", "del": "Delete",
            "up": "Up", "down": "Down", "left": "Left", "right": "Right",
            "home": "Home", "end": "End", "pageup": "Page_Up",
            "pagedown": "Page_Down", "insert": "Insert",
        }
        key = key_map.get(key, key)
        mod_map = {
            "ctrl": "ctrl", "control": "ctrl", "shift": "shift",
            "alt": "alt", "super": "logo", "win": "logo",
            "meta": "logo", "logo": "logo",
        }
        args = ["wtype"]
        used_mods = []
        for mod in mods:
            mapped = mod_map.get(mod)
            if mapped:
                args += ["-M", mapped]
                used_mods.append(mapped)
        args += ["-k", key]
        for mapped in reversed(used_mods):
            args += ["-m", mapped]
        out = _run(args, timeout=12)
        _check(out, "wtype")
        state["last_message"] = f"Нажато: {keys}"
        return {"port": "out", "output": keys}

    if ntype == "run_shell":
        command = render("command").strip()
        if not command:
            raise RuntimeError("пустая команда терминала")
        cwd = os.path.expanduser(render("cwd").strip()) or None
        if cwd and not os.path.isdir(cwd):
            raise RuntimeError(f"папка не найдена: {cwd}")
        timeout = min(300.0, max(0.5, _num(render("timeout"), 20)))
        out = subprocess.run(
            ["bash", "-lc", command], capture_output=True, text=True,
            timeout=timeout, cwd=cwd, env=_env(),
        )
        vars_["stdout"] = out.stdout
        vars_["stderr"] = out.stderr
        vars_["exit_code"] = str(out.returncode)
        if out.returncode != 0:
            detail = (out.stderr or out.stdout or "").strip()
            raise RuntimeError(f"код {out.returncode}: {_clip(detail, 500)}")
        text = out.stdout.strip()
        state["last_message"] = text or "Команда выполнена"
        return {"port": "out", "output": _clip(text or "ok")}

    if ntype == "delay":
        seconds = min(300.0, max(0.0, _num(render("seconds"), 1)))
        time.sleep(seconds)
        return {"port": "out", "output": f"Пауза {seconds:g} с"}

    if ntype == "set_variable":
        name = render("name").strip()
        if not re.fullmatch(r"[A-Za-z_][\w.-]*", name or ""):
            raise RuntimeError("имя переменной: буквы, цифры, _ . -")
        value = render("value")
        vars_[name] = value
        state["last_message"] = f"{name} = {_clip(value, 200)}"
        return {"port": "out", "output": f"{name} = {_clip(value, 300)}"}

    if ntype == "text_transform":
        text = render("text")
        op = str(cfg.get("op") or "trim").strip().lower()
        if op == "upper":
            result = text.upper()
        elif op == "lower":
            result = text.lower()
        elif op == "trim":
            result = text.strip()
        elif op == "urlencode":
            result = urllib.parse.quote(text, safe="")
        elif op == "replace":
            result = text.replace(render("find"), render("replace"))
        elif op == "regex_replace":
            try:
                result = re.sub(render("find"), render("replace"), text)
            except re.error as exc:
                raise RuntimeError(f"неверное регулярное выражение: {exc}")
        elif op == "length":
            result = str(len(text))
        elif op == "json_get":
            try:
                data = json.loads(text)
                for part in render("path").strip().split("."):
                    if not part:
                        continue
                    data = data[int(part)] if isinstance(data, list) else data.get(part)
                result = "" if data is None else (json.dumps(data, ensure_ascii=False) if isinstance(data, (dict, list)) else str(data))
            except Exception as exc:
                raise RuntimeError(f"не удалось разобрать JSON: {exc}")
        else:
            result = text
        var_name = render("var").strip() or "text_result"
        if not re.fullmatch(r"[A-Za-z_][\w.-]*", var_name):
            var_name = "text_result"
        vars_[var_name] = result
        state["last_message"] = result
        return {"port": "out", "output": _clip(result, 500)}

    if ntype == "condition":
        ok, left, right = eval_condition(cfg, render)
        port = "true" if ok else "false"
        state["last_message"] = f"{left} {'=' if ok else '≠'} {right} → {'да' if ok else 'нет'}"
        return {"port": port, "output": "Да" if ok else "Нет"}

    if ntype == "repeat":
        raw_count = render("count").strip()
        try:
            count = int(float(raw_count.replace(",", ".")))
        except (TypeError, ValueError):
            count = 2
        count = max(1, min(1000, count))
        key = f"__repeat_{node.get('id')}"
        remaining = state.setdefault("loops", {}).get(key)
        if remaining is None:
            remaining = count
        if remaining > 0:
            remaining -= 1
            state["loops"][key] = remaining
            idx = count - remaining
            vars_["i"] = str(idx)
            vars_["loop_index"] = str(idx)
            vars_["loop_total"] = str(count)
            return {"port": "body", "output": f"Итерация {idx} из {count}"}
        state["loops"].pop(key, None)
        return {"port": "done", "output": "Цикл завершён"}

    if ntype == "clipboard":
        action = str(cfg.get("action") or "set").strip().lower()
        if action == "get":
            out = _run(["wl-paste", "--no-newline"], timeout=8)
            text = _check(out, "wl-paste")
        else:
            text = render("text")
            out = _run(["wl-copy"], timeout=8, input_text=text)
            _check(out, "wl-copy")
        vars_["clipboard"] = text
        state["last_message"] = f"Буфер: {_clip(text, 200)}"
        return {"port": "out", "output": _clip(text, 500)}

    if ntype == "volume":
        action = str(cfg.get("action") or "set").strip().lower()
        raw_value = render("value").replace("%", "").strip()
        if action == "get":
            out = _run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], timeout=8)
            info = _check(out, "pactl")
        elif action == "mute":
            out = _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"], timeout=8)
            info = "Звук выключен"
            _check(out, "pactl")
        elif action == "unmute":
            out = _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"], timeout=8)
            info = "Звук включён"
            _check(out, "pactl")
        elif action == "up":
            out = _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"+{raw_value or 5}%"], timeout=8)
            info = f"Громкость +{raw_value or 5}%"
            _check(out, "pactl")
        elif action == "down":
            out = _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"-{raw_value or 5}%"], timeout=8)
            info = f"Громкость -{raw_value or 5}%"
            _check(out, "pactl")
        else:
            value = max(0, min(150, int(_num(raw_value, 50))))
            out = _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{value}%"], timeout=8)
            info = f"Громкость {value}%"
            _check(out, "pactl")
        state["last_message"] = info
        return {"port": "out", "output": info}

    if ntype == "media":
        action = str(cfg.get("action") or "play-pause").strip().lower()
        if action not in {"play-pause", "play", "pause", "next", "previous", "stop"}:
            action = "play-pause"
        out = _run(["playerctl", action], timeout=8)
        _check(out, "playerctl")
        state["last_message"] = f"Медиа: {action}"
        return {"port": "out", "output": action}

    if ntype == "brightness":
        action = str(cfg.get("action") or "set").strip().lower()
        raw_value = render("value").replace("%", "").strip()
        if action == "get":
            out = _run(["brightnessctl", "get"], timeout=8)
            val = _check(out, "brightnessctl")
            max_out = _run(["brightnessctl", "max"], timeout=8)
            mx = _check(max_out, "brightnessctl") or "1"
            pct = round(100 * _num(val, 0) / max(1.0, _num(mx, 100)))
            info = f"Яркость {pct}%"
        elif action == "up":
            step = max(1, int(_num(raw_value, 10)))
            out = _run(["brightnessctl", "set", f"{step}%+"], timeout=8)
            info = f"Яркость +{step}%"
            _check(out, "brightnessctl")
        elif action == "down":
            step = max(1, int(_num(raw_value, 10)))
            out = _run(["brightnessctl", "set", f"{step}%-"], timeout=8)
            info = f"Яркость -{step}%"
            _check(out, "brightnessctl")
        else:
            value = max(1, min(100, int(_num(raw_value, 50))))
            out = _run(["brightnessctl", "set", f"{value}%"], timeout=8)
            info = f"Яркость {value}%"
            _check(out, "brightnessctl")
        state["last_message"] = info
        return {"port": "out", "output": info}

    if ntype == "screenshot":
        path = render("path").strip() or "~/Pictures/Astra/screenshot-{{timestamp}}.png"
        path = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        out = _run(["grim", path], timeout=15)
        _check(out, "grim")
        vars_["screenshot"] = path
        state["last_message"] = f"Скриншот сохранён: {path}"
        return {"port": "out", "output": path}

    if ntype == "workspace":
        ws = render("workspace").strip() or "1"
        if not re.fullmatch(r"\d+", ws):
            raise RuntimeError("номер рабочего стола должен быть числом")
        out = _run(["hyprctl", "dispatch", "workspace", ws], timeout=6)
        _check(out, "hyprctl workspace")
        state["last_message"] = f"Рабочий стол {ws}"
        return {"port": "out", "output": f"Рабочий стол {ws}"}

    if ntype == "system_time":
        now = _now_tuple()
        helpers = _time_helper_vars(now)
        vars_.update(helpers)
        vars_["date"] = helpers["time_date"]
        vars_["time"] = time.strftime("%H:%M:%S", now)
        vars_["now"] = time.strftime("%d.%m.%Y %H:%M:%S", now)
        vars_["timestamp"] = helpers["time_timestamp"]
        fmt = str(cfg.get("format") or "%H:%M:%S").strip()
        if fmt not in _TIME_FORMATS:
            fmt = "%H:%M:%S"
        value = helpers["time_timestamp"] if fmt == "unix" else time.strftime(fmt, now)
        var_name = render("var").strip() or "time_now"
        if not re.fullmatch(r"[A-Za-z_][\w.-]*", var_name):
            raise RuntimeError("имя переменной для времени: буквы, цифры, _, . и -")
        vars_[var_name] = value
        state["last_message"] = value
        return {"port": "out", "output": value}

    if ntype == "system_action":
        action = str(cfg.get("action") or "lock").strip().lower()
        spec = _system_action_spec(action)
        delay = min(300.0, max(0.0, _num(render("delay"), 1)))
        if action == "lock":
            detail = ""
            try:
                out = _run(["loginctl", "lock-session"], timeout=8)
                if out.returncode == 0:
                    state["last_message"] = spec["message"]
                    return {"port": "out", "output": spec["message"]}
                detail = (out.stderr or out.stdout or "").strip()
            except Exception as exc:
                detail = str(exc)
            if not shutil.which("hyprlock"):
                raise RuntimeError("не удалось заблокировать экран" + (f": {detail}" if detail else ""))
            proc = _spawn_detached_chain(["hyprlock"])
            time.sleep(0.18)
            rc = proc.poll()
            if rc not in (None, 0):
                raise RuntimeError(f"не удалось запустить hyprlock (код {rc})")
            state["last_message"] = spec["message"]
            return {"port": "out", "output": spec["message"]}
        if action == "hibernate" and not _hibernate_supported():
            raise RuntimeError("гибернация не поддерживается системой (в /sys/power/state нет disk)")
        _spawn_detached_chain(spec["command"], spec.get("fallback"), delay)
        msg = spec["message"] + (f" через {delay:g} с" if delay > 0 else "")
        state["last_message"] = msg
        return {"port": "out", "output": msg}

    if ntype in {"file_write", "file_append"}:
        path = os.path.abspath(os.path.expanduser(render("path").strip()))
        if not render("path").strip():
            raise RuntimeError("не указан путь к файлу")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        content = render("content")
        mode = "a" if ntype == "file_append" else "w"
        with open(path, mode, encoding="utf-8") as f:
            f.write(content)
        vars_["file"] = path
        msg = ("Дописано в " if mode == "a" else "Записано в ") + path
        state["last_message"] = msg
        return {"port": "out", "output": msg}

    if ntype == "file_read":
        raw_path = render("path").strip()
        if not raw_path:
            raise RuntimeError("не указан путь к файлу")
        path = os.path.abspath(os.path.expanduser(raw_path))
        if not os.path.isfile(path):
            raise RuntimeError(f"файл не найден: {path}")
        with open(path, encoding="utf-8", errors="replace") as f:
            data = f.read(2_000_000)
        var_name = render("var").strip() or "file_content"
        if not re.fullmatch(r"[A-Za-z_][\w.-]*", var_name):
            var_name = "file_content"
        vars_[var_name] = data
        state["last_message"] = _clip(data, 2000)
        return {"port": "out", "output": _clip(data)}

    if ntype == "http_request":
        method = str(cfg.get("method") or "GET").strip().upper()
        url = render("url").strip()
        if not url:
            raise RuntimeError("не указан URL")
        if not re.match(r"^https?://", url):
            url = "https://" + url
        headers = {"User-Agent": "Astra-Commands/1.0"}
        raw_headers = cfg.get("headers")
        if isinstance(raw_headers, str) and raw_headers.strip():
            try:
                parsed = json.loads(raw_headers)
                if isinstance(parsed, dict):
                    headers.update({str(k): str(v) for k, v in parsed.items()})
            except Exception:
                for line in raw_headers.splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip()] = v.strip()
        elif isinstance(raw_headers, dict):
            headers.update({str(k): str(v) for k, v in raw_headers.items()})
        body_text = render("body") if method in {"POST", "PUT", "PATCH", "DELETE"} else ""
        data_bytes = body_text.encode("utf-8") if body_text else None
        if data_bytes is not None and "Content-Type" not in headers:
            headers["Content-Type"] = "application/json; charset=utf-8" if body_text.lstrip()[:1] in "[{" else "text/plain; charset=utf-8"
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        timeout = min(120.0, max(1.0, _num(render("timeout"), 15)))
        status = 0
        body = ""
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = resp.status
                body = resp.read(2_000_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            status = exc.code
            body = exc.read(500_000).decode("utf-8", "replace")
            vars_["http_status"] = str(status)
            vars_["http_body"] = body
            raise RuntimeError(f"HTTP {status}: {_clip(body, 300)}")
        except Exception:
            raise
        vars_["http_status"] = str(status)
        vars_["http_body"] = body
        state["last_message"] = f"HTTP {status}, {len(body)} симв."
        return {"port": "out", "output": _clip(body or f"HTTP {status}")}

    if ntype == "ai_prompt":
        prompt = render("prompt").strip()
        if not prompt:
            raise RuntimeError("не указан запрос к ИИ")
        system = render("system").strip()
        provider = render("provider").strip()
        # Старые команды без поля provider работали с локальной Ollama.
        if "provider" not in cfg and not provider:
            provider = "ollama_local"
        model = render("model").strip()
        timeout = max(1, min(300, int(_num(render("timeout"), 90))))
        try:
            result = ai_providers.complete(
                prompt, system=system, provider=provider,
                model=model, timeout=timeout,
            )
        except ai_providers.AIProviderError as exc:
            raise RuntimeError(str(exc)) from None
        answer = str(result.get("answer") or "")
        provider_id = str(result.get("provider") or "")
        provider_name = str(result.get("provider_label") or provider_id)
        selected_model = str(result.get("model") or "")
        var_name = render("var").strip() or "ai"
        if not re.fullmatch(r"[A-Za-z_][\w.-]*", var_name):
            var_name = "ai"
        vars_["ai_provider"] = provider_id
        vars_["ai_provider_label"] = provider_name
        vars_["ai_model"] = selected_model
        vars_[var_name] = answer
        state["last_message"] = answer
        return {"port": "out", "output": _clip(answer)}

    if ntype == "agent_task":
        prompt = render("prompt").strip()
        if not prompt:
            raise RuntimeError("не указана задача для агента")
        agent_id = render("agent").strip() or "opencode"
        provider = render("provider").strip()
        model = render("model").strip()
        cwd = render("cwd").strip()
        raw_mode = render("permission_mode").strip()
        create_cwd = str(cfg.get("create_cwd") or "").strip().lower() in (
            "1", "true", "yes", "on", "да", "вкл",
        )
        result = _start_agent_task({
            "agent_id": agent_id,
            "prompt": prompt,
            "provider": provider or None,
            "model": model or None,
            "cwd": cwd or None,
            "create_cwd": create_cwd,
            "permission_mode": raw_mode or None,
            "origin": "chat",
        })
        session = result.get("session") or {}
        sid = str(session.get("id") or "")
        agent_name = str(session.get("agent_name") or agent_id)
        status = str(session.get("status") or "")
        var_name = render("var").strip() or "agent_session"
        if not re.fullmatch(r"[A-Za-z_][\w.-]*", var_name):
            var_name = "agent_session"
        vars_[var_name] = sid
        vars_["agent_session_id"] = sid
        vars_["agent_session_status"] = status
        sel_provider = str(session.get("provider") or "")
        sel_model = str(session.get("model") or "")
        choice = ""
        if sel_provider or sel_model:
            choice = f" ({sel_provider or 'по выбору'}/{sel_model or 'по умолчанию'})"
        msg = (f"Задача агенту {agent_name}{choice} запущена: сессия {sid}. "
               "Ход выполнения — во вкладке «AI Agents».")
        state["last_message"] = msg
        return {"port": "out", "output": msg}

    if ntype == "run_command":
        ref = render("command").strip()
        target = _find_command(ref)
        if not target:
            raise RuntimeError(f"команда «{ref}» не найдена")
        parsed_args = {}
        raw_args = render("args").strip()
        if raw_args:
            try:
                parsed_args = json.loads(raw_args)
                if not isinstance(parsed_args, dict):
                    parsed_args = {}
            except Exception as exc:
                raise RuntimeError(f"аргументы должны быть JSON-объектом: {exc}")
        child_args = {k: v for k, v in vars_.items() if not str(k).startswith("__")}
        child_args.update(parsed_args)
        child = execute_command(target, args=child_args, depth=state["depth"] + 1, start_node_id=None)
        vars_["result"] = child.get("reply") or ""
        if not child.get("ok"):
            raise RuntimeError(child.get("error") or "вложенная команда завершилась с ошибкой")
        state["last_message"] = child.get("reply") or ""
        return {"port": "out", "output": _clip(child.get("reply") or "")}

    if ntype.startswith("mcp_"):
        service = str(cfg.get("service") or "").strip()
        if not service:
            if ntype.startswith("mcp_custom_"):
                service = "custom-" + ntype[len("mcp_custom_"):]
            else:
                service = ntype[len("mcp_"):]
        tool = render("tool").strip()
        if not service:
            raise RuntimeError("не выбран MCP-сервис")
        if not tool:
            raise RuntimeError("не выбран инструмент MCP")
        raw_args = render("args").strip()
        parsed_args = {}
        if raw_args:
            try:
                parsed_args = json.loads(raw_args)
            except Exception as exc:
                raise RuntimeError(f"аргументы MCP должны быть JSON-объектом: {exc}")
            if not isinstance(parsed_args, dict):
                raise RuntimeError("аргументы MCP должны быть JSON-объектом")
        answer = _mcp_call(service, tool, parsed_args)
        var_name = render("var").strip() or "mcp_result"
        if not re.fullmatch(r"[A-Za-z_][\w.-]*", var_name):
            var_name = "mcp_result"
        vars_[var_name] = answer
        state["last_message"] = answer
        return {"port": "out", "output": _clip(answer or "MCP-инструмент выполнен")}

    raise RuntimeError(f"неизвестный блок: {ntype}")


# ── graph runner ────────────────────────────────────────────────────────────
def _find_command(ref):
    ref = str(ref or "").strip()
    if not ref:
        return None
    commands = load_commands()
    for cmd in commands:
        if cmd.get("id") == ref:
            return cmd
    low = ref.lower().replace("ё", "е")
    for cmd in commands:
        if str(cmd.get("name") or "").lower().replace("ё", "е") == low:
            return cmd
    for cmd in commands:
        if low in str(cmd.get("name") or "").lower().replace("ё", "е"):
            return cmd
    return None


def execute_command(command, args=None, depth=0, start_node_id=None):
    if depth > 5:
        return {"ok": False, "matched": True, "error": "слишком глубокая вложенность команд",
                "reply": "Слишком глубокая вложенность команд.", "steps": []}
    if not isinstance(command, dict):
        return {"ok": False, "matched": True, "error": "команда не найдена",
                "reply": "Команда не найдена.", "steps": []}
    cmd = command
    name = str(cmd.get("name") or "Команда")
    nodes = cmd.get("nodes") or []
    if not nodes:
        return {"ok": False, "matched": True, "command_id": cmd.get("id"),
                "command_name": name, "error": "в команде нет блоков",
                "reply": f"В команде «{name}» нет блоков.", "steps": []}
    node_map = {n.get("id"): n for n in nodes}
    edges = cmd.get("edges") or []
    starts = [n for n in nodes if n.get("type") == "start"]
    if start_node_id and start_node_id in node_map:
        current = start_node_id
    elif starts:
        current = starts[0].get("id")
    else:
        targets = {e.get("to") for e in edges}
        roots = [n.get("id") for n in nodes if n.get("id") not in targets]
        current = roots[0] if roots else nodes[0].get("id")

    vars_ = _base_vars(args or {})
    state = {
        "vars": vars_,
        "messages": [],
        "last_message": "",
        "loops": {},
        "depth": depth,
    }
    steps = []
    started = time.perf_counter()
    ok = True
    error = ""
    step_limit = 250
    for _ in range(step_limit):
        node = node_map.get(current)
        if not node:
            error = "ветка ведёт к несуществующему блоку"
            ok = False
            break
        node_started = time.perf_counter()
        ntype = node.get("type") or ""
        title = _node_title(node)
        try:
            result = _exec_node(node, state)
        except Exception as exc:
            error = str(exc)
            ok = False
            steps.append({
                "node": node.get("id"), "type": ntype, "title": title,
                "status": "error", "output": _clip(error, 600),
                "ms": round((time.perf_counter() - node_started) * 1000),
            })
            break
        steps.append({
            "node": node.get("id"), "type": ntype, "title": title,
            "status": "ok", "port": result.get("port"),
            "output": _clip(result.get("output") or "", 1500),
            "ms": round((time.perf_counter() - node_started) * 1000),
        })
        if result.get("stop"):
            break
        port = result.get("port") or "out"
        edge = next((e for e in edges
                     if e.get("from") == node.get("id")
                     and (e.get("fromPort") or "out") == port), None)
        if not edge:
            break
        current = edge.get("to")
    else:
        ok = False
        error = "превышен лимит шагов (возможен бесконечный цикл)"

    duration_ms = round((time.perf_counter() - started) * 1000)
    if ok:
        # Каждый блок «Сообщение» — отдельное сообщение в чат.
        messages = [str(message or "").strip() for message in state["messages"]
                    if str(message or "").strip()]
        reply = "\n".join(messages).strip()
        if not reply:
            reply = str(state["last_message"] or "").strip() or f"Команда «{name}» выполнена."
            messages = [reply]
    else:
        messages = []
        reply = f"Не удалось выполнить команду «{name}»: {error}"
    public_vars = {k: v for k, v in vars_.items() if not str(k).startswith("__")}
    return {
        "ok": ok,
        "matched": True,
        "command_id": cmd.get("id"),
        "command_name": name,
        "reply": reply,
        "messages": messages,
        "error": error,
        "steps": steps,
        "vars": public_vars,
        "duration_ms": duration_ms,
    }


def run_payload(payload):
    payload = payload if isinstance(payload, dict) else {}
    text = str(payload.get("text") or "").strip()
    ref = str(payload.get("id") or payload.get("name") or "").strip()
    match = None
    if text and not ref:
        match = match_command(text)
        if not match:
            return {"ok": False, "matched": False, "error": "команда не найдена",
                    "reply": "Подходящая команда не найдена."}
        cmd = match["command"]
        args = dict(match.get("args") or {})
        if isinstance(payload.get("args"), dict):
            args.update(payload["args"])
        result = execute_command(cmd, args=args, start_node_id=match.get("start_node_id"))
        result["matched"] = True
        result["phrase"] = match.get("phrase")
        return result
    cmd = _find_command(ref)
    if not cmd:
        return {"ok": False, "matched": False,
                "error": f"команда «{ref}» не найдена",
                "reply": f"Команда «{ref}» не найдена."}
    args = payload.get("args") if isinstance(payload.get("args"), dict) else {}
    node_ref = str(payload.get("node") or "").strip()
    result = execute_command(cmd, args=args, start_node_id=node_ref or None)
    result["matched"] = True
    return result


def match_and_run(text):
    """Для чата/голоса: None, если ни один триггер не подошёл."""
    match = match_command(text)
    if not match:
        return None
    cmd = match["command"]
    result = execute_command(cmd, args=match.get("args") or {},
                             start_node_id=match.get("start_node_id"))
    result["matched"] = True
    result["phrase"] = match.get("phrase")
    return result


def commands_summary():
    """Краткий каталог включённых команд для подсказки инструменту run_command."""
    items = []
    for cmd in load_commands():
        items.append({
            "id": cmd.get("id"),
            "name": cmd.get("name"),
            "group": cmd.get("group"),
            "enabled": bool(cmd.get("enabled", True)),
            "triggers": command_triggers(cmd),
            "blocks": len(cmd.get("nodes") or []),
        })
    return items
