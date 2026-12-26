#!/usr/bin/env python3
"""Настройки J.A.R.V.I.S.: выбор голоса и параметры запуска voice.py.

Графическое окно (tkinter, работает под Hyprland/XWayland):
  слева  — список всех доступных голосов (piper + silero + gtts), у каждого
           кнопка ▶ прослушивания записанного образца фразы
           (~/jarvis_voice_samples/*.wav); одобренные голоса отмечены ★;
  справа — темп, живость, наполнители, обращение, модель whisper,
           инструменты, память, история; кнопки внизу собирают флаги и
           запускают voice.py в терминале по умолчанию.

Запуск: ~/.venvs/tts/bin/python jarvis_gui.py
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

HOME = Path.home()
sys.path.insert(0, str(HOME))
SAMPLES = HOME / "jarvis_voice_samples"
SETTINGS = HOME / ".jarvis_gui.json"
VENV_PY = HOME / ".venvs" / "tts" / "bin" / "python"
VOICE_PY = HOME / "voice.py"

DEFAULTS = {
    "voice": "sil-baya",        # локальный голос по умолчанию (без сети)
    "rate": 0,                  # темп, % (-30..+30)
    "lively": True,             # живой разброс тона/темпа
    "filler": True,             # «секунду, сэр» перед командой
    "tools": True,              # выполнять команды сам
    "switch_url_workspace": True,  # переходить на стол открытой ссылки
    "memory": True,             # долговременная память
    "show_thinking": False,     # показывать thinking модели
    "no_wake": False,           # реагировать без обращения
    "aec": True,                # вычитать звук динамиков из микрофона
    "wake": "Астра",            # слова-обращения (можно через запятую)
    "wake_gender": "female",    # род имени ассистента: male / female
    "kws_strict": "soft",       # soft / strict / off
    "wake_model": "",           # путь к обученной CNN (пусто = Vosk+Whisper)
    "stt_engine": "whisper",    # распознаватель команд: whisper / google
    "stt_model": "small",       # whisper: small (точнее) / base (быстрее)
    "stt_fast": True,           # быстрый проход small перед основной моделью
    "llm_provider": "ollama",   # ollama / groq
    "llm_model": "beam:cloud",  # модель выбранного провайдера
    "history": 10,              # сколько реплик помнить
    "media_default": "music",   # если не сказано: music/video/ask
    "follow_wait": 5.0,         # ждать продолжение без имени после ответа, с
    "greeting": False,          # приветствие при запуске и после 30-мин паузы
}

LLM_PROVIDERS = {
    "ollama": "Ollama Cloud",
    "ollama_local": "Ollama (локально)",
    "lmstudio": "LM Studio (локально)",
    "groq": "Groq API",
    "openrouter": "OpenRouter",
}
LLM_DEFAULT_MODELS = {
    "ollama": "beam:cloud",
    "ollama_local": "llama3.2",
    "lmstudio": "local-model",
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "openai/gpt-4o-mini",
}
LOCAL_LLM_PROVIDERS = frozenset(("ollama_local", "lmstudio"))

# Ключи провайдеров лежат не в профиле, а в отдельном файле с правами 600.
# В профиль (~/.jarvis_gui.json) они не попадают и в логи не выводятся.
SECRETS_FILE = HOME / ".jarvis_secrets.json"
LLM_KEY_FIELDS = {
    "ollama": "ollama_api_key",
    "groq": "groq_api_key",
    "openrouter": "openrouter_api_key",
}
LLM_KEY_ENV = {
    "ollama": "OLLAMA_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


def load_secrets() -> dict:
    """Содержимое ~/.jarvis_secrets.json; при ошибке — пустой словарь."""
    try:
        data = json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:                            # noqa: BLE001
        return {}


def save_secrets(data: dict) -> None:
    """Атомарно сохранить секреты, не потеряв остальные ключи, права 600."""
    tmp = SECRETS_FILE.with_name(SECRETS_FILE.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, SECRETS_FILE)
    try:
        os.chmod(SECRETS_FILE, 0o600)
    except OSError:
        pass


def api_key_for_provider(provider: str) -> str:
    """Действующий ключ провайдера: окружение, затем файл секретов."""
    provider = _llm_provider_key(provider)
    if provider in LOCAL_LLM_PROVIDERS:
        return ""
    env_name = LLM_KEY_ENV[provider]
    env_value = str(os.environ.get(env_name) or "").strip()
    if env_value:
        return env_value
    data = load_secrets()
    return str(data.get(LLM_KEY_FIELDS[provider]) or "").strip()


def set_api_key(provider: str, key: str) -> None:
    """Сохранить ключ провайдера; пустая строка удаляет его из секретов."""
    provider = _llm_provider_key(provider)
    if provider in LOCAL_LLM_PROVIDERS:
        return
    field = LLM_KEY_FIELDS[provider]
    value = str(key or "").strip()
    data = load_secrets()
    if value:
        data[field] = value
    else:
        data.pop(field, None)
    save_secrets(data)


def _llm_provider_key(value: str) -> str:
    value = str(value or "").strip().lower()
    if value in LLM_PROVIDERS:
        return value
    for key, label in LLM_PROVIDERS.items():
        if value == label.lower():
            return key
    return "ollama"


# --- список голосов ----------------------------------------------------------
# одобренные пользователем (нравятся) — сначала, со звездой
APPROVED = ("ru-ruslan", "sil-xenia", "sil-baya", "sil-kseniya",
            "sil-gamat", "sil-eduard")

PIPER_LABEL = {"ru": "piper — Дмитрий (основной)", "ru-ruslan": "piper — Руслан",
               "ru-denis": "piper — Денис", "ru-irina": "piper — Ирина (жен.)"}
# ключ --piper-voice -> файл образца (некоторые ключи — псевдонимы одного голоса)
PIPER_SAMPLE = {"ru": "dmitri", "ru-ruslan": "ruslan", "ru-denis": "denis",
                "ru-irina": "irina", "ru-dmitri": "dmitri"}

SIL_NAMES = {
    "xenia": "Xenia", "kseniya": "Kseniya", "baya": "Baya", "aidar": "Aidar",
    "eugene": "Eugene", "gamat": "Гамат", "zara": "Зара", "aigul": "Айгуль",
    "alfia": "Альфия", "alfia2": "Альфия-2", "miyau": "Мияу",
    "ramilia": "Рамиля", "dmitriy": "Дмитрий", "vika": "Вика",
    "eduard": "Эдуард", "zhadyra": "Жадыра", "zhazira": "Жазира",
    "kejilgan": "Кежилган", "kermen": "Кермен", "nurgul": "Нургуль",
    "oksana": "Оксана", "onaoy": "Оной", "safarhuja": "Сафархужа",
    "albina": "Альбина", "marat": "Марат", "bogdan": "Богдан",
    "saida": "Саида", "igor": "Игорь", "roman": "Роман",
    "karina": "Карина", "sibday": "Сыбдай", "ekaterina": "Екатерина",
    "alexandr": "Александр", "zinaida": "Зинаида",
}


def voice_rows() -> list[tuple[str, str, str]]:
    """(ключ voice.py, подпись, файл образца). Все доступные голоса."""
    import tts                                    # списки читаем с диска

    rows: list[tuple[str, str, str]] = []

    def add(key: str, label: str, sample: str) -> None:
        star = "  ★ рекомендую" if key in APPROVED else ""
        rows.append((key, f"{label}{star}", f"{sample}.wav"))

    for key in tts.list_piper_voices():
        short = PIPER_SAMPLE.get(key, key)     # ru-dmitri = dmitri.wav
        add(key, PIPER_LABEL.get(key, f"piper {key}"), short)
    for key in tts.list_silero_voices():
        who = SIL_NAMES.get(key[4:], key[4:])
        ver = ("v5" if key[4:] in ("aidar", "baya", "kseniya",
                                   "xenia", "eugene") else "CIS")
        add(key, f"silero — {who} ({ver})", key[4:])
    add("gtts", "gtts — женский (онлайн, запасной)", "gtts_fem")

    def rank(key: str) -> tuple[int, int]:
        if key in APPROVED:
            return (0, APPROVED.index(key))
        if key == "gtts":
            return (3, 0)
        if key in PIPER_SAMPLE:
            order = ("ru", "ru-ruslan", "ru-denis", "ru-irina", "ru-dmitri")
            return (1, order.index(key) if key in order else 99)
        return (2, 0)

    rows.sort(key=lambda r: rank(r[0]))
    return rows


def load_profile() -> dict:
    """Профиль настроек: DEFAULTS, поверх — то, что сохранено на диске."""
    data = dict(DEFAULTS)
    if SETTINGS.exists():
        try:
            data.update(json.loads(SETTINGS.read_text(encoding="utf-8")))
        except Exception:                        # noqa: BLE001
            pass
    return data


def save_profile(data: dict) -> None:
    SETTINGS.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                        encoding="utf-8")


def _hyprland_terminal() -> str | None:
    """Терминал из `$terminal = ...` в конфиге Hyprland, если он задан."""
    conf = HOME / ".config" / "hypr" / "hyprland.conf"
    try:
        text = conf.read_text(encoding="utf-8")
    except OSError:
        return None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"\$(?:terminal|term)\s*=\s*(.+?)\s*$", line)
        if m:
            value = m.group(1).strip().strip("\"'")
            if value:
                return value
    return None


def default_terminal() -> str | None:
    """Терминал по умолчанию: $TERMINAL, XDG, Hyprland, затем известные."""
    for var in ("TERMINAL", "TERM_EMULATOR"):
        value = (os.environ.get(var) or "").strip()
        if not value:
            continue
        try:
            parts = shlex.split(value)
        except ValueError:
            continue
        if parts and shutil.which(parts[0]):
            return value
    if shutil.which("xdg-terminal-exec"):
        return "xdg-terminal-exec"
    value = _hyprland_terminal()
    if value:
        try:
            parts = shlex.split(value)
        except ValueError:
            parts = []
        if parts and shutil.which(parts[0]):
            return value
    for name in ("alacritty", "kitty", "foot", "wezterm",
                 "gnome-terminal", "konsole", "xfce4-terminal", "xterm"):
        if shutil.which(name):
            return name
    return None


def terminal_argv(terminal: str, args: list[str]) -> list[str]:
    """Собрать команду запуска `args` в выбранном терминале."""
    try:
        parts = shlex.split(terminal)
    except ValueError:
        parts = [terminal]
    if not parts:
        parts = [terminal]
    name = Path(parts[0]).name
    if name == "xdg-terminal-exec":
        return [*parts, *args]
    if name in ("alacritty", "kitty"):
        return [*parts, "--title", "JARVIS", "-e", *args]
    if name in ("foot", "footclient"):
        return [*parts, "-T", "JARVIS", *args]
    if name == "wezterm":
        return [*parts, "start", "--", *args]
    if name in ("gnome-terminal", "kgx"):
        return [*parts, "--title", "JARVIS", "--", *args]
    if name == "konsole":
        return [*parts, "-p", "tabtitle=JARVIS", "-e", *args]
    if name == "xfce4-terminal":
        return [*parts, "--title", "JARVIS", "-x", *args]
    if name == "xterm":
        return [*parts, "-title", "JARVIS", "-e", *args]
    return [*parts, "-e", *args]


def build_launch_args(s: dict) -> list[str]:
    """Профиль настроек -> флаги командной строки voice.py."""
    args = [str(VENV_PY), str(VOICE_PY)]
    voice = s.get("voice") or ""
    if voice == "gtts":
        args += ["--engine", "gtts"]
    elif voice:
        args += ["--piper-voice", voice]
    rate = int(s.get("rate") or 0)
    if rate:
        args += ["--rate-tts", f"{rate:+d}%"]
    if not s.get("lively", True):
        args.append("--no-lively")
    if not s.get("filler", True):
        args.append("--no-filler")
    stt_engine = str(s.get("stt_engine") or "whisper").strip().lower()
    if stt_engine == "google":
        args += ["--stt-engine", "google"]
    stt = s.get("stt_model") or "small"
    if stt != "small":
        args += ["--stt-model", stt]
    if not s.get("stt_fast", True):
        args += ["--stt-fast-model", "off"]
    provider = _llm_provider_key(s.get("llm_provider", "ollama"))
    args += ["--llm-provider", provider]
    llm = str(s.get("llm_model") or "").strip()
    if not llm or (llm in LLM_DEFAULT_MODELS.values()
                   and llm != LLM_DEFAULT_MODELS[provider]):
        llm = LLM_DEFAULT_MODELS[provider]
    # LM Studio и Groq/OpenRouter говорят по OpenAI-совместимому API,
    # локальная Ollama — по своему /api/chat.
    if provider in ("groq", "openrouter", "lmstudio"):
        args += ["--groq-model", llm]
    else:
        args += ["--ollama-model", llm]
    wake_val = str(s.get("wake") or "").strip()
    if s.get("no_wake"):
        args.append("--no-wake")
    elif wake_val:
        args += ["--wake", wake_val]
    else:
        # Пустой список слов — явный «слушать без обращения».
        args += ["--wake", ""]
    gender = str(s.get("wake_gender") or "male").strip().lower()
    if gender not in ("male", "female"):
        gender = "male"
    if gender != "male":
        args += ["--wake-gender", gender]
    ks = s.get("kws_strict") or "soft"
    if ks not in ("soft", "strict", "off"):
        ks = "soft"
    if ks != "soft":
        args += ["--kws-strict", ks]
    wm = str(s.get("wake_model") or "").strip()
    if wm:
        args += ["--wake-model", wm]
    if not s.get("tools", True):
        args.append("--no-tools")
    if not s.get("memory", True):
        args.append("--no-memory")
    if not s.get("aec", True):
        args.append("--no-aec")
    if not s.get("greeting", False):
        args.append("--no-greeting")
    if s.get("show_thinking"):
        args.append("--show-thinking")
    try:
        hist = int(s.get("history") or 0)
    except (TypeError, ValueError):
        hist = DEFAULTS["history"]
    if hist != DEFAULTS["history"]:
        args += ["--history", str(hist)]
    md = str(s.get("media_default") or DEFAULTS["media_default"])
    if md not in ("music", "video", "ask"):
        md = DEFAULTS["media_default"]
    args += ["--media-default", md]
    try:
        fw = float(s.get("follow_wait", DEFAULTS["follow_wait"]))
    except (TypeError, ValueError):
        fw = DEFAULTS["follow_wait"]
    if fw != DEFAULTS["follow_wait"]:
        args += ["--follow-wait", f"{fw:g}"]
    return args


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Настройки J.A.R.V.I.S.")
        self.minsize(820, 560)
        self.geometry("880x660")
        self.protocol("WM_DELETE_WINDOW", self.close)

        self.player: subprocess.Popen | None = None
        self.rows = voice_rows()
        self.voice_var = tk.StringVar()
        self.voice_var.trace_add("write", lambda *_: self.status(
            f"Выбран голос: {self.voice_var.get()}"))

        left = ttk.Frame(self, padding=(8, 8, 4, 8))
        right = ttk.Frame(self, padding=(4, 8, 8, 8))
        left.pack(side="left", fill="y")
        right.pack(side="left", fill="both", expand=True)

        self.build_voice_list(left)
        self.build_settings(right)

        bar = ttk.Frame(self, padding=8)
        bar.pack(side="bottom", fill="x")
        ttk.Button(bar, text="▶ Прослушать выбранный",
                   command=self.play_selected).pack(side="left", padx=3)
        ttk.Button(bar, text="Запустить ассистента",
                   command=self.launch).pack(side="left", padx=3)
        ttk.Button(bar, text="Сохранить настройки",
                   command=self.save).pack(side="left", padx=3)
        ttk.Button(bar, text="Открыть папку с образцами",
                   command=self.open_samples).pack(side="left", padx=3)

        self.status_text = tk.StringVar(value="Готово.")
        ttk.Label(self, textvariable=self.status_text,
                  relief="sunken", anchor="w", padding=(6, 2)
                  ).pack(side="bottom", fill="x")

        self.load()

    # --- левая колонка: список голосов --------------------------------------
    def build_voice_list(self, parent) -> None:
        head = ttk.Frame(parent)
        head.pack(fill="x")
        ttk.Label(head, text="Голос", font=("", 11, "bold")).pack(side="left")
        ttk.Label(head, text="★ — рекомендую", foreground="#c89000"
                  ).pack(side="right")

        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True)
        canvas = tk.Canvas(wrap, highlightthickness=0, width=360)
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        canvas.bind("<Configure>", lambda e: canvas.configure(
            scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        def wheel(ev):                       # прокрутка колесом (X11/FF-события)
            if ev.num == 4 or (hasattr(ev, "delta") and ev.delta > 0):
                canvas.yview_scroll(-1, "units")
            elif ev.num == 5 or (hasattr(ev, "delta") and ev.delta < 0):
                canvas.yview_scroll(1, "units")

        for seq in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
            canvas.bind_all(seq, wheel)

        for i, (key, label, sample) in enumerate(self.rows):
            rowf = ttk.Frame(inner)
            rowf.pack(fill="x", pady=1)
            rb = ttk.Radiobutton(rowf, text=label, value=key,
                                 variable=self.voice_var)
            rb.grid(row=0, column=0, sticky="w")
            self.rows[i] = (key, label, sample)
            play = ttk.Button(rowf, text="▶", width=3,
                              command=lambda s=sample: self.play(s))
            play.grid(row=0, column=1, padx=(2, 0))
            if not (SAMPLES / sample).exists():
                play.state(["disabled"])

    # --- правая колонка: настройки ------------------------------------------
    def build_settings(self, parent) -> None:
        ttk.Label(parent, text="Параметры речи и поведения",
                  font=("", 11, "bold")).pack(anchor="w")

        box = ttk.Frame(parent)
        box.pack(fill="x", pady=6)

        ttk.Label(box, text="Темп речи:").grid(row=0, column=0, sticky="w")
        self.rate_lbl = tk.StringVar(value="+0%")
        self.rate = tk.IntVar(value=0)
        sc = ttk.Scale(box, from_=-30, to=30, variable=self.rate,
                       command=self._rate_shown)
        sc.grid(row=0, column=1, sticky="we", padx=6)
        ttk.Label(box, textvariable=self.rate_lbl, width=6).grid(
            row=0, column=2, sticky="w")
        box.columnconfigure(1, weight=1)

        checks = [
            ("lively", "Живой характер (случайный тон/темп)"),
            ("filler", "Наполнитель «секунду, сэр» перед командой"),
            ("tools", "Выполнять команды сам (инструменты)"),
            ("switch_url_workspace",
             "Переходить на рабочий стол открытой ссылки"),
            ("memory", "Память (факты, предпочтения, умения, сводки)"),
            ("aec", "Подавлять эхо из динамиков (AEC)"),
            ("show_thinking", "Показывать thinking модели в логе"),
        ]
        self.vars: dict[str, tk.BooleanVar] = {}
        for name, text in checks:
            v = tk.BooleanVar(value=True)
            self.vars[name] = v
            ttk.Checkbutton(box, text=text, variable=v).grid(
                sticky="w", pady=1, in_=box, columnspan=3)

        wakef = ttk.Frame(box)
        wakef.grid(sticky="we", pady=2, columnspan=3)
        self.no_wake = tk.BooleanVar(value=False)
        ttk.Checkbutton(wakef, text="Слушать всё без обращения",
                        variable=self.no_wake).pack(side="left")
        ttk.Label(wakef, text="      обращение:").pack(side="left")
        self.wake = tk.StringVar(value="Астра")
        ttk.Entry(wakef, textvariable=self.wake, width=24).pack(
            side="left", padx=3)
        ttk.Label(wakef, text="(через запятую)").pack(side="left")

        ttk.Label(box, text="Проверка имени:").grid(sticky="w")
        self.kws_strict = tk.StringVar(value="мягкая (похоже на имя)")
        ttk.Combobox(box, textvariable=self.kws_strict, state="readonly",
                     values=("мягкая (похоже на имя)", "строгая",
                             "без проверки"),
                     width=28).grid(sticky="w", pady=2, columnspan=3)

        ttk.Label(box, text="Модель распознавания:").grid(sticky="w")
        self.stt = tk.StringVar(value="small")
        ttk.Combobox(box, textvariable=self.stt, state="readonly",
                     values=("small (точнее)", "medium (максимум, медленнее)",
                             "base (быстрее)"),
                     width=28).grid(sticky="w", pady=2, columnspan=3)

        ttk.Label(box, text="Провайдер ИИ:").grid(sticky="w")
        self.llm_provider = tk.StringVar(value=LLM_PROVIDERS["ollama"])
        provider_box = ttk.Combobox(
            box, textvariable=self.llm_provider, state="readonly",
            values=tuple(LLM_PROVIDERS.values()), width=28)
        provider_box.grid(sticky="w", pady=2, columnspan=3)
        provider_box.bind("<<ComboboxSelected>>",
                          self._llm_provider_changed)

        ttk.Label(box, text="Модель ИИ:").grid(sticky="w")
        self.llm_model = tk.StringVar(value=LLM_DEFAULT_MODELS["ollama"])
        ttk.Entry(box, textvariable=self.llm_model, width=28).grid(
            sticky="w", pady=2, columnspan=3)

        self._llm_key_label = ttk.Label(box, text="API-ключ:")
        self._llm_key_label.grid(sticky="w")
        self.llm_api_key = tk.StringVar()
        self._llm_key_entry = ttk.Entry(
            box, textvariable=self.llm_api_key, width=28)
        self._llm_key_entry.grid(sticky="w", pady=2, columnspan=3)
        self._llm_key_hint = ttk.Label(
            box, text="хранится в ~/.jarvis_secrets.json",
            foreground="#666")
        self._llm_key_hint.grid(sticky="w", columnspan=3)

        ttk.Label(box, text="Реплик помнить (история):").grid(sticky="w")
        self.history = tk.IntVar(value=10)
        ttk.Spinbox(box, from_=0, to=50, textvariable=self.history,
                    width=6).grid(sticky="w", pady=2, columnspan=3)

        ttk.Label(box, text="Если не сказано, что останавливать:").grid(
            sticky="w", pady=(6, 0))
        self.media_default = tk.StringVar(value="музыка")
        ttk.Combobox(box, textvariable=self.media_default, state="readonly",
                     values=("музыка", "видео", "спрашивать"),
                     width=18).grid(sticky="w", pady=2, columnspan=3)

        hint = ("Изменения применяются при запуске ассистента: "
                "сохранятся в ~/.jarvis_gui.json и превратятся в флаги "
                "voice.py (--piper-voice, --rate-tts, …).")
        ttk.Label(parent, text=hint, wraplength=380, foreground="#666"
                  ).pack(anchor="w", pady=(10, 0))

    def _llm_provider_changed(self, *_a) -> None:
        provider = _llm_provider_key(self.llm_provider.get())
        # У провайдеров разные имена моделей; при смене подставляем дефолт,
        # чтобы в Groq случайно не улетело «beam:cloud» и наоборот.
        self.llm_model.set(LLM_DEFAULT_MODELS[provider])
        # Поле ключа всегда показывает ключ именно выбранного провайдера:
        # есть — заполняется, нет — остаётся пустым. Локальным моделям
        # ключ не нужен, поэтому поле для них просто убираем.
        self.llm_api_key.set(api_key_for_provider(provider))
        self._sync_llm_key_visibility(provider)

    def _sync_llm_key_visibility(self, provider: str) -> None:
        local = provider in LOCAL_LLM_PROVIDERS
        for widget in (getattr(self, "_llm_key_label", None),
                       getattr(self, "_llm_key_entry", None),
                       getattr(self, "_llm_key_hint", None)):
            if widget is None:
                continue
            if local:
                widget.grid_remove()
            else:
                widget.grid()

    def _rate_shown(self, *_a) -> None:
        v = int(float(self.rate.get()))
        self.rate_lbl.set(f"{v:+d}%")
        self.rate.set(v)

    # --- действия ------------------------------------------------------------
    def status(self, text: str) -> None:
        self.status_text.set(text)

    def play(self, sample: str) -> None:
        path = SAMPLES / f"{sample}.wav"
        if not path.exists():
            self.status(f"Образца нет: {path.name}");  return
        self.stop_player()
        try:
            self.player = subprocess.Popen(
                ["mpv", "--no-config", "--really-quiet", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
            self.status(f"Играю образец: {path.name}")
        except Exception as e:                   # noqa: BLE001
            self.status(f"Плеер не запустился: {e}")

    def play_selected(self) -> None:
        key = self.voice_var.get()
        for k, _label, sample in self.rows:
            if k == key:
                self.status(f"Выбран голос: {key}")
                self.play(sample)
                return
        self.status("Голос не выбран.")

    def stop_player(self) -> None:
        if self.player is not None and self.player.poll() is None:
            try:
                self.player.terminate()
            except Exception:                    # noqa: BLE001
                pass
        self.player = None

    def launch(self) -> None:
        self.save(quiet=True)
        args = build_launch_args(self.state())
        terminal = default_terminal()
        if terminal:
            argv = terminal_argv(terminal, args)
            subprocess.Popen(argv, cwd=str(HOME), start_new_session=True)
            term_name = Path(shlex.split(terminal)[0]).name
            self.status(f"Запуск в {term_name}: " + " ".join(args[2:]))
        else:
            subprocess.Popen(args, cwd=str(HOME), start_new_session=True)
            self.status("терминал по умолчанию не найден — запуск в фоне.")

    def open_samples(self) -> None:
        subprocess.Popen(["xdg-open", str(SAMPLES)], start_new_session=True)
        self.status(f"Открываю {SAMPLES}")

    # --- состояние и профиль -------------------------------------------------
    def state(self) -> dict:
        stt = self.stt.get().split(" ")[0]
        # В веб-пульте есть поля, которых нет в нативном окне (детектор
        # имени, выбор облачного распознавателя, быстрый проход). Нативное
        # окно не редактирует их, но не должно затирать при сохранении.
        prev = load_profile()
        wake_model = str(prev.get("wake_model") or "")
        wake_gender = str(prev.get(
            "wake_gender", DEFAULTS["wake_gender"]) or "male")
        stt_engine = str(prev.get("stt_engine") or "whisper").strip().lower()
        if stt_engine != "google":
            stt_engine = "whisper"
        stt_fast = bool(prev.get("stt_fast", DEFAULTS["stt_fast"]))
        return {
            "voice": self.voice_var.get(),
            "rate": int(float(self.rate.get())),
            "lively": self.vars["lively"].get(),
            "filler": self.vars["filler"].get(),
            "tools": self.vars["tools"].get(),
            "switch_url_workspace": self.vars["switch_url_workspace"].get(),
            "memory": self.vars["memory"].get(),
            "aec": self.vars["aec"].get(),
            "show_thinking": self.vars["show_thinking"].get(),
            "no_wake": self.no_wake.get(),
            "wake": self.wake.get(),
            "wake_gender": wake_gender,
            "kws_strict": {"мягкая (похоже на имя)": "soft",
                           "строгая": "strict",
                           "без проверки": "off"}.get(
                               self.kws_strict.get(), "soft"),
            "wake_model": wake_model,
            "stt_engine": stt_engine,
            "stt_model": stt,
            "stt_fast": stt_fast,
            "llm_provider": _llm_provider_key(self.llm_provider.get()),
            "llm_model": self.llm_model.get().strip(),
            "history": int(self.history.get() or DEFAULTS["history"]),
            "media_default": {"музыка": "music", "видео": "video",
                              "спрашивать": "ask"}.get(
                                  self.media_default.get(), "music"),
        }

    def load(self) -> None:
        data = load_profile()
        self.voice_var.set(data["voice"])
        self.rate.set(data["rate"])
        self.rate_lbl.set(f"{data['rate']:+d}%")
        for name, v in self.vars.items():
            v.set(bool(data.get(name, True)
                       if name in ("lively", "filler", "tools", "memory",
                                   "aec")
                       else data.get(name)))
        self.vars["show_thinking"].set(bool(data.get("show_thinking")))
        self.no_wake.set(bool(data.get("no_wake")))
        self.wake.set(data.get("wake", DEFAULTS["wake"]))
        self.kws_strict.set({"soft": "мягкая (похоже на имя)",
                             "strict": "строгая",
                             "off": "без проверки"}.get(
                                 data.get("kws_strict", "soft"),
                                 "мягкая (похоже на имя)"))
        model = data.get("stt_model", "small")
        self.stt.set("base (быстрее)" if model.startswith("base")
                     else "medium (максимум, медленнее)"
                     if model.startswith("medium") else "small (точнее)")
        provider = _llm_provider_key(data.get("llm_provider", "ollama"))
        self.llm_provider.set(LLM_PROVIDERS[provider])
        llm_model = str(data.get("llm_model")
                        or LLM_DEFAULT_MODELS[provider]).strip()
        if llm_model == LLM_DEFAULT_MODELS["ollama" if provider == "groq"
                                              else "groq"]:
            llm_model = LLM_DEFAULT_MODELS[provider]
        self.llm_model.set(llm_model)
        self.llm_api_key.set(api_key_for_provider(provider))
        self._sync_llm_key_visibility(provider)
        self.history.set(int(data.get("history", 10)))
        md = data.get("media_default", DEFAULTS["media_default"])
        self.media_default.set({"music": "музыка", "video": "видео",
                                "ask": "спрашивать"}.get(md, "музыка"))
        # выбранный голос может отсутствовать в новом списке — берём первый
        if not any(k == self.voice_var.get() for k, _l, _s in self.rows):
            self.voice_var.set(self.rows[0][0])
        self.status(f"Профиль загружен: голос {self.voice_var.get()}")

    def save(self, quiet: bool = False) -> None:
        save_profile(self.state())
        set_api_key(_llm_provider_key(self.llm_provider.get()),
                    self.llm_api_key.get())
        if not quiet:
            self.status("настройки сохранены в ~/.jarvis_gui.json")

    def close(self) -> None:
        self.stop_player()
        self.destroy()


def main() -> int:
    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
