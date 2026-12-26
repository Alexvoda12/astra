#!/usr/bin/env python3
"""Темы окна таймера Астры: те же оси, что в Настройках → Вид.

Настройки нового интерфейса сохраняют выбранную основу, цветовую тему и
стиль оформления в ~/.astra_theme.json (через new/server.py). Этот модуль
читает файл и собирает CSS для GTK-окна таймера, чтобы оно менялось вместе
с темой интерфейса.
"""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path

HOME = Path.home()
THEME_FILE = Path(os.environ.get("ASTRA_THEME_FILE")
                  or (HOME / ".astra_theme.json"))

SCHEMES = ("dark", "light")
PALETTES = ("obsidian", "warm", "cool", "lime")
APPEARANCES = ("default", "glass", "translucent", "frosted")
THEME_DEFAULT = {
    "color_scheme": "dark",
    "color_theme": "obsidian",
    "appearance": "default",
    "timer_appearance": "default",
}

# ── настройки верхнего островка таймеров (Настройки → Вид → Островок) ──
ISLAND_POSITIONS = ("top", "bottom", "left", "right")
ISLAND_CONFIG_DEFAULT = {
    "position": "top",
    "edge_gap": 8.0,
    "cross_offset": 0.0,
    "scale": 1.0,
    "idle_width": 252.0,
    "idle_height": 40.0,
    "expanded_width": 372.0,
    "max_width": 720.0,
    "expanded_height": 88.0,
    "font_scale": 1.0,
    "corner_scale": 1.0,
    "hover_pad": 10.0,
    "hover_opacity": 0.06,
    "show_date": True,
    "show_seconds": False,
    "media_enabled": True,
    "enabled": True,
    "appear_on_track": False,
}
ISLAND_CONFIG_LIMITS = {
    "edge_gap": (0.0, 400.0),
    "cross_offset": (-3000.0, 3000.0),
    "scale": (0.6, 2.0),
    "idle_width": (120.0, 900.0),
    "idle_height": (28.0, 180.0),
    "expanded_width": (240.0, 1400.0),
    "max_width": (240.0, 1800.0),
    "expanded_height": (48.0, 260.0),
    "font_scale": (0.7, 1.6),
    "corner_scale": (0.0, 1.0),
    "hover_pad": (0.0, 120.0),
    "hover_opacity": (0.0, 1.0),
}
ISLAND_CONFIG_BOOLS = (
    "show_date", "show_seconds", "media_enabled",
    "enabled", "appear_on_track",
)
ISLAND_CONFIG_FIELDS = (
    "position", *ISLAND_CONFIG_LIMITS.keys(), *ISLAND_CONFIG_BOOLS)


def _island_number(value, default, lo, hi):
    if isinstance(value, bool) or value is None:
        return float(default)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(number):
        return float(default)
    return float(max(float(lo), min(float(hi), number)))


def normalize_island_config(raw, base=None) -> dict:
    """Объединить частичные настройки островка с базой и ограничить пороги."""
    data = raw if isinstance(raw, dict) else {}
    base_data = base if isinstance(base, dict) else {}
    result = {}
    pos = data.get("position", base_data.get(
        "position", ISLAND_CONFIG_DEFAULT["position"]))
    pos = str(pos or "").strip().lower()
    if pos not in ISLAND_POSITIONS:
        base_pos = str(base_data.get(
            "position", ISLAND_CONFIG_DEFAULT["position"]) or "").lower()
        pos = base_pos if base_pos in ISLAND_POSITIONS else "top"
    result["position"] = pos
    for field, (lo, hi) in ISLAND_CONFIG_LIMITS.items():
        default = ISLAND_CONFIG_DEFAULT[field]
        base_value = base_data.get(field, default)
        value = data[field] if field in data else base_value
        result[field] = _island_number(value, base_value, lo, hi)
    for field in ISLAND_CONFIG_BOOLS:
        default = bool(ISLAND_CONFIG_DEFAULT[field])
        base_value = base_data.get(field, default)
        if not isinstance(base_value, bool):
            base_value = default
        value = data[field] if field in data else base_value
        result[field] = value if isinstance(value, bool) else base_value
    # Максимальная ширина уведомления не может быть меньше базовой.
    if result["max_width"] < result["expanded_width"]:
        result["max_width"] = result["expanded_width"]
    # Показ по треку имеет смысл только вместе с отображением трека.
    if not result["media_enabled"]:
        result["appear_on_track"] = False
    return result


def read_island_config(path: Path | str | None = None) -> dict:
    target = Path(path) if path is not None else THEME_FILE
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        raw = None
    data = raw.get("island") if isinstance(raw, dict) else None
    return normalize_island_config(data)


def _hex_rgb(color: str) -> tuple[int, int, int]:
    value = str(color or "").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        return (128, 128, 128)
    try:
        return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))
    except ValueError:
        return (128, 128, 128)


def _palette(*, bg, bg_soft, surface, surface2, text, text_soft, muted,
             muted2, accent, accent2, on_accent, line, line_soft,
             shadow_rgb, light, highlight_rgb=None):
    return {
        "bg": bg,
        "bg_soft": bg_soft,
        "surface": surface,
        "surface2": surface2,
        "text": text,
        "text_soft": text_soft,
        "muted": muted,
        "muted2": muted2,
        "accent": accent,
        "accent2": accent2,
        "on_accent": on_accent,
        "line": line,
        "line_soft": line_soft,
        "shadow_rgb": tuple(shadow_rgb),
        "light": bool(light),
        "highlight_rgb": tuple(highlight_rgb or ((255, 255, 255) if light else _hex_rgb(text))),
    }


PALETTE_TOKENS = {
    ("obsidian", "dark"): _palette(
        bg="#0a0a0c", bg_soft="#1c1c1f", surface="#1d1d23",
        surface2="#121216", text="#ececef", text_soft="#d8d8dc",
        muted="#9e9ea1", muted2="#76767e", accent="#e9e9ec",
        accent2="#ffffff", on_accent="#17171b",
        line="rgba(255, 255, 255, 0.085)",
        line_soft="rgba(255, 255, 255, 0.055)",
        shadow_rgb=(0, 0, 0), light=False,
    ),
    ("obsidian", "light"): _palette(
        bg="#edf0f6", bg_soft="#f6f8fc", surface="#ffffff",
        surface2="#f3f6fb", text="#20222b", text_soft="#343846",
        muted="#6e7482", muted2="#8b91a0", accent="#3e63d8",
        accent2="#5b7cf0", on_accent="#ffffff",
        line="rgba(25, 35, 55, 0.10)",
        line_soft="rgba(25, 35, 55, 0.055)",
        shadow_rgb=(40, 52, 78), light=True,
    ),
    ("warm", "dark"): _palette(
        bg="#120e0a", bg_soft="#1c1510", surface="#251d16",
        surface2="#17110d", text="#f3eadf", text_soft="#dbcbbb",
        muted="#ad9c88", muted2="#887967", accent="#e6a15a",
        accent2="#f4c47a", on_accent="#2d1908",
        line="rgba(255, 231, 203, 0.10)",
        line_soft="rgba(255, 231, 203, 0.055)",
        shadow_rgb=(0, 0, 0), light=False,
    ),
    ("warm", "light"): _palette(
        bg="#f4ede3", bg_soft="#fbf6ee", surface="#fffbf5",
        surface2="#f5ede2", text="#2d241b", text_soft="#524334",
        muted="#7a6b5b", muted2="#9d8c78", accent="#b9682c",
        accent2="#d88f4a", on_accent="#fff9f2",
        line="rgba(73, 47, 25, 0.11)",
        line_soft="rgba(73, 47, 25, 0.06)",
        shadow_rgb=(73, 47, 25), light=True,
    ),
    ("cool", "dark"): _palette(
        bg="#08101a", bg_soft="#0e1a27", surface="#12202f",
        surface2="#0b1521", text="#e9f2fb", text_soft="#c5d5e6",
        muted="#8da3ba", muted2="#677f98", accent="#67b7ea",
        accent2="#93d4ff", on_accent="#051724",
        line="rgba(210, 231, 251, 0.10)",
        line_soft="rgba(210, 231, 251, 0.055)",
        shadow_rgb=(0, 4, 10), light=False,
    ),
    ("cool", "light"): _palette(
        bg="#e9f1f8", bg_soft="#f6fafe", surface="#f9fcff",
        surface2="#edf4fb", text="#172533", text_soft="#3e5062",
        muted="#63788c", muted2="#889bad", accent="#1e7fbd",
        accent2="#40a3de", on_accent="#f6fcff",
        line="rgba(24, 50, 77, 0.11)",
        line_soft="rgba(24, 50, 77, 0.06)",
        shadow_rgb=(24, 50, 77), light=True,
    ),
    ("lime", "dark"): _palette(
        bg="#0d1208", bg_soft="#151d0d", surface="#18210f",
        surface2="#10170a", text="#f1f6dc", text_soft="#d6e2b9",
        muted="#a4b385", muted2="#7e8d61", accent="#b6e33c",
        accent2="#f2d13b", on_accent="#142006",
        line="rgba(225, 244, 180, 0.11)",
        line_soft="rgba(225, 244, 180, 0.06)",
        shadow_rgb=(3, 6, 0), light=False,
    ),
    ("lime", "light"): _palette(
        bg="#f1f5e3", bg_soft="#fbfdf2", surface="#fbfdf2",
        surface2="#eef4dc", text="#232c13", text_soft="#45532b",
        muted="#6a7851", muted2="#8d9a75", accent="#5f8f16",
        accent2="#d8b51c", on_accent="#fbfff0",
        line="rgba(55, 72, 22, 0.12)",
        line_soft="rgba(55, 72, 22, 0.065)",
        shadow_rgb=(45, 60, 18), light=True,
    ),
}


def rgb01(color: str) -> tuple[float, float, float]:
    r, g, b = _hex_rgb(color)
    return (r / 255.0, g / 255.0, b / 255.0)


def _rgba(color: str, alpha: float) -> str:
    r, g, b = _hex_rgb(color)
    return f"rgba({r}, {g}, {b}, {alpha:g})"


def _rgba_rgb(rgb, alpha: float) -> str:
    r, g, b = rgb
    return f"rgba({r}, {g}, {b}, {alpha:g})"


def _mix(c1: str, c2: str, amount: float) -> str:
    amount = max(0.0, min(1.0, amount))
    r1, g1, b1 = _hex_rgb(c1)
    r2, g2, b2 = _hex_rgb(c2)
    return "#{:02x}{:02x}{:02x}".format(
        round(r1 + (r2 - r1) * amount),
        round(g1 + (g2 - g1) * amount),
        round(b1 + (b2 - b1) * amount),
    )


def normalize_theme(raw) -> dict:
    data = raw if isinstance(raw, dict) else {}
    scheme = str(data.get("color_scheme") or "").strip().lower()
    palette = str(data.get("color_theme") or "").strip().lower()
    appearance = str(data.get("appearance") or "").strip().lower()
    if appearance not in APPEARANCES:
        appearance = THEME_DEFAULT["appearance"]
    timer_appearance = str(data.get("timer_appearance") or "").strip().lower()
    if timer_appearance not in APPEARANCES:
        # Старый файл без отдельной настройки: окно таймера следует
        # общему стилю оформления интерфейса.
        timer_appearance = appearance
    return {
        "color_scheme": scheme if scheme in SCHEMES else THEME_DEFAULT["color_scheme"],
        "color_theme": palette if palette in PALETTES else THEME_DEFAULT["color_theme"],
        "appearance": appearance,
        "timer_appearance": timer_appearance,
    }


def read_theme(path: Path | str | None = None) -> dict:
    target = Path(path) if path is not None else THEME_FILE
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        raw = None
    return normalize_theme(raw)


def palette_for(theme) -> dict:
    state = normalize_theme(theme)
    key = (state["color_theme"], state["color_scheme"])
    tokens = dict(PALETTE_TOKENS.get(key) or PALETTE_TOKENS[("obsidian", "dark")])
    tokens.update(state)
    return tokens


def _card_style(theme: dict) -> tuple[str, str, str, str]:
    """Вернуть (background-color, background-image, border, box-shadow)."""
    p = palette_for(theme)
    appearance = p.get("timer_appearance") or p["appearance"]
    surface_rgb = _hex_rgb(p["surface"])
    surface2_rgb = _hex_rgb(p["surface2"])
    high = p["highlight_rgb"]
    shadow = p["shadow_rgb"]
    light = p["light"]
    if appearance == "glass":
        if light:
            bg_color = _rgba_rgb(surface_rgb, 0.72)
            top, mid = _rgba_rgb(high, 0.64), _rgba_rgb(high, 0.20)
            border = _rgba_rgb(high, 0.86)
            shadow_css = (
                f"0 26px 58px {_rgba_rgb(shadow, 0.16)}, "
                f"inset 0 1px 0 {_rgba_rgb(high, 0.90)}"
            )
        else:
            bg_color = _rgba_rgb(surface_rgb, 0.68)
            top, mid = _rgba_rgb(high, 0.16), _rgba_rgb(high, 0.055)
            border = _rgba_rgb(high, 0.18)
            shadow_css = (
                f"0 26px 58px {_rgba_rgb(shadow, 0.38)}, "
                f"inset 0 1px 0 {_rgba_rgb(high, 0.20)}"
            )
        image = (
            f"linear-gradient(145deg, {top} 0%, {mid} 28%, "
            f"{_rgba_rgb(high, 0.0)} 58%)"
        )
        return bg_color, image, border, shadow_css
    if appearance == "translucent":
        if light:
            bg_color = _rgba_rgb(surface_rgb, 0.54)
            top, mid = _rgba_rgb(high, 0.46), _rgba_rgb(high, 0.14)
            border = _rgba_rgb(high, 0.72)
            shadow_css = (
                f"0 22px 52px {_rgba_rgb(shadow, 0.14)}, "
                f"inset 0 1px 0 {_rgba_rgb(high, 0.76)}"
            )
        else:
            bg_color = _rgba_rgb(surface_rgb, 0.54)
            top, mid = _rgba_rgb(high, 0.075), _rgba_rgb(high, 0.022)
            border = _rgba_rgb(high, 0.14)
            shadow_css = (
                f"0 22px 52px {_rgba_rgb(shadow, 0.34)}, "
                f"inset 0 1px 0 {_rgba_rgb(high, 0.10)}"
            )
        image = (
            f"linear-gradient(145deg, {top} 0%, {mid} 28%, "
            f"{_rgba_rgb(high, 0.0)} 58%)"
        )
        return bg_color, image, border, shadow_css
    if appearance == "frosted":
        if light:
            milky = _mix(p["surface"], p["text"], 0.035)
            bg_color = _rgba(milky, 0.94)
            top, mid = _rgba_rgb(high, 0.74), _rgba_rgb(high, 0.28)
            border = _rgba_rgb(high, 0.92)
            shadow_css = (
                f"0 28px 64px {_rgba_rgb(shadow, 0.17)}, "
                f"inset 0 1px 0 {_rgba_rgb(high, 0.94)}, "
                f"inset 0 0 48px {_rgba_rgb(high, 0.14)}"
            )
        else:
            milky = _mix(p["surface"], p["text"], 0.14)
            bg_color = _rgba(milky, 0.92)
            top, mid = _rgba_rgb(high, 0.20), _rgba_rgb(high, 0.08)
            border = _rgba_rgb(high, 0.24)
            shadow_css = (
                f"0 28px 64px {_rgba_rgb(shadow, 0.44)}, "
                f"inset 0 1px 0 {_rgba_rgb(high, 0.26)}, "
                f"inset 0 0 48px {_rgba_rgb(high, 0.04)}"
            )
        image = (
            f"linear-gradient(145deg, {top} 0%, {mid} 30%, "
            f"{_rgba_rgb(high, 0.0)} 62%)"
        )
        return bg_color, image, border, shadow_css
    # По умолчанию — плотные матовые панели без стеклянных бликов.
    bg_color = p["surface"]
    image = f"linear-gradient(180deg, {p['surface']} 0%, {p['surface2']} 100%)"
    border = p["line"]
    shadow_css = (
        f"0 24px 60px {_rgba_rgb(shadow, 0.20 if light else 0.48)}, "
        f"inset 0 1px 0 {_rgba_rgb(high, 0.06 if not light else 0.30)}"
    )
    return bg_color, image, border, shadow_css


def _normalize_css_scale(scale) -> float:
    try:
        value = float(scale)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(value) or value <= 0:
        return 1.0
    return max(0.1, min(4.0, value))


def _scale_px(css: str, scale: float) -> str:
    """Пропорционально масштабировать все px-размеры CSS окна таймера."""
    if abs(scale - 1.0) < 1e-6:
        return css

    def repl(match):
        raw = match.group(1)
        try:
            value = float(raw)
        except ValueError:
            return match.group(0)
        if value == 0:
            return "0px"
        scaled = value * scale
        if scaled > 0:
            result = max(1, int(round(scaled)))
        else:
            result = -max(1, int(round(abs(scaled))))
        return f"{result}px"

    return re.sub(r"(-?\d+(?:\.\d+)?)px", repl, css)


def build_css(raw_theme=None, scale: float = 1.0) -> bytes:
    theme = normalize_theme(raw_theme)
    p = palette_for(theme)
    text = p["text"]
    high = p["highlight_rgb"]
    text_rgb = _hex_rgb(text)
    bg_color, image, border, shadow_css = _card_style(theme)
    light = p["light"]
    title_alpha = 0.68 if light else 0.60
    caption_alpha = 0.56 if light else 0.48
    icon_alpha = 0.66 if light else 0.60
    stop_alpha = 0.70 if light else 0.62
    hover_bg = _rgba_rgb(high, 0.12 if light else 0.10)
    active_bg = _rgba_rgb(high, 0.20 if light else 0.16)
    press_bg = _rgba_rgb(high, 0.18 if light else 0.14)
    digits_paused = _rgba_rgb(text_rgb, 0.52)
    css = f"""
window.astra-timer,
window.astra-timer.background,
window.astra-peek,
window.astra-peek.background {{
  background: transparent;
  background-color: transparent;
  background-image: none;
  border: 0;
  box-shadow: none;
}}
window.astra-alert,
window.astra-alert.background {{
  background: transparent;
  background-color: transparent;
  background-image: none;
  border: 0;
  box-shadow: none;
}}
window.astra-alert drawingarea {{
  background: transparent;
}}
window.astra-island,
window.astra-island.background {{
  background: transparent;
  background-color: transparent;
  background-image: none;
  border: 0;
  box-shadow: none;
}}
window.astra-island drawingarea {{
  background: transparent;
}}
.astra-timer .card {{
  background-color: {bg_color};
  background-image: {image};
  border: 1px solid {border};
  border-radius: 22px;
  box-shadow: {shadow_css};
  padding: 14px 16px 16px 16px;
}}
.astra-timer .title {{
  color: {_rgba_rgb(text_rgb, title_alpha)};
  font-size: 12.5px;
  font-weight: 600;
}}
.astra-timer .close {{
  min-width: 28px;
  min-height: 28px;
  padding: 0;
  border: 0;
  border-radius: 14px;
  background: transparent;
  background-image: none;
  box-shadow: none;
  color: {_rgba_rgb(text_rgb, icon_alpha)};
  font-size: 17px;
  font-weight: 500;
  outline: none;
}}
.astra-timer .close:hover {{
  background-color: {hover_bg};
  color: {text};
}}
.astra-timer .close:active {{
  background-color: {active_bg};
}}
.astra-timer .caption {{
  color: {_rgba_rgb(text_rgb, caption_alpha)};
  font-size: 12px;
  font-weight: 500;
}}
.astra-timer .digits {{
  color: {text};
  font-family: "Inter", "Cantarell", "DejaVu Sans", sans-serif;
  font-size: 58px;
  font-weight: 500;
}}
.astra-timer .digits.paused {{
  color: {digits_paused};
}}
.astra-timer .pause {{
  min-height: 0;
  min-width: 0;
  padding: 9px 17px;
  border: 0;
  border-radius: 19px;
  background-color: {p['accent']};
  background-image: none;
  box-shadow: none;
  color: {p['on_accent']};
  font-size: 13px;
  font-weight: 600;
  outline: none;
}}
.astra-timer .pause:hover {{
  background-color: {p['accent2']};
}}
.astra-timer .pause:active {{
  background-color: {_mix(p['accent'], p['bg'], 0.18)};
}}
.astra-timer .stop {{
  min-width: 38px;
  min-height: 38px;
  padding: 0;
  border: 0;
  border-radius: 19px;
  background: transparent;
  background-image: none;
  box-shadow: none;
  color: {_rgba_rgb(text_rgb, stop_alpha)};
  font-size: 21px;
  font-weight: 500;
  outline: none;
}}
.astra-timer .stop:hover {{
  background-color: {hover_bg};
  color: {text};
}}
.astra-timer .stop:active {{
  background-color: {press_bg};
}}
"""
    css = _scale_px(css, _normalize_css_scale(scale))
    return css.encode("utf-8")
