#!/usr/bin/env python3
"""Astra home-screen server: static files + /api/widgets with real data.

Endpoints:
  GET  /home, /comands, /ai, /voice, /workshop, /companion, /settings и вложенные
       /ai/base, /ai/persona, /voice/tts, /voice/wake,
       /settings/commands, /settings/speech, /settings/appearance -> Astra SPA
  GET  /api/widgets          -> { updatedAt, ram, cpu, vram, weather, rates, player }
  GET  /api/player           -> текущий трек, позиция и обложка (для живого обновления плеера)
  GET  /api/player/art/<id>  -> обложка текущего трека (локальный кэш)
  GET  /api/timers           -> { ok, now, timers: [{id,label,due,remaining,total,alarm}] }
  GET  /api/voice/level      -> { ok, speaking, level, ts } громкость голоса для губ
  GET  /api/dance            -> { ok, active, position, duration, ... } танец «танцуй»
  GET  /api/chat/progress?id=... -> фаза, инструмент и размышления текущего хода
  GET  /api/settings/commands -> настройки выполнения команд (переключатель ссылок)
  POST /api/settings/commands -> сохранить переключатель в ~/.jarvis_gui.json
  GET  /api/settings/theme    -> выбранная тема интерфейса для окна таймера
  POST /api/settings/theme    -> сохранить тему в ~/.astra_theme.json
  GET  /api/settings/island   -> положение, размеры и отступы верхнего островка
  POST /api/settings/island   -> сохранить настройки островка в ~/.astra_theme.json
  GET  /api/settings/speech   -> распознаватель, модель Whisper, AEC и наличие ключа Google
  POST /api/settings/speech   -> сохранить настройки речи и ключ Google в секреты
  GET  /api/profile           -> профиль пользователя: имя, дата рождения, рассказ о себе
  POST /api/profile           -> сохранить профиль пользователя в ~/.jarvis_gui.json
  POST /api/chat             -> текстовый запрос к ассистенту
  POST /api/player/toggle|next|previous -> control via playerctl (MPRIS)
  GET/POST /api/agents/*       -> Agent Manager: внешние CLI-агенты и сессии

Run:  python3 server.py [port]     (default port 8899)
"""
import array
import base64
import datetime
import glob
import hashlib
import json
import math
import mimetypes
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
_WORKSPACE_ROOT = os.path.dirname(ROOT)
if _WORKSPACE_ROOT not in sys.path:
    sys.path.insert(0, _WORKSPACE_ROOT)
import astra_timer_theme  # noqa: E402  (общие настройки островка/темы)
import command_engine  # noqa: E402  (локальный редактор/движок команд)
import mcp_runtime  # noqa: E402  (MCP-клиент, сервисы и магазин)
import agent_manager  # noqa: E402  (Agent Manager: внешние CLI-агенты)
import agent_chat_tools  # noqa: E402  (встроенные чатовые инструменты Agent Manager)
import ai_providers  # noqa: E402  (прямые ИИ-провайдеры для блока «ИИ-запрос»)
HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8899"))
SPA_ROUTES = {
    "/step/1", "/step/2",
    "/home", "/comands", "/commands", "/ai", "/voice", "/workshop",
    "/companion", "/settings", "/agents",
    "/ai/base", "/ai/persona",
    "/voice/tts", "/voice/wake",
    "/settings/commands", "/settings/speech", "/settings/appearance",
}
SPA_PREFIXES = ("/ai/", "/voice/", "/settings/", "/agents/")


def is_spa_path(path):
    clean = str(path or "/").rstrip("/") or "/"
    return clean in SPA_ROUTES or any(clean.startswith(prefix) for prefix in SPA_PREFIXES)

mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("model/gltf-binary", ".vrm")

_lock = threading.Lock()
_cache = {}
_cpu_pct = 0.0
_prev_cpu = None

# ── громкость голоса ассистента для губ VRM-модели ───────────────────
_voice_level_lock = threading.Lock()
_voice_level = 0.0
_voice_level_ts = 0.0
_voice_sampler_started = False
VOICE_LEVEL_RATE = 16000
VOICE_LEVEL_CHUNK = VOICE_LEVEL_RATE // 50 * 2   # 20 мс, s16le mono


# ── helpers ──────────────────────────────────────────────────────────
def http_json(url, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": "astra-widgets/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def cached(key, ttl, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[1] < ttl:
            return hit[0]
    try:
        val = fn()
    except Exception:
        val = None
    with _lock:
        if val is None and hit:
            return hit[0]  # keep stale value on network failure
        _cache[key] = (val, time.time())
    return val


# ── system ───────────────────────────────────────────────────────────
def read_ram():
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            name, rest = line.split(":", 1)
            info[name] = int(rest.split()[0])
    total = info["MemTotal"] / 1048576.0
    avail = info.get("MemAvailable", info.get("MemFree", 0)) / 1048576.0
    used = total - avail
    return {
        "pct": round(used / total * 100),
        "used": round(used, 1),
        "total": round(total, 1),
    }


def _read_proc_stat():
    with open("/proc/stat") as f:
        fields = [int(x) for x in f.readline().split()[1:]]
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    return idle, sum(fields)


def _cpu_sampler():
    """Samples /proc/stat every second; _cpu_pct holds smoothed busy %."""
    global _cpu_pct, _prev_cpu
    while True:
        cur = _read_proc_stat()
        if _prev_cpu:
            di = cur[0] - _prev_cpu[0]
            dt = cur[1] - _prev_cpu[1]
            if dt > 0:
                busy = (1 - di / dt) * 100.0
                _cpu_pct = max(0.0, min(100.0, _cpu_pct + (busy - _cpu_pct) * 0.5))
        _prev_cpu = cur
        time.sleep(1)


def read_cpu_temp():
    for temp_path in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        zone = temp_path.rsplit("/", 2)[-2]
        try:
            with open(f"/sys/class/thermal/{zone}/type") as f:
                if f.read().strip() != "x86_pkg_temp":
                    continue
            with open(temp_path) as f:
                t = int(f.read()) / 1000.0
            if 10 < t < 120:
                return round(t)
        except Exception:
            continue
    return None


def read_vram():
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used,memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4)
            if out.returncode == 0 and out.stdout.strip():
                used_s, total_s = out.stdout.strip().splitlines()[0].split(",")
                used, total = int(used_s), int(total_s)
                if total > 0:
                    return {"pct": round(used / total * 100),
                            "used": round(used / 1024, 1),
                            "total": round(total / 1024, 1)}
        except Exception:
            pass
    for used_path in glob.glob("/sys/class/drm/card*/device/mem_info_vram_used"):
        try:
            with open(used_path) as f:
                used = int(f.read())
            with open(used_path.replace("_used", "_total")) as f:
                total = int(f.read())
            if total > 0:
                return {"pct": round(used / total * 100),
                        "used": round(used / 2 ** 30, 1),
                        "total": round(total / 2 ** 30, 1)}
        except Exception:
            continue
    return None


# ── weather / rates ──────────────────────────────────────────────────
def fetch_geo():
    for url in ("https://ipwho.is/", "http://ip-api.com/json/"):
        try:
            d = http_json(url, timeout=5)
            if d.get("success") is False:
                continue
            lat = d.get("latitude", d.get("lat"))
            lon = d.get("longitude", d.get("lon"))
            if lat and lon:
                return {"lat": lat, "lon": lon, "city": d.get("city") or ""}
        except Exception:
            continue
    return {"lat": 55.75, "lon": 37.62, "city": "Москва"}


def fetch_weather():
    geo = cached("geo", 86400, fetch_geo)
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
           "&current=temperature_2m,weather_code,is_day"
           % (geo["lat"], geo["lon"]))
    d = http_json(url, timeout=6)
    cur = d["current"]
    return {"temp": cur["temperature_2m"], "code": cur["weather_code"],
            "day": cur.get("is_day", 1), "city": geo.get("city", "")}


def fetch_rates():
    last_err = None
    for _ in range(2):
        try:
            d = http_json("https://www.cbr-xml-daily.ru/daily_json.js", timeout=6)
            usd = d["Valute"]["USD"]
            value = float(str(usd["Value"]).replace(",", "."))
            prev = float(str(usd["Previous"]).replace(",", "."))
            change = (value - prev) / prev * 100 if prev else None
            return {"usd": value,
                    "change": round(change, 2) if change is not None else None}
        except Exception as exc:
            last_err = exc
    try:
        d = http_json("https://open.er-api.com/v6/latest/USD", timeout=6)
        return {"usd": d["rates"]["RUB"], "change": None}
    except Exception:
        raise last_err


# ── player (MPRIS via playerctl) ─────────────────────────────────────
SOURCE_NAMES = {
    "chromium": "Chrome", "google-chrome": "Chrome", "chrome": "Chrome",
    "firefox": "Firefox", "brave-browser": "Brave", "opera": "Opera",
    "spotify": "Spotify", "vlc": "VLC", "mpv": "mpv",
    "rhythmbox": "Rhythmbox", "audacious": "Audacious", "smplayer": "SMPlayer",
    "ncspot": "ncspot", "plasma-browser-integration": "Браузер",
}


def pctl(args, timeout=4):
    return subprocess.run(["playerctl", *args],
                          capture_output=True, text=True, timeout=timeout)


_ART_LOCK = threading.Lock()
_ART_CACHE = {}
_ART_MAX = 12
_ART_MAX_BYTES = 4 * 1024 * 1024
_ART_KEY_RE = re.compile(r"^[a-f0-9]{24}$")


def _sniff_image_mime(data):
    if not data:
        return ""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return "image/avif"
    return ""


def _store_player_art(key, data, mime):
    with _ART_LOCK:
        if key in _ART_CACHE:
            return
        _ART_CACHE[key] = {"data": data, "mime": mime}
        while len(_ART_CACHE) > _ART_MAX:
            oldest = next(iter(_ART_CACHE))
            _ART_CACHE.pop(oldest, None)


def player_art_data(key):
    key = str(key or "")
    if not _ART_KEY_RE.fullmatch(key):
        return None
    with _ART_LOCK:
        hit = _ART_CACHE.get(key)
        if not hit:
            return None
        return {"data": hit["data"], "mime": hit["mime"]}


def resolve_player_art(raw):
    """Вернуть URL обложки для браузера: remote как есть, локальные — через кэш."""
    raw = str(raw or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low.startswith("http://") or low.startswith("https://"):
        return raw
    try:
        if low.startswith("data:image/"):
            match = re.match(
                r"^data:(image/[a-z0-9.+-]+);base64,(.*)$", raw, re.I | re.S)
            if not match:
                return ""
            declared = match.group(1).lower().replace("image/jpg", "image/jpeg")
            if declared not in ("image/jpeg", "image/png", "image/webp",
                                "image/gif", "image/avif"):
                return ""
            payload = match.group(2)
            if len(payload) > 8_000_000:
                return ""
            key = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
            if player_art_data(key):
                return f"/api/player/art/{key}"
            try:
                data = base64.b64decode(payload, validate=False)
            except Exception:
                return ""
            if not data or len(data) > _ART_MAX_BYTES:
                return ""
            mime = _sniff_image_mime(data)
            if not mime:
                return ""
            _store_player_art(key, data, mime)
            return f"/api/player/art/{key}"
        if low.startswith("file://"):
            parsed = urllib.parse.urlparse(raw)
            if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
                return ""
            path = urllib.request.url2pathname(
                urllib.parse.unquote(parsed.path or ""))
            if not path or not os.path.isfile(path):
                return ""
            info = os.stat(path)
            if info.st_size <= 0 or info.st_size > _ART_MAX_BYTES:
                return ""
            signature = f"{raw}\0{info.st_mtime_ns}\0{info.st_size}\0{info.st_ino}"
            key = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:24]
            if player_art_data(key):
                return f"/api/player/art/{key}"
            with open(path, "rb") as f:
                data = f.read(_ART_MAX_BYTES + 1)
            if not data or len(data) > _ART_MAX_BYTES:
                return ""
            mime = _sniff_image_mime(data)
            if not mime:
                return ""
            _store_player_art(key, data, mime)
            return f"/api/player/art/{key}"
    except Exception:
        return ""
    return ""


def read_player():
    if not shutil.which("playerctl"):
        return {"available": False, "playing": False, "art_url": ""}
    try:
        out = pctl(["-a", "metadata", "--format",
                    "{{playerName}}\t{{status}}\t{{title}}\t{{artist}}\t"
                    "{{mpris:length}}\t{{mpris:artUrl}}"])
    except Exception:
        return {"available": True, "playing": False, "art_url": ""}
    rows = []
    for line in out.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 5 and parts[1] in ("Playing", "Paused", "Stopped"):
            rows.append(parts)
    if not rows:
        return {"available": True, "playing": False, "title": "",
                "artist": "", "source": "", "position": 0, "length": 0,
                "art_url": ""}
    chosen = (next((r for r in rows if r[1] == "Playing"), None)
              or next((r for r in rows if r[1] == "Paused"), None)
              or rows[0])
    name, status, title, artist, length_us = chosen[:5]
    art_raw = chosen[5] if len(chosen) > 5 else ""
    art_url = resolve_player_art(art_raw)
    position = 0.0
    try:
        position = float(pctl(["-p", name, "position"]).stdout.strip())
    except Exception:
        pass
    try:
        length = int(length_us) / 1e6 if length_us.strip() else 0.0
    except Exception:
        length = 0.0
    return {"available": True, "playing": status == "Playing",
            "title": title, "artist": artist,
            "source": SOURCE_NAMES.get(name, name),
            "position": round(position, 1), "length": round(length, 1),
            "art_url": art_url}


PLAYER_CMDS = {"toggle": "play-pause", "next": "next", "previous": "previous"}


def player_cmd(cmd):
    if cmd not in PLAYER_CMDS or not shutil.which("playerctl"):
        return False
    try:
        return pctl([PLAYER_CMDS[cmd]]).returncode == 0
    except Exception:
        return False


# ── громкость голоса для губ 3D-компаньона ───────────────────────────
def _voice_level_sampler():
    """Слушать monitor системного выхода через parec и писать RMS-уровень.

    Работает непрерывно и очень дёшево (20-мс куски s16le mono). Если
    parec/pulse недоступны, поток просто перезапускается раз в секунду;
    сам сервер и остальные API при этом не страдают. Гейт «говорит ли
    сейчас ассистент» ставится уже в read_voice_level() по state-файлу.
    """
    global _voice_level, _voice_level_ts
    while True:
        proc = None
        try:
            proc = subprocess.Popen(
                ["parec", "--format=s16le", "--rate=16000", "--channels=1",
                 "--latency-msec=20", "-d", "@DEFAULT_MONITOR@"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0)
            while True:
                raw = b""
                while len(raw) < VOICE_LEVEL_CHUNK:
                    part = proc.stdout.read(VOICE_LEVEL_CHUNK - len(raw))
                    if not part:
                        break
                    raw += part
                if len(raw) < VOICE_LEVEL_CHUNK:
                    break
                usable = len(raw) - (len(raw) % 2)
                if usable <= 0:
                    continue
                samples = array.array("h")
                samples.frombytes(raw[:usable])
                if sys.byteorder == "big":
                    samples.byteswap()
                energy = sum(v * v for v in samples)
                if not samples:
                    continue
                rms = math.sqrt(energy / len(samples)) / 32768.0
                # Речь обычно даёт RMS 0.02–0.15; растягиваем в 0..1.
                level = min(1.0, rms * 5.5)
                if level < 0.018:
                    level = 0.0
                with _voice_level_lock:
                    _voice_level = level
                    _voice_level_ts = time.time()
        except Exception:
            pass
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        time.sleep(0.8)


def start_voice_level_sampler():
    global _voice_sampler_started
    with _voice_level_lock:
        if _voice_sampler_started:
            return
        _voice_sampler_started = True
    threading.Thread(target=_voice_level_sampler, daemon=True,
                     name="voice-level").start()


def read_voice_level():
    """Текущий уровень голоса для /api/voice/level (только когда говорит)."""
    try:
        speaking = read_jarvis_state().get("mode") == "speaking"
    except Exception:
        speaking = False
    with _voice_level_lock:
        level = _voice_level
        ts = _voice_level_ts
    now = time.time()
    if now - ts > 0.45:
        level = 0.0
    return {"ok": True, "speaking": bool(speaking),
            "level": round(max(0.0, min(1.0, level)), 4),
            "ts": round(ts, 3), "now": round(now, 3)}


def read_dance_state():
    """Состояние офлайн-команды «танцуй» для 3D-компаньона.

    voice.py пишет ~/.jarvis_dance.json при старте трека и по его окончании.
    Дополнительный предохранитель по duration не даёт анимации зависнуть,
    если голосовой процесс был убит во время воспроизведения.
    """
    now = time.time()
    try:
        with open(JARVIS_DANCE, encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        st = {}
    try:
        started = float(st.get("started_at") or 0.0)
    except (TypeError, ValueError):
        started = 0.0
    try:
        duration = max(0.0, float(st.get("duration") or 0.0))
    except (TypeError, ValueError):
        duration = 0.0
    elapsed = max(0.0, now - started) if started > 0 else 0.0
    active = bool(st.get("active")) and started > 0 and duration > 0 and elapsed <= duration + 0.08
    position = min(duration, elapsed) if started > 0 else 0.0
    return {
        "ok": True,
        "active": active,
        "id": str(st.get("id") or ""),
        "title": str(st.get("title") or ""),
        "track": str(st.get("track") or ""),
        "animation": str(st.get("animation") or ""),
        "started_at": round(started, 6),
        "duration": round(duration, 4),
        "elapsed": round(elapsed, 4),
        "position": round(max(0.0, position), 4),
        "now": round(now, 6),
    }


# ── jarvis text bridge (Astra ↔ voice.py) ─────────────────────────────
JARVIS_STATE = os.path.expanduser("~/.jarvis_state.json")
JARVIS_DANCE = os.path.expanduser("~/.jarvis_dance.json")
JARVIS_TIMERS = os.path.expanduser("~/.jarvis_timers.json")
JARVIS_PROFILE = os.path.expanduser("~/.jarvis_gui.json")
JARVIS_TEXT_IN = os.path.expanduser("~/.jarvis_text_in.json")
JARVIS_TEXT_OUT = os.path.expanduser("~/.jarvis_text_out.json")
JARVIS_PROGRESS = os.path.expanduser("~/.jarvis_progress.json")
JARVIS_FORCE = os.path.expanduser("~/.jarvis_force_listen")
JARVIS_RUN = os.path.expanduser("~/jarvis_run.py")
TTS_PY = os.path.expanduser("~/.venvs/tts/bin/python")
_chat_lock = threading.Lock()


def read_jarvis_state():
    try:
        with open(JARVIS_STATE, encoding="utf-8") as f:
            st = json.load(f)
        return {"mode": st.get("mode") or "offline",
                "activity": st.get("activity") or "",
                "detail": st.get("detail") or "",
                "since": st.get("since"),
                "pid": st.get("pid")}
    except Exception:
        return {"mode": "offline", "activity": "", "detail": "",
                "since": None, "pid": None}


def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return True
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _drop_bridge_request(req_id):
    """Убрать наш необработанный запрос, чтобы он не всплыл после рестарта."""
    try:
        with open(JARVIS_TEXT_IN, encoding="utf-8") as f:
            cur = json.load(f)
        if str(cur.get("id")) == str(req_id):
            os.unlink(JARVIS_TEXT_IN)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass


def read_assistant_profile():
    """Имя и род из профиля: для подписи «твоя/твой <имя>»."""
    wake = ""
    gender = "male"
    try:
        with open(JARVIS_PROFILE, encoding="utf-8") as f:
            prof = json.load(f)
        raw = prof.get("wake")
        if isinstance(raw, (list, tuple)):
            wake = ", ".join(str(x) for x in raw)
        else:
            wake = str(raw or "")
        g = str(prof.get("wake_gender") or "").strip().lower()
        if g in ("female", "женский", "жен", "ж", "f"):
            gender = "female"
    except (OSError, ValueError, TypeError):
        pass
    first = next((part.strip() for part in wake.split(",") if part.strip()), "")
    name = " ".join(first.split()).strip()
    if not name:
        name = "Джарвис"
    else:
        name = name[:1].upper() + name[1:]
    return {"name": name, "gender": gender}


def read_assistant_name():
    """Имя для кнопки запуска (совместимость со старыми вызовами)."""
    return read_assistant_profile()["name"]


def read_chat_progress(req_id):
    """Живой прогресс хода из voice.py: фаза, инструмент, размышления."""
    if not req_id:
        return {"ok": True, "active": False}
    try:
        with open(JARVIS_PROGRESS, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return {"ok": True, "active": False}
    if str(data.get("id") or "") != str(req_id) or not data.get("active"):
        return {"ok": True, "active": False}
    return {
        "ok": True,
        "active": True,
        "phase": str(data.get("phase") or "thinking")[:40],
        "activity": str(data.get("activity") or "")[:160],
        "tool": str(data.get("tool") or "")[:80],
        "tool_args": str(data.get("tool_args") or "")[:240],
        "thinking": str(data.get("thinking") or "")[-4000:],
        "ts": data.get("ts"),
    }


def read_timers():
    """Активные таймеры ассистента (файл пишет voice.py, здесь только чтение)."""
    now = time.time()
    try:
        with open(JARVIS_TIMERS, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError, TypeError):
        raw = []
    if not isinstance(raw, list):
        raw = []
    timers = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            due = float(item.get("due"))
            tid = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if due <= 0:
            continue
        label = " ".join(str(item.get("label") or "").split())[:200]
        if not label:
            label = "Таймер"
        try:
            created = float(item.get("created") or 0)
        except (TypeError, ValueError):
            created = 0.0
        total = max(0.0, due - created) if 0 < created <= due else 0.0
        timers.append({
            "id": tid,
            "label": label,
            "due": due,
            "created": created if created > 0 else None,
            "total": total,
            "remaining": max(0.0, due - now),
            "alarm": bool(item.get("alarm")),
        })
    timers.sort(key=lambda t: t["due"])
    return {"ok": True, "now": now, "timers": timers}


_mcp_runtime = None
_mcp_runtime_lock = threading.Lock()


def get_mcp_runtime():
    global _mcp_runtime
    if _mcp_runtime is None:
        with _mcp_runtime_lock:
            if _mcp_runtime is None:
                _mcp_runtime = mcp_runtime.MCPRuntime()
    return _mcp_runtime


def _command_mcp_invoke(service, tool, arguments):
    """MCP-блоки команд вызывают runtime напрямую, без лишнего HTTP-круга."""
    return get_mcp_runtime().call_mcp_tool(service, tool, arguments)


command_engine.set_mcp_invoker(_command_mcp_invoke)

# ── Agent Manager: внешние CLI-агенты (Codex, Claude Code, OpenCode, ...) ──
_agent_manager = None
_agent_manager_lock = threading.Lock()


def get_agent_manager():
    global _agent_manager
    if _agent_manager is None:
        with _agent_manager_lock:
            if _agent_manager is None:
                _agent_manager = agent_manager.AgentManager()
    return _agent_manager


def _command_agent_task(payload):
    """Блок «Дать задачу агенту» запускает сессию в общем Agent Manager."""
    data = payload if isinstance(payload, dict) else {}
    provider = data.get("provider")
    model = data.get("model")
    try:
        summary = get_agent_manager().start_session(
            data.get("agent_id") or data.get("agent"),
            data.get("prompt"),
            cwd=data.get("cwd") or None,
            create_cwd=bool(data.get("create_cwd")),
            provider=provider if provider not in ("", None) else None,
            model=model if model not in ("", None) else None,
            permission_mode=data.get("permission_mode") or None,
            origin="chat",
            persist_selection=False,
        )
        return {"ok": True, "session": summary}
    except agent_manager.AgentError as exc:
        return {"ok": False, "error": exc.message}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


command_engine.set_agent_task_invoker(_command_agent_task)


def shutdown_agent_manager():
    global _agent_manager
    mgr = _agent_manager
    if mgr is not None:
        try:
            mgr.shutdown()
        except Exception as exc:  # noqa: BLE001
            print(f"[agents] shutdown: {exc}", flush=True)


def _agents_api(handler, fn):
    try:
        result = fn()
        if result is not None:
            handler.send_json(result)
        return True
    except agent_manager.AgentError as exc:
        handler.send_json({"ok": False, "error": exc.message}, exc.status)
        return True
    except (BrokenPipeError, ConnectionResetError):
        return True
    except Exception as exc:  # noqa: BLE001
        handler.send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)
        return True


_AGENT_SESSION_RE = re.compile(r"^/api/agents/sessions/([^/]+)(?:/(events|raw|stop|restart|continue|input|permission|permission-mode))?$")


def _agent_session_route(path):
    match = _AGENT_SESSION_RE.match(path)
    if not match:
        return None, None
    return urllib.parse.unquote(match.group(1)), match.group(2)


def _assistant_tool_schemas():
    """Встроенные инструменты Agent Manager + включённые MCP-сервисы."""
    tools = agent_chat_tools.tool_definitions(get_agent_manager())
    try:
        tools = tools + get_mcp_runtime().assistant_tools()
    except Exception as exc:  # noqa: BLE001
        print(f"[mcp] assistant_tools: {exc}", flush=True)
    return tools


def handle_agents_get(handler, path, query):
    if path == "/api/agents":
        return _agents_api(handler, lambda: get_agent_manager().list_agents())
    if path == "/api/agents/permissions":
        return _agents_api(handler, lambda: {"ok": True, "permissions": get_agent_manager().permission_snapshot()})
    if path == "/api/agents/sessions":
        qs = urllib.parse.parse_qs(query)
        limit = (qs.get("limit") or ["50"])[0]
        def list_sessions_with_permissions():
            data = get_agent_manager().list_sessions(limit=limit)
            data["permissions"] = get_agent_manager().permission_snapshot()
            return data
        return _agents_api(handler, list_sessions_with_permissions)
    sid, action = _agent_session_route(path)
    if sid:
        qs = urllib.parse.parse_qs(query)
        if action is None:
            return _agents_api(handler, lambda: get_agent_manager().session_detail(sid))
        if action == "events":
            after = (qs.get("after") or ["0"])[0]
            limit = (qs.get("limit") or ["500"])[0]
            return _agents_api(
                handler, lambda: get_agent_manager().session_events(sid, after=after, limit=limit))
        if action == "raw":
            tail = (qs.get("tail") or [str(agent_manager.MAX_RAW_TAIL)])[0]
            if (qs.get("download") or ["0"])[0] in ("1", "true", "yes"):
                def send_raw_file():
                    data = get_agent_manager().raw_log(sid, tail_bytes=tail)
                    body = str(data.get("raw_log") or "").encode("utf-8", "replace")
                    handler.send_response(200)
                    handler.send_header("Content-Type", "text/plain; charset=utf-8")
                    handler.send_header("Content-Disposition",
                                        f'attachment; filename="astra-{sid}.log"')
                    handler.send_header("Cache-Control", "no-store")
                    handler.send_header("Content-Length", str(len(body)))
                    handler.end_headers()
                    handler.wfile.write(body)
                    return None
                return _agents_api(handler, send_raw_file)
            return _agents_api(handler, lambda: get_agent_manager().raw_log(sid, tail_bytes=tail))
    return False


def handle_agents_post(handler, path, body):
    if not path.startswith("/api/agents/"):
        return False
    if path == "/api/agents/check":
        return _agents_api(handler, lambda: get_agent_manager().check_agents(force=True))
    if path == "/api/agents/permissions":
        def save_permissions():
            result = get_agent_manager().update_permission_settings(
                body.get("target"),
                mode=body.get("mode") if "mode" in body else None,
                agent_id=body.get("agent_id") or body.get("agent"),
                reset=bool(body.get("reset")),
            )
            result["permissions"] = get_agent_manager().permission_snapshot()
            return result
        return _agents_api(handler, save_permissions)
    if path == "/api/agents/preferences":
        def save_preferences():
            return get_agent_manager().set_agent_preferences(
                body.get("agent_id") or body.get("agent"),
                provider=body.get("provider") if "provider" in body else None,
                model=body.get("model") if "model" in body else None,
                reset=bool(body.get("reset")),
            )
        return _agents_api(handler, save_preferences)
    if path == "/api/agents/sessions":
        def start():
            provider = body.get("provider") if "provider" in body else None
            model = body.get("model") if "model" in body else None
            return {"ok": True, "session": get_agent_manager().start_session(
                body.get("agent_id") or body.get("agent"), body.get("prompt"),
                cwd=body.get("cwd") or None,
                create_cwd=bool(body.get("create_cwd")),
                provider=provider, model=model,
                permission_mode=body.get("permission_mode") if "permission_mode" in body else None,
                origin=body.get("origin") or "ui",
            )}
        return _agents_api(handler, start)
    sid, action = _agent_session_route(path)
    if not sid or not action:
        return False
    mgr = get_agent_manager()
    if action == "stop":
        return _agents_api(handler, lambda: mgr.stop_session(sid))
    if action == "restart":
        return _agents_api(handler, lambda: mgr.restart_session(
            sid, cwd=body.get("cwd") or None, create_cwd=bool(body.get("create_cwd"))))
    if action == "continue":
        prompt = body.get("prompt") if "prompt" in body else None
        return _agents_api(handler, lambda: mgr.continue_session(
            sid, prompt, cwd=body.get("cwd") or None,
            create_cwd=bool(body.get("create_cwd"))))
    if action == "input":
        enter = body.get("enter", True)
        return _agents_api(handler, lambda: mgr.send_input(
            sid, body.get("text") if body.get("text") is not None else body.get("input") or "",
            enter=bool(enter)))
    if action == "permission":
        return _agents_api(handler, lambda: mgr.respond_permission(
            sid, body.get("request_id"), body.get("decision")))
    if action == "permission-mode":
        return _agents_api(handler, lambda: mgr.set_session_permission_mode(
            sid, body.get("permission_mode") or body.get("mode")))
    return False


def _read_json_body(handler):
    try:
        length = int(handler.headers.get("Content-Length") or 0)
        if length > 2_000_000:
            return {}
        data = json.loads(handler.rfile.read(length) or b"{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _mcp_api(handler, fn):
    try:
        handler.send_json(fn())
    except mcp_runtime.RuntimeErrorMCP as exc:
        handler.send_json({"ok": False, "error": exc.message}, exc.status)
    except Exception as exc:  # noqa: BLE001
        handler.send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)


def handle_mcp_get(handler, path):
    if path == "/api/mcp/catalog":
        _mcp_api(handler, lambda: get_mcp_runtime().catalog())
        return True
    if path == "/api/mcp/state":
        _mcp_api(handler, lambda: get_mcp_runtime().snapshot())
        return True
    if path == "/api/mcp/assistant/tools":
        _mcp_api(handler, lambda: {"ok": True, "tools": _assistant_tool_schemas()})
        return True
    return False


def handle_mcp_post(handler, path, body):
    if not path.startswith("/api/mcp/"):
        return False
    rt = get_mcp_runtime()
    if path == "/api/mcp/master":
        _mcp_api(handler, lambda: rt.set_master(bool(body.get("enabled"))))
        return True
    if path == "/api/mcp/store/install":
        _mcp_api(handler, lambda: rt.install_service(body.get("id")))
        return True
    if path == "/api/mcp/store/uninstall":
        _mcp_api(handler, lambda: rt.uninstall_service(body.get("id")))
        return True
    if path == "/api/mcp/service/toggle":
        _mcp_api(handler, lambda: rt.toggle_service(body.get("id"), bool(body.get("enabled"))))
        return True
    if path == "/api/mcp/service/credentials":
        _mcp_api(handler, lambda: rt.save_credentials(
            body.get("id"), body.get("values") or {}, clear=body.get("clear") or []))
        return True
    if path == "/api/mcp/service/test":
        _mcp_api(handler, lambda: rt.test_service(body.get("id")))
        return True
    if path == "/api/mcp/custom/add":
        _mcp_api(handler, lambda: rt.add_custom(
            body.get("name"), body.get("transport") or "stdio", body.get("target")))
        return True
    if path == "/api/mcp/custom/toggle":
        _mcp_api(handler, lambda: rt.toggle_custom(body.get("id"), bool(body.get("enabled"))))
        return True
    if path == "/api/mcp/custom/delete":
        _mcp_api(handler, lambda: rt.delete_custom(body.get("id")))
        return True
    if path == "/api/mcp/assistant/call":
        name = str(body.get("name") or "").strip()
        arguments = body.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        if name.startswith(agent_chat_tools.PREFIX):
            _mcp_api(handler, lambda: agent_chat_tools.call_tool(
                get_agent_manager(), name, arguments))
        else:
            _mcp_api(handler, lambda: rt.assistant_call(name, arguments))
        return True
    if path == "/api/mcp/tool":
        sid = str(body.get("service") or body.get("id") or "").strip()
        tool = str(body.get("tool") or body.get("name") or "").strip()
        arguments = body.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        _mcp_api(handler, lambda: rt.call_mcp_tool(sid, tool, arguments))
        return True
    return False


def jarvis_chat(text, timeout=180, progress_id=""):
    # Пользовательские команды с офлайн-триггерами выполняются локально и
    # работают даже при выключенном голосовом ассистенте/без LLM.
    try:
        matched = command_engine.match_and_run(text)
    except Exception as exc:
        matched = {"matched": True, "ok": False,
                   "reply": f"Не удалось выполнить команду: {exc}",
                   "command_name": "", "steps": []}
    if matched is not None:
        ok = bool(matched.get("ok"))
        reply = matched.get("reply") or ("Готово." if ok else "Команда не выполнена.")
        messages = matched.get("messages")
        if isinstance(messages, list):
            messages = [str(part).strip() for part in messages if str(part or "").strip()]
        else:
            messages = []
        if not messages:
            messages = [reply]
        return {
            "ok": True,
            "reply": reply,
            "messages": messages,
            "code": 0 if ok else 1,
            "command": {
                "id": matched.get("command_id"),
                "name": matched.get("command_name"),
                "ok": ok,
            },
            "command_result": matched,
        }
    start_state = read_jarvis_state()
    if start_state["mode"] == "offline":
        return {"ok": False, "reason": "offline"}
    if not _chat_lock.acquire(blocking=False):
        return {"ok": False, "reason": "busy"}
    try:
        start_pid = start_state.get("pid")
        rid = f"{int(time.time() * 1000)}-{os.urandom(4).hex()}"
        tmp = JARVIS_TEXT_IN + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"id": rid, "text": text,
                       "progress_id": str(progress_id or rid),
                       "ts": time.time()}, f, ensure_ascii=False)
        os.replace(tmp, JARVIS_TEXT_IN)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with open(JARVIS_TEXT_OUT, encoding="utf-8") as f:
                    out = json.load(f)
                if str(out.get("id")) == rid:
                    try:
                        os.unlink(JARVIS_TEXT_OUT)
                    except OSError:
                        pass
                    if out.get("error"):
                        return {"ok": False, "reason": out["error"]}
                    return {"ok": True, "reply": out.get("reply") or "",
                            "code": out.get("code")}
            except FileNotFoundError:
                pass
            except json.JSONDecodeError:
                pass
            # Если голосовой процесс выключили или перезапустили, старый
            # запрос уже никто не обслуживает: не держим мьютекс до таймаута.
            st = read_jarvis_state()
            if st["mode"] == "offline":
                _drop_bridge_request(rid)
                return {"ok": False, "reason": "offline"}
            st_pid = st.get("pid")
            if start_pid and ((st_pid and st_pid != start_pid)
                              or not _pid_alive(start_pid)):
                _drop_bridge_request(rid)
                return {"ok": False, "reason": "restarted"}
            time.sleep(0.25)
        _drop_bridge_request(rid)
        return {"ok": False, "reason": "timeout"}
    finally:
        _chat_lock.release()


def jarvis_mic():
    if read_jarvis_state()["mode"] == "offline":
        return {"ok": False, "reason": "offline"}
    try:
        with open(JARVIS_FORCE, "w", encoding="utf-8") as f:
            f.write(str(time.time()))
        return {"ok": True}
    except OSError as exc:
        return {"ok": False, "reason": str(exc)}


def jarvis_launch():
    if read_jarvis_state()["mode"] != "offline":
        return {"ok": True, "already": True}
    if not (os.path.isfile(JARVIS_RUN) and os.path.isfile(TTS_PY)):
        return {"ok": False, "reason": "not-found"}
    try:
        logf = open(os.path.expanduser("~/.jarvis_logs/astra_launch.log"),
                    "a", encoding="utf-8")
        subprocess.Popen([TTS_PY, JARVIS_RUN],
                         start_new_session=True,
                         stdout=logf, stderr=logf,
                         cwd=os.path.expanduser("~"))
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


# ── настройки выполнения команд (независимо от старого пульта) ────────
GUI_PROFILE = os.path.expanduser(
    os.environ.get("ASTRA_GUI_PROFILE") or "~/.jarvis_gui.json")


def read_command_settings():
    data = {}
    try:
        with open(GUI_PROFILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        pass
    except Exception as exc:
        return {"ok": False, "error": f"не удалось прочитать настройки: {exc}"}
    if not isinstance(data, dict):
        data = {}
    return {
        "ok": True,
        "switch_url_workspace": bool(data.get("switch_url_workspace", True)),
    }


def save_command_settings(body):
    body = dict(body or {})
    if ("switch_url_workspace" in body
            and not isinstance(body["switch_url_workspace"], bool)):
        return {"ok": False, "error": "switch_url_workspace должен быть true/false"}
    data = {}
    try:
        with open(GUI_PROFILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        pass
    except Exception as exc:
        return {"ok": False, "error": f"не удалось прочитать настройки: {exc}"}
    if not isinstance(data, dict):
        data = {}
    if "switch_url_workspace" in body:
        data["switch_url_workspace"] = body["switch_url_workspace"]
    tmp = GUI_PROFILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, GUI_PROFILE)
    except Exception as exc:
        return {"ok": False, "error": f"не удалось сохранить настройки: {exc}"}
    return {
        "ok": True,
        "settings": {
            "switch_url_workspace": bool(data.get("switch_url_workspace", True)),
        },
    }


# ── профиль пользователя (имя, дата рождения, о себе) ─────────────────
USER_PROFILE_FIELDS = ("user_name", "user_birthday", "user_about")
USER_PROFILE_NAME_MAX = 32
USER_PROFILE_ABOUT_MAX = 500
USER_PROFILE_LOCK = threading.RLock()


def _normalize_profile_name(value):
    text = " ".join(str(value or "").split())
    return "".join(ch for ch in text if ch.isprintable())


def _normalize_profile_about(value):
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _profile_birth_date(value):
    """Вернуть (ok, 'YYYY-MM-DD'|'', ошибка). Пустая дата допустима."""
    text = str(value or "").strip()
    if not text:
        return True, "", ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return False, "", "дата рождения должна быть в формате ГГГГ-ММ-ДД"
    try:
        parsed = datetime.date.fromisoformat(text)
    except ValueError:
        return False, "", "такая дата рождения не существует"
    if parsed > datetime.date.today():
        return False, "", "дата рождения не может быть в будущем"
    if parsed.year < 1900:
        return False, "", "слишком давняя дата рождения"
    return True, parsed.isoformat(), ""


def _user_profile_from_data(data):
    data = data if isinstance(data, dict) else {}
    ok, birthday, _ = _profile_birth_date(data.get("user_birthday"))
    return {
        "name": _normalize_profile_name(data.get("user_name"))[:USER_PROFILE_NAME_MAX],
        "birth_date": birthday if ok else "",
        "about": _normalize_profile_about(data.get("user_about"))[:USER_PROFILE_ABOUT_MAX],
    }


def read_user_profile():
    try:
        data = _read_json_dict(GUI_PROFILE, "настройки")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "profile": _user_profile_from_data(data),
        "has_profile": any(key in data for key in USER_PROFILE_FIELDS),
    }


def save_user_profile(body):
    if not isinstance(body, dict):
        return {"ok": False, "error": "нужен объект профиля"}
    with USER_PROFILE_LOCK:
        try:
            data = _read_json_dict(GUI_PROFILE, "настройки")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        touched = False
        if "name" in body:
            if not isinstance(body["name"], str):
                return {"ok": False, "error": "имя должно быть строкой"}
            name = _normalize_profile_name(body["name"])
            if not name:
                return {"ok": False, "error": "имя не может быть пустым"}
            if len(name) > USER_PROFILE_NAME_MAX:
                return {"ok": False,
                        "error": f"имя длиннее {USER_PROFILE_NAME_MAX} символов"}
            if not re.search(r"[^\W_]", name, re.UNICODE):
                return {"ok": False,
                        "error": "в имени должна быть хотя бы одна буква или цифра"}
            data["user_name"] = name
            touched = True
        if "birth_date" in body:
            if not isinstance(body["birth_date"], str):
                return {"ok": False, "error": "дата рождения должна быть строкой"}
            ok, birthday, error = _profile_birth_date(body["birth_date"])
            if not ok:
                return {"ok": False, "error": error}
            data["user_birthday"] = birthday
            touched = True
        if "about" in body:
            if not isinstance(body["about"], str):
                return {"ok": False, "error": "рассказ о себе должен быть строкой"}
            about = _normalize_profile_about(body["about"])
            if len(about) > USER_PROFILE_ABOUT_MAX:
                return {"ok": False,
                        "error": f"рассказ о себе длиннее {USER_PROFILE_ABOUT_MAX} символов"}
            data["user_about"] = about
            touched = True
        if not touched:
            return {"ok": False, "error": "нет полей профиля для сохранения"}
        try:
            _write_json_dict(GUI_PROFILE, data)
        except Exception as exc:                 # noqa: BLE001
            return {"ok": False, "error": f"не удалось сохранить профиль: {exc}"}
    return {
        "ok": True,
        "profile": _user_profile_from_data(data),
        "has_profile": True,
    }


# ── тема интерфейса для отдельного окна таймера ───────────────────────
THEME_FILE = os.path.expanduser(os.environ.get("ASTRA_THEME_FILE")
                                or "~/.astra_theme.json")
THEME_DEFAULT = {
    "color_scheme": "dark",
    "color_theme": "obsidian",
    "background": "sketch",
    "appearance": "default",
    "timer_appearance": "default",
}
THEME_SAVE_LOCK = threading.Lock()
THEME_ALLOWED = {
    "color_scheme": ("dark", "light"),
    "color_theme": ("obsidian", "warm", "cool", "lime"),
    "background": ("sketch", "smoke", "blue", "graphite"),
    "appearance": ("default", "glass", "translucent", "frosted"),
    "timer_appearance": ("default", "glass", "translucent", "frosted"),
}


def normalize_theme_settings(raw):
    data = raw if isinstance(raw, dict) else {}
    result = {}
    for field, allowed in THEME_ALLOWED.items():
        value = str(data.get(field) or "").strip().lower()
        if field == "timer_appearance" and value not in allowed:
            # Старый файл без отдельного стиля таймера: наследуем стиль UI.
            value = result.get("appearance", THEME_DEFAULT["appearance"])
        if value not in allowed:
            value = THEME_DEFAULT[field]
        result[field] = value
    return result


def read_theme_settings():
    persisted = os.path.exists(THEME_FILE)
    try:
        data = _read_json_dict(THEME_FILE, "тему")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "theme": normalize_theme_settings(data),
            "persisted": persisted}


def save_theme_settings(body):
    if not isinstance(body, dict):
        return {"ok": False, "error": "ожидается объект темы"}
    updates = {}
    for field, allowed in THEME_ALLOWED.items():
        if field not in body:
            continue
        if not isinstance(body.get(field), str):
            return {"ok": False, "error": f"{field} должен быть строкой"}
        value = body[field].strip().lower()
        if value not in allowed:
            return {"ok": False,
                    "error": f"{field} должен быть одним из: {', '.join(allowed)}"}
        updates[field] = value
    with THEME_SAVE_LOCK:
        try:
            raw = _read_json_dict(THEME_FILE, "тему")
            current = normalize_theme_settings(raw)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        current.update(updates)
        to_write = dict(current)
        if "island" in raw:
            to_write["island"] = astra_timer_theme.normalize_island_config(
                raw.get("island"))
        try:
            _write_json_dict(THEME_FILE, to_write)
        except Exception as exc:
            return {"ok": False, "error": f"не удалось сохранить тему: {exc}"}
    return {"ok": True, "theme": current}


def read_island_settings():
    try:
        raw = _read_json_dict(THEME_FILE, "настройки островка")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "island": astra_timer_theme.normalize_island_config(raw.get("island")),
        "persisted": "island" in raw,
    }


def save_island_settings(body):
    if not isinstance(body, dict):
        return {"ok": False, "error": "ожидается объект настроек островка"}
    payload = body.get("island") if "island" in body else body
    if not isinstance(payload, dict):
        return {"ok": False, "error": "island должен быть объектом"}
    with THEME_SAVE_LOCK:
        try:
            raw = _read_json_dict(THEME_FILE, "настройки островка")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    current = astra_timer_theme.normalize_island_config(raw.get("island"))
    merged = dict(current)
    fields = astra_timer_theme.ISLAND_CONFIG_FIELDS
    for field in fields:
        if field not in payload:
            continue
        value = payload[field]
        if field == "position":
            if not isinstance(value, str):
                return {"ok": False,
                        "error": "position должен быть строкой"}
            value = value.strip().lower()
            if value not in astra_timer_theme.ISLAND_POSITIONS:
                return {
                    "ok": False,
                    "error": "position должен быть одним из: "
                             + ", ".join(astra_timer_theme.ISLAND_POSITIONS),
                }
            merged[field] = value
            continue
        if field in astra_timer_theme.ISLAND_CONFIG_BOOLS:
            if not isinstance(value, bool):
                return {
                    "ok": False,
                    "error": f"{field} должен быть true или false",
                }
            merged[field] = value
            continue
        if (isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))):
            return {"ok": False, "error": f"{field} должен быть числом"}
        lo, hi = astra_timer_theme.ISLAND_CONFIG_LIMITS[field]
        if float(value) < lo or float(value) > hi:
            return {
                "ok": False,
                "error": f"{field} должен быть в диапазоне от {lo:g} до {hi:g}",
            }
        merged[field] = float(value)
    normalized = astra_timer_theme.normalize_island_config(merged)
    with THEME_SAVE_LOCK:
        try:
            # Перечитываем файл под замком, чтобы не потерять тему,
            # сохранённую параллельным запросом.
            fresh = _read_json_dict(THEME_FILE, "настройки островка")
            fresh = dict(fresh)
            fresh["island"] = normalized
            _write_json_dict(THEME_FILE, fresh)
        except Exception as exc:
            return {"ok": False,
                    "error": f"не удалось сохранить настройки островка: {exc}"}
    return {"ok": True, "island": normalized}


# ── настройки распознавания речи (независимо от старого пульта) ───────
SECRETS_FILE = os.path.expanduser("~/.jarvis_secrets.json")
GOOGLE_SPEECH_KEY_FIELD = "google_speech_api_key"
GOOGLE_SPEECH_API_KEY_ENV = "GOOGLE_SPEECH_API_KEY"
STT_ENGINES = ("whisper", "google")
STT_MODELS = ("base", "small", "medium")


def _read_json_dict(path, label):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as exc:
        raise ValueError(f"не удалось прочитать {label}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _write_json_dict(path, data, mode=None):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)
    if mode is not None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def _google_stt_key_present():
    if str(os.environ.get(GOOGLE_SPEECH_API_KEY_ENV) or "").strip():
        return True
    try:
        secrets = _read_json_dict(SECRETS_FILE, "секреты")
    except ValueError:
        return False
    return bool(str(secrets.get(GOOGLE_SPEECH_KEY_FIELD) or "").strip())


def read_speech_settings():
    try:
        data = _read_json_dict(GUI_PROFILE, "настройки")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    engine = str(data.get("stt_engine") or "whisper").strip().lower()
    if engine not in STT_ENGINES:
        engine = "whisper"
    model = str(data.get("stt_model") or "small").strip().lower()
    if model not in STT_MODELS:
        model = "small"
    return {
        "ok": True,
        "stt_engine": engine,
        "stt_model": model,
        "stt_fast": bool(data.get("stt_fast", True)),
        "aec": bool(data.get("aec", True)),
        "google_key_set": _google_stt_key_present(),
    }


def save_speech_settings(body):
    body = dict(body or {})
    if ("stt_engine" in body
            and str(body["stt_engine"]).strip().lower() not in STT_ENGINES):
        return {"ok": False, "error": "stt_engine должен быть whisper или google"}
    if ("stt_model" in body
            and str(body["stt_model"]).strip().lower() not in STT_MODELS):
        return {"ok": False, "error": "stt_model должен быть base, small или medium"}
    for name, label in (("stt_fast", "stt_fast"), ("aec", "aec")):
        if name in body and not isinstance(body[name], bool):
            return {"ok": False, "error": f"{label} должен быть true/false"}
    raw_key = body.get("google_stt_api_key")
    if raw_key is not None and not isinstance(raw_key, str):
        return {"ok": False, "error": "google_stt_api_key должен быть строкой"}
    clear_key = bool(body.get("clear_google_stt_api_key"))
    new_key = str(raw_key or "").strip()

    try:
        data = _read_json_dict(GUI_PROFILE, "настройки")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if "stt_engine" in body:
        data["stt_engine"] = str(body["stt_engine"]).strip().lower()
    if "stt_model" in body:
        data["stt_model"] = str(body["stt_model"]).strip().lower()
    if "stt_fast" in body:
        data["stt_fast"] = bool(body["stt_fast"])
    if "aec" in body:
        data["aec"] = bool(body["aec"])

    secrets = None
    if clear_key or new_key:
        try:
            secrets = _read_json_dict(SECRETS_FILE, "секреты")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if clear_key and not new_key:
            secrets.pop(GOOGLE_SPEECH_KEY_FIELD, None)
        if new_key:
            secrets[GOOGLE_SPEECH_KEY_FIELD] = new_key
    try:
        _write_json_dict(GUI_PROFILE, data)
        if secrets is not None:
            _write_json_dict(SECRETS_FILE, secrets, mode=0o600)
    except Exception as exc:
        return {"ok": False, "error": f"не удалось сохранить настройки: {exc}"}
    settings = read_speech_settings()
    if not settings.get("ok"):
        return settings
    return {"ok": True, "settings": settings}


# ── jarvis_web пульт: прокси для вкладок ИИ/Голос ─────────────────────
# Свой сервер не дублирует логику пульта: берём готовые /api/* из
# ~/jarvis_web.py (запускаем его сами, без окна, если он ещё не поднят).
PULT_PORT_FILE = os.path.expanduser("~/.jarvis_pult_port")
PULT_PY = os.path.expanduser("~/.venvs/tts/bin/python")
PULT_WEB = os.path.expanduser("~/jarvis_web.py")
_pult_lock = threading.Lock()
_pult_cache = {"url": None}


def _pult_alive(url):
    try:
        with urllib.request.urlopen(url + "/api/status", timeout=0.6) as r:
            return r.status == 200
    except Exception:
        return False


def pult_url():
    """URL живого пульта; при необходимости поднимаем jarvis_web (без окна)."""
    if _pult_cache["url"] and _pult_alive(_pult_cache["url"]):
        return _pult_cache["url"]
    candidates = []
    try:
        saved = open(PULT_PORT_FILE, encoding="utf-8").read().strip()
        if saved.startswith("http"):
            candidates.append(saved)
    except OSError:
        pass
    candidates += [f"http://127.0.0.1:{p}" for p in range(8765, 8781)]
    for url in candidates:
        if _pult_alive(url):
            _pult_cache["url"] = url
            return url
    with _pult_lock:
        if _pult_cache["url"] and _pult_alive(_pult_cache["url"]):
            return _pult_cache["url"]
        if not (os.path.isfile(PULT_PY) and os.path.isfile(PULT_WEB)):
            return None
        try:
            logf = open(os.path.expanduser("~/.jarvis_logs/astra_pult.log"),
                        "a", encoding="utf-8")
            subprocess.Popen([PULT_PY, PULT_WEB, "--no-open"],
                             start_new_session=True,
                             stdout=logf, stderr=logf,
                             cwd=os.path.expanduser("~"))
        except Exception:
            return None
        for _ in range(50):            # до ~10 с: пульт грузит jarvis_gui
            time.sleep(0.2)
            for port in range(8765, 8781):
                url = f"http://127.0.0.1:{port}"
                if _pult_alive(url):
                    _pult_cache["url"] = url
                    return url
    return None


def pult_call(method, rest, body=None, timeout=60):
    """Проксирует запрос на пульт; rest вида '/settings?x=1'."""
    base = pult_url()
    if not base:
        return {"ok": False, "error": "pult-down"}
    data = json.dumps(body).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(
        base + "/api" + rest, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "error": f"пульт: HTTP {exc.code}"}
    except Exception as exc:
        return {"ok": False, "error": f"пульт недоступен: {exc}"}


# ── API ──────────────────────────────────────────────────────────────
def collect():
    return {
        "updatedAt": int(time.time()),
        "ram": read_ram(),
        "cpu": {"pct": round(_cpu_pct, 1), "temp": read_cpu_temp()},
        "vram": read_vram(),
        "weather": cached("weather", 300, fetch_weather),
        "rates": cached("rates", 1800, fetch_rates),
        "player": read_player(),
        "jarvis": {**read_jarvis_state(), **read_assistant_profile()},
    }


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def end_headers(self):
        # Локальная разработка: браузер не должен показывать старые css/js/svg.
        if not getattr(self, "_skip_default_cache", False):
            self.send_header("Cache-Control", "no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
        super().end_headers()

    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/player/art/"):
            key = path[len("/api/player/art/"):]
            art = player_art_data(key)
            if not art:
                self.send_error(404)
                return
            body = art["data"]
            self._skip_default_cache = True
            self.send_response(200)
            self.send_header("Content-Type", art["mime"])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400, immutable")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/player":
            try:
                self.send_json(read_player())
            except Exception as exc:
                self.send_json({"error": str(exc)}, 500)
            return
        if path == "/api/widgets":
            try:
                self.send_json(collect())
            except Exception as exc:
                self.send_json({"error": str(exc)}, 500)
            return
        if path == "/api/chat/progress":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            req_id = (qs.get("id") or [""])[0]
            self.send_json(read_chat_progress(req_id))
            return
        if path == "/api/timers":
            self.send_json(read_timers())
            return
        if path == "/api/voice/level":
            self.send_json(read_voice_level())
            return
        if path == "/api/dance":
            self.send_json(read_dance_state())
            return
        if path == "/api/settings/commands":
            self.send_json(read_command_settings())
            return
        if path == "/api/commands":
            try:
                self.send_json({"ok": True, "version": command_engine.VERSION,
                                "commands": command_engine.load_commands()})
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return
        if path == "/api/commands/list":
            try:
                self.send_json({"ok": True, "commands": command_engine.commands_summary()})
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return
        if path == "/api/settings/theme":
            self.send_json(read_theme_settings())
            return
        if path == "/api/settings/island":
            self.send_json(read_island_settings())
            return
        if path == "/api/settings/speech":
            self.send_json(read_speech_settings())
            return
        if path == "/api/profile":
            self.send_json(read_user_profile())
            return
        parsed = urllib.parse.urlparse(self.path)
        if path.startswith("/api/agents"):
            handled = handle_agents_get(self, path, parsed.query)
            if handled is not False:
                return
            self.send_json({"ok": False, "error": "неизвестный метод Agent Manager"}, 404)
            return
        if handle_mcp_get(self, path):
            return
        if path == "/api/ai/providers":
            query = urllib.parse.parse_qs(parsed.query)
            force = str((query.get("refresh") or [""])[0]).strip().lower() in (
                "1", "true", "yes", "да")
            self.send_json(ai_providers.list_providers(force=force))
            return
        if self.path.startswith("/api/pult"):
            rest = self.path[len("/api/pult"):]
            if not rest.startswith("/") or rest.startswith("//"):
                self.send_error(404)
                return
            self.send_json(pult_call("GET", rest, timeout=30))
            return
        # SPA: прямой заход на /home, /voice, /settings/appearance и т.п.
        # отдаёт index.html; вкладки внутри разделов разбирает app.js.
        if is_spa_path(path):
            self.path = "/index.html"
        super().do_GET()

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/agents"):
            body = _read_json_body(self)
            if handle_agents_post(self, path, body):
                return
            self.send_json({"ok": False, "error": "неизвестный метод Agent Manager"}, 404)
            return
        if path.startswith("/api/mcp/"):
            body = _read_json_body(self)
            if handle_mcp_post(self, path, body):
                return
            self.send_json({"ok": False, "error": "неизвестный метод MCP"}, 404)
            return
        if self.path.startswith("/api/pult"):
            rest = self.path[len("/api/pult"):]
            if not rest.startswith("/") or rest.startswith("//"):
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                body = {}
            self.send_json(pult_call("POST", rest, body))
            return
        if path == "/api/profile":
            self.send_json(save_user_profile(_read_json_body(self)))
            return
        if path == "/api/settings/commands":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                body = {}
            self.send_json(save_command_settings(body))
            return
        if path == "/api/settings/theme":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                body = {}
            self.send_json(save_theme_settings(body))
            return
        if path == "/api/settings/island":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                body = {}
            self.send_json(save_island_settings(body))
            return
        if path == "/api/settings/speech":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                body = {}
            self.send_json(save_speech_settings(body))
            return
        if path.startswith("/api/commands"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    body = {}
            except Exception:
                body = {}
            try:
                if path == "/api/commands":
                    commands = body.get("commands")
                    if not isinstance(commands, list):
                        self.send_json({"ok": False, "error": "нужен список commands"})
                        return
                    saved = command_engine.save_commands(commands)
                    self.send_json({"ok": True, "commands": saved, "hotkeys": sync_hotkeys()})
                    return
                if path == "/api/commands/save":
                    saved = command_engine.upsert_command(body.get("command") or body)
                    if not saved:
                        self.send_json({"ok": False, "error": "некорректная команда"})
                        return
                    self.send_json({"ok": True, "command": saved,
                                    "commands": command_engine.load_commands(),
                                    "hotkeys": sync_hotkeys()})
                    return
                if path == "/api/commands/delete":
                    cid = str(body.get("id") or "")
                    deleted = command_engine.delete_command(cid)
                    self.send_json({"ok": deleted, "commands": command_engine.load_commands(),
                                    "hotkeys": sync_hotkeys()})
                    return
                if path == "/api/commands/import":
                    saved = command_engine.import_commands(
                        body, mode=str(body.get("mode") or "merge"))
                    if saved is None:
                        self.send_json({"ok": False, "error": "некорректный файл команд"})
                        return
                    self.send_json({"ok": True, "commands": saved, "hotkeys": sync_hotkeys()})
                    return
                if path == "/api/commands/run":
                    result = command_engine.run_payload(body)
                    self.send_json(result)
                    return
                if path == "/api/commands/match":
                    match = command_engine.match_command(str(body.get("text") or ""))
                    if not match:
                        self.send_json({"ok": True, "matched": False})
                        return
                    cmd = match["command"]
                    self.send_json({"ok": True, "matched": True,
                                    "id": cmd.get("id"), "name": cmd.get("name"),
                                    "args": match.get("args") or {},
                                    "phrase": match.get("phrase")})
                    return
                self.send_json({"ok": False, "error": "неизвестный метод команд"}, 404)
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return
        if path == "/api/chat":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                text = str(body.get("text") or "").strip()
                if not text:
                    self.send_json({"ok": False, "reason": "empty"})
                    return
                progress_id = str(body.get("progress_id") or "")
                self.send_json(jarvis_chat(text, progress_id=progress_id))
            except Exception as exc:
                self.send_json({"ok": False, "reason": str(exc)}, 500)
            return
        if path == "/api/jarvis/mic":
            self.send_json(jarvis_mic())
            return
        if path == "/api/jarvis/launch":
            self.send_json(jarvis_launch())
            return
        if path.startswith("/api/player/"):
            self.send_json({"ok": player_cmd(path.rsplit("/", 1)[-1])})
            return
        self.send_error(404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()


def ensure_island():
    """Запустить верхний Dynamic Island, если графическая сессия доступна.

    Островок живёт отдельным процессом и не зависит от вкладки браузера:
    в простое показывает время и дату, а события таймера получает по сокету.
    Повторный запуск безопасен — новый процесс сам завершится, если островок
    уже работает.
    """
    if os.environ.get("ASTRA_NO_ISLAND"):
        return
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return
    script = os.path.join(os.path.dirname(ROOT), "astra_timer_window.py")
    if not os.path.isfile(script):
        return
    python = "/usr/bin/python3"
    if not os.path.isfile(python):
        python = os.sys.executable or shutil.which("python3") or "python3"
    try:
        subprocess.Popen(
            [python, script, "--island"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
            env=os.environ.copy(), close_fds=True)
    except Exception:
        pass


# ── Глобальные триггеры: горячие клавиши (Hyprland), расписание, старт ───────
HOTKEY_PREFIX = "astra-hotkey|"
_TRIGGER_SYNC_LOCK = threading.Lock()
_SCHEDULE_STATE_FILE = (os.environ.get("ASTRA_SCHEDULE_STATE_FILE")
                        or os.path.expanduser("~/.astra_schedule_state.json"))
_SCHEDULE_STATE_LOCK = threading.Lock()


def _lua_str(value):
    text = str(value if value is not None else "")
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n") + "'"


def _hotkey_script_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "hotkey_run.sh")


def _hyprctl(args, timeout=5):
    if not shutil.which("hyprctl"):
        return False, "hyprctl не найден"
    env = os.environ.copy()
    if not env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        candidates = sorted(glob.glob(os.path.join(runtime, "hypr", "*", ".socket.sock")))
        if candidates:
            env["HYPRLAND_INSTANCE_SIGNATURE"] = os.path.basename(os.path.dirname(candidates[-1]))
    try:
        proc = subprocess.run(["hyprctl", *args], capture_output=True, text=True,
                              timeout=timeout, env=env)
    except Exception as exc:
        return False, str(exc)
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    text = out if not err else (err if not out else out + "\n" + err)
    return proc.returncode == 0, text


def _hypr_eval(code):
    ok, out = _hyprctl(["eval", code])
    text = (out or "").strip()
    low = text.lower()
    if ok and not (low.startswith("error") or "lua error" in low):
        return True, out
    detail = text
    for marker in ("failed to create bind: ", "hl.bind: ", "hl.unbind: "):
        idx = detail.rfind(marker)
        if idx >= 0:
            detail = detail[idx + len(marker):]
            break
    else:
        idx = detail.rfind(": ")
        if idx >= 0:
            detail = detail[idx + 2:]
    return False, (detail.strip() or "Hyprland недоступен")[:240]


def sync_hotkeys():
    """Сверяет горячие клавиши команд с активными биндами Hyprland.

    Возвращает {"ok": bool, "bound": [...], "errors": {cmd_id: текст}, "error": ...}.
    """
    result = {"ok": True, "bound": [], "errors": {}}
    with _TRIGGER_SYNC_LOCK:
        desired = {}
        safe_id = re.compile(r"^[A-Za-z0-9_.:-]+$")
        for item in command_engine.command_hotkeys():
            cid = str(item.get("id") or "")
            nid = str(item.get("node") or "")
            if not safe_id.match(cid) or (nid and not safe_id.match(nid)):
                result["errors"][cid] = "недопустимые символы в id команды или блока"
                continue
            desc = f"{HOTKEY_PREFIX}{item['hotkey']}|{cid}|{nid}"
            desired[desc] = {"hotkey": item["hotkey"], "id": cid, "node": nid}
        ok, out = _hyprctl(["-j", "binds"])
        if not ok:
            result["ok"] = False
            result["error"] = "Hyprland недоступен"
            return result
        try:
            binds = json.loads(out or "[]")
        except Exception:
            result["ok"] = False
            result["error"] = "не разобран список биндов Hyprland"
            return result
        current = {}
        for bind in binds if isinstance(binds, list) else []:
            desc = bind.get("description") or ""
            if desc.startswith(HOTKEY_PREFIX):
                current[desc] = desc[len(HOTKEY_PREFIX):].split("|", 1)[0]
        # снять устаревшие бинды: точечно через объект ASTRA_HK, иначе hl.unbind по сочетанию
        for desc, key in current.items():
            if desc in desired:
                continue
            lit = _lua_str(desc)
            code = (
                "local done = false; "
                f"if ASTRA_HK and ASTRA_HK[{lit}] then "
                f"done = pcall(function() ASTRA_HK[{lit}]:remove() end); ASTRA_HK[{lit}] = nil end; "
                f"if not done then hl.unbind({_lua_str(key)}) end"
            )
            eval_ok, eval_out = _hypr_eval(code)
            if not eval_ok:
                print(f"[хоткеи] не удалось снять {key}: {eval_out}", flush=True)
        # назначить недостающие
        script = _hotkey_script_path()
        for desc, item in desired.items():
            if desc in current:
                result["bound"].append({"id": item["id"], "node": item["node"], "hotkey": item["hotkey"]})
                continue
            exec_cmd = f"sh {script} {PORT} {item['id']}"
            if item["node"]:
                exec_cmd += f" {item['node']}"
            lit = _lua_str(desc)
            code = (
                "ASTRA_HK = ASTRA_HK or {}; "
                f"if ASTRA_HK[{lit}] then pcall(function() ASTRA_HK[{lit}]:remove() end) end; "
                f"ASTRA_HK[{lit}] = hl.bind({_lua_str(item['hotkey'])}, "
                f"hl.dsp.exec_cmd({_lua_str(exec_cmd)}), {{ description = {lit} }})"
            )
            eval_ok, eval_out = _hypr_eval(code)
            if not eval_ok:
                result["errors"][item["id"]] = (eval_out or "ошибка Hyprland")[:200]
            else:
                result["bound"].append({"id": item["id"], "node": item["node"], "hotkey": item["hotkey"]})
        return result


def _schedule_state_load():
    try:
        with open(_SCHEDULE_STATE_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _schedule_state_save(state):
    try:
        tmp = _SCHEDULE_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, _SCHEDULE_STATE_FILE)
    except Exception:
        pass


def _fire_command(cmd_id, node_id, reason=""):
    def run():
        try:
            res = command_engine.run_payload({"id": cmd_id, "node": node_id or ""})
            if isinstance(res, dict) and res.get("ok") is False:
                print(f"[триггер] {reason}: команда {cmd_id} — {res.get('error') or 'ошибка'}",
                      flush=True)
            else:
                print(f"[триггер] {reason}: команда {cmd_id} выполнена", flush=True)
        except Exception as exc:
            print(f"[триггер] {reason}: команда {cmd_id} — {exc}", flush=True)
    threading.Thread(target=run, daemon=True).start()


def _notify_birthday(name=""):
    clean = " ".join(str(name or "").split())[:32]
    text = f"С днём рождения, {clean}!" if clean else "С днём рождения!"
    print(f"[др] {text}", flush=True)
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.Popen(
            ["notify-send", "-a", "Астра", "-i", "dialog-information",
             "-u", "normal", "-t", "15000", "--", "Астра",
             f"{text} Желаю здоровья, удачи и всего самого доброго."],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except Exception as exc:                     # noqa: BLE001
        print(f"[др] не удалось показать уведомление: {exc}", flush=True)


def _trigger_scheduler_loop():
    """Фон: ежедневное время ЧЧ:ММ, интервал в минутах и запуск при старте Астры."""
    state = _schedule_state_load()
    startup_done = False
    while True:
        try:
            now = time.time()
            lt = time.localtime(now)
            today = time.strftime("%Y-%m-%d", lt)
            hm = time.strftime("%H:%M", lt)
            changed = False
            # Поздравление с днём рождения: один раз в день, пока открыт сервер.
            profile_res = read_user_profile()
            profile = (profile_res.get("profile") or {}) if profile_res.get("ok") else {}
            birth_raw = str(profile.get("birth_date") or "")
            if birth_raw:
                try:
                    bd = datetime.date.fromisoformat(birth_raw)
                except ValueError:
                    bd = None
                if bd is not None and bd.day == lt.tm_mday and bd.month == lt.tm_mon:
                    key = f"birthday|{today}|{birth_raw}"
                    if key not in state:
                        state[key] = now
                        changed = True
                        _notify_birthday(profile.get("name") or "")
            for item in command_engine.command_schedules():
                cid, nid = item["id"], item["node"]
                t = item.get("time") or ""
                if t and t == hm:
                    key = f"daily|{cid}|{nid}|{today}|{t}"
                    if key not in state:
                        state[key] = now
                        changed = True
                        _fire_command(cid, nid, f"расписание {t}")
                iv = int(item.get("interval") or 0)
                if iv > 0:
                    key = f"interval|{cid}|{nid}"
                    last = state.get(key)
                    if last is None:
                        state[key] = now
                        changed = True
                    elif now - float(last) >= iv * 60 - 1:
                        state[key] = now
                        changed = True
                        _fire_command(cid, nid, f"интервал {iv} мин")
            if not startup_done:
                startup_done = True
                for item in command_engine.command_startups():
                    _fire_command(item["id"], item["node"], "старт Астры")
            fresh = {}
            for key, value in state.items():
                if key.startswith("daily|"):
                    if f"|{today}|" in key:
                        fresh[key] = value
                elif key.startswith("birthday|"):
                    if f"|{today}|" in key:
                        fresh[key] = value
                else:
                    fresh[key] = value
            if len(fresh) != len(state):
                state = fresh
                changed = True
            if changed:
                with _SCHEDULE_STATE_LOCK:
                    _schedule_state_save(state)
        except Exception as exc:
            print(f"[расписание] {exc}", flush=True)
        time.sleep(10)


def _trigger_reconcile_loop():
    """Фон: переприменяет хоткеи после reload Hyprland или правок команд."""
    time.sleep(1)
    while True:
        try:
            res = sync_hotkeys()
            if not res.get("ok"):
                print(f"[хоткеи] {res.get('error')}", flush=True)
        except Exception as exc:
            print(f"[хоткеи] {exc}", flush=True)
        time.sleep(30)


def main():
    global PORT
    if len(os.sys.argv) > 1:
        PORT = int(os.sys.argv[1])
    ensure_island()
    start_voice_level_sampler()
    threading.Thread(target=_cpu_sampler, daemon=True).start()

    def warm():
        cached("geo", 86400, fetch_geo)
        cached("weather", 300, fetch_weather)
        cached("rates", 1800, fetch_rates)

    threading.Thread(target=warm, daemon=True).start()
    threading.Thread(target=_trigger_scheduler_loop, daemon=True).start()
    threading.Thread(target=_trigger_reconcile_loop, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Astra server: http://{HOST}:{PORT}/  (API: /api/widgets)")

    def _handle_stop(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, _handle_stop)
        signal.signal(signal.SIGINT, _handle_stop)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutdown_agent_manager()
        try:
            server.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
