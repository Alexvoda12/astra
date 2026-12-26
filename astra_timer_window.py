#!/usr/bin/env python3
"""Плавающее окно таймера Астры (GTK4, Wayland/Hyprland).

Читает ~/.jarvis_timers.json (его ведёт voice.py), показывает ближайший
активный таймер. Кнопки «Пауза/Продолжить» и «−» кладут команды в
~/.jarvis_timers_ctl/, которые разбирает voice.py.

Окно:
  * без рамок, тёмное «стекло», скруглённые углы, перетаскивается мышью;
  * уголок в правом нижнем углу меняет размер только пропорционально
    исходным 360×244 (вместе со шрифтами, отступами и кнопками);
  * закрепляется на всех рабочих столах Hyprland (window rule pin),
    чтобы следовать за фокусом;
  * запоминает последнюю позицию и масштаб (~/.astra_timer_window.json);
  * закрывается само, когда активных таймеров не осталось.

Запуск: /usr/bin/python3 astra_timer_window.py  (системный Python с PyGObject)
"""
from __future__ import annotations

import base64
import fcntl
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path


def _ensure_layer_shell_preload() -> None:
    """Подгрузить gtk4-layer-shell раньше libwayland для режимов островка.

    Gtk4LayerShell в Python-процессе работает только если его библиотека
    загружена до libwayland-client. Иначе init_for_window() молча падает и
    островок становится обычным окном ниже верхней панели. При необходимости
    перезапускаем себя один раз с LD_PRELOAD (только при наличии Wayland).
    """
    args = sys.argv[1:]
    if not any(a in ("--island", "--alert") for a in args):
        return
    if os.environ.get("ASTRA_LAYER_SHELL_PRELOADED") == "1":
        return
    if "libgtk4-layer-shell" in (os.environ.get("LD_PRELOAD") or ""):
        return
    if not (os.environ.get("WAYLAND_DISPLAY") or "").strip():
        return
    candidates = (
        "/usr/lib/libgtk4-layer-shell.so.0",
        "/usr/lib/libgtk4-layer-shell.so.1",
        "/usr/lib64/libgtk4-layer-shell.so.0",
        "/usr/lib/x86_64-linux-gnu/libgtk4-layer-shell.so.0",
    )
    lib = next((p for p in candidates if os.path.isfile(p)), None)
    if lib is None:
        return
    env = os.environ.copy()
    prev = (env.get("LD_PRELOAD") or "").strip()
    env["LD_PRELOAD"] = lib + (":" + prev if prev else "")
    env["ASTRA_LAYER_SHELL_PRELOADED"] = "1"
    try:
        os.execve(sys.executable,
                  [sys.executable, os.path.abspath(__file__), *args], env)
    except OSError:
        return


_ensure_layer_shell_preload()

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from astra_timer_theme import (  # noqa: E402
    ISLAND_CONFIG_DEFAULT, ISLAND_POSITIONS, build_css,
    normalize_island_config, palette_for, read_island_config, read_theme,
    rgb01,
)

HOME = Path.home()
TIMERS_FILE = Path(os.environ.get("ASTRA_TIMERS_FILE")
                   or (HOME / ".jarvis_timers.json"))
CTL_DIR = Path(os.environ.get("ASTRA_TIMERS_CTL_DIR")
               or (HOME / ".jarvis_timers_ctl"))
POS_FILE = Path(os.environ.get("ASTRA_TIMER_POS_FILE")
                or (HOME / ".astra_timer_window.json"))
PEEK_FILE = Path(str(POS_FILE) + ".peek")
MAIN_LOCK_FILE = Path(str(POS_FILE) + ".main.lock")

APP_ID = "ru.astra.Timer"
APP_ID_PEEK = "ru.astra.TimerPeek"
APP_ID_ALERT = "ru.astra.TimerAlert"
APP_ID_ISLAND = "ru.astra.TimerIsland"
RULE_NAME = "astra-timer-window"
RULE_NAME_PEEK = "astra-timer-peek-window"
RULE_NAME_ALERT = "astra-timer-alert-window"
RULE_NAME_ISLAND = "astra-island-window"
ALERT_NAMESPACE = "astra-timer-alert"
ISLAND_NAMESPACE = "astra-island"
# Dynamic Island: компактная капсула вверху по центру. В простое — время и
# дата, при срабатывании таймера плавно раскрывается под текст уведомления.
ISLAND_TOP = 8.0
ISLAND_IDLE_W = 252.0
ISLAND_IDLE_H = 40.0
ISLAND_EXPANDED_H = 88.0
ISLAND_MIN_EXPANDED_W = 372.0
ISLAND_MAX_EXPANDED_W = 720.0
ISLAND_CHROME_W = 140.0
ISLAND_PAD_X = 20.0
ISLAND_ICON_R = 21.0
ISLAND_ICON_GAP = 14.0
ISLAND_CLOSE_R = 16.0
ISLAND_CLOSE_CROSS = 6.2
ISLAND_CLOSE_HIT = 22.0
ISLAND_CLOSE_GAP = 12.0
ISLAND_STRIP_H = 136.0
# Запасное окно без layer-shell: узкая центрированная полоса, а не весь экран.
ISLAND_FALLBACK_W = 900.0
ISLAND_EXPAND_S = 0.54
ISLAND_COLLAPSE_S = 0.42
ISLAND_WIDTH_S = 0.34
ISLAND_INTRO_S = 0.42
ISLAND_PULSE_S = 2.8
ISLAND_FRAME_MS = 16
ISLAND_CLOCK_MS = 250
ISLAND_HOVER_MS = 33
ISLAND_HOVER_FADE_S = 0.14
ISLAND_HOVER_PAD = 10.0
ISLAND_HOVER_OPACITY = 0.06
ISLAND_CLOSE_READY_MORPH = 0.72
ISLAND_MEDIA_POLL_S = 0.65
ISLAND_MEDIA_STOP_GRACE_S = 0.9
ISLAND_MEDIA_FADE_S = 0.24
ISLAND_ART_MAX_BYTES = 6 * 1024 * 1024
ISLAND_ART_CACHE_PX = 192
ISLAND_SOURCE_NAMES = {
    "chromium": "Chrome", "google-chrome": "Chrome", "chrome": "Chrome",
    "firefox": "Firefox", "brave-browser": "Brave", "brave": "Brave",
    "opera": "Opera", "spotify": "Spotify", "vlc": "VLC", "mpv": "mpv",
    "rhythmbox": "Rhythmbox", "audacious": "Audacious",
    "smplayer": "SMPlayer", "ncspot": "ncspot",
    "plasma-browser-integration": "Браузер",
}
ISLAND_RU_WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
ISLAND_RU_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
ALERT_MS = 7000
ALERT_ALARM_MS = 10000
ALERT_INTRO_S = 0.34
ALERT_BG_INTRO_S = 1.6
ALERT_PULSE_S = 3.0
ALERT_PULSE_DEPTH = 0.30
ALERT_PULSE_RADIUS_DEPTH = 0.05
ALERT_CLOSE_S = 0.30
ALERT_BG_RADIUS_START = 0.12
ALERT_CLOSE_OFFSET_X = 31.0
ALERT_CLOSE_OFFSET_Y = 27.0
ALERT_CLOSE_RADIUS = 17.0
ALERT_CLOSE_CROSS = 7.0
ALERT_CLOSE_HIT = 20.0
ALERT_FRAME_MS = 16
WIN_W, WIN_H = 360, 244
MIN_SCALE, MAX_SCALE = 0.7, 2.2
PEEK_SHORT, PEEK_LONG = 28, 70
PEEK_MARGIN = 8
PEEK_EDGES = ("left", "right", "top", "bottom")
POLL_MS = 200
ANIM_FRAME_MS = 16
ANIM_STEP_MS = 6
ANIM_HIDE_S = 0.28
ANIM_PEEK_IN_S = 0.24
ANIM_PEEK_OUT_S = 0.28
ANIM_SHOW_S = 0.42
GENERIC_LABELS = {"таймер", "напоминание", "будильник"}


def _normalize_scale(value, fallback: float = 1.0) -> float:
    """Ограничить масштаб таймера; размер всегда пропорционален 360×244."""
    try:
        scale = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(scale):
        return fallback
    return max(MIN_SCALE, min(MAX_SCALE, scale))


def _scaled_size(scale: float = 1.0) -> tuple[int, int]:
    scale = _normalize_scale(scale)
    return (max(1, int(round(WIN_W * scale))),
            max(1, int(round(WIN_H * scale))))


def _resize_scale(start_scale: float, start_w: int, start_h: int,
                  dx: float, dy: float, low: float = MIN_SCALE,
                  high: float = MAX_SCALE) -> float:
    """Масштаб при перетаскивании угла с сохранением пропорций.

    Смещение курсора проецируется на диагональ исходного прямоугольника:
    движение вдоль диагонали меняет размер, поперёк — почти не меняет.
    """
    start_scale = _normalize_scale(start_scale)
    denom = float(start_w) * float(start_w) + float(start_h) * float(start_h)
    if denom <= 0:
        return max(MIN_SCALE, min(MAX_SCALE, start_scale))
    projection = 1.0 + (float(dx) * float(start_w)
                        + float(dy) * float(start_h)) / denom
    scale = start_scale * max(0.05, projection)
    high = max(MIN_SCALE, min(MAX_SCALE, float(high)))
    return max(MIN_SCALE, min(high, scale))


def _max_scale_for_pos(x: int, y: int, mon: dict | None) -> float:
    """Максимальный масштаб, при котором окно влезает в рабочую область."""
    if mon is None:
        return MAX_SCALE
    wx, wy, ww, wh = _work_area(mon)
    avail_w = max(WIN_W * MIN_SCALE, (wx + ww) - int(x))
    avail_h = max(WIN_H * MIN_SCALE, (wy + wh) - int(y))
    return max(MIN_SCALE, min(MAX_SCALE, avail_w / WIN_W, avail_h / WIN_H))


# CSS собирается в astra_timer_theme.py по текущей теме интерфейса.


# ── Hyprland: закрепление на всех рабочих столах и позиция ──────────────
def _hypr(*args: str, timeout: float = 2.0) -> str:
    try:
        out = subprocess.run(["hyprctl", *args], capture_output=True,
                             text=True, timeout=timeout)
        return out.stdout or ""
    except Exception:
        return ""


def _hypr_socket_request(payload: str, timeout: float = 0.5) -> str | None:
    """Быстрый запрос к IPC-сокету Hyprland без запуска процесса hyprctl."""
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not sig:
        return None
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/1000"
    path = Path(runtime) / "hypr" / sig / ".socket.sock"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(path))
            sock.sendall(payload.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
        return b"".join(chunks).decode("utf-8", "replace")
    except Exception:
        return None


def _hypr_eval(lua: str, *, allow_cli_fallback: bool = True) -> str:
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return ""
    out = _hypr_socket_request("eval " + lua + "\n")
    if out is not None:
        return out
    if allow_cli_fallback:
        return _hypr("eval", lua)
    return ""


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _read_monitors() -> list[dict]:
    try:
        monitors = json.loads(_hypr("monitors", "-j") or "[]")
    except Exception:
        monitors = []
    result = []
    if not isinstance(monitors, list):
        return result
    for mon in monitors:
        if not isinstance(mon, dict):
            continue
        try:
            mx, my = int(mon.get("x", 0)), int(mon.get("y", 0))
            mw, mh = int(mon.get("width", 0)), int(mon.get("height", 0))
        except (TypeError, ValueError):
            continue
        if mw <= 0 or mh <= 0:
            continue
        raw_reserved = mon.get("reserved") or [0, 0, 0, 0]
        if not isinstance(raw_reserved, (list, tuple)):
            raw_reserved = [0, 0, 0, 0]
        reserved = [_as_int(v) for v in raw_reserved[:4]]
        while len(reserved) < 4:
            reserved.append(0)
        reserved = tuple(max(0, v) for v in reserved)
        result.append({
            "name": str(mon.get("name") or ""),
            "id": mon.get("id"),
            "x": mx, "y": my, "width": mw, "height": mh,
            "reserved": reserved,
            "focused": bool(mon.get("focused")),
        })
    return result


def _gdk_monitors() -> list[dict]:
    """Запасной вариант для X11/Xvfb, где нет Hyprland IPC."""
    try:
        display = Gdk.Display.get_default()
        if display is None:
            return []
        model = display.get_monitors()
        result = []
        for i in range(model.get_n_items()):
            mon = model.get_item(i)
            geo = mon.get_geometry()
            if geo.width <= 0 or geo.height <= 0:
                continue
            result.append({
                "name": "", "id": i,
                "x": int(geo.x), "y": int(geo.y),
                "width": int(geo.width), "height": int(geo.height),
                "reserved": (0, 0, 0, 0),
                "focused": i == 0,
            })
        return result
    except Exception:
        return []


def _all_monitors() -> list[dict]:
    return _read_monitors() or _gdk_monitors()


def _work_area(mon: dict) -> tuple[int, int, int, int]:
    raw = mon.get("reserved") or (0, 0, 0, 0)
    try:
        left, top, right, bottom = (max(0, int(v)) for v in raw[:4])
    except Exception:
        left = top = right = bottom = 0
    mx, my = int(mon.get("x", 0)), int(mon.get("y", 0))
    mw, mh = int(mon.get("width", 0)), int(mon.get("height", 0))
    return (mx + left, my + top,
            max(1, mw - left - right), max(1, mh - top - bottom))


def _clamp_axis(value: float, low: float, high: float) -> int:
    if high < low:
        return int(round(low))
    return int(round(min(max(value, low), high)))


def _clamp_work_pos(x: int, y: int, mon: dict,
                    w: int = WIN_W, h: int = WIN_H) -> tuple[int, int]:
    wx, wy, ww, wh = _work_area(mon)
    return (_clamp_axis(x, wx, wx + ww - w),
            _clamp_axis(y, wy, wy + wh - h))


def _write_json_atomic(path: Path, payload: dict) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_scale() -> float:
    try:
        data = json.loads(POS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return 1.0
    return _normalize_scale(data.get("scale", 1.0))


def _load_pos() -> tuple[int, int] | None:
    try:
        data = json.loads(POS_FILE.read_text(encoding="utf-8"))
        x, y = int(data["x"]), int(data["y"])
        scale = _normalize_scale(data.get("scale", 1.0))
    except Exception:
        return None
    w, h = _scaled_size(scale)
    return _clamp_pos(x, y, w, h)


def _write_pos(x: int, y: int, scale: float = 1.0) -> None:
    try:
        _write_json_atomic(POS_FILE, {
            "x": int(x), "y": int(y),
            "scale": round(_normalize_scale(scale), 5),
        })
    except Exception:
        pass


def _clamp_pos(x: int, y: int, w: int = WIN_W,
               h: int = WIN_H) -> tuple[int, int]:
    """Не дать окну уехать за пределы мониторов после смены конфигурации."""
    mons = _all_monitors()
    if not mons:
        return x, y
    cx, cy = x + w // 2, y + h // 2
    chosen = None
    for mon in mons:
        mx, my = mon["x"], mon["y"]
        if (mx <= cx < mx + mon["width"]
                and my <= cy < my + mon["height"]):
            chosen = mon
            break
    if chosen is None:
        def dist(mon):
            mx, my, mw, mh = (mon["x"], mon["y"],
                              mon["width"], mon["height"])
            px = min(max(cx, mx), mx + mw)
            py = min(max(cy, my), my + mh)
            return (px - cx) ** 2 + (py - cy) ** 2
        chosen = min(mons, key=dist)
    mx, my, mw, mh = (chosen["x"], chosen["y"],
                      chosen["width"], chosen["height"])
    x = _clamp_axis(x, mx, mx + mw - w)
    y = _clamp_axis(y, my, my + mh - h)
    return x, y


def _find_client(cls: str) -> dict | None:
    try:
        clients = json.loads(_hypr("clients", "-j") or "[]")
    except Exception:
        return None
    if not isinstance(clients, list):
        return None
    for win in clients:
        if not isinstance(win, dict):
            continue
        if str(win.get("class") or win.get("initialClass") or "") != cls:
            continue
        return win
    return None


def _save_pos(scale: float | None = None) -> None:
    """Сохранить текущую позицию и масштаб окна (at) перед закрытием."""
    client = _find_client(APP_ID)
    if not client:
        return
    at = client.get("at") or []
    if isinstance(at, list) and len(at) == 2:
        try:
            if scale is None:
                size = client.get("size") or []
                if isinstance(size, list) and len(size) == 2 and size[0]:
                    scale = float(size[0]) / float(WIN_W)
                else:
                    scale = _load_scale()
            _write_pos(int(at[0]), int(at[1]), scale)
        except (TypeError, ValueError):
            pass


def _default_pos(w: int = WIN_W, h: int = WIN_H) -> tuple[int, int] | None:
    """Центр активного монитора — стартовая позиция до первого перетаскивания."""
    mons = _all_monitors()
    if not mons:
        return None
    chosen = next((m for m in mons if m.get("focused")), mons[0])
    mx, my, mw, mh = (chosen["x"], chosen["y"],
                      chosen["width"], chosen["height"])
    return mx + max(0, (mw - w) // 2), my + max(0, (mh - h) // 2)


def _monitor_for_rect(x: int, y: int, w: int, h: int,
                      monitors: list[dict] | None = None) -> dict | None:
    mons = monitors if monitors is not None else _all_monitors()
    if not mons:
        return None
    cx, cy = x + w / 2.0, y + h / 2.0
    for mon in mons:
        mx, my = mon["x"], mon["y"]
        if (mx <= cx < mx + mon["width"]
                and my <= cy < my + mon["height"]):
            return mon

    def dist(mon):
        mx, my, mw, mh = (mon["x"], mon["y"],
                          mon["width"], mon["height"])
        px = min(max(cx, mx), mx + mw)
        py = min(max(cy, my), my + mh)
        return (px - cx) ** 2 + (py - cy) ** 2

    return min(mons, key=dist)


def nearest_edge(x: int, y: int, w: int, h: int, mon: dict) -> str:
    """Ближайший к окну край рабочей области монитора."""
    wx, wy, ww, wh = _work_area(mon)
    distances = (
        (x - wx, "left"),
        ((wx + ww) - (x + w), "right"),
        (y - wy, "top"),
        ((wy + wh) - (y + h), "bottom"),
    )
    return min(distances, key=lambda item: item[0])[1]


def hidden_position(x: int, y: int, w: int, h: int, mon: dict,
                    edge: str) -> tuple[int, int]:
    """Полностью увести окно за физический край монитора."""
    if edge == "left":
        return mon["x"] - w, y
    if edge == "right":
        return mon["x"] + mon["width"], y
    if edge == "top":
        return x, mon["y"] - h
    return x, mon["y"] + mon["height"]


def peek_size(edge: str) -> tuple[int, int]:
    if edge in ("left", "right"):
        return PEEK_SHORT, PEEK_LONG
    return PEEK_LONG, PEEK_SHORT


def peek_position(edge: str, anchor: float, mon: dict) -> tuple[int, int]:
    """Координаты вкладки-стрелки у края; anchor — центр по длинной оси."""
    pw, ph = peek_size(edge)
    wx, wy, ww, wh = _work_area(mon)
    if edge == "left":
        return (mon["x"],
                _clamp_axis(anchor - ph / 2.0,
                            wy + PEEK_MARGIN, wy + wh - ph - PEEK_MARGIN))
    if edge == "right":
        return (mon["x"] + mon["width"] - pw,
                _clamp_axis(anchor - ph / 2.0,
                            wy + PEEK_MARGIN, wy + wh - ph - PEEK_MARGIN))
    if edge == "top":
        return (_clamp_axis(anchor - pw / 2.0,
                            mon["x"] + PEEK_MARGIN,
                            mon["x"] + mon["width"] - pw - PEEK_MARGIN),
                wy)
    return (_clamp_axis(anchor - pw / 2.0,
                        mon["x"] + PEEK_MARGIN,
                        mon["x"] + mon["width"] - pw - PEEK_MARGIN),
            wy + wh - ph)


def _monitor_for_tab(edge: str, px: int, py: int) -> dict | None:
    pw, ph = peek_size(edge)
    return _monitor_for_rect(px, py, pw, ph)


def restore_start_position(edge: str, px: int, py: int, mon: dict,
                           w: int = WIN_W, h: int = WIN_H) -> tuple[int, int]:
    """Откуда выдвигать окно таймера при клике по вкладке."""
    if edge in ("left", "right"):
        cx = px + PEEK_SHORT / 2.0
        cy = py + PEEK_LONG / 2.0
    else:
        cx = px + PEEK_LONG / 2.0
        cy = py + PEEK_SHORT / 2.0
    if edge == "left":
        return mon["x"] - w, int(round(cy - h / 2.0))
    if edge == "right":
        return mon["x"] + mon["width"], int(round(cy - h / 2.0))
    if edge == "top":
        return int(round(cx - w / 2.0)), mon["y"] - h
    return int(round(cx - w / 2.0)), mon["y"] + mon["height"]


def _apply_hypr_rule() -> None:
    """Плавающее окно, закреплённое на всех рабочих столах (+ позиция)."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return
    move_part = ""
    pos = _load_pos()
    if pos is None:
        pos = _default_pos(*_scaled_size(_load_scale()))
    if pos is not None:
        move_part = f', move = "{pos[0]} {pos[1]}"'
    lua = (
        r'local ok, err = pcall(function() hl.window_rule({ name = "'
        + RULE_NAME
        + r'", match = { class = "^(ru\\.astra\\.Timer)$" }, '
        + "float = true, pin = true, no_anim = true, "
        + "no_shadow = true, border_size = 0, rounding = 0, "
        + "keep_aspect_ratio = true"
        + move_part
        + " }) end)"
    )
    _hypr_eval(lua)


def _apply_peek_rule(x: int, y: int) -> None:
    """Правило для узкой вкладки-стрелки у края экрана."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return
    move_part = f', move = "{int(x)} {int(y)}"'
    lua = (
        r'local ok, err = pcall(function() hl.window_rule({ name = "'
        + RULE_NAME_PEEK
        + r'", match = { class = "^(ru\\.astra\\.TimerPeek)$" }, '
        + "float = true, pin = true, no_initial_focus = true, "
        + "no_anim = true, no_shadow = true, border_size = 0, rounding = 0"
        + move_part
        + " }) end)"
    )
    _hypr_eval(lua)


def _apply_alert_rule(x: int, y: int) -> None:
    """Запасной вариант без layer-shell: окно поверх рабочего стола."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return
    lua = (
        r'local ok, err = pcall(function() hl.window_rule({ name = "'
        + RULE_NAME_ALERT
        + r'", match = { class = "^(ru\\.astra\\.TimerAlert)$" }, '
        + "float = true, pin = true, no_initial_focus = true, "
        + "no_anim = true, no_shadow = true, border_size = 0, rounding = 0, "
        + f'move = "{int(x)} {int(y)}"'
        + " }) end)"
    )
    _hypr_eval(lua)


def _apply_island_rule(x: int, y: int, w: int, h: int) -> None:
    """Запасной вариант без layer-shell: узкая полоса у верхнего края."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return
    lua = (
        r'local ok, err = pcall(function() hl.window_rule({ name = "'
        + RULE_NAME_ISLAND
        + r'", match = { class = "^(ru\\.astra\\.TimerIsland)$" }, '
        + "float = true, pin = true, no_initial_focus = true, "
        + "no_anim = true, no_shadow = true, border_size = 0, rounding = 0, "
        + f'move = "{int(x)} {int(y)}", size = "{int(w)} {int(h)}"'
        + " }) end)"
    )
    _hypr_eval(lua)


def _move_window(addr: str, x: int, y: int) -> None:
    addr = str(addr or "")
    if not addr or not re.fullmatch(r"0x[0-9a-fA-F]+", addr):
        return
    lua = (
        'local ok, res = pcall(function() return hl.dispatch('
        'hl.dsp.window.move({'
        f' x = {int(x)}, y = {int(y)}, window = "address:{addr}"'
        ' })) end)'
    )
    _hypr_eval(lua, allow_cli_fallback=False)


def _resize_window(addr: str, x: int, y: int, w: int, h: int) -> None:
    """Точно задать размер окна и вернуть его в нужную точку (без сдвига
    Hyprland при resize, который обычно сохраняет центр окна)."""
    addr = str(addr or "")
    if not addr or not re.fullmatch(r"0x[0-9a-fA-F]+", addr):
        return
    lua = (
        'local ok, res = pcall(function() '
        'hl.dispatch(hl.dsp.window.resize({'
        f' x = {max(1, int(w))}, y = {max(1, int(h))}, "exact", '
        f'window = "address:{addr}"'
        ' })); '
        'hl.dispatch(hl.dsp.window.move({'
        f' x = {int(x)}, y = {int(y)}, window = "address:{addr}"'
        ' })); '
        'return res end)'
    )
    _hypr_eval(lua, allow_cli_fallback=False)


def _cursor_pos() -> tuple[int, int] | None:
    try:
        data = json.loads(_hypr("cursorpos", "-j", timeout=1.0) or "")
        return int(data["x"]), int(data["y"])
    except Exception:
        return None


# ── файлы состояния: позиция вкладки и единственный экземпляр окна ─────
def _read_peek_state() -> dict | None:
    try:
        data = json.loads(PEEK_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _write_peek_state(payload: dict) -> None:
    try:
        _write_json_atomic(PEEK_FILE, payload)
    except Exception:
        pass


def _remove_peek_state(pid: int | None = None) -> None:
    if pid is not None:
        data = _read_peek_state()
        if data is not None and _as_int(data.get("pid")) != int(pid):
            return
    try:
        PEEK_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _pid_is_peek(pid: int) -> bool:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except Exception:
        return False
    parts = [p.decode("utf-8", "ignore") for p in raw.split(b"\0") if p]
    return (any(p.endswith("astra_timer_window.py") for p in parts)
            and "--peek" in parts)


def _stop_existing_peek() -> None:
    data = _read_peek_state()
    pid = _as_int(data.get("pid")) if data else 0
    closing = bool(data.get("closing")) if data else False
    if pid > 0 and pid != os.getpid() and not closing and _pid_is_peek(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    _remove_peek_state()


_MAIN_LOCK_FD: int | None = None


def _acquire_main_lock() -> int | None:
    """Один активный экземпляр окна таймера; вкладка --peek его не держит."""
    global _MAIN_LOCK_FD
    if _MAIN_LOCK_FD is not None:
        return _MAIN_LOCK_FD
    try:
        MAIN_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(MAIN_LOCK_FILE), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    try:
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode("ascii"))
    except OSError:
        pass
    _MAIN_LOCK_FD = fd
    return fd


def _ease_in_out_cubic(t: float) -> float:
    t = min(1.0, max(0.0, t))
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def _ease_out_cubic(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return 1.0 - (1.0 - t) ** 3


def _ease_in_out_sine(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return 0.5 - 0.5 * math.cos(math.pi * t)


# ── Всплывающее уведомление о сработавшем таймере ──────────────────────
def _alert_gradient_stops(light: bool = False):
    """Прозрачность фона от центра верхней границы к углам и низу.

    Координата 0 — центр верхней границы экрана (полный цвет темы),
    1 — верхние углы и середина нижней границы (полная прозрачность).
    В светлой теме фон чуть деликатнее, чтобы не заливать светлый стол.
    """
    stops = (
        (0.00, 0.98),
        (0.10, 0.86),
        (0.24, 0.62),
        (0.42, 0.36),
        (0.62, 0.17),
        (0.80, 0.06),
        (0.93, 0.015),
        (1.00, 0.0),
    )
    factor = 0.82 if light else 1.0
    return tuple((pos, alpha * factor) for pos, alpha in stops)


def _alert_motion(now: float, closing: float = 0.0) -> dict:
    """Появление, мягкая пульсация фона и плавное закрытие по крестику."""
    now = max(0.0, float(now))
    closing = max(0.0, float(closing))
    card_in = _ease_out_cubic(min(1.0, now / ALERT_INTRO_S))
    bg_progress = min(1.0, now / ALERT_BG_INTRO_S)
    # Синусоидальное ease-in-out даёт очень мягкий старт и финиш: фон
    # начинается с едва заметного свечения в верхнем центре, затем плавно
    # разрастается и набирает цвет, не вспыхивая в середине анимации.
    bg_in = _ease_in_out_sine(bg_progress)
    bg_radius_intro = (ALERT_BG_RADIUS_START
                       + (1.0 - ALERT_BG_RADIUS_START)
                       * _ease_in_out_sine(bg_progress))
    # Пульсация стартует после появления фона с нулевой производной:
    # яркость и радиус плавно «дышат» вокруг полного значения.
    pulse_t = max(0.0, now - ALERT_BG_INTRO_S)
    pulse_wave = 0.5 - 0.5 * math.cos(
        2.0 * math.pi * pulse_t / ALERT_PULSE_S)
    pulse_opacity = 1.0 - ALERT_PULSE_DEPTH * pulse_wave
    pulse_radius = 1.0 - ALERT_PULSE_RADIUS_DEPTH * pulse_wave
    close_progress = min(1.0, closing / ALERT_CLOSE_S)
    close_fade = 1.0 - _ease_in_out_sine(close_progress)
    return {
        "card_in": card_in,
        "card_out": close_fade,
        "card_opacity": card_in * close_fade,
        "bg_opacity": bg_in * pulse_opacity * close_fade,
        "bg_radius": (bg_radius_intro * pulse_radius
                      * (0.90 + 0.10 * close_fade)),
        "pulse": pulse_wave,
        "closing": close_progress,
    }


def _alert_layout(w: float, h: float, reserved_top: int = 0):
    """Геометрия карточки уведомления: (x, y, width, height, scale)."""
    w = max(1.0, float(w))
    h = max(1.0, float(h))
    scale = max(0.82, min(1.45, w / 2560.0))
    card_w = min(max(320.0, w - 48.0 * scale), 540.0 * scale)
    card_h = 108.0 * scale
    card_x = (w - card_w) / 2.0
    card_y = max(22.0 * scale,
                 max(0, int(reserved_top)) + 24.0 * scale)
    max_y = max(22.0 * scale, h - card_h - 24.0 * scale)
    card_y = min(card_y, max_y)
    return card_x, card_y, card_w, card_h, scale


def _alert_close_geometry(w: float, h: float, reserved_top: int = 0):
    """Центр и радиус зоны нажатия крупного крестика уведомления."""
    x, y, cw, ch, s = _alert_layout(w, h, reserved_top)
    gx = x + cw - ALERT_CLOSE_OFFSET_X * s
    gy = y + ALERT_CLOSE_OFFSET_Y * s
    hit = max(ALERT_CLOSE_HIT, ALERT_CLOSE_HIT * s)
    return gx, gy, hit


def _alert_close_bounds(w: float, h: float, reserved_top: int = 0):
    """Прямоугольник крестика: только он получает клики, фон прозрачен."""
    gx, gy, hit = _alert_close_geometry(w, h, reserved_top)
    left = int(math.floor(gx - hit))
    top = int(math.floor(gy - hit))
    right = int(math.ceil(gx + hit))
    bottom = int(math.ceil(gy + hit))
    return left, top, max(1, right - left), max(1, bottom - top)


def _parse_alert_payload(argv: list[str]) -> dict:
    """Разобрать аргументы запуска `--alert '<json>'`."""
    title = "Таймер сработал"
    subtitle = "Время вышло"
    alarm = False
    duration_ms = ALERT_MS
    raw = ""
    if len(argv) >= 3 and argv[1] == "--alert":
        raw = str(argv[2])
    data = None
    if raw:
        try:
            data = json.loads(raw)
        except Exception:
            data = None
    if not isinstance(data, dict):
        if raw:
            title = raw
        data = {}
    if data.get("title"):
        title = " ".join(str(data.get("title")).split())[:120]
    alarm = bool(data.get("alarm"))
    default_subtitle = "Пора вставать" if alarm else "Время вышло"
    if data.get("subtitle"):
        subtitle = " ".join(str(data.get("subtitle")).split())[:200]
    else:
        subtitle = default_subtitle
    try:
        duration_ms = int(data.get("duration_ms") or 0)
    except (TypeError, ValueError):
        duration_ms = 0
    if duration_ms <= 0:
        duration_ms = ALERT_ALARM_MS if alarm else ALERT_MS
    duration_ms = max(1500, min(60000, duration_ms))
    return {
        "title": title or ("Будильник сработал" if alarm
                           else "Таймер сработал"),
        "subtitle": subtitle,
        "alarm": alarm,
        "duration_ms": duration_ms,
    }


def _focused_reserved_top() -> int:
    """Высота верхней панели активного монитора (чтобы не закрыть её)."""
    try:
        mons = _all_monitors()
    except Exception:
        mons = []
    mon = next((m for m in mons if m.get("focused")),
               mons[0] if mons else None)
    if not mon:
        return 0
    raw = mon.get("reserved") or (0, 0, 0, 0)
    try:
        return max(0, int(raw[1]))
    except (TypeError, ValueError, IndexError):
        return 0


class _WindowMover:
    """Плавное перемещение окна по таймеру без блокирующих вызовов hyprctl."""

    def __init__(self) -> None:
        self._source = 0
        self._state: dict | None = None

    def cancel(self) -> None:
        if self._source:
            try:
                GLib.source_remove(self._source)
            except Exception:
                pass
            self._source = 0
        self._state = None

    def animate(self, addr: str, start: tuple[int, int],
                end: tuple[int, int], duration: float, easing,
                done=None, on_step=None) -> None:
        self.cancel()
        self._state = {
            "addr": addr,
            "start": (int(start[0]), int(start[1])),
            "end": (int(end[0]), int(end[1])),
            "duration": max(0.01, float(duration)),
            "easing": easing,
            "done": done,
            "on_step": on_step,
            "last": None,
            "t0": time.monotonic(),
        }

        def step() -> bool:
            st = self._state
            if st is None:
                self._source = 0
                return False
            t = min(1.0, max(0.0,
                             (time.monotonic() - st["t0"]) / st["duration"]))
            k = st["easing"](t)
            sx, sy = st["start"]
            ex, ey = st["end"]
            x = int(round(sx + (ex - sx) * k))
            y = int(round(sy + (ey - sy) * k))
            if st["on_step"] is not None:
                st["on_step"](x, y)
            if st["last"] != (x, y):
                st["last"] = (x, y)
                _move_window(st["addr"], x, y)
            if t >= 1.0:
                if st["last"] != (ex, ey):
                    _move_window(st["addr"], ex, ey)
                if st["on_step"] is not None:
                    st["on_step"](ex, ey)
                done = st["done"]
                self._source = 0
                self._state = None
                if done is not None:
                    done()
                return False
            return True

        self._source = GLib.timeout_add(ANIM_STEP_MS, step)


# ── Команды движку таймеров (pause/resume/cancel) ──────────────────────
def send_control(action: str, tid: int) -> None:
    """Положить команду в очередь voice.py (файл на команду, без гонок)."""
    try:
        CTL_DIR.mkdir(parents=True, exist_ok=True)
        name = f"cmd-{time.time_ns()}-{os.getpid()}.json"
        tmp = CTL_DIR / (name + ".tmp")
        tmp.write_text(json.dumps({"action": action, "id": int(tid),
                                   "ts": time.time()}, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, CTL_DIR / name)
    except Exception:
        pass


def read_timers() -> list[dict]:
    """Активные таймеры из файла, отсортированные по остатку времени."""
    try:
        raw = json.loads(TIMERS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    now = time.time()
    items: list[dict] = []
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
        paused_at = item.get("paused_at")
        try:
            paused_at = float(paused_at) if paused_at else None
        except (TypeError, ValueError):
            paused_at = None
        remaining = max(0.0, (due - paused_at) if paused_at else (due - now))
        label = " ".join(str(item.get("label") or "Таймер").split())[:200]
        items.append({
            "id": tid,
            "due": due,
            "label": label or "Таймер",
            "alarm": bool(item.get("alarm")),
            "paused": paused_at is not None,
            "remaining": remaining,
        })
    items.sort(key=lambda t: t["remaining"])
    return items


def format_time(seconds: float) -> str:
    total = max(0, int(math.ceil(max(0.0, seconds) - 1e-6)))
    if total >= 3600:
        hours = total // 3600
        minutes = (total % 3600) // 60
        return f"{hours}:{minutes:02d}:{total % 60:02d}"
    return f"{total // 60:02d}:{total % 60:02d}"


# ── Иконка паузы/продолжения (без зависимости от темы иконок) ───────────
class GlyphIcon(Gtk.DrawingArea):
    def __init__(self, size: int = 13):
        super().__init__()
        self._size = 0
        self.set_icon_size(size)
        self._paused = True           # True → рисуем «пауза» (||)
        self._rgb = (0.09, 0.09, 0.11)
        self.set_valign(Gtk.Align.CENTER)
        self.set_draw_func(self._draw)

    def set_icon_size(self, size: int) -> None:
        size = max(1, int(round(size)))
        if size == self._size:
            return
        self._size = size
        self.set_content_width(size)
        self.set_content_height(size)

    def set_paused(self, paused: bool) -> None:
        if self._paused != paused:
            self._paused = paused
            self.queue_draw()

    def set_rgb(self, rgb) -> None:
        rgb = tuple(float(v) for v in rgb[:3])
        if rgb != self._rgb:
            self._rgb = rgb
            self.queue_draw()

    def _draw(self, _area, cr, w, h) -> None:
        cr.set_source_rgb(*self._rgb)
        if self._paused:
            bar = w * 0.24
            gap = w * 0.20
            x0 = (w - (2 * bar + gap)) / 2
            y0 = h * 0.16
            bh = h * 0.68
            r = bar / 2
            for i in range(2):
                x = x0 + i * (bar + gap)
                cr.new_sub_path()
                cr.arc(x + r, y0 + r, r, math.pi, 2 * math.pi)
                cr.arc(x + r, y0 + bh - r, r, 0, math.pi)
                cr.close_path()
                cr.fill()
        else:
            cr.move_to(w * 0.26, h * 0.14)
            cr.line_to(w * 0.80, h * 0.50)
            cr.line_to(w * 0.26, h * 0.86)
            cr.close_path()
            cr.fill()


class ResizeGrip(Gtk.DrawingArea):
    """Уголок в правом нижнем углу: тянет размер строго по пропорции."""

    def __init__(self):
        super().__init__()
        self._rgb = (0.9, 0.9, 0.92)
        self._hover = False
        self.set_halign(Gtk.Align.END)
        self.set_valign(Gtk.Align.END)
        self.set_draw_func(self._draw)
        self.set_tooltip_text("Потяните уголок, чтобы изменить размер таймера")
        self.set_cursor_from_name("nwse-resize")
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", self._on_enter)
        motion.connect("leave", self._on_leave)
        self.add_controller(motion)

    def set_size_px(self, size: int) -> None:
        size = max(18, int(round(size)))
        self.set_content_width(size)
        self.set_content_height(size)

    def set_rgb(self, rgb) -> None:
        rgb = tuple(float(v) for v in rgb[:3])
        if rgb != self._rgb:
            self._rgb = rgb
            self.queue_draw()

    def _on_enter(self, *_args) -> None:
        self._hover = True
        self.queue_draw()

    def _on_leave(self, *_args) -> None:
        self._hover = False
        self.queue_draw()

    def _draw(self, _area, cr, w: int, h: int) -> None:
        cr.save()
        cr.set_source_rgba(*self._rgb, 0.56 if self._hover else 0.30)
        cr.set_line_width(max(1.0, min(w, h) * 0.075))
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        for frac in (0.42, 0.68):
            cr.move_to(w * frac, h * 0.86)
            cr.line_to(w * 0.86, h * frac)
            cr.stroke()
        cr.restore()


class TimerWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application,
                 restore_start: tuple[int, int] | None = None,
                 restore_target: tuple[int, int] | None = None,
                 scale: float = 1.0):
        super().__init__(application=app)
        self.set_title("Таймер")
        self.set_decorated(False)
        self.set_resizable(True)
        self._scale = _normalize_scale(scale)
        self._w, self._h = _scaled_size(self._scale)
        self.set_default_size(self._w, self._h)
        self.add_css_class("astra-timer")
        self._shown_id = None
        self._shown_paused = None
        self._shown_caption = None
        self._theme_state = None
        self._deadline_close = 0.0
        self._hiding = False
        self._hide_peek_spawned = False
        self._mover = _WindowMover()
        self._restore_start = restore_start
        self._restore_target = restore_target
        self._restore_tries = 0
        self._reveal_at = 0.0
        if restore_start is not None and restore_target is not None:
            try:
                self._reveal_at = float(
                    os.environ.get("ASTRA_TIMER_REVEAL_AT") or 0)
            except (TypeError, ValueError):
                self._reveal_at = 0.0
        self._resizing = False
        self._resize_addr = ""
        self._resize_origin = (0, 0)
        self._resize_start_scale = self._scale
        self._resize_start_size = (self._w, self._h)
        self._resize_cursor: tuple[int, int] | None = None
        self._resize_mon: dict | None = None
        self._resize_settle_until = 0.0

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("card")
        card.set_hexpand(True)
        card.set_vexpand(True)

        # Заголовок: «Таймер» слева, × справа.
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.title_label = Gtk.Label(label="Таймер")
        self.title_label.add_css_class("title")
        self.title_label.set_halign(Gtk.Align.START)
        self.title_label.set_hexpand(True)
        self.title_label.set_margin_start(4)
        close_btn = Gtk.Button(label="\u00d7")
        close_btn.add_css_class("close")
        close_btn.set_tooltip_text("Скрыть окно (таймер продолжит идти)")
        close_btn.set_halign(Gtk.Align.END)
        close_btn.connect("clicked", self._on_close)
        header.append(self.title_label)
        header.append(close_btn)

        # Центр: подпись (если задана) и большие цифры.
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        center.set_vexpand(True)
        center.set_valign(Gtk.Align.CENTER)
        center.set_halign(Gtk.Align.CENTER)
        self._center = center
        self.caption_label = Gtk.Label(label="")
        self.caption_label.add_css_class("caption")
        self.caption_label.set_visible(False)
        self.time_label = Gtk.Label(label="00:00")
        self.time_label.add_css_class("digits")
        self.time_label.set_halign(Gtk.Align.CENTER)
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_font_features_new("tnum 1"))
        self.time_label.set_attributes(attrs)
        center.append(self.caption_label)
        center.append(self.time_label)

        # Кнопки: «Пауза» и «−» (отменить таймер).
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        controls.set_halign(Gtk.Align.CENTER)
        controls.set_valign(Gtk.Align.END)
        controls.set_margin_top(6)
        self._controls = controls
        self.pause_btn = Gtk.Button()
        self.pause_btn.add_css_class("pause")
        self.pause_btn.set_tooltip_text("Поставить таймер на паузу")
        pause_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pause_box.set_halign(Gtk.Align.CENTER)
        self._pause_box = pause_box
        self.pause_icon = GlyphIcon(13)
        self.pause_text = Gtk.Label(label="Пауза")
        pause_box.append(self.pause_icon)
        pause_box.append(self.pause_text)
        self.pause_btn.set_child(pause_box)
        self.pause_btn.connect("clicked", self._on_pause)
        self.stop_btn = Gtk.Button(label="\u2212")
        self.stop_btn.add_css_class("stop")
        self.stop_btn.set_tooltip_text("Отменить таймер")
        self.stop_btn.connect("clicked", self._on_stop)
        controls.append(self.pause_btn)
        controls.append(self.stop_btn)

        card.append(header)
        card.append(center)
        card.append(controls)
        handle = Gtk.WindowHandle()
        handle.set_child(card)

        overlay = Gtk.Overlay()
        overlay.set_child(handle)
        self._grip = ResizeGrip()
        grip_drag = Gtk.GestureDrag()
        grip_drag.set_button(Gdk.BUTTON_PRIMARY)
        grip_drag.connect("drag-begin", self._on_resize_begin)
        grip_drag.connect("drag-update", self._on_resize_update)
        grip_drag.connect("drag-end", self._on_resize_end)
        self._grip.add_controller(grip_drag)
        self._grip_drag = grip_drag
        overlay.add_overlay(self._grip)
        self._overlay = overlay
        self._root = overlay
        self.set_child(overlay)
        if restore_start is not None and restore_target is not None:
            overlay.set_opacity(0.0)

        self._apply_scale_metrics()
        self._apply_theme(force=True)
        self.connect("close-request", self._on_close_request)
        GLib.timeout_add(POLL_MS, self._tick)

    # ── пропорциональный размер и масштаб содержимого ───────────────
    def _apply_scale_metrics(self) -> None:
        s = self._scale
        self.title_label.set_margin_start(max(1, int(round(4 * s))))
        self._center.set_spacing(max(1, int(round(2 * s))))
        self._controls.set_spacing(max(1, int(round(10 * s))))
        self._controls.set_margin_top(max(1, int(round(6 * s))))
        self._pause_box.set_spacing(max(1, int(round(8 * s))))
        self.pause_icon.set_icon_size(max(1, int(round(13 * s))))
        self._grip.set_size_px(max(18, int(round(24 * s))))
        grip_margin = max(3, int(round(7 * s)))
        self._grip.set_margin_end(grip_margin)
        self._grip.set_margin_bottom(grip_margin)

    def _load_theme_css(self, state=None) -> None:
        if state is None:
            state = self._theme_state
        app = self.get_application()
        provider = getattr(app, "theme_provider", None)
        if provider is None:
            return
        try:
            provider.load_from_data(build_css(state, self._scale))
        except GLib.Error:
            try:
                provider.load_from_data(build_css(None, self._scale))
            except GLib.Error:
                pass

    def _apply_scale(self, scale: float, *, resize_window: bool = False) -> None:
        scale = _normalize_scale(scale)
        w, h = _scaled_size(scale)
        if (w, h) == (self._w, self._h) and scale == self._scale:
            return
        self._scale = scale
        self._w, self._h = w, h
        self._apply_scale_metrics()
        self._load_theme_css(self._theme_state)
        if resize_window and self._resize_addr:
            _resize_window(self._resize_addr, self._resize_origin[0],
                           self._resize_origin[1], w, h)
            self._resize_settle_until = time.monotonic() + 0.35

    def _on_resize_begin(self, _gesture, _start_x: float,
                         _start_y: float) -> None:
        self._resizing = False
        if self._hiding:
            return
        addr, pos = self._client_info()
        if not addr or pos is None:
            return
        self._resizing = True
        self._resize_addr = addr
        self._resize_origin = (int(pos[0]), int(pos[1]))
        self._resize_start_scale = self._scale
        self._resize_start_size = (self._w, self._h)
        self._resize_cursor = _cursor_pos()
        self._resize_mon = (_monitor_for_rect(pos[0], pos[1], self._w, self._h)
                            or next(iter(_all_monitors()), None))

    def _on_resize_update(self, _gesture, offset_x: float,
                          offset_y: float) -> None:
        if not self._resizing:
            return
        cur = _cursor_pos()
        if self._resize_cursor is not None and cur is not None:
            dx = float(cur[0] - self._resize_cursor[0])
            dy = float(cur[1] - self._resize_cursor[1])
        else:
            dx, dy = float(offset_x), float(offset_y)
        max_scale = _max_scale_for_pos(self._resize_origin[0],
                                       self._resize_origin[1],
                                       self._resize_mon)
        scale = _resize_scale(self._resize_start_scale,
                              self._resize_start_size[0],
                              self._resize_start_size[1],
                              dx, dy, MIN_SCALE, max_scale)
        self._apply_scale(scale, resize_window=True)

    def _on_resize_end(self, _gesture, _offset_x: float,
                       _offset_y: float) -> None:
        if not self._resizing:
            return
        self._resizing = False
        self._resize_cursor = None
        _write_pos(self._resize_origin[0], self._resize_origin[1],
                   self._scale)
        self._resize_addr = ""
        self._resize_mon = None

    def _enforce_proportional_size(self) -> None:
        """Если размер изменили в обход уголка (Super+drag), вернуть пропорцию."""
        if self._resizing or self._hiding:
            return
        if time.monotonic() < self._resize_settle_until:
            return
        aw, ah = int(self.get_width()), int(self.get_height())
        if aw <= 1 or ah <= 1:
            return
        if abs(aw - self._w) <= 1 and abs(ah - self._h) <= 1:
            return
        scale_by_w = aw / float(WIN_W)
        scale_by_h = ah / float(WIN_H)
        if abs(scale_by_w - self._scale) >= abs(scale_by_h - self._scale):
            scale = scale_by_w
        else:
            scale = scale_by_h
        scale = _normalize_scale(scale)
        addr, pos = self._client_info()
        if not addr or pos is None:
            return
        mon = (_monitor_for_rect(pos[0], pos[1], aw, ah)
               or next(iter(_all_monitors()), None))
        px, py = int(pos[0]), int(pos[1])
        if mon is not None:
            wx, wy, ww, wh = _work_area(mon)
            w, h = _scaled_size(scale)
            px = _clamp_axis(px, wx, wx + ww - w)
            py = _clamp_axis(py, wy, wy + wh - h)
        self._resize_addr = addr
        self._resize_origin = (px, py)
        self._apply_scale(scale, resize_window=True)
        self._resize_addr = ""
        _write_pos(px, py, self._scale)

    # ── тема окна следует за настройками нового интерфейса ───────────
    def _apply_theme(self, force: bool = False) -> None:
        state = read_theme()
        if not force and state == self._theme_state:
            return
        self._theme_state = state
        self._load_theme_css(state)
        p = palette_for(state)
        self.pause_icon.set_rgb(rgb01(p["on_accent"]))
        self._grip.set_rgb(rgb01(p["text"]))

    # ── действия кнопок ──────────────────────────────────────────────
    def _current(self) -> dict | None:
        timers = read_timers()
        return timers[0] if timers else None

    def _on_pause(self, _btn) -> None:
        item = self._current()
        if not item:
            return
        send_control("resume" if item["paused"] else "pause", item["id"])

    def _on_stop(self, _btn) -> None:
        item = self._current()
        if not item:
            return
        send_control("cancel", item["id"])

    def _client_info(self) -> tuple[str, tuple[int, int] | None]:
        client = _find_client(APP_ID)
        if not client:
            return "", None
        addr = str(client.get("address") or "")
        at = client.get("at") or []
        pos = None
        if isinstance(at, (list, tuple)) and len(at) >= 2:
            try:
                pos = (int(at[0]), int(at[1]))
            except (TypeError, ValueError):
                pos = None
        return addr, pos

    def _on_close(self, _btn=None) -> None:
        self._hide_to_edge()

    def _hide_to_edge(self) -> None:
        if self._hiding:
            return
        self._hiding = True
        self._mover.cancel()
        w, h = self._w, self._h
        addr, pos = self._client_info()
        if pos is None:
            pos = _load_pos() or _default_pos(w, h) or (0, 0)
        _write_pos(pos[0], pos[1], self._scale)
        mon = _monitor_for_rect(pos[0], pos[1], w, h)
        if mon is None:
            self._spawn_peek("right", h / 2.0, "")
            self._hide_peek_spawned = True
            self._quit()
            return
        edge = nearest_edge(pos[0], pos[1], w, h, mon)
        if edge in ("left", "right"):
            anchor = pos[1] + h / 2.0
        else:
            anchor = pos[0] + w / 2.0
        target = hidden_position(pos[0], pos[1], w, h, mon, edge)
        if addr and target != pos:
            # Заранее запускаем процесс вкладки: пока окно уезжает за край,
            # он успевает загрузиться и ждёт сигнала, чтобы выехать сразу.
            reveal_at = time.monotonic() + ANIM_HIDE_S + 0.02
            self._spawn_peek(edge, anchor, str(mon.get("name") or ""),
                             reveal_at)
            self._hide_peek_spawned = True
            self._mover.animate(
                addr, pos, target, ANIM_HIDE_S, _ease_in_out_cubic,
                done=lambda: self._finish_hide(edge, anchor, mon))
        else:
            self._finish_hide(edge, anchor, mon)

    def _finish_hide(self, edge: str, anchor: float, mon: dict) -> None:
        if not self._hide_peek_spawned:
            self._spawn_peek(edge, anchor, str(mon.get("name") or ""))
            self._hide_peek_spawned = True
        self._quit()

    def _spawn_peek(self, edge: str, anchor: float, monitor_name: str,
                    reveal_at: float | None = None) -> None:
        child_env = os.environ.copy()
        if reveal_at is not None:
            child_env["ASTRA_PEEK_REVEAL_AT"] = f"{float(reveal_at):.6f}"
        else:
            child_env.pop("ASTRA_PEEK_REVEAL_AT", None)
        try:
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()),
                 "--peek", edge, f"{float(anchor):.2f}", monitor_name],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
                env=child_env)
        except Exception:
            return
        _write_peek_state({
            "pid": proc.pid, "edge": edge,
            "anchor": float(anchor), "monitor": monitor_name,
        })

    def _animate_window(self, addr: str, start: tuple[int, int],
                        end: tuple[int, int], duration: float, easing,
                        done=None) -> None:
        self._mover.animate(addr, start, end, duration, easing, done=done)

    def begin_restore(self) -> None:
        if self._restore_start is None or self._restore_target is None:
            self._root.set_opacity(1.0)
            return
        self._restore_tries = 0
        GLib.timeout_add(ANIM_FRAME_MS, self._restore_ready_step)

    def _restore_ready_step(self) -> bool:
        addr, _pos = self._client_info()
        if not addr:
            self._restore_tries += 1
            if self._restore_tries > 30:
                self._root.set_opacity(1.0)
                return False
            return True
        start = (int(self._restore_start[0]), int(self._restore_start[1]))
        target = (int(self._restore_target[0]), int(self._restore_target[1]))
        _resize_window(addr, start[0], start[1], self._w, self._h)

        def reveal_and_animate() -> bool:
            self._root.set_opacity(1.0)
            self._mover.animate(addr, start, target, ANIM_SHOW_S,
                                _ease_out_cubic)
            return False

        wait_s = self._reveal_at - time.monotonic()
        wait_ms = max(ANIM_FRAME_MS, int(round(wait_s * 1000)))
        GLib.timeout_add(wait_ms, reveal_and_animate)
        return False

    def _on_close_request(self, _win) -> bool:
        if not self._hiding:
            _save_pos(self._scale)
        app = self.get_application()
        if app is not None:
            app.quit()
        return False

    def _quit(self) -> None:
        app = self.get_application()
        if app is not None:
            app.quit()
        else:
            self.destroy()

    # ── обновление раз в 200 мс ──────────────────────────────────────
    def _tick(self) -> bool:
        self._apply_theme()
        self._enforce_proportional_size()
        timers = read_timers()
        if not timers:
            if not self._hiding:
                _save_pos(self._scale)
            self._quit()
            return False
        item = timers[0]
        tid = item["id"]
        paused = item["paused"]
        label = item["label"].strip()
        caption = "" if label.lower() in GENERIC_LABELS else label
        if tid != self._shown_id:
            self._shown_id = tid
            self.title_label.set_text("Будильник" if item["alarm"] else "Таймер")
        if caption != self._shown_caption:
            self._shown_caption = caption
            self.caption_label.set_text(caption)
            self.caption_label.set_visible(bool(caption))
        if paused != self._shown_paused:
            self._shown_paused = paused
            self.pause_text.set_text("Продолжить" if paused else "Пауза")
            self.pause_btn.set_tooltip_text(
                "Продолжить таймер" if paused else "Поставить таймер на паузу")
            self.pause_icon.set_paused(not paused)
            if paused:
                self.time_label.add_css_class("paused")
            else:
                self.time_label.remove_css_class("paused")
        self.time_label.set_text(format_time(item["remaining"]))
        return True


class PeekWindow(Gtk.ApplicationWindow):
    """Узкая вкладка-стрелка у края экрана для свёрнутого окна таймера."""

    def __init__(self, app: Gtk.Application, edge: str, anchor: float,
                 monitor_name: str):
        super().__init__(application=app)
        if edge not in PEEK_EDGES:
            edge = "right"
        self._edge = edge
        mons = _all_monitors()
        mon = next((m for m in mons
                    if monitor_name and m.get("name") == monitor_name), None)
        if mon is None:
            mon = next((m for m in mons if m.get("focused")),
                       mons[0] if mons else None)
        if mon is None:
            mon = {"name": "", "id": 0, "x": 0, "y": 0,
                   "width": 1920, "height": 1080,
                   "reserved": (0, 0, 0, 0), "focused": True}
        self._mon = mon
        self._wx, self._wy, self._ww, self._wh = _work_area(mon)
        self._pw, self._ph = peek_size(edge)
        self._px, self._py = peek_position(edge, float(anchor), mon)
        self._cur_px, self._cur_py = self._px, self._py
        self._mover = _WindowMover()
        self._intro_tries = 0
        self._intro_done = False
        self._opening = False
        self._closing = False
        self._reveal_at = 0.0
        try:
            self._reveal_at = float(os.environ.get("ASTRA_PEEK_REVEAL_AT") or 0)
        except (TypeError, ValueError):
            self._reveal_at = 0.0
        self._dragging = False
        self._drag_origin = (self._px, self._py)
        self._drag_cursor: tuple[int, int] | None = None
        self._drag_moved = False
        self._address = ""
        self._theme_state = read_theme()
        _apply_peek_rule(self._px, self._py)

        self.set_title("Таймер")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_default_size(self._pw, self._ph)
        self.add_css_class("astra-peek")
        self._area = Gtk.DrawingArea()
        self._area.set_content_width(self._pw)
        self._area.set_content_height(self._ph)
        self._area.set_hexpand(False)
        self._area.set_vexpand(False)
        self._area.set_draw_func(self._draw)
        self._area.set_tooltip_text("Показать таймер")
        self._area.set_cursor_from_name("pointer")
        self._area.set_opacity(0.0)
        self.set_child(self._area)

        click = Gtk.GestureClick()
        click.set_button(Gdk.BUTTON_PRIMARY)
        click.connect("pressed", self._on_click_pressed)
        click.connect("released", self._on_click_released)
        self._area.add_controller(click)
        drag = Gtk.GestureDrag()
        drag.set_button(Gdk.BUTTON_PRIMARY)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self._area.add_controller(drag)
        self._click = click
        self._drag = drag

        self._write_state()
        GLib.timeout_add(ANIM_FRAME_MS, self._intro_step)
        GLib.timeout_add(POLL_MS, self._tick)

    def _write_state(self) -> None:
        payload = {
            "pid": os.getpid(), "edge": self._edge,
            "x": self._px, "y": self._py,
            "monitor": str(self._mon.get("name") or ""),
        }
        if self._closing:
            payload["closing"] = True
        _write_peek_state(payload)

    def _ensure_address(self) -> str:
        if self._address:
            return self._address
        client = _find_client(APP_ID_PEEK)
        if client:
            self._address = str(client.get("address") or "")
        return self._address

    def _hidden_xy(self, px: int, py: int) -> tuple[int, int]:
        _wx, wy, _ww, wh = _work_area(self._mon)
        if self._edge == "left":
            return int(self._mon["x"]) - self._pw, int(py)
        if self._edge == "right":
            return int(self._mon["x"]) + int(self._mon["width"]), int(py)
        if self._edge == "top":
            return int(px), wy - self._ph
        return int(px), wy + wh

    def _set_cur(self, x: int, y: int) -> None:
        self._cur_px, self._cur_py = int(x), int(y)

    def _cancel_anim(self) -> None:
        self._mover.cancel()

    def _intro_step(self) -> bool:
        addr = self._ensure_address()
        if not addr:
            self._intro_tries += 1
            if self._intro_tries < 12:
                return True
            self._area.set_opacity(1.0)
            self._cur_px, self._cur_py = self._px, self._py
            self._intro_done = True
            return False
        start = self._hidden_xy(self._px, self._py)
        self._cur_px, self._cur_py = start
        _move_window(addr, start[0], start[1])
        wait_s = self._reveal_at - time.monotonic()
        wait_ms = max(ANIM_FRAME_MS, int(round(wait_s * 1000)))

        def reveal() -> bool:
            if self._opening:
                return False
            self._area.set_opacity(1.0)
            self._mover.animate(
                addr, start, (self._px, self._py),
                ANIM_PEEK_IN_S, _ease_out_cubic, done=self._finish_intro,
                on_step=self._set_cur)
            return False

        GLib.timeout_add(wait_ms, reveal)
        return False

    def _finish_intro(self) -> None:
        self._cur_px, self._cur_py = self._px, self._py
        self._intro_done = True

    def _draw(self, _area, cr, w: int, h: int) -> None:
        p = palette_for(self._theme_state)
        timer_appearance = p.get("timer_appearance") or p.get("appearance")
        alpha = {
            "default": 1.0,
            "frosted": 0.94,
            "glass": 0.78,
            "translucent": 0.64,
        }.get(timer_appearance, 0.97)
        cr.save()
        if self._edge == "right":
            cr.translate(w, 0)
            cr.scale(-1, 1)
        elif self._edge == "top":
            cr.translate(w, 0)
            cr.rotate(math.pi / 2)
        elif self._edge == "bottom":
            cr.translate(0, h)
            cr.rotate(-math.pi / 2)

        cw, ch = PEEK_SHORT, PEEK_LONG
        r = cw / 2.0
        cr.new_path()
        cr.move_to(0, 0)
        cr.line_to(cw - r, 0)
        cr.arc(cw - r, r, r, -math.pi / 2, 0)
        cr.line_to(cw, ch - r)
        cr.arc(cw - r, ch - r, r, 0, math.pi / 2)
        cr.line_to(0, ch)
        cr.close_path()

        surf, surf2 = rgb01(p["surface"]), rgb01(p["surface2"])
        grad = cairo.LinearGradient(0, 0, cw, 0)
        grad.add_color_stop_rgba(0.0, *surf2, alpha)
        grad.add_color_stop_rgba(1.0, *surf, alpha)
        cr.set_source(grad)
        cr.fill_preserve()
        text = rgb01(p["text"])
        high = tuple(float(v) / 255.0 for v in p["highlight_rgb"][:3])
        if p.get("light"):
            cr.set_source_rgba(*text, 0.16)
        else:
            cr.set_source_rgba(*high, 0.24)
        cr.set_line_width(1.0)
        cr.stroke()

        mid = ch / 2.0
        cr.move_to(cw * 0.34, mid - 8.5)
        cr.line_to(cw * 0.64, mid)
        cr.line_to(cw * 0.34, mid + 8.5)
        cr.set_source_rgba(*text, 0.86)
        cr.set_line_width(2.7)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.stroke()
        cr.restore()

    def _on_click_pressed(self, _gesture, _n_press: int,
                          _x: float, _y: float) -> None:
        self._drag_moved = False

    def _on_click_released(self, _gesture, _n_press: int,
                           _x: float, _y: float) -> None:
        if self._drag_moved:
            return
        self._open_timer()

    def _on_drag_begin(self, _gesture, _start_x: float,
                       _start_y: float) -> None:
        if self._opening:
            return
        if not self._intro_done:
            self._cancel_anim()
            self._area.set_opacity(1.0)
            self._cur_px, self._cur_py = self._px, self._py
            self._intro_done = True
        self._dragging = True
        self._drag_moved = False
        self._drag_origin = (self._px, self._py)
        self._drag_cursor = _cursor_pos()
        self._area.set_cursor_from_name("grabbing")

    def _on_drag_update(self, _gesture, offset_x: float,
                        offset_y: float) -> None:
        if not self._dragging or self._opening:
            return
        self._drag_moved = True
        cur = _cursor_pos()
        if self._drag_cursor is not None and cur is not None:
            dx = cur[0] - self._drag_cursor[0]
            dy = cur[1] - self._drag_cursor[1]
        else:
            dx, dy = float(offset_x), float(offset_y)
        if self._edge in ("left", "right"):
            low = self._wy + PEEK_MARGIN
            high = self._wy + self._wh - self._ph - PEEK_MARGIN
            nx = (int(self._mon["x"]) if self._edge == "left"
                  else int(self._mon["x"]) + int(self._mon["width"]) - self._pw)
            ny = _clamp_axis(self._drag_origin[1] + dy, low, high)
        else:
            low = int(self._mon["x"]) + PEEK_MARGIN
            high = (int(self._mon["x"]) + int(self._mon["width"])
                    - self._pw - PEEK_MARGIN)
            nx = _clamp_axis(self._drag_origin[0] + dx, low, high)
            ny = (self._wy if self._edge == "top"
                  else self._wy + self._wh - self._ph)
        if (nx, ny) == (self._px, self._py):
            return
        self._px, self._py = nx, ny
        self._cur_px, self._cur_py = nx, ny
        _move_window(self._ensure_address(), nx, ny)

    def _on_drag_end(self, _gesture, _offset_x: float,
                     _offset_y: float) -> None:
        was_dragging = self._dragging
        self._dragging = False
        self._drag_cursor = None
        self._area.set_cursor_from_name("pointer")
        if was_dragging:
            self._write_state()

    def _open_timer(self) -> None:
        if self._opening:
            return
        self._opening = True
        px, py = int(round(self._cur_px)), int(round(self._cur_py))
        addr = self._ensure_address()
        hidden = self._hidden_xy(px, py)
        if addr and hidden != (px, py):
            # Запускаем окно таймера заранее: пока вкладка уезжает за край,
            # оно успевает загрузиться и начинает выезд ровно в нужный момент.
            reveal_at = time.monotonic() + ANIM_PEEK_OUT_S + 0.02
            self._closing = True
            self._write_state()
            if not self._spawn_main(px, py, reveal_at):
                self._closing = False
                self._opening = False
                self._write_state()
                return
            self._area.set_opacity(1.0)
            self._mover.animate(
                addr, (px, py), hidden, ANIM_PEEK_OUT_S, _ease_in_out_cubic,
                done=self._finish_close, on_step=self._set_cur)
        else:
            self._finish_open_timer(int(self._px), int(self._py))

    def _spawn_main(self, px: int, py: int,
                    reveal_at: float | None = None) -> bool:
        child_env = os.environ.copy()
        if reveal_at is not None:
            child_env["ASTRA_TIMER_REVEAL_AT"] = f"{float(reveal_at):.6f}"
        else:
            child_env.pop("ASTRA_TIMER_REVEAL_AT", None)
        try:
            subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--from-peek",
                 self._edge, str(int(px)), str(int(py))],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
                env=child_env)
        except Exception:
            return False
        return True

    def _finish_open_timer(self, px: int, py: int) -> None:
        if not self._spawn_main(px, py):
            self._closing = False
            self._opening = False
            self._write_state()
            return
        _remove_peek_state(os.getpid())
        self._quit()

    def _finish_close(self) -> None:
        _remove_peek_state(os.getpid())
        self._quit()

    def _quit(self) -> None:
        app = self.get_application()
        if app is not None:
            app.quit()
        else:
            self.destroy()

    def _tick(self) -> bool:
        state = read_theme()
        if state != self._theme_state:
            self._theme_state = state
            self._area.queue_draw()
        if not read_timers():
            _remove_peek_state(os.getpid())
            self._quit()
            return False
        return True


class PeekApp(Gtk.Application):
    def __init__(self, provider: Gtk.CssProvider, edge: str, anchor: float,
                 monitor_name: str):
        super().__init__(application_id=APP_ID_PEEK,
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.theme_provider = provider
        self.edge = edge
        self.anchor = anchor
        self.monitor_name = monitor_name

    def do_activate(self):
        _install_provider(self.theme_provider)
        win = PeekWindow(self, self.edge, self.anchor, self.monitor_name)
        win.present()


class TimerApp(Gtk.Application):
    def __init__(self, provider: Gtk.CssProvider,
                 restore_start: tuple[int, int] | None = None,
                 restore_target: tuple[int, int] | None = None,
                 scale: float = 1.0):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.theme_provider = provider
        self.restore_start = restore_start
        self.restore_target = restore_target
        self.scale = _normalize_scale(scale)

    def do_activate(self):
        _install_provider(self.theme_provider)
        _apply_hypr_rule()
        win = TimerWindow(self, self.restore_start, self.restore_target,
                          self.scale)
        win.present()
        if self.restore_start is not None and self.restore_target is not None:
            win.begin_restore()


def _mix_rgb(a, b, t: float):
    t = max(0.0, min(1.0, float(t)))
    return (a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def _rounded_rect(cr, x: float, y: float, w: float, h: float,
                  r: float) -> None:
    r = max(0.0, min(float(r), float(w) / 2.0, float(h) / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


def _draw_pango_text(cr, text: str, x: float, y: float, max_w: float,
                     size_px: float, rgb, alpha: float,
                     *, semibold: bool = False) -> None:
    if not text or alpha <= 0.002:
        return
    family = "Noto Sans, Cantarell, DejaVu Sans"
    try:
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import PangoCairo
    except Exception:
        PangoCairo = None
    if PangoCairo is not None:
        layout = PangoCairo.create_layout(cr)
        desc = Pango.FontDescription()
        desc.set_family(family)
        desc.set_absolute_size(max(1.0, float(size_px)) * Pango.SCALE)
        desc.set_weight(Pango.Weight.SEMIBOLD if semibold
                        else Pango.Weight.MEDIUM)
        layout.set_font_description(desc)
        layout.set_text(text, -1)
        layout.set_width(int(max(1.0, float(max_w)) * Pango.SCALE))
        layout.set_ellipsize(Pango.EllipsizeMode.END)
        layout.set_single_paragraph_mode(True)
        cr.save()
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, layout)
        cr.restore()
        return
    cr.save()
    cr.select_font_face("DejaVu Sans")
    cr.set_font_size(max(1.0, float(size_px)))
    cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
    cr.move_to(x, y + float(size_px))
    cr.show_text(text)
    cr.restore()


def _draw_pango_text_marquee(cr, text: str, x: float, y: float, max_w: float,
                             size_px: float, rgb, alpha: float, *,
                             semibold: bool = False,
                             offset: float = 0.0) -> None:
    """Нарисовать строку без многоточия в окне max_w со сдвигом offset."""
    if not text or alpha <= 0.002:
        return
    box_w = max(1.0, float(max_w))
    shift = max(0.0, float(offset))
    family = "Noto Sans, Cantarell, DejaVu Sans"
    try:
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import PangoCairo
    except Exception:
        PangoCairo = None
    cr.save()
    cr.rectangle(x - 0.5, y - 2.0, box_w + 1.0, float(size_px) * 2.2)
    cr.clip()
    cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
    if PangoCairo is not None:
        try:
            layout = PangoCairo.create_layout(cr)
            desc = Pango.FontDescription()
            desc.set_family(family)
            desc.set_absolute_size(max(1.0, float(size_px)) * Pango.SCALE)
            desc.set_weight(Pango.Weight.SEMIBOLD if semibold
                            else Pango.Weight.MEDIUM)
            layout.set_font_description(desc)
            layout.set_text(text, -1)
            layout.set_single_paragraph_mode(True)
            cr.move_to(x - shift, y)
            PangoCairo.show_layout(cr, layout)
            cr.restore()
            return
        except Exception:
            pass
    cr.select_font_face("DejaVu Sans")
    cr.set_font_size(max(1.0, float(size_px)))
    cr.move_to(x - shift, y + float(size_px))
    cr.show_text(text)
    cr.restore()


def _draw_alert_bell(cr, cx: float, cy: float, size: float,
                     rgb, alpha: float) -> None:
    cr.save()
    cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
    cr.new_path()
    cr.move_to(cx - size * 0.42, cy + size * 0.20)
    cr.curve_to(cx - size * 0.42, cy - size * 0.05,
                cx - size * 0.30, cy - size * 0.42,
                cx, cy - size * 0.42)
    cr.curve_to(cx + size * 0.30, cy - size * 0.42,
                cx + size * 0.42, cy - size * 0.05,
                cx + size * 0.42, cy + size * 0.20)
    cr.line_to(cx + size * 0.55, cy + size * 0.32)
    cr.curve_to(cx + size * 0.25, cy + size * 0.38,
                cx - size * 0.25, cy + size * 0.38,
                cx - size * 0.55, cy + size * 0.32)
    cr.close_path()
    cr.fill()
    cr.arc(cx, cy - size * 0.47, size * 0.085, 0.0, 2.0 * math.pi)
    cr.fill()
    cr.arc(cx, cy + size * 0.48, size * 0.11, 0.0, 2.0 * math.pi)
    cr.fill()
    cr.restore()


def _draw_alert_scene(cr, w: float, h: float, *, title: str,
                      subtitle: str, alarm: bool, theme,
                      opacity: float = 1.0, slide: float = 0.0,
                      reserved_top: int = 0,
                      bg_opacity: float | None = None,
                      bg_radius: float = 1.0) -> None:
    """Нарисовать прозрачный фон-веер и карточку уведомления."""
    opacity = max(0.0, min(1.0, float(opacity)))
    bg_alpha = opacity if bg_opacity is None else max(
        0.0, min(1.0, float(bg_opacity)))
    if (opacity <= 0.002 and bg_alpha <= 0.002) or w <= 1 or h <= 1:
        return
    bg_radius = max(0.05, min(1.0, float(bg_radius)))
    p = palette_for(theme)
    light = bool(p["light"])
    accent = rgb01(p["accent"])
    text_rgb = rgb01(p["text"])
    text_soft = rgb01(p["text_soft"])
    surface = rgb01(p["surface"])
    surface2 = rgb01(p["surface2"])
    high = tuple(v / 255.0 for v in p["highlight_rgb"])
    shadow_rgb = tuple(v / 255.0 for v in p["shadow_rgb"])

    # Фон: от центра верхней границы (полный цвет темы) к верхним углам
    # и середине нижней границы (полная прозрачность). Эллиптический
    # градиент проходит ровно через эти три точки. При появлении он мягко
    # проявляется и разрастается из верхнего центра, а при исчезновении
    # растворяется медленнее карточки.
    if bg_alpha > 0.002:
        cr.save()
        full_radius = float(w) / 2.0
        radius = full_radius * bg_radius
        ratio = full_radius / max(1.0, float(h))
        cr.translate(float(w) / 2.0, 0.0)
        cr.scale(1.0, ratio)
        grad = cairo.RadialGradient(0.0, 0.0, 0.0, 0.0, 0.0, radius)
        for offset, alpha in _alert_gradient_stops(light):
            grad.add_color_stop_rgba(
                offset, accent[0], accent[1], accent[2],
                alpha * bg_alpha)
        cr.set_source(grad)
        cr.rectangle(-float(w) / 2.0, 0.0, float(w), float(h) * ratio)
        cr.fill()
        cr.restore()

    if opacity <= 0.002:
        return
    x, y, cw, ch, s = _alert_layout(w, h, reserved_top)
    y += float(slide)
    cr.push_group()

    # Мягкая тень под карточкой (без размытия, несколько слоёв).
    shadow_scale = 0.55 if light else 1.0
    for extra, alpha in ((3.0, 0.14), (9.0, 0.085), (18.0, 0.045)):
        e = extra * s
        _rounded_rect(cr, x - e, y + 6.0 * s - e,
                      cw + 2.0 * e, ch + 2.0 * e, 26.0 * s + e)
        cr.set_source_rgba(shadow_rgb[0], shadow_rgb[1], shadow_rgb[2],
                           alpha * shadow_scale)
        cr.fill()

    # Стеклянная карточка в цветах выбранной темы.
    radius_card = 26.0 * s
    top_rgb = _mix_rgb(surface, high, 0.10 if light else 0.055)
    bot_rgb = _mix_rgb(surface2, surface, 0.18 if light else 0.08)
    top_a = 0.93 if light else 0.87
    bot_a = 0.88 if light else 0.82
    bg = cairo.LinearGradient(0.0, y, 0.0, y + ch)
    bg.add_color_stop_rgba(0.0, top_rgb[0], top_rgb[1], top_rgb[2], top_a)
    bg.add_color_stop_rgba(1.0, bot_rgb[0], bot_rgb[1], bot_rgb[2], bot_a)
    _rounded_rect(cr, x, y, cw, ch, radius_card)
    cr.set_source(bg)
    cr.fill()

    _rounded_rect(cr, x + 0.5, y + 0.5, cw - 1.0, ch - 1.0,
                  max(1.0, radius_card - 0.5))
    cr.set_source_rgba(high[0], high[1], high[2],
                       0.66 if light else 0.17)
    cr.set_line_width(max(1.0, 1.0 * s))
    cr.stroke()

    # Круглая плашка с колокольчиком.
    icx = x + 50.0 * s
    icy = y + ch / 2.0
    cr.arc(icx, icy, 24.0 * s, 0.0, 2.0 * math.pi)
    cr.set_source_rgba(accent[0], accent[1], accent[2],
                       0.14 if light else 0.17)
    cr.fill()
    cr.arc(icx, icy, 23.5 * s, 0.0, 2.0 * math.pi)
    cr.set_source_rgba(accent[0], accent[1], accent[2], 0.30)
    cr.set_line_width(max(1.0, 1.0 * s))
    cr.stroke()
    _draw_alert_bell(cr, icx, icy + 0.5 * s, 26.0 * s, accent, 0.96)

    tx = x + 88.0 * s
    text_w = max(10.0, cw - 88.0 * s - 72.0 * s)
    _draw_pango_text(cr, title, tx, y + 27.0 * s, text_w,
                     16.5 * s, text_rgb, 0.96, semibold=True)
    _draw_pango_text(cr, subtitle, tx, y + 55.0 * s, text_w,
                     13.5 * s, text_soft, 0.74)

    # Крупная кнопка закрытия справа вверху: заметная круглая подложка
    # и увеличенный крестик. Кликабельна только её зона.
    gx = x + cw - ALERT_CLOSE_OFFSET_X * s
    gy = y + ALERT_CLOSE_OFFSET_Y * s
    button_r = ALERT_CLOSE_RADIUS * s
    cr.arc(gx, gy, button_r, 0.0, 2.0 * math.pi)
    cr.set_source_rgba(text_rgb[0], text_rgb[1], text_rgb[2],
                       0.09 if light else 0.08)
    cr.fill_preserve()
    cr.set_source_rgba(text_rgb[0], text_rgb[1], text_rgb[2],
                       0.26 if light else 0.22)
    cr.set_line_width(max(1.0, 1.2 * s))
    cr.stroke()
    gl = ALERT_CLOSE_CROSS * s
    cr.set_source_rgba(text_rgb[0], text_rgb[1], text_rgb[2],
                       0.78 if light else 0.72)
    cr.set_line_width(max(1.8, 2.4 * s))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.move_to(gx - gl, gy - gl)
    cr.line_to(gx + gl, gy + gl)
    cr.move_to(gx + gl, gy - gl)
    cr.line_to(gx - gl, gy + gl)
    cr.stroke()

    cr.pop_group_to_source()
    cr.paint_with_alpha(opacity)


class AlertWindow(Gtk.ApplicationWindow):
    """Верхнее уведомление о сработавшем таймере на весь монитор."""

    def __init__(self, app: Gtk.Application, title: str, subtitle: str,
                 alarm: bool = False, duration_ms: int = ALERT_MS):
        super().__init__(application=app)
        self._title = title
        self._subtitle = subtitle
        self._alarm = bool(alarm)
        # duration_ms оставлен в payload для совместимости: уведомление
        # больше не исчезает само, его закрывает только крестик.
        self._closing_at = None
        self._started = None
        self._closing = False
        self._tick_id = 0
        self._layer_shell = False
        self._fb_tries = 0
        self._fb_mon = None
        self._input_region_key = None
        self._draw_size = None
        self._reserved_top = _focused_reserved_top()
        self.set_title(title)
        self.set_decorated(False)
        self.add_css_class("astra-alert")
        self.set_cursor_from_name("pointer")
        self._area = Gtk.DrawingArea()
        self._area.set_hexpand(True)
        self._area.set_vexpand(True)
        self._area.set_can_target(True)
        self._area.set_draw_func(self._on_draw)
        click = Gtk.GestureClick()
        click.set_button(Gdk.BUTTON_PRIMARY)
        click.connect("pressed", self._on_close_pressed)
        self._area.add_controller(click)
        self._click = click
        self.set_child(self._area)
        self.connect("map", self._on_map)
        self._layer_shell = self._init_layer_shell()
        if not self._layer_shell:
            self._init_fallback()
        self._tick_id = GLib.timeout_add(ALERT_FRAME_MS, self._tick)

    def _apply_input_region(self) -> bool:
        """Пропускать клики сквозь фон, оставив кликабельным крестик."""
        try:
            surface = self.get_surface()
            if surface is None:
                return False
            w, h = self._draw_size or (0, 0)
            if w <= 1 or h <= 1:
                w = int(self._area.get_width())
                h = int(self._area.get_height())
            if w <= 1 or h <= 1:
                w = int(self.get_width())
                h = int(self.get_height())
            if w <= 1 or h <= 1:
                return False
            key = (w, h, int(self._reserved_top))
            if key == self._input_region_key:
                return True
            left, top, rw, rh = _alert_close_bounds(
                w, h, self._reserved_top)
            region = cairo.Region(cairo.RectangleInt(
                int(left), int(top), int(rw), int(rh)))
            surface.set_input_region(region)
            self._input_region_key = key
            return True
        except Exception:
            return False

    def _on_close_pressed(self, _gesture, n_press: int, x: float,
                          y: float) -> None:
        if self._closing or n_press <= 0:
            return
        w, h = self._draw_size or (int(self._area.get_width()),
                                   int(self._area.get_height()))
        if w <= 1 or h <= 1:
            return
        left, top, rw, rh = _alert_close_bounds(w, h, self._reserved_top)
        if left <= x <= left + rw and top <= y <= top + rh:
            self._closing = True
            self._closing_at = time.monotonic()
            self._area.queue_draw()

    def _on_map(self, *_args) -> None:
        # Отсчёт анимации начинается с первого нарисованного кадра, а не с
        # map: иначе часть плавного появления градиента могла пройти до
        # того, как окно реально появилось на экране.
        self._apply_input_region()
        GLib.idle_add(self._apply_input_region)
        GLib.timeout_add(120, self._apply_input_region)

    def _init_layer_shell(self) -> bool:
        try:
            gi.require_version("Gtk4LayerShell", "1.0")
            from gi.repository import Gtk4LayerShell as LayerShell
            if not LayerShell.is_supported():
                return False
            LayerShell.init_for_window(self)
            LayerShell.set_namespace(self, ALERT_NAMESPACE)
            LayerShell.set_layer(self, LayerShell.Layer.OVERLAY)
            for edge in (LayerShell.Edge.TOP, LayerShell.Edge.BOTTOM,
                         LayerShell.Edge.LEFT, LayerShell.Edge.RIGHT):
                LayerShell.set_anchor(self, edge, True)
            LayerShell.set_exclusive_zone(self, -1)
            LayerShell.set_keyboard_mode(self, LayerShell.KeyboardMode.NONE)
            return True
        except Exception:
            return False

    def _init_fallback(self) -> None:
        mons = _all_monitors()
        mon = next((m for m in mons if m.get("focused")),
                   mons[0] if mons else None)
        if mon is None:
            mon = {"name": "", "id": 0, "x": 0, "y": 0,
                   "width": 1920, "height": 1080,
                   "reserved": (0, 0, 0, 0), "focused": True}
        self._fb_mon = mon
        try:
            self.set_default_size(int(mon["width"]), int(mon["height"]))
        except Exception:
            pass
        _apply_alert_rule(int(mon.get("x") or 0), int(mon.get("y") or 0))
        self.connect("map", lambda *_args: GLib.timeout_add(
            30, self._fix_fallback_geometry))

    def _fix_fallback_geometry(self) -> bool:
        if self._layer_shell or self._fb_mon is None:
            return False
        client = _find_client(APP_ID_ALERT)
        addr = str((client or {}).get("address") or "")
        if not addr:
            self._fb_tries += 1
            return self._fb_tries < 20
        mon = self._fb_mon
        _resize_window(addr, int(mon.get("x") or 0),
                       int(mon.get("y") or 0),
                       int(mon.get("width") or 1920),
                       int(mon.get("height") or 1080))
        return False

    def _on_draw(self, _area, cr, w: int, h: int) -> None:
        if (int(w), int(h)) != self._draw_size:
            self._draw_size = (int(w), int(h))
            self._input_region_key = None
            if self.get_mapped():
                GLib.idle_add(self._apply_input_region)
        if self._started is None:
            self._started = time.monotonic()
        now = max(0.0, time.monotonic() - self._started)
        closing_elapsed = 0.0
        if self._closing_at is not None:
            closing_elapsed = max(0.0, time.monotonic() - self._closing_at)
            if closing_elapsed >= ALERT_CLOSE_S:
                return
        motion = _alert_motion(now, closing_elapsed)
        scale = max(0.82, min(1.45, float(w) / 2560.0))
        slide = -18.0 * scale * (1.0 - motion["card_in"]) \
            - 10.0 * scale * (1.0 - motion["card_out"])
        _draw_alert_scene(
            cr, w, h, title=self._title, subtitle=self._subtitle,
            alarm=self._alarm, theme=read_theme(),
            opacity=motion["card_opacity"], slide=slide,
            reserved_top=self._reserved_top,
            bg_opacity=motion["bg_opacity"],
            bg_radius=motion["bg_radius"])

    def _tick(self) -> bool:
        if self._closing_at is not None and (
                time.monotonic() - self._closing_at >= ALERT_CLOSE_S):
            self._tick_id = 0
            self._quit()
            return False
        if self._started is None:
            self._area.queue_draw()
            return True
        self._area.queue_draw()
        return True

    def _quit(self) -> None:
        if self._tick_id:
            try:
                GLib.source_remove(self._tick_id)
            except Exception:
                pass
            self._tick_id = 0
        app = self.get_application()
        if app is not None:
            app.quit()
        else:
            self.destroy()

    def _on_close_request(self, _win) -> bool:
        if self._tick_id:
            try:
                GLib.source_remove(self._tick_id)
            except Exception:
                pass
            self._tick_id = 0
        return False


class AlertApp(Gtk.Application):
    def __init__(self, provider: Gtk.CssProvider, payload: dict):
        super().__init__(application_id=APP_ID_ALERT,
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.theme_provider = provider
        self.payload = payload

    def do_activate(self):
        _install_provider(self.theme_provider)
        win = AlertWindow(
            self, self.payload["title"], self.payload["subtitle"],
            bool(self.payload.get("alarm")),
            int(self.payload.get("duration_ms") or ALERT_MS))
        win.present()


# ── Dynamic Island вверху экрана ───────────────────────────────────────
# Постоянная компактная капсула по центру верхнего края. В простое на ней
# время и дата; при срабатывании таймера она плавно раскрывается и вмещает
# колокольчик, заголовок, подпись и крупный крестик закрытия. Старое большое
# уведомление на весь экран больше не показывается: голосовой процесс
# по-прежнему запускает `astra_timer_window.py --alert <json>`, а этот режим
# передаёт событие уже работающему островку (или сам становится им).
def _island_socket_path() -> Path:
    explicit = os.environ.get("ASTRA_ISLAND_SOCKET")
    if explicit:
        return Path(explicit)
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return Path(runtime) / f"astra-island-{os.getuid()}.sock"


def send_island_event(payload: dict, path: Path | str | None = None,
                      timeout: float = 0.35) -> bool:
    """Отправить событие таймера на островок по Unix-сокету."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(max(0.05, float(timeout)))
    target = Path(path) if path is not None else _island_socket_path()
    try:
        sock.connect(str(target))
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"
        sock.sendall(data)
        return True
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


class IslandIpc:
    """Одноэкземплярный Unix-сокет островка: приём событий таймера."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else _island_socket_path()
        self._sock = None
        self._thread = None
        self._stop = threading.Event()
        self._on_event = None
        self._bound = False
        self._inode = None

    def bind(self) -> bool:
        """Занять сокет. False — значит островок уже запущен в другом окне."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if self.path.exists():
            if send_island_event({"_ping": True}, self.path, timeout=0.15):
                return False
            try:
                self.path.unlink()
            except OSError:
                return False
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(self.path))
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            sock.listen(16)
            sock.settimeout(0.25)
            st = self.path.stat()
            self._inode = (st.st_dev, st.st_ino)
        except OSError:
            try:
                sock.close()
            except OSError:
                pass
            return False
        self._sock = sock
        self._bound = True
        return True

    def start(self, on_event) -> None:
        self._on_event = on_event
        self._thread = threading.Thread(
            target=self._loop, name="astra-island-ipc", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(0.5)
                data = b""
                while b"\n" not in data and len(data) < (1 << 20):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                for line in data.splitlines():
                    if not line.strip():
                        continue
                    try:
                        payload = json.loads(line.decode("utf-8"))
                    except Exception:
                        continue
                    if not isinstance(payload, dict) or payload.get("_ping"):
                        continue
                    callback = self._on_event
                    if callback is not None:
                        try:
                            callback(payload)
                        except Exception:
                            pass
            except Exception:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=0.6)
        if self._bound:
            try:
                st = self.path.stat()
                if self._inode is None or (st.st_dev, st.st_ino) == self._inode:
                    self.path.unlink()
            except OSError:
                pass
            self._bound = False


def _normalize_island_alert(payload) -> dict | None:
    if not isinstance(payload, dict):
        return None
    title = " ".join(str(payload.get("title") or "").split())
    subtitle = " ".join(str(payload.get("subtitle") or "").split())
    alarm = bool(payload.get("alarm"))
    if not title:
        title = "Будильник сработал" if alarm else "Таймер сработал"
    if not subtitle:
        subtitle = "Пора вставать" if alarm else "Время вышло"
    return {"title": title, "subtitle": subtitle, "alarm": alarm}


def island_time_date(ts: float | None = None, *,
                     show_seconds: bool = False) -> tuple[str, str]:
    """Время и дата для простоя: («16:42», «сб, 19 декабря»)."""
    tm = time.localtime(time.time() if ts is None else float(ts))
    if show_seconds:
        clock = f"{tm.tm_hour:02d}:{tm.tm_min:02d}:{tm.tm_sec:02d}"
    else:
        clock = f"{tm.tm_hour:02d}:{tm.tm_min:02d}"
    weekday = ISLAND_RU_WEEKDAYS[tm.tm_wday]
    month = ISLAND_RU_MONTHS[tm.tm_mon - 1]
    return clock, f"{weekday}, {tm.tm_mday} {month}"


def island_scale_for_width(monitor_w: float) -> float:
    try:
        w = float(monitor_w)
    except (TypeError, ValueError):
        w = 2560.0
    if not math.isfinite(w) or w <= 0:
        w = 2560.0
    return max(0.9, min(1.45, w / 2560.0))


def _island_est_text_w(text: str, size_px: float, *,
                       semibold: bool = False) -> float:
    if not text:
        return 0.0
    factor = 0.59 if semibold else 0.54
    return sum((0.30 if ch.isspace() else factor) * size_px for ch in text)


def island_effective_scale(monitor_w: float, cfg=None,
                           scale: float | None = None) -> float:
    """Итоговый масштаб островка: авто по ширине монитора × выбор пользователя."""
    if scale is not None:
        try:
            value = float(scale)
            return value if math.isfinite(value) and value > 0 else 1.0
        except (TypeError, ValueError):
            return 1.0
    c = normalize_island_config(cfg)
    return island_scale_for_width(monitor_w) * float(c["scale"])


def island_expanded_width(title: str, subtitle: str, monitor_w: float,
                          scale: float | None = None, cfg=None,
                          reserved=None) -> float:
    """Ширина раскрытого островка, достаточная для текста уведомления."""
    c = normalize_island_config(cfg)
    s = island_effective_scale(monitor_w, c, scale)
    font = float(c["font_scale"])
    text_w = max(
        150.0,
        _island_est_text_w(title or "", 16.5 * font, semibold=True),
        _island_est_text_w(subtitle or "", 13.2 * font),
    )
    base = ISLAND_CHROME_W + text_w
    min_w = float(c["expanded_width"])
    max_w = max(min_w, float(c["max_width"]))
    base = max(min_w, min(max_w, base))
    raw_reserved = reserved or (0, 0, 0, 0)
    try:
        rl, _rt, rr, _rb = (max(0, int(v)) for v in raw_reserved[:4])
    except Exception:
        rl = rr = 0
    work_w = max(1.0, float(monitor_w) - rl - rr)
    avail = max(260.0, work_w / max(0.1, s) - 32.0)
    base = min(base, max(min_w, avail) if avail < min_w else avail)
    return base * s


def island_layout(monitor_w: float, monitor_h: float, cfg, morph: float,
                  exp_w: float, reserved=None, scale: float | None = None
                  ) -> tuple[float, float, float, float, float]:
    """Полное положение капсулы в координатах монитора: x, y, w, h, r.

    Положение задаётся стороной (top/bottom/left/right), отступом от края и
    смещением вдоль края от центра. Размеры и отступы — в базовых px и
    умножаются на общий масштаб островка.
    """
    c = normalize_island_config(cfg)
    s = island_effective_scale(monitor_w, c, scale)
    m = max(0.0, min(1.0, float(morph)))
    raw_reserved = reserved or (0, 0, 0, 0)
    try:
        rl, rt, rr, rb = (max(0, int(v)) for v in raw_reserved[:4])
    except Exception:
        rl = rt = rr = rb = 0
    work_x0 = float(rl)
    work_y0 = float(rt)
    work_x1 = max(work_x0 + 1.0, float(monitor_w) - rr)
    work_y1 = max(work_y0 + 1.0, float(monitor_h) - rb)
    work_w = work_x1 - work_x0
    work_h = work_y1 - work_y0

    idle_w = float(c["idle_width"]) * s
    idle_h = float(c["idle_height"]) * s
    exp_w = max(idle_w, float(exp_w))
    exp_h = float(c["expanded_height"]) * s
    long_len = idle_w + (exp_w - idle_w) * m
    thickness = idle_h + (exp_h - idle_h) * m
    gap = float(c["edge_gap"]) * s
    off = float(c["cross_offset"]) * s
    pos = c["position"]
    vertical = pos in ("left", "right")
    # У боковых краёв островок повёрнут вертикально: длинная сторона идёт
    # вдоль края, а толщина — от края внутрь экрана.
    if vertical:
        w, h = thickness, long_len
    else:
        w, h = long_len, thickness

    if pos == "top":
        y = work_y0 + gap
        x = work_x0 + (work_w - w) / 2.0 + off
        low, high = work_x0, max(work_x0, work_x1 - w)
        x = min(max(x, low), high)
        if y + h > work_y1:
            y = max(work_y0, work_y1 - h)
    elif pos == "bottom":
        y = work_y1 - gap - h
        x = work_x0 + (work_w - w) / 2.0 + off
        low, high = work_x0, max(work_x0, work_x1 - w)
        x = min(max(x, low), high)
        if y < work_y0:
            y = work_y0
    elif pos == "left":
        x = work_x0 + gap
        y = work_y0 + (work_h - h) / 2.0 + off
        low, high = work_y0, max(work_y0, work_y1 - h)
        y = min(max(y, low), high)
        if x + w > work_x1:
            x = max(work_x0, work_x1 - w)
    else:  # right
        x = work_x1 - gap - w
        y = work_y0 + (work_h - h) / 2.0 + off
        low, high = work_y0, max(work_y0, work_y1 - h)
        y = min(max(y, low), high)
        if x < work_x0:
            x = work_x0
    radius = (thickness / 2.0) * (1.0 - 0.20 * m) * float(c["corner_scale"])
    return x, y, w, h, max(0.0, radius)


def island_is_vertical(cfg) -> bool:
    """Островок вертикальный у левого и правого краёв экрана."""
    return normalize_island_config(cfg)["position"] in ("left", "right")


def island_max_expanded_width(monitor_w: float, cfg=None, reserved=None) -> float:
    c = normalize_island_config(cfg)
    s = island_effective_scale(monitor_w, c)
    rl = rr = 0
    try:
        raw = reserved or (0, 0, 0, 0)
        rl, rr = max(0, int(raw[0])), max(0, int(raw[2]))
    except Exception:
        pass
    work_w = max(1.0, float(monitor_w) - rl - rr)
    avail = max(260.0, work_w / max(0.1, s) - 32.0)
    base = min(float(c["max_width"]), avail)
    base = max(float(c["expanded_width"]), base)
    return base * s


def island_surface_rect(monitor_w: float, monitor_h: float, cfg, reserved=None
                        ) -> tuple[int, int, int, int]:
    """Прямоугольник прозрачной поверхности вокруг островка (с запасом под тень).

    Поверхность охватывает и компактное, и максимально раскрытое состояние,
    поэтому анимация раскрытия не меняет размер окна layer-shell.
    """
    c = normalize_island_config(cfg)
    s = island_effective_scale(monitor_w, c)
    max_w = island_max_expanded_width(monitor_w, c, reserved)
    r0 = island_layout(monitor_w, monitor_h, c, 0.0, max_w, reserved, s)
    r1 = island_layout(monitor_w, monitor_h, c, 1.0, max_w, reserved, s)
    pad = 28.0 * s + 3.0
    left = math.floor(min(r0[0], r1[0]) - pad)
    top = math.floor(min(r0[1], r1[1]) - pad)
    right = math.ceil(max(r0[0] + r0[2], r1[0] + r1[2]) + pad)
    bottom = math.ceil(max(r0[1] + r0[3], r1[1] + r1[3]) + pad)
    left = max(0, min(int(monitor_w) - 1, left))
    top = max(0, min(int(monitor_h) - 1, top))
    right = max(left + 1, min(int(monitor_w), right))
    bottom = max(top + 1, min(int(monitor_h), bottom))
    return left, top, max(1, right - left), max(1, bottom - top)


def island_close_pose(monitor_w: float, monitor_h: float, cfg, morph: float,
                      exp_w: float, reserved=None, scale: float | None = None
                      ) -> tuple[float, float, float]:
    """Абсолютные координаты центра и радиус зоны нажатия крестика."""
    c = normalize_island_config(cfg)
    s = island_effective_scale(monitor_w, c, scale)
    x, y, w, h, _r = island_layout(
        monitor_w, monitor_h, c, morph, exp_w, reserved, s)
    if island_is_vertical(c):
        # Вертикальный островок повёрнут на 90°: крестик у нижнего конца.
        gx = x + w / 2.0
        gy = y + h - (ISLAND_PAD_X + ISLAND_CLOSE_R) * s
    else:
        gx = x + w - (ISLAND_PAD_X + ISLAND_CLOSE_R) * s
        gy = y + h / 2.0
    hit = ISLAND_CLOSE_HIT * s
    return gx, gy, hit


def island_geometry(monitor_w: float, morph: float, exp_w: float,
                    scale: float, top_offset: float = 0.0
                    ) -> tuple[float, float, float, float, float]:
    """Капсула между компактным и раскрытым состояниями: x, y, w, h, r."""
    m = max(0.0, min(1.0, float(morph)))
    s = float(scale)
    idle_w = ISLAND_IDLE_W * s
    idle_h = ISLAND_IDLE_H * s
    exp_w = max(idle_w, float(exp_w))
    exp_h = ISLAND_EXPANDED_H * s
    w = idle_w + (exp_w - idle_w) * m
    h = idle_h + (exp_h - idle_h) * m
    x = (float(monitor_w) - w) / 2.0
    y = max(0.0, float(top_offset)) + ISLAND_TOP * s
    radius = h / 2.0 * (1.0 - 0.20 * m)
    return x, y, w, h, radius


def island_close_geometry(monitor_w: float, morph: float, exp_w: float,
                          scale: float, top_offset: float = 0.0
                          ) -> tuple[float, float, float]:
    """Центр и радиус зоны нажатия крупного крестика на островке."""
    s = float(scale)
    x, y, w, h, _r = island_geometry(
        monitor_w, morph, exp_w, s, top_offset=top_offset)
    gx = x + w - (ISLAND_PAD_X + ISLAND_CLOSE_R) * s
    gy = y + h / 2.0
    hit = ISLAND_CLOSE_HIT * s
    return gx, gy, hit


def island_close_bounds(monitor_w: float, morph: float, exp_w: float,
                        scale: float, top_offset: float = 0.0
                        ) -> tuple[int, int, int, int]:
    gx, gy, hit = island_close_geometry(
        monitor_w, morph, exp_w, scale, top_offset=top_offset)
    left = int(math.floor(gx - hit))
    top = int(math.floor(gy - hit))
    right = int(math.ceil(gx + hit))
    bottom = int(math.ceil(gy + hit))
    return left, top, max(1, right - left), max(1, bottom - top)


def island_morph_progress(elapsed: float, duration: float) -> float:
    try:
        d = max(1e-6, float(duration))
    except (TypeError, ValueError):
        d = 1.0
    return _ease_in_out_cubic(max(0.0, min(1.0, float(elapsed) / d)))


def island_pulse(now: float, started_at: float) -> float:
    t = max(0.0, float(now) - float(started_at))
    return 0.5 - 0.5 * math.cos(2.0 * math.pi * t / ISLAND_PULSE_S)


def _hypr_cursor_fast() -> tuple[int, int] | None:
    """Позиция курсора через IPC-сокет без запуска hyprctl на каждый кадр."""
    out = _hypr_socket_request("cursorpos", timeout=0.05)
    if not out:
        return None
    parts = out.strip().replace(",", " ").split()
    if len(parts) < 2:
        return None
    try:
        return int(float(parts[0])), int(float(parts[1]))
    except (TypeError, ValueError):
        return None


def island_hover_hit(px: float, py: float, pill, pad: float = 0.0) -> bool:
    """Попадает ли точка (в координатах монитора) в капсулу островка."""
    try:
        x, y, w, h = (float(v) for v in pill[:4])
        px, py, pad = float(px), float(py), max(0.0, float(pad))
    except (TypeError, ValueError, IndexError):
        return False
    return (x - pad <= px <= x + w + pad
            and y - pad <= py <= y + h + pad)


def island_hover_opacity(progress: float,
                         floor: float = ISLAND_HOVER_OPACITY) -> float:
    """Прозрачность островка при наведении: от 1.0 до заданного минимума."""
    p = max(0.0, min(1.0, float(progress)))
    try:
        low = float(floor)
    except (TypeError, ValueError):
        low = ISLAND_HOVER_OPACITY
    if not math.isfinite(low):
        low = ISLAND_HOVER_OPACITY
    low = max(0.0, min(1.0, low))
    return 1.0 - (1.0 - low) * p


def island_hover_pad(cfg) -> float:
    """Настраиваемый запас вокруг островка для срабатывания прозрачности."""
    return normalize_island_config(cfg)["hover_pad"]


# ── Сейчас играет: MPRIS, обложка и плавная типографика островка ────────
def _clean_island_text(value, limit: int = 220) -> str:
    if value is None:
        return ""
    text = " ".join(str(value).replace("\x00", " ").split())
    if len(text) > limit:
        text = text[:max(1, limit - 1)].rstrip() + "…"
    return text


def island_source_name(name) -> str:
    raw = _clean_island_text(name, 80)
    if not raw:
        return ""
    base = raw.split(".", 1)[0]
    return ISLAND_SOURCE_NAMES.get(base.lower(), base)


def parse_island_playerctl(output: str) -> dict | None:
    """Разобрать `playerctl -a metadata` и выбрать играющий трек."""
    chosen = None
    for line in str(output or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        name, status, title, artist, length_us = parts[:5]
        art_url = parts[5] if len(parts) > 5 else ""
        if status.strip() != "Playing":
            continue
        candidate = (name, title, artist, length_us, art_url)
        chosen = candidate
        if _clean_island_text(title) or _clean_island_text(artist):
            break
    if chosen is None:
        return None
    name, title, artist, length_us, art_url = chosen
    title = _clean_island_text(title)
    artist = _clean_island_text(artist)
    if not title:
        title = artist or "Сейчас играет"
        if artist == title:
            artist = ""
    try:
        length = max(0.0, float(str(length_us).strip() or 0) / 1e6)
    except (TypeError, ValueError):
        length = 0.0
    if not math.isfinite(length):
        length = 0.0
    return {
        "playing": True,
        "player": _clean_island_text(name, 80),
        "title": title,
        "artist": artist,
        "source": island_source_name(name),
        "length": round(length, 3),
        "art_url": str(art_url or "").strip(),
    }


def island_media_read() -> dict | None:
    """Один опрос MPRIS для фонового потока островка (не для UI-потока)."""
    if not shutil.which("playerctl"):
        return None
    fmt = ("{{playerName}}\t{{status}}\t{{title}}\t{{artist}}\t"
           "{{mpris:length}}\t{{mpris:artUrl}}")
    try:
        out = subprocess.run(
            ["playerctl", "-a", "metadata", "--format", fmt],
            capture_output=True, text=True, timeout=1.5)
    except Exception:
        return None
    media = parse_island_playerctl(out.stdout)
    if media is None:
        return None
    length = float(media.get("length") or 0)
    position = 0.0
    if length > 0 and media.get("player"):
        try:
            pos = subprocess.run(
                ["playerctl", "-p", str(media["player"]), "position"],
                capture_output=True, text=True, timeout=0.8)
            position = float(pos.stdout.strip())
        except Exception:
            position = 0.0
    if not math.isfinite(position):
        position = 0.0
    media["position"] = round(max(0.0, min(length, position)), 3) if length > 0 else 0.0
    media["position_at"] = time.monotonic()
    return media


def island_media_active(media) -> bool:
    if not isinstance(media, dict) or not media.get("playing"):
        return False
    return bool(media.get("title") or media.get("artist")
                or media.get("source"))


def island_media_lines(media) -> tuple[str, str]:
    if not isinstance(media, dict):
        return "", ""
    title = _clean_island_text(media.get("title"))
    artist = _clean_island_text(media.get("artist"))
    source = _clean_island_text(media.get("source"), 64)
    if not title:
        title = artist or "Сейчас играет"
        if artist == title:
            artist = ""
    sub_parts = []
    for part in (artist, source):
        if part and part != title and part.casefold() not in {
                x.casefold() for x in sub_parts}:
            sub_parts.append(part)
    return title, " · ".join(sub_parts)


def island_media_progress(media, now: float | None = None) -> float | None:
    if not isinstance(media, dict) or not media.get("playing"):
        return None
    try:
        length = float(media.get("length") or 0)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(length) or length <= 0:
        return None
    try:
        position = float(media.get("position") or 0)
    except (TypeError, ValueError):
        position = 0.0
    at = media.get("position_at")
    if at is not None:
        try:
            at = float(at)
            cur = time.monotonic() if now is None else float(now)
            if math.isfinite(at) and math.isfinite(cur):
                position += max(0.0, cur - at)
        except (TypeError, ValueError):
            pass
    if not math.isfinite(position):
        position = 0.0
    return max(0.0, min(1.0, position / length))


def island_media_width(media, monitor_w: float, scale: float | None = None,
                       cfg=None, reserved=None) -> float:
    """Ширина островка в режиме трека: остаётся компактной, как в простое.

    Медиа-режим больше не растягивает капсулу под длинное название: трек
    показывается внутри тех же ``idle_width × idle_height``.
    """
    c = normalize_island_config(cfg)
    s = island_effective_scale(monitor_w, c, scale)
    return float(c["idle_width"]) * s


def island_eq_levels(phase: float, count: int = 4) -> list[float]:
    """Плавные уровни эквалайзера (0..1) как функция времени."""
    p = float(phase or 0.0)
    freqs = (5.1, 6.3, 4.4, 7.2)
    offsets = (0.0, 1.7, 3.1, 4.6)
    out = []
    for i in range(max(0, int(count))):
        v1 = 0.5 + 0.5 * math.sin(p * freqs[i % 4] + offsets[i % 4])
        v2 = 0.5 + 0.5 * math.sin(
            p * freqs[(i + 1) % 4] * 0.61 + offsets[(i + 2) % 4])
        lvl = 0.18 + 0.82 * max(0.0, min(1.0, 0.65 * v1 + 0.35 * v2))
        out.append(lvl)
    return out


def island_marquee_offset(text_w: float, max_w: float, age: float, *,
                          pause: float = 1.15,
                          speed: float = 22.0) -> float:
    """Смещение бегущей строки для длинного названия трека в островке.

    Строка сначала стоит, плавно уезжает влево до конца, делает паузу и
    возвращается обратно; короткие названия не двигаются.
    """
    try:
        tw = max(0.0, float(text_w))
        max_width = max(1.0, float(max_w))
        t = max(0.0, float(age))
        hold = max(0.0, float(pause))
        move_speed = max(1.0, float(speed))
    except (TypeError, ValueError):
        return 0.0
    if not (math.isfinite(tw) and math.isfinite(max_width)
            and math.isfinite(t) and math.isfinite(hold)
            and math.isfinite(move_speed)):
        return 0.0
    overflow = tw - max_width
    if overflow <= 0.5:
        return 0.0
    duration = overflow / move_speed
    cycle = 2.0 * (hold + duration)
    if cycle <= 0.0:
        return 0.0
    p = t % cycle
    if p < hold:
        return 0.0
    p -= hold
    if p < duration:
        return overflow * (p / duration)
    p -= duration
    if p < hold:
        return overflow
    p -= hold
    if p < duration:
        return overflow * (1.0 - p / duration)
    return 0.0


def _island_image_magic(data) -> bool:
    if not data:
        return False
    return bool(
        data.startswith(b"\xff\xd8\xff")
        or data.startswith(b"\x89PNG\r\n\x1a\n")
        or data[:6] in (b"GIF87a", b"GIF89a")
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        or (data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"))
    )


def island_fetch_art_bytes(url, timeout: float = 2.2,
                           max_bytes: int = ISLAND_ART_MAX_BYTES) -> bytes | None:
    """Забрать обложку из data:/file:///http(s), не блокируя UI-поток."""
    raw = str(url or "").strip()
    if not raw:
        return None
    try:
        low = raw.lower()
        if low.startswith("data:"):
            match = re.match(r"^data:image/[a-z0-9.+-]+(?:;[^,]*)?,", raw,
                             re.I)
            if not match:
                return None
            payload = raw[match.end():]
            if len(payload) > max_bytes * 2 + 16:
                return None
            if ";base64" in match.group(0).lower():
                data = base64.b64decode(payload, validate=False)
            else:
                data = urllib.parse.unquote_to_bytes(payload)
            if not data or len(data) > max_bytes:
                return None
            return data if _island_image_magic(data) else None
        if low.startswith("file://") or raw.startswith("/"):
            if low.startswith("file://"):
                parsed = urllib.parse.urlparse(raw)
                if parsed.scheme != "file" or parsed.netloc not in (
                        "", "localhost"):
                    return None
                path = urllib.request.url2pathname(
                    urllib.parse.unquote(parsed.path or ""))
            else:
                path = raw
            if not path or not os.path.isfile(path):
                return None
            info = os.stat(path)
            if info.st_size <= 0 or info.st_size > max_bytes:
                return None
            with open(path, "rb") as f:
                data = f.read(max_bytes + 1)
            if len(data) > max_bytes or not _island_image_magic(data):
                return None
            return data
        if low.startswith(("http://", "https://")):
            req = urllib.request.Request(
                raw, headers={
                    "User-Agent": "Mozilla/5.0 AstraIsland/1.0",
                    "Accept": "image/*,*/*;q=0.8",
                })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(max_bytes + 1)
            if not data or len(data) > max_bytes:
                return None
            return data if _island_image_magic(data) else None
    except Exception:
        return None
    return None


def island_decode_art_pixbuf(data, max_px: int = ISLAND_ART_CACHE_PX):
    """Декодировать обложку в квадратный GdkPixbuf (вызывать в UI-потоке)."""
    if not data or len(data) > ISLAND_ART_MAX_BYTES \
            or not _island_image_magic(data):
        return None
    try:
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        pb = loader.get_pixbuf()
        if pb is None:
            return None
        w, h = pb.get_width(), pb.get_height()
        if w <= 0 or h <= 0:
            return None
        side = min(w, h)
        if w != h:
            pb = pb.new_subpixbuf((w - side) // 2, (h - side) // 2,
                                  side, side)
        if side > int(max_px):
            pb = pb.scale_simple(int(max_px), int(max_px),
                                 GdkPixbuf.InterpType.BILINEAR)
        return pb
    except Exception:
        return None


class IslandMediaPoller:
    """Фоновый опрос MPRIS; UI получает снимки через callback."""

    def __init__(self, on_update, interval: float = ISLAND_MEDIA_POLL_S,
                 reader=None):
        self._on_update = on_update
        self._interval = max(0.1, float(interval))
        self._reader = reader or island_media_read
        self._stop = threading.Event()
        self._thread = None
        self._was_active = False

    def start(self) -> None:
        thread = self._thread
        if thread is not None and thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="astra-island-media", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 0.8) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() \
                and thread is not threading.current_thread():
            try:
                wait = max(0.0, float(timeout))
            except (TypeError, ValueError):
                wait = 0.8
            thread.join(timeout=wait)
        self._thread = None

    def _emit(self, media) -> None:
        try:
            self._on_update(media)
        except Exception:
            pass

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                media = self._reader()
            except Exception:
                media = None
            if island_media_active(media):
                self._was_active = True
                self._emit(media)
            elif self._was_active:
                self._was_active = False
                self._emit(None)
            if self._stop.wait(self._interval):
                break


def _pango_text_size(cr, text: str, size_px: float, *,
                     semibold: bool = False) -> tuple[float, float]:
    if not text:
        return 0.0, float(size_px) * 1.3
    family = "Noto Sans, Cantarell, DejaVu Sans"
    try:
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import PangoCairo
    except Exception:
        PangoCairo = None
    if PangoCairo is not None:
        try:
            layout = PangoCairo.create_layout(cr)
            desc = Pango.FontDescription()
            desc.set_family(family)
            desc.set_absolute_size(max(1.0, float(size_px)) * Pango.SCALE)
            desc.set_weight(Pango.Weight.SEMIBOLD if semibold
                            else Pango.Weight.MEDIUM)
            layout.set_font_description(desc)
            layout.set_text(text, -1)
            w, h = layout.get_pixel_size()
            return float(w), float(h)
        except Exception:
            pass
    return (_island_est_text_w(text, size_px, semibold=semibold),
            float(size_px) * 1.36)


def _island_accent(theme) -> tuple[float, float, float]:
    p = palette_for(theme)
    accent = rgb01(p["accent"])
    lum = 0.2126 * accent[0] + 0.7152 * accent[1] + 0.0722 * accent[2]
    if lum < 0.46:
        accent = _mix_rgb(accent, (1.0, 1.0, 1.0), min(0.5, (0.46 - lum) * 0.9))
    return accent


def _draw_island_note(cr, cx: float, cy: float, size: float,
                      rgb, alpha: float) -> None:
    """Векторная нота для островка, когда у трека нет обложки."""
    u = max(4.0, float(size))
    cr.save()
    cr.set_source_rgba(rgb[0], rgb[1], rgb[2], float(alpha))
    # Головки нот.
    for hx, hy in ((cx - 0.18 * u, cy + 0.20 * u),
                   (cx + 0.18 * u, cy + 0.12 * u)):
        cr.save()
        cr.translate(hx, hy)
        cr.rotate(-0.30)
        cr.scale(0.20 * u, 0.135 * u)
        cr.arc(0.0, 0.0, 1.0, 0.0, 2.0 * math.pi)
        cr.restore()
        cr.fill()
    # Штили и перекладина.
    cr.set_line_width(max(1.2, 0.095 * u))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for sx, y0, y1 in ((cx - 0.05 * u, cy + 0.16 * u, cy - 0.34 * u),
                       (cx + 0.31 * u, cy + 0.08 * u, cy - 0.42 * u)):
        cr.move_to(sx, y0)
        cr.line_to(sx, y1)
        cr.stroke()
    cr.move_to(cx - 0.09 * u, cy - 0.36 * u)
    cr.line_to(cx + 0.35 * u, cy - 0.47 * u)
    cr.line_to(cx + 0.35 * u, cy - 0.34 * u)
    cr.line_to(cx - 0.09 * u, cy - 0.23 * u)
    cr.close_path()
    cr.fill()
    cr.restore()


def _draw_island_art(cr, pixbuf, x: float, y: float, size: float,
                     radius: float, accent, alpha: float) -> None:
    cr.save()
    _rounded_rect(cr, x, y, size, size, radius)
    cr.clip()
    drew = False
    if pixbuf is not None:
        try:
            w = float(pixbuf.get_width())
            h = float(pixbuf.get_height())
            if w > 0 and h > 0 and hasattr(Gdk, "cairo_set_source_pixbuf"):
                cr.save()
                cr.translate(x, y)
                cr.scale(size / w, size / h)
                Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0.0, 0.0)
                cr.paint_with_alpha(float(alpha))
                cr.restore()
                drew = True
        except Exception:
            drew = False
    if not drew:
        sat = max(accent) - min(accent)
        if sat < 0.12:
            # Нейтральный акцент (обсидиан) не даёт цвета — для заглушки
            # обложки используем мягкий сине-фиолетовый градиент.
            art_a, art_b = (0.35, 0.36, 0.88), (0.12, 0.58, 0.82)
        else:
            art_a = _mix_rgb(accent, (1.0, 1.0, 1.0), 0.10)
            art_b = _mix_rgb(accent, (0.04, 0.04, 0.07), 0.62)
        grad = cairo.LinearGradient(x, y, x + size, y + size)
        grad.add_color_stop_rgba(0.0, art_a[0], art_a[1], art_a[2], 0.96 * alpha)
        grad.add_color_stop_rgba(1.0, art_b[0], art_b[1], art_b[2], 0.98 * alpha)
        cr.set_source(grad)
        cr.rectangle(x, y, size, size)
        cr.fill()
        glow = cairo.RadialGradient(
            x + size * 0.25, y + size * 0.22, 0.0,
            x + size * 0.25, y + size * 0.22, size * 0.72)
        glow.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, 0.24 * alpha)
        glow.add_color_stop_rgba(0.55, 1.0, 1.0, 1.0, 0.04 * alpha)
        glow.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0)
        cr.set_source(glow)
        cr.rectangle(x, y, size, size)
        cr.fill()
        _draw_island_note(
            cr, x + size * 0.50, y + size * 0.50, size * 0.62,
            (0.99, 0.99, 1.0), 0.94 * alpha)
    sheen = cairo.LinearGradient(x, y, x, y + size)
    sheen.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, 0.15 * alpha)
    sheen.add_color_stop_rgba(0.45, 1.0, 1.0, 1.0, 0.0)
    sheen.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.18 * alpha)
    cr.set_source(sheen)
    cr.rectangle(x, y, size, size)
    cr.fill()
    cr.restore()
    _rounded_rect(cr, x + 0.5, y + 0.5, max(1.0, size - 1.0),
                  max(1.0, size - 1.0), max(0.0, radius - 0.5))
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.20 * alpha)
    cr.set_line_width(1.0)
    cr.stroke()


def _draw_island_media(cr, x: float, y: float, pw: float, ph: float,
                       scale: float, fmult: float, media: dict,
                       accent, alpha: float, *, art=None,
                       progress: float | None = None,
                       phase: float = 0.0,
                       age: float = 0.0) -> None:
    """Компактная карточка трека внутри обычной капсулы островка.

    Островок не расширяется: обложка, две строки и эквалайзер аккуратно
    помещаются в ``idle_width × idle_height`` и масштабируются, если
    пользователь изменил размеры капсулы в настройках.
    """
    if not island_media_active(media) or alpha <= 0.002:
        return
    s = float(scale)
    unit = min(1.12, (ph / max(0.1, s)) / 40.0,
               (pw / max(0.1, s)) / 252.0)
    u = s * max(0.55, unit)
    # Текст не должен вылезать из компактной капсулы при большом font_scale.
    font_raw = u * max(0.4, float(fmult or 1.0))
    font = min(font_raw, max(0.7 * s, (ph - 10.0 * s) / 30.0))
    icy = y + ph / 2.0

    pad = 7.0 * u
    art_size = max(14.0 * u, min(ph - 12.0 * u, 24.0 * u))
    art_x = x + pad
    art_y = icy - art_size / 2.0
    _draw_island_art(
        cr, art, art_x, art_y, art_size, art_size * 0.30, accent, alpha)

    bar_w = 2.5 * u
    bar_gap = 1.9 * u
    eq_w = 4.0 * bar_w + 3.0 * bar_gap
    eq_gap = 6.0 * u
    right_pad = 9.0 * u
    text_x = art_x + art_size + 8.0 * u
    text_right = x + pw - right_pad - eq_w - eq_gap
    max_tw = max(24.0 * u, text_right - text_x)
    title, sub = island_media_lines(media)
    title_size = 11.6 * font
    title_w, _title_h = _pango_text_size(
        cr, title, title_size, semibold=True)
    if title_w > max_tw + 0.5:
        marquee = island_marquee_offset(title_w, max_tw, age)
        _draw_pango_text_marquee(
            cr, title, text_x, icy - 16.0 * font, max_tw, title_size,
            (0.97, 0.97, 0.985), 0.96 * alpha, semibold=True,
            offset=marquee)
    else:
        _draw_pango_text(
            cr, title, text_x, icy - 16.0 * font, max_tw, title_size,
            (0.97, 0.97, 0.985), 0.96 * alpha, semibold=True)
    _draw_pango_text(
        cr, sub, text_x, icy + 0.2 * font, max_tw, 9.0 * font,
        (0.76, 0.77, 0.82), 0.80 * alpha)

    if progress is not None:
        frac = max(0.0, min(1.0, float(progress)))
        bar_y = icy + 14.2 * font
        bar_h = max(1.2, 1.8 * u)
        _rounded_rect(cr, text_x, bar_y, max_tw, bar_h, bar_h / 2.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.12 * alpha)
        cr.fill()
        fill_w = max_tw * frac
        if fill_w > 0.4:
            _rounded_rect(cr, text_x, bar_y, max(bar_h, fill_w),
                          bar_h, bar_h / 2.0)
            cr.set_source_rgba(accent[0], accent[1], accent[2],
                               0.92 * alpha)
            cr.fill()

    levels = island_eq_levels(phase, 4)
    start_x = x + pw - right_pad - eq_w
    baseline = icy + 9.0 * u
    for i, lvl in enumerate(levels):
        bh = (4.0 + 14.0 * float(lvl)) * u
        bx = start_x + i * (bar_w + bar_gap)
        _rounded_rect(cr, bx, baseline - bh, bar_w, bh, bar_w / 2.0)
        cr.set_source_rgba(accent[0], accent[1], accent[2],
                           (0.52 + 0.42 * float(lvl)) * alpha)
        cr.fill()


def _draw_island_scene(cr, w: float, h: float, *, morph: float, exp_w: float,
                       scale: float, time_text: str, date_text: str,
                       title: str = "", subtitle: str = "",
                       alarm: bool = False, theme=None, pulse: float = 0.0,
                       opacity: float = 1.0, slide: float = 0.0,
                       queue_count: int = 0, top_offset: float = 0.0,
                       pill=None, font_scale: float = 1.0,
                       vertical: bool = False, media: dict | None = None,
                       media_art=None, media_progress: float | None = None,
                       media_time: float = 0.0,
                       media_reveal: float | None = None,
                       show_date: bool = True,
                       media_age: float = 0.0) -> None:
    """Нарисовать капсулу-островок и её содержимое на прозрачном фоне."""
    if w <= 1 or h <= 1 or opacity <= 0.002:
        return
    if theme is None:
        theme = read_theme()
    accent = _island_accent(theme)
    m = max(0.0, min(1.0, float(morph)))
    s = float(scale)
    if pill is not None:
        raw_x, raw_y, raw_w, raw_h, rad = (float(v) for v in pill)
    else:
        raw_x, raw_y, raw_w, raw_h, rad = island_geometry(
            w, m, exp_w, s, top_offset=top_offset)
    rad = max(0.0, rad)
    fmult = max(0.4, float(font_scale or 1.0))
    if media_reveal is None:
        media_ma = 1.0 if media is not None else 0.0
    else:
        media_ma = _ease_in_out_sine(
            max(0.0, min(1.0, float(media_reveal))))
    idle_alpha = max(0.0, 1.0 - m / 0.38) * (1.0 - media_ma)
    raw_exp = max(0.0, min(1.0, (m - 0.20) / 0.62))
    exp_alpha = _ease_in_out_sine(raw_exp)

    cr.save()
    if vertical:
        # Поворачиваем всю сцену на 90° вокруг центра капсулы: у боковых
        # краёв длинная сторона становится вертикальной, а содержимое
        # (часы, дата, уведомление и крестик) поворачивается вместе с ней.
        cx = raw_x + raw_w / 2.0
        cy = raw_y + raw_h / 2.0
        cr.translate(cx, cy)
        cr.rotate(math.pi / 2.0)
        x, y, pw, ph = -raw_h / 2.0, -raw_w / 2.0, raw_h, raw_w
    else:
        x = raw_x
        y = raw_y + float(slide)
        pw, ph = raw_w, raw_h
    cr.push_group()

    # Мягкая тень под «пилюлей» (несколько слоёв, без размытия).
    sh = s * (0.85 + 0.35 * m)
    for extra, alpha in ((2.5, 0.13), (7.0, 0.085), (15.0, 0.045)):
        e = extra * sh
        _rounded_rect(cr, x - e, y + (4.0 + 1.5 * m) * s - e,
                      pw + 2.0 * e, ph + 2.0 * e, rad + e)
        cr.set_source_rgba(0.0, 0.0, 0.0, alpha)
        cr.fill()

    # Почти чёрное стекло, как у Dynamic Island.
    _rounded_rect(cr, x, y, pw, ph, rad)
    bg = cairo.LinearGradient(0.0, y, 0.0, y + ph)
    bg.add_color_stop_rgba(0.0, 0.085, 0.085, 0.10, 0.975)
    bg.add_color_stop_rgba(0.5, 0.045, 0.045, 0.058, 0.978)
    bg.add_color_stop_rgba(1.0, 0.018, 0.018, 0.024, 0.985)
    cr.set_source(bg)
    cr.fill()

    cr.save()
    _rounded_rect(cr, x, y, pw, ph, rad)
    cr.clip()

    if exp_alpha > 0.002:
        # Внутреннее мягкое свечение в цвете темы; пульсирует только
        # внутри капсулы и не выходит на рабочий стол.
        icx = x + (ISLAND_PAD_X + ISLAND_ICON_R) * s
        icy = y + ph / 2.0
        glow_r = max(pw * 0.8, 180.0 * s)
        grad = cairo.RadialGradient(icx, icy, 0.0, icx, icy, glow_r)
        ga = (0.10 + 0.055 * float(pulse)) * exp_alpha
        grad.add_color_stop_rgba(0.0, accent[0], accent[1], accent[2], ga)
        grad.add_color_stop_rgba(
            0.45, accent[0], accent[1], accent[2], ga * 0.35)
        grad.add_color_stop_rgba(1.0, accent[0], accent[1], accent[2], 0.0)
        cr.set_source(grad)
        cr.rectangle(x, y, pw, ph)
        cr.fill()
    elif media is not None and media_ma > 0.002:
        unit = min(1.12, (ph / max(0.1, s)) / 40.0,
                   (pw / max(0.1, s)) / 252.0)
        icx = x + 19.0 * s * max(0.55, unit)
        icy = y + ph / 2.0
        glow_r = max(pw * 0.72, 140.0 * s)
        grad = cairo.RadialGradient(icx, icy, 0.0, icx, icy, glow_r)
        ga = 0.13 * media_ma
        grad.add_color_stop_rgba(0.0, accent[0], accent[1], accent[2], ga)
        grad.add_color_stop_rgba(
            0.5, accent[0], accent[1], accent[2], ga * 0.32)
        grad.add_color_stop_rgba(1.0, accent[0], accent[1], accent[2], 0.0)
        cr.set_source(grad)
        cr.rectangle(x, y, pw, ph)
        cr.fill()

    if idle_alpha > 0.002 and time_text:
        t_size = 15.5 * s * fmult
        d_size = 12.5 * s * fmult
        gap = 12.0 * s * fmult
        show_date_text = bool(show_date and date_text)
        tw, th = _pango_text_size(cr, time_text, t_size, semibold=True)
        if show_date_text:
            dw, dh = _pango_text_size(cr, date_text, d_size)
        else:
            dw, dh, gap = 0.0, 0.0, 0.0
        avail_w = max(1.0, pw - 24.0 * s)
        avail_h = max(1.0, ph - 8.0 * s)
        fit = min(1.0,
                  avail_w / max(1.0, tw + gap + dw),
                  avail_h / max(1.0, max(th, dh)))
        fit = max(0.42, fit)
        if fit < 0.999:
            t_size *= fit
            d_size *= fit
            gap *= fit
            tw, th = _pango_text_size(cr, time_text, t_size, semibold=True)
            if show_date_text:
                dw, dh = _pango_text_size(cr, date_text, d_size)
        total = tw + gap + dw
        sx = x + pw / 2.0 - total / 2.0
        cy = y + ph / 2.0
        _draw_pango_text(
            cr, time_text, sx, cy - th / 2.0 + 0.3 * s * fit, tw + 2.0,
            t_size, (0.965, 0.965, 0.98), 0.94 * idle_alpha,
            semibold=True)
        if show_date_text:
            _draw_pango_text(
                cr, date_text, sx + tw + gap, cy - dh / 2.0 + 0.8 * s * fit,
                dw + 2.0, d_size, (0.72, 0.735, 0.79), 0.86 * idle_alpha)

    if exp_alpha > 0.002 and title:
        # При нестандартной высоте уведомления содержимое плавно уменьшается,
        # чтобы не вылезать за скруглённую капсулу.
        act = min(1.0, max(0.42, (ph / max(0.1, s)) / 88.0))
        fs = s * fmult * act
        icx = x + (ISLAND_PAD_X + ISLAND_ICON_R) * s
        icy = y + ph / 2.0
        r = ISLAND_ICON_R * s * act
        cr.arc(icx, icy, r + (5.0 + 1.6 * float(pulse)) * s * act,
               0.0, 2.0 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2],
                           (0.07 + 0.05 * float(pulse)) * exp_alpha)
        cr.fill()
        cr.arc(icx, icy, r, 0.0, 2.0 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2],
                           0.17 * exp_alpha)
        cr.fill()
        cr.arc(icx, icy, r, 0.0, 2.0 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2],
                           (0.36 + 0.14 * float(pulse)) * exp_alpha)
        cr.set_line_width(max(1.0, 1.1 * s * act))
        cr.stroke()
        _draw_alert_bell(cr, icx, icy + 0.5 * s * act,
                         (23.5 if alarm else 22.5) * s * act, accent,
                         0.97 * exp_alpha)

        if queue_count > 1:
            bx = icx + r * 0.72
            by = icy - r * 0.72
            br = 9.0 * s * act
            cr.arc(bx, by, br, 0.0, 2.0 * math.pi)
            cr.set_source_rgba(accent[0], accent[1], accent[2],
                               0.98 * exp_alpha)
            cr.fill()
            label = str(min(queue_count, 9)) if queue_count <= 9 else "9+"
            bw, bh = _pango_text_size(cr, label, 10.5 * fs, semibold=True)
            _draw_pango_text(
                cr, label, bx - bw / 2.0, by - bh / 2.0 + 0.2 * fs,
                br * 2.0, 10.5 * fs, (0.045, 0.045, 0.06),
                0.98 * exp_alpha, semibold=True)

        tx = x + (ISLAND_PAD_X + 2.0 * ISLAND_ICON_R
                  + ISLAND_ICON_GAP) * s
        max_tw = max(20.0, pw - ISLAND_CHROME_W * s)
        title_size = 16.5 * fs
        sub_size = 13.2 * fs
        _draw_pango_text(
            cr, title, tx, icy - 24.5 * fs, max_tw, title_size,
            (0.97, 0.97, 0.985), 0.96 * exp_alpha, semibold=True)
        _draw_pango_text(
            cr, subtitle, tx, icy + 1.0 * fs, max_tw, sub_size,
            (0.76, 0.77, 0.82), 0.80 * exp_alpha)

        gx = x + pw - (ISLAND_PAD_X + ISLAND_CLOSE_R) * s
        gy = icy
        br = ISLAND_CLOSE_R * s * act
        cr.arc(gx, gy, br, 0.0, 2.0 * math.pi)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.085 * exp_alpha)
        cr.fill()
        cr.arc(gx, gy, br, 0.0, 2.0 * math.pi)
        cr.set_source_rgba(1.0, 1.0, 1.0,
                           (0.22 + 0.05 * float(pulse)) * exp_alpha)
        cr.set_line_width(max(1.0, 1.1 * s * act))
        cr.stroke()
        gl = ISLAND_CLOSE_CROSS * s * act
        cr.set_source_rgba(0.93, 0.94, 0.97, 0.78 * exp_alpha)
        cr.set_line_width(max(1.7, 2.2 * s * act))
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(gx - gl, gy - gl)
        cr.line_to(gx + gl, gy + gl)
        cr.move_to(gx + gl, gy - gl)
        cr.line_to(gx - gl, gy + gl)
        cr.stroke()
    if media is not None and media_ma > 0.002 and exp_alpha <= 0.002:
        _draw_island_media(
            cr, x, y, pw, ph, s, fmult, media, accent, media_ma,
            art=media_art, progress=media_progress, phase=media_time,
            age=media_age)
    cr.restore()

    # Тонкая светлая кромка, как блик на стекле.
    border = cairo.LinearGradient(0.0, y, 0.0, y + ph)
    border.add_color_stop_rgba(
        0.0, 1.0, 1.0, 1.0, 0.20 + 0.04 * float(pulse) * exp_alpha)
    border.add_color_stop_rgba(0.45, 1.0, 1.0, 1.0, 0.09)
    border.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.055)
    _rounded_rect(cr, x + 0.5 * s, y + 0.5 * s,
                  max(1.0, pw - 1.0 * s), max(1.0, ph - 1.0 * s),
                  max(0.0, rad - 0.5 * s))
    cr.set_source(border)
    cr.set_line_width(max(1.0, 1.0 * s))
    cr.stroke()

    cr.pop_group_to_source()
    cr.paint_with_alpha(float(opacity))
    cr.restore()


class IslandWindow(Gtk.ApplicationWindow):
    """Постоянный островок: время/дата в простое, таймер при событии.

    Положение, отступ от края, ширина/высота и масштаб читаются из
    ~/.astra_theme.json (секция island) и применяются на лету.
    """

    def __init__(self, app: Gtk.Application):
        super().__init__(application=app)
        self._mapped = False
        self._window_shown = False
        self._pending_alerts = []
        self._alerts = []
        self._shown_alert = None
        self._alert_started = 0.0
        self._morph = 0.0
        self._morph_from = 0.0
        self._morph_to = 0.0
        self._morph_started = None
        self._morph_duration = ISLAND_EXPAND_S
        self._exp_w = None
        self._width_from = 0.0
        self._width_to = 0.0
        self._width_started = None
        self._width_duration = ISLAND_WIDTH_S
        self._born = None
        self._frame_id = 0
        self._clock_id = 0
        self._hover_id = 0
        self._hover = 0.0
        self._hover_from = 0.0
        self._hover_to = 0.0
        self._hover_started = None
        self._draw_size = None
        self._input_rect = "unset"
        self._theme_cache = read_theme()
        self._theme_at = time.monotonic()
        self._cfg = read_island_config()
        self._layer_shell = False
        self._layer = None
        self._time_text, self._date_text = island_time_date(
            show_seconds=bool(self._cfg["show_seconds"]))
        self._media = None
        self._media_missing_at = None
        self._media_art_url = ""
        self._media_art = None
        self._media_art_token = 0
        self._media_poller = None
        self._media_key = None
        self._media_born = 0.0
        self._media_reveal = 0.0
        self._media_reveal_from = 0.0
        self._media_reveal_to = 0.0
        self._media_reveal_started = None
        self._media_reveal_duration = ISLAND_MEDIA_FADE_S
        self._media_hiding = False

        mons = _all_monitors()
        mon = next((m for m in mons if m.get("focused")),
                   mons[0] if mons else None)
        if mon is None:
            mon = {"name": "", "id": 0, "x": 0, "y": 0,
                   "width": 2560, "height": 1440,
                   "reserved": (0, 0, 0, 0), "focused": True}
        self._monitor = mon
        self._monitor_x = int(mon.get("x") or 0)
        self._monitor_y = int(mon.get("y") or 0)
        self._monitor_w = max(640, int(mon.get("width") or 2560))
        self._monitor_h = max(480, int(mon.get("height") or 1440))
        raw_res = mon.get("reserved") or (0, 0, 0, 0)
        try:
            res_list = [max(0, int(v)) for v in list(raw_res)[:4]]
        except Exception:
            res_list = []
        while len(res_list) < 4:
            res_list.append(0)
        self._reserved = tuple(res_list[:4])
        self._top_offset = float(self._reserved[1])
        self._scale = island_effective_scale(self._monitor_w, self._cfg)
        self._surface = island_surface_rect(
            self._monitor_w, self._monitor_h, self._cfg, self._reserved)
        self._win_w = self._surface[2]
        self._win_h = self._surface[3]

        self.set_title("Astra Island")
        self.set_decorated(False)
        self.set_resizable(False)
        self.add_css_class("astra-island")
        self._area = Gtk.DrawingArea()
        self._area.set_hexpand(True)
        self._area.set_vexpand(True)
        self._area.set_can_target(True)
        self._area.set_draw_func(self._on_draw)
        click = Gtk.GestureClick()
        click.set_button(Gdk.BUTTON_PRIMARY)
        click.connect("pressed", self._on_pressed)
        self._area.add_controller(click)
        self._click = click
        self.set_child(self._area)

        self._layer_shell = self._init_layer_shell()
        if not self._layer_shell:
            self._init_fallback()
        self._apply_window_geometry()
        self.connect("map", self._on_map)
        self.connect("unmap", self._on_unmap)
        self._clock_id = GLib.timeout_add(ISLAND_CLOCK_MS, self._clock_tick)

    def _init_layer_shell(self) -> bool:
        try:
            gi.require_version("Gtk4LayerShell", "1.0")
            from gi.repository import Gtk4LayerShell as LayerShell
            if not LayerShell.is_supported():
                return False
            self._layer = LayerShell
            LayerShell.init_for_window(self)
            LayerShell.set_namespace(self, ISLAND_NAMESPACE)
            LayerShell.set_layer(self, LayerShell.Layer.OVERLAY)
            # Поверхность — небольшой прозрачный прямоугольник вокруг
            # островка, прижатый к левому верхнему углу и сдвинутый полями.
            # Так работают все четыре положения без полноэкранного слоя.
            for edge in (LayerShell.Edge.TOP, LayerShell.Edge.LEFT):
                LayerShell.set_anchor(self, edge, True)
            for edge in (LayerShell.Edge.BOTTOM, LayerShell.Edge.RIGHT):
                try:
                    LayerShell.set_anchor(self, edge, False)
                except Exception:
                    pass
            LayerShell.set_exclusive_zone(self, -1)
            LayerShell.set_keyboard_mode(self, LayerShell.KeyboardMode.NONE)
            return True
        except Exception:
            return False

    def _init_fallback(self) -> None:
        self._reposition_fallback()

    def _reposition_fallback(self) -> None:
        sx, sy, sw, sh = self._surface
        _apply_island_rule(self._monitor_x + sx, self._monitor_y + sy,
                           sw, sh)

    def _apply_window_geometry(self) -> None:
        """Применить прямоугольник поверхности к layer-shell или окну X11."""
        sx, sy, sw, sh = self._surface
        try:
            self.set_default_size(sw, sh)
            self.set_size_request(sw, sh)
            self._area.set_size_request(sw, sh)
        except Exception:
            pass
        if self._layer_shell and self._layer is not None:
            try:
                self._layer.set_margin(self, self._layer.Edge.LEFT, int(sx))
                self._layer.set_margin(self, self._layer.Edge.TOP, int(sy))
            except Exception:
                pass
        elif not self._layer_shell:
            self._reposition_fallback()
        self._input_rect = "unset"
        try:
            self._area.queue_draw()
        except Exception:
            pass

    def _refresh_settings(self, now: float) -> None:
        theme = read_theme()
        cfg = read_island_config()
        changed = False
        if theme != self._theme_cache:
            self._theme_cache = theme
            changed = True
        if cfg != self._cfg:
            self._cfg = cfg
            self._scale = island_effective_scale(self._monitor_w, cfg)
            self._surface = island_surface_rect(
                self._monitor_w, self._monitor_h, cfg, self._reserved)
            if self._alerts:
                self._exp_w = self._target_width(self._alerts[0])
                self._width_started = None
            self._apply_window_geometry()
            try:
                self._apply_input_region()
            except Exception:
                pass
            clock, date = island_time_date(
                show_seconds=bool(cfg["show_seconds"]))
            if (clock, date) != (self._time_text, self._date_text):
                self._time_text, self._date_text = clock, date
            if not cfg["media_enabled"] or not self._wants_media_poll(cfg):
                self._stop_media_poll(wait=False)
                if self._media is not None \
                        or self._media_missing_at is not None:
                    self._clear_media()
            elif self._media_poller is None:
                self._start_media_poll()
            self._sync_visibility()
            changed = True
        self._theme_at = now
        if changed:
            try:
                self._area.queue_draw()
            except Exception:
                pass

    def _wants_media_poll(self, cfg=None) -> bool:
        """Нужен ли опрос MPRIS: для капсулы или показа по треку."""
        c = cfg if cfg is not None else self._cfg
        if not c.get("media_enabled", True):
            return False
        return bool(c.get("enabled", True)
                    or c.get("appear_on_track", False))

    def _should_show(self) -> bool:
        """Показывать ли окно сейчас с учётом «убрать» и показа по треку."""
        if self._cfg.get("enabled", True):
            return True
        if not self._cfg.get("appear_on_track", False) \
                or not self._cfg.get("media_enabled", True):
            return False
        return bool(
            island_media_active(self._media)
            and self._media_missing_at is None
            and not self._media_hiding)

    def _reset_hidden_state(self) -> None:
        """Сбросить уведомления и анимации, пока окно убрано с экрана."""
        self._alerts.clear()
        self._pending_alerts.clear()
        self._shown_alert = None
        self._alert_started = 0.0
        self._morph = 0.0
        self._morph_from = 0.0
        self._morph_to = 0.0
        self._morph_started = None
        self._exp_w = None
        self._width_started = None
        self._hover = 0.0
        self._hover_from = 0.0
        self._hover_to = 0.0
        self._hover_started = None
        self._input_rect = "unset"
        self._clear_media()

    def _sync_visibility(self, force: bool = False) -> bool:
        """Показать или убрать окно островка по текущим настройкам."""
        want = self._should_show()
        if want == self._window_shown and not force:
            return False
        if want:
            self._window_shown = True
            self._born = time.monotonic()
            try:
                self.present()
            except Exception:
                self._window_shown = False
                return False
        else:
            self._window_shown = False
            self._reset_hidden_state()
            try:
                self.set_visible(False)
            except Exception:
                pass
        return True

    def _theme(self, now: float):
        if self._theme_cache is None:
            self._refresh_settings(now)
        return self._theme_cache

    def _on_map(self, *_args) -> None:
        self._mapped = True
        self._apply_window_geometry()
        self._area.queue_draw()
        self._ensure_frames()
        self._apply_input_region()
        GLib.idle_add(self._apply_input_region)
        if not self._hover_id:
            self._hover_id = GLib.timeout_add(
                ISLAND_HOVER_MS, self._poll_hover)
        self._start_media_poll()
        self._update_hover(_hypr_cursor_fast())
        pending = self._pending_alerts
        self._pending_alerts = []
        for payload in pending:
            self.push_alert(payload)

    def _on_unmap(self, *_args) -> None:
        self._mapped = False
        self._input_rect = "unset"

    def _current_pill_rect(self):
        alert = self._alerts[0] if self._alerts else self._shown_alert
        if alert is not None:
            exp_w = self._current_exp_w(alert)
        else:
            exp_w = float(self._cfg["idle_width"]) * self._scale
        return island_layout(
            self._monitor_w, self._monitor_h, self._cfg, self._morph,
            exp_w, self._reserved, self._scale)

    def _update_hover(self, cursor) -> None:
        inside = False
        if cursor is not None:
            pill = self._current_pill_rect()
            inside = island_hover_hit(
                float(cursor[0]) - self._monitor_x,
                float(cursor[1]) - self._monitor_y,
                pill, island_hover_pad(self._cfg) * self._scale)
        target = 1.0 if inside else 0.0
        if abs(target - self._hover_to) < 1e-6 and (
                self._hover_started is not None
                or abs(self._hover - target) < 1e-6):
            return
        self._hover_to = target
        self._hover_from = self._hover
        if abs(self._hover - target) < 1e-3:
            self._hover = target
            self._hover_started = None
        else:
            self._hover_started = time.monotonic()
        try:
            self._ensure_frames()
            self._area.queue_draw()
        except Exception:
            pass

    def _poll_hover(self) -> bool:
        if not self._mapped:
            self._hover_id = 0
            return False
        self._update_hover(_hypr_cursor_fast())
        return True

    def _start_media_poll(self) -> None:
        if self._media_poller is not None:
            return
        if not self._wants_media_poll():
            return

        def on_media(media):
            try:
                GLib.idle_add(self._apply_media, media)
            except Exception:
                pass

        poller = IslandMediaPoller(on_media)
        self._media_poller = poller
        poller.start()

    def _stop_media_poll(self, wait: bool = True) -> None:
        poller = self._media_poller
        self._media_poller = None
        if poller is not None:
            try:
                poller.stop(timeout=0.8 if wait else 0.0)
            except Exception:
                pass

    def stop(self) -> None:
        self._stop_media_poll()
        self._media_art_token += 1

    def _set_media_art_url(self, url) -> None:
        url = str(url or "").strip()
        if url == self._media_art_url:
            return
        self._media_art_url = url
        self._media_art = None
        self._media_art_token += 1
        if not url:
            return
        token = self._media_art_token

        def load_art():
            data = island_fetch_art_bytes(url)
            if data is None:
                return
            try:
                GLib.idle_add(self._finish_media_art, token, data)
            except Exception:
                pass

        threading.Thread(
            target=load_art, name="astra-island-art", daemon=True).start()

    def _finish_media_art(self, token: int, data) -> bool:
        if token != self._media_art_token:
            return False
        pb = island_decode_art_pixbuf(data)
        if pb is not None and token == self._media_art_token:
            self._media_art = pb
            try:
                self._area.queue_draw()
            except Exception:
                pass
        return False

    def _clear_media(self) -> None:
        self._media = None
        self._media_missing_at = None
        self._media_key = None
        self._media_born = 0.0
        self._media_art_url = ""
        self._media_art = None
        self._media_art_token += 1
        self._media_reveal = 0.0
        self._media_reveal_from = 0.0
        self._media_reveal_to = 0.0
        self._media_reveal_started = None
        self._media_hiding = False

    def _animate_media_reveal(self, target: float,
                              now: float | None = None) -> None:
        target = 1.0 if float(target) >= 0.5 else 0.0
        if self._media_reveal_started is None \
                and abs(self._media_reveal - target) < 0.002:
            self._media_reveal = target
            self._media_reveal_to = target
            return
        if self._media_reveal_started is not None \
                and abs(self._media_reveal_to - target) < 0.002:
            return
        self._media_reveal_from = self._media_reveal
        self._media_reveal_to = target
        self._media_reveal_started = (time.monotonic() if now is None
                                      else float(now))
        self._media_reveal_duration = max(0.05, ISLAND_MEDIA_FADE_S)
        self._ensure_frames()

    def _update_media_reveal(self, now: float) -> bool:
        if self._media_reveal_started is None:
            return False
        progress = ((now - self._media_reveal_started)
                    / max(0.01, self._media_reveal_duration))
        if progress >= 1.0:
            self._media_reveal = self._media_reveal_to
            self._media_reveal_started = None
        else:
            progress = max(0.0, min(1.0, progress))
            self._media_reveal = (
                self._media_reveal_from
                + (self._media_reveal_to - self._media_reveal_from)
                * progress)
        if self._media_hiding and self._media_reveal_started is None \
                and self._media_reveal <= 0.002:
            self._media_missing_at = None
            self._clear_media()
        return True

    def _sync_media_reveal(self, now: float) -> None:
        visible = (
            self._cfg.get("media_enabled", True)
            and island_media_active(self._media)
            and not self._media_hiding
            and not self._alerts
            and self._shown_alert is None
            and self._morph <= 0.02
        )
        if visible:
            if self._media_reveal_to != 1.0 or self._media_reveal < 0.998:
                self._animate_media_reveal(1.0, now)
        elif not self._media_hiding and (
                self._media_reveal > 0.002
                or self._media_reveal_started is not None):
            self._animate_media_reveal(0.0, now)

    def _expire_media(self, now: float) -> bool:
        if self._media_missing_at is None:
            return False
        if now - self._media_missing_at < ISLAND_MEDIA_STOP_GRACE_S:
            return False
        self._media_missing_at = None
        if not island_media_active(self._media):
            self._clear_media()
            self._sync_visibility()
            return True
        self._media_hiding = True
        if self._media_reveal <= 0.002 \
                and self._media_reveal_started is None:
            self._clear_media()
        else:
            self._animate_media_reveal(0.0, now)
        self._sync_visibility()
        try:
            self._area.queue_draw()
        except Exception:
            pass
        return True

    def _apply_media(self, media) -> bool:
        now = time.monotonic()
        if not self._cfg.get("media_enabled", True) \
                or not self._wants_media_poll():
            if self._media is not None:
                self._clear_media()
                self._sync_visibility()
                try:
                    self._area.queue_draw()
                except Exception:
                    pass
            return False
        if not island_media_active(media):
            if self._media is not None and not self._media_hiding \
                    and self._media_missing_at is None:
                self._media_missing_at = now
                self._ensure_frames()
                try:
                    self._area.queue_draw()
                except Exception:
                    pass
            return False
        key = (str(media.get("title") or ""),
               str(media.get("artist") or ""),
               str(media.get("player") or ""))
        if key != self._media_key:
            self._media_key = key
            self._media_born = now
        self._media = dict(media)
        self._media_missing_at = None
        self._media_hiding = False
        art_url = str(media.get("art_url") or "").strip()
        if art_url != self._media_art_url:
            self._set_media_art_url(art_url)
        self._sync_visibility()
        self._sync_media_reveal(now)
        try:
            self._ensure_frames()
            self._area.queue_draw()
        except Exception:
            pass
        return False

    def _ensure_frames(self) -> None:
        if self._frame_id or not self._mapped:
            return
        self._frame_id = GLib.timeout_add(ISLAND_FRAME_MS, self._tick)

    def _begin_morph(self, target: float, base_s: float) -> None:
        now = time.monotonic()
        cur = self._morph
        target = max(0.0, min(1.0, float(target)))
        dist = abs(target - cur)
        if dist < 1e-4:
            self._morph = target
            self._morph_started = None
            return
        self._morph_from = cur
        self._morph_to = target
        self._morph_started = now
        self._morph_duration = max(0.10, float(base_s) * max(0.30, dist))
        self._ensure_frames()

    def _animate_exp_width(self, target: float) -> None:
        now = time.monotonic()
        if self._exp_w is None or abs(self._exp_w - target) < 0.5:
            self._exp_w = float(target)
            self._width_started = None
            return
        self._width_from = float(self._exp_w)
        self._width_to = float(target)
        self._width_started = now
        self._width_duration = ISLAND_WIDTH_S
        self._ensure_frames()

    def _target_width(self, alert: dict | None) -> float:
        if not alert:
            return float(self._cfg["idle_width"]) * self._scale
        return island_expanded_width(
            alert.get("title") or "", alert.get("subtitle") or "",
            self._monitor_w, self._scale, self._cfg, self._reserved)

    def push_alert(self, payload, *_args) -> None:
        alert = _normalize_island_alert(payload)
        if alert is None:
            return
        if not self._should_show():
            return
        if not self._mapped:
            self._pending_alerts.append(payload)
            return
        was_active = bool(self._alerts)
        self._alerts.append(alert)
        if not was_active:
            self._shown_alert = alert
            self._alert_started = time.monotonic()
            target = self._target_width(alert)
            if self._morph >= 0.98:
                self._animate_exp_width(target)
                self._begin_morph(1.0, ISLAND_EXPAND_S)
            else:
                self._exp_w = target
                self._width_started = None
                self._begin_morph(1.0, ISLAND_EXPAND_S)
        self._sync_media_reveal(time.monotonic())
        self._ensure_frames()
        self._area.queue_draw()

    def _dismiss_active(self) -> None:
        if not self._alerts:
            return
        self._alerts.pop(0)
        if self._alerts:
            nxt = self._alerts[0]
            self._shown_alert = nxt
            self._alert_started = time.monotonic()
            self._animate_exp_width(self._target_width(nxt))
        else:
            if self._cfg.get("media_enabled", True) \
                    and island_media_active(self._media) \
                    and self._media_missing_at is None \
                    and not self._media_hiding:
                # Сначала плавно свернуть уведомление, затем в той же
                # компактной капсуле проявится трек.
                self._animate_media_reveal(0.0, time.monotonic())
                self._begin_morph(0.0, ISLAND_COLLAPSE_S)
            else:
                if self._media_missing_at is not None:
                    self._media_missing_at = None
                    self._clear_media()
                self._begin_morph(0.0, ISLAND_COLLAPSE_S)
        self._ensure_frames()
        try:
            GLib.idle_add(self._apply_input_region)
        except Exception:
            pass
        self._area.queue_draw()

    def _current_exp_w(self, alert: dict | None) -> float:
        if self._exp_w is not None and alert is not None:
            return self._exp_w
        return self._target_width(alert)

    def _current_close_bounds(self):
        if not self._alerts or self._morph < ISLAND_CLOSE_READY_MORPH:
            return None
        alert = self._alerts[0]
        exp_w = self._current_exp_w(alert)
        gx, gy, hit = island_close_pose(
            self._monitor_w, self._monitor_h, self._cfg, self._morph,
            exp_w, self._reserved, self._scale)
        sx, sy, sw, sh = self._surface
        cx = gx - sx
        cy = gy - sy
        left = max(0, int(math.floor(cx - hit)))
        top = max(0, int(math.floor(cy - hit)))
        right = min(int(sw), int(math.ceil(cx + hit)))
        bottom = min(int(sh), int(math.ceil(cy + hit)))
        return left, top, max(1, right - left), max(1, bottom - top)

    def _apply_input_region(self) -> bool:
        """Клики проходят сквозь островок везде, кроме крестика.

        Возвращает False, чтобы GLib.idle_add выполнил вызов один раз и снял
        источник; иначе idle-колбэк крутился бы бесконечно и грузил CPU.
        """
        try:
            if not self.get_mapped():
                return False
            surface = self.get_surface()
            if surface is None:
                return False
            bounds = self._current_close_bounds()
            if bounds == self._input_rect:
                return False
            if bounds is None:
                region = cairo.Region()
            else:
                region = cairo.Region(cairo.RectangleInt(
                    int(bounds[0]), int(bounds[1]),
                    int(bounds[2]), int(bounds[3])))
            surface.set_input_region(region)
            self._input_rect = bounds
        except Exception:
            pass
        return False

    def _on_pressed(self, _gesture, n_press: int, x: float, y: float) -> None:
        if n_press <= 0 or not self._alerts:
            return
        bounds = self._current_close_bounds()
        if bounds is None:
            return
        left, top, rw, rh = bounds
        if left <= x <= left + rw and top <= y <= top + rh:
            self._dismiss_active()

    def _on_draw(self, _area, cr, w: int, h: int) -> None:
        if (int(w), int(h)) != self._draw_size:
            self._draw_size = (int(w), int(h))
            try:
                GLib.idle_add(self._apply_input_region)
            except Exception:
                pass
        now = time.monotonic()
        if self._born is None:
            self._born = now
        intro_p = max(0.0, min(1.0, (now - self._born) / ISLAND_INTRO_S))
        intro = _ease_out_cubic(intro_p)
        alert = self._alerts[0] if self._alerts else self._shown_alert
        media_view = (self._media if alert is None
                      and self._cfg.get("media_enabled", True)
                      and island_media_active(self._media) else None)
        title = alert["title"] if alert else ""
        subtitle = alert["subtitle"] if alert else ""
        alarm = bool(alert.get("alarm")) if alert else False
        if alert is not None:
            exp_w = self._current_exp_w(alert)
        elif self._exp_w is not None and self._morph > 0.001:
            exp_w = float(self._exp_w)
        else:
            exp_w = float(self._cfg["idle_width"]) * self._scale
        media_progress = (island_media_progress(media_view, now)
                          if media_view is not None else None)
        media_age = (max(0.0, now - self._media_born)
                     if media_view is not None and self._media_born > 0.0
                     else 0.0)
        pulse = 0.0
        if self._alerts:
            pulse = island_pulse(now, self._alert_started)
        slide = -5.0 * self._scale * (1.0 - intro)
        pill = island_layout(
            self._monitor_w, self._monitor_h, self._cfg, self._morph,
            exp_w, self._reserved, self._scale)
        sx, sy = self._surface[0], self._surface[1]
        local_pill = (pill[0] - sx, pill[1] - sy,
                      pill[2], pill[3], pill[4])
        _draw_island_scene(
            cr, float(w), float(h), morph=self._morph, exp_w=exp_w,
            scale=self._scale, time_text=self._time_text,
            date_text=self._date_text, title=title, subtitle=subtitle,
            alarm=alarm, theme=self._theme(now), pulse=pulse,
            opacity=intro * island_hover_opacity(
                self._hover, self._cfg["hover_opacity"]), slide=slide,
            queue_count=len(self._alerts), pill=local_pill,
            font_scale=float(self._cfg["font_scale"]),
            vertical=island_is_vertical(self._cfg),
            media=media_view,
            media_art=self._media_art if media_view is not None else None,
            media_progress=media_progress, media_time=now,
            media_reveal=self._media_reveal,
            show_date=bool(self._cfg["show_date"]),
            media_age=media_age)

    def _tick(self) -> bool:
        if not self._mapped:
            self._frame_id = 0
            return False
        now = time.monotonic()
        changed = self._expire_media(now)
        if not self._mapped or not self._window_shown:
            self._frame_id = 0
            return False
        if self._morph_started is not None:
            p = max(0.0, min(1.0, (now - self._morph_started)
                             / max(1e-6, self._morph_duration)))
            eased = _ease_out_cubic(p)
            self._morph = (self._morph_from
                           + (self._morph_to - self._morph_from) * eased)
            changed = True
            if p >= 1.0:
                self._morph = self._morph_to
                self._morph_started = None
        if self._width_started is not None:
            p = max(0.0, min(1.0, (now - self._width_started)
                             / max(1e-6, self._width_duration)))
            eased = _ease_out_cubic(p)
            self._exp_w = (self._width_from
                           + (self._width_to - self._width_from) * eased)
            changed = True
            if p >= 1.0:
                self._exp_w = self._width_to
                self._width_started = None
        if self._hover_started is not None:
            p = max(0.0, min(1.0, (now - self._hover_started)
                             / max(1e-6, ISLAND_HOVER_FADE_S)))
            eased = _ease_out_cubic(p)
            self._hover = (self._hover_from
                           + (self._hover_to - self._hover_from) * eased)
            changed = True
            if p >= 1.0:
                self._hover = self._hover_to
                self._hover_started = None
        if not self._alerts and self._morph <= 0.0001 \
                and self._morph_started is None:
            self._shown_alert = None
        self._sync_media_reveal(now)
        if self._update_media_reveal(now):
            changed = True
        if self._born is None:
            changed = True
        elif now - self._born < ISLAND_INTRO_S:
            changed = True
        active = bool(self._alerts) or island_media_active(self._media) \
            or self._media_missing_at is not None
        if changed or active:
            self._area.queue_draw()
        self._apply_input_region()
        if self._morph_started is None and self._width_started is None \
                and self._hover_started is None \
                and self._media_reveal_started is None and not active \
                and self._born is not None \
                and now - self._born >= ISLAND_INTRO_S:
            self._frame_id = 0
            return False
        return True

    def _clock_tick(self) -> bool:
        self._refresh_settings(time.monotonic())
        clock, date = island_time_date(
            show_seconds=bool(self._cfg.get("show_seconds")))
        if (clock, date) != (self._time_text, self._date_text):
            self._time_text = clock
            self._date_text = date
            self._area.queue_draw()
        return True


class IslandApp(Gtk.Application):
    def __init__(self, provider: Gtk.CssProvider, initial_alert: dict | None = None):
        super().__init__(application_id=APP_ID_ISLAND,
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.theme_provider = provider
        self.initial_alert = initial_alert
        self.ipc = None
        self.window = None

    def do_activate(self):
        ipc = IslandIpc()
        if not ipc.bind():
            if self.initial_alert is not None:
                send_island_event(self.initial_alert, ipc.path)
            self.quit()
            return
        self.ipc = ipc
        _install_provider(self.theme_provider)
        win = IslandWindow(self)
        self.window = win
        self.connect("shutdown", self._on_shutdown)
        if self.initial_alert is not None:
            win._pending_alerts.append(self.initial_alert)
        win._sync_visibility(force=True)
        # Опрос MPRIS нужен и у скрытого островка: он может появиться,
        # когда заиграет трек (Настройки → Островок → Видимость).
        win._start_media_poll()
        ipc.start(lambda payload: GLib.idle_add(win.push_alert, payload))

    def _on_shutdown(self, *_args):
        if self.ipc is not None:
            self.ipc.stop()
            self.ipc = None
        if self.window is not None:
            try:
                self.window.stop()
            except Exception:
                pass


def _build_provider(scale: float = 1.0) -> Gtk.CssProvider:
    provider = Gtk.CssProvider()
    try:
        provider.load_from_data(build_css(read_theme(), scale))
    except GLib.Error:
        try:
            provider.load_from_data(build_css(None, scale))
        except GLib.Error:
            pass
    return provider


def _install_provider(provider: Gtk.CssProvider) -> None:
    display = Gdk.Display.get_default()
    if display is not None:
        try:
            # Пользовательский ~/.config/gtk-4.0/gtk.css (Matugen) задаёт
            # window { background: ... } на приоритете USER. Наш стиль должен
            # быть выше, иначе фон окна таймера становится непрозрачным и
            # закрывает скруглённые углы и прозрачность стекла.
            priority = getattr(Gtk, "STYLE_PROVIDER_PRIORITY_USER", 800) + 1
            Gtk.StyleContext.add_provider_for_display(
                display, provider, priority)
        except Exception:
            pass


def main() -> int:
    argv = list(sys.argv)
    if len(argv) >= 2 and argv[1] == "--island":
        provider = _build_provider()
        return IslandApp(provider).run([])

    if len(argv) >= 2 and argv[1] == "--alert":
        payload = _parse_alert_payload(argv)
        provider = _build_provider()
        return IslandApp(provider, initial_alert=payload).run([])

    if len(argv) >= 2 and argv[1] == "--peek":
        edge = argv[2] if len(argv) > 2 else "right"
        if edge not in PEEK_EDGES:
            edge = "right"
        try:
            anchor = float(argv[3]) if len(argv) > 3 else 720.0
        except (TypeError, ValueError):
            anchor = 720.0
        monitor_name = argv[4] if len(argv) > 4 else ""
        if not read_timers():
            return 0
        provider = _build_provider()
        return PeekApp(provider, edge, anchor, monitor_name).run([])

    restore_from = None
    if len(argv) >= 5 and argv[1] == "--from-peek":
        edge = argv[2] if argv[2] in PEEK_EDGES else "left"
        try:
            restore_from = (edge, int(argv[3]), int(argv[4]))
        except (TypeError, ValueError):
            restore_from = None

    if not read_timers():
        return 0
    if _acquire_main_lock() is None:
        return 0
    _stop_existing_peek()

    scale = _load_scale()
    w, h = _scaled_size(scale)
    target = _load_pos() or _default_pos(w, h)
    restore_start = None
    restore_target = None
    if restore_from is not None and target is not None:
        edge, px, py = restore_from
        mon = _monitor_for_tab(edge, px, py)
        if mon is not None:
            restore_start = restore_start_position(edge, px, py, mon, w, h)
            tmon = _monitor_for_rect(target[0], target[1], w, h) or mon
            restore_target = _clamp_work_pos(target[0], target[1], tmon,
                                             w, h)

    provider = _build_provider(scale)
    return TimerApp(provider, restore_start, restore_target, scale).run([])


if __name__ == "__main__":
    raise SystemExit(main())
