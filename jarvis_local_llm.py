"""Локальные LLM-рантаймы: Ollama и LM Studio.

Модуль только читает состояние: установлен ли рантайм, запущен ли его
локальный API и какие модели доступны. Ничего не запускает и не меняет.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import threading
import time
import urllib.request
from pathlib import Path

OLLAMA_URL = (os.environ.get("OLLAMA_LOCAL_BASE_URL")
              or "http://127.0.0.1:11434").rstrip("/")
LMSTUDIO_URL = (os.environ.get("LMSTUDIO_BASE_URL")
                or "http://127.0.0.1:1234/v1").rstrip("/")
CACHE_TTL = 4.0

_lock = threading.Lock()
_cache: tuple[float, dict] | None = None


def _http_json(url: str, timeout: float = 0.9) -> dict:
    req = urllib.request.Request(
        url, headers={"User-Agent": "astra-local-llm/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    return data if isinstance(data, dict) else {}


def _has_app(name: str, roots: tuple[Path, ...] = ()) -> bool:
    """Есть ли программа в PATH или характерный каталог/AppImage."""
    if shutil.which(name):
        return True
    needle = name.lower().replace(" ", "")
    for root in roots:
        try:
            for entry in root.iterdir():
                low = entry.name.lower().replace(" ", "")
                if needle in low or low in (needle, needle + ".appimage"):
                    return True
        except OSError:
            continue
    return False


def ollama_installed() -> bool:
    if shutil.which("ollama"):
        return True
    return any(p.exists() for p in (
        Path.home() / ".ollama",
        Path("/usr/share/ollama"),
        Path("/usr/lib/ollama"),
        Path("/usr/local/bin/ollama"),
        Path("/usr/bin/ollama"),
    ))


def lmstudio_installed() -> bool:
    if any(shutil.which(x) for x in ("lmstudio", "lm-studio", "lms")):
        return True
    # LM Studio на Linux часто ставится AppImage/CLI не в PATH.
    for candidate in (
        Path.home() / ".lmstudio" / "bin" / "lms",
        Path.home() / ".lmstudio" / "LM Studio.AppImage",
        Path.home() / ".local" / "bin" / "lm-studio",
        Path("/opt") / "LM Studio" / "lm-studio",
        Path("/opt") / "lm-studio" / "lm-studio",
    ):
        if candidate.exists():
            return True
    roots = (
        Path.home() / ".lmstudio",
        Path.home() / ".local" / "share" / "lm-studio",
        Path.home() / "Applications",
        Path.home() / ".local" / "bin",
        Path("/opt"),
        Path("/usr/local/bin"),
    )
    for name in ("lmstudio", "lm-studio", "lm studio", "lms"):
        if _has_app(name, roots):
            return True
    for apps in (Path.home() / ".local" / "share" / "applications",
                 Path("/usr/share/applications")):
        try:
            for entry in apps.iterdir():
                low = entry.name.lower()
                if "lmstudio" in low or "lm studio" in low or "lm-studio" in low:
                    return True
        except OSError:
            continue
    return False


def _ollama_models() -> list[str]:
    data = _http_json(OLLAMA_URL + "/api/tags")
    out: list[str] = []
    for item in data.get("models") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("model") or "").strip()
        if not name:
            continue
        # Облачные модели Ollama к локальному рантайму не относим.
        if item.get("remote_host") or name.endswith(":cloud") or "-cloud" in name:
            continue
        if name not in out:
            out.append(name)
    return sorted(out, key=str.lower)


def _lmstudio_models() -> list[str]:
    data = _http_json(LMSTUDIO_URL + "/models")
    out: list[str] = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("id") or item.get("name") or "").strip()
        if name and name not in out:
            out.append(name)
    return sorted(out, key=str.lower)


def _provider(installed: bool, running: bool, models: list[str]) -> dict:
    if not installed and not running:
        note = "(отсутствует)"
    elif not running:
        note = "(не запущен)"
    else:
        note = ""
    return {
        "installed": bool(installed or running),
        "running": bool(running),
        "models": models,
        "note": note,
    }


def probe(force: bool = False) -> dict:
    """Состояние локальных провайдеров. Кэш — чтобы не дёргать API часто."""
    global _cache
    now = time.monotonic()
    with _lock:
        if not force and _cache and now - _cache[0] < CACHE_TTL:
            return copy.deepcopy(_cache[1])

    ollama_ok = ollama_installed()
    lm_ok = lmstudio_installed()
    ollama_models: list[str] = []
    lm_models: list[str] = []
    ollama_running = False
    lm_running = False

    try:
        ollama_models = _ollama_models()
        ollama_running = True
    except Exception:                       # noqa: BLE001
        pass
    try:
        lm_models = _lmstudio_models()
        lm_running = True
    except Exception:                       # noqa: BLE001
        pass

    result = {
        "ok": True,
        "providers": {
            "ollama_local": _provider(
                ollama_ok, ollama_running, ollama_models),
            "lmstudio": _provider(lm_ok, lm_running, lm_models),
        },
        "ollama_url": OLLAMA_URL,
        "lmstudio_url": LMSTUDIO_URL,
        "updated": int(time.time()),
    }
    with _lock:
        _cache = (now, copy.deepcopy(result))
    return result
