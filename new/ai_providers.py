#!/usr/bin/env python3
"""Прямые ИИ-провайдеры Астры для блока «ИИ-запрос».

Поддерживаются те же провайдеры, что и в настройках ассистента:
Ollama Cloud, Groq API, OpenRouter, локальные Ollama и LM Studio.
Ключи берутся из окружения или ~/.jarvis_secrets.json и никогда не
возвращаются наружу. Настройки по умолчанию читаются из ~/.jarvis_gui.json.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_PROFILE = "~/.jarvis_gui.json"
DEFAULT_SECRETS = "~/.jarvis_secrets.json"

PROVIDERS = {
    "ollama": {
        "label": "Ollama Cloud",
        "default_model": "beam:cloud",
        "kind": "ollama",
        "base_default": "https://ollama.com",
        "base_env": "OLLAMA_BASE_URL",
        "base_secret": "ollama_base_url",
        "key_env": "OLLAMA_API_KEY",
        "key_secret": "ollama_api_key",
    },
    "groq": {
        "label": "Groq API",
        "default_model": "llama-3.3-70b-versatile",
        "kind": "openai",
        "base_default": "https://api.groq.com/openai/v1",
        "base_env": "GROQ_BASE_URL",
        "base_secret": "groq_base_url",
        "key_env": "GROQ_API_KEY",
        "key_secret": "groq_api_key",
    },
    "openrouter": {
        "label": "OpenRouter",
        "default_model": "openai/gpt-4o-mini",
        "kind": "openai",
        "base_default": "https://openrouter.ai/api/v1",
        "base_env": "OPENROUTER_BASE_URL",
        "base_secret": "openrouter_base_url",
        "key_env": "OPENROUTER_API_KEY",
        "key_secret": "openrouter_api_key",
    },
    "ollama_local": {
        "label": "Ollama (локально)",
        "default_model": "llama3.2",
        "kind": "ollama",
        "base_default": "http://127.0.0.1:11434",
        "base_env": "OLLAMA_LOCAL_BASE_URL",
    },
    "lmstudio": {
        "label": "LM Studio (локально)",
        "default_model": "local-model",
        "kind": "openai",
        "base_default": "http://127.0.0.1:1234/v1",
        "base_env": "LMSTUDIO_BASE_URL",
    },
}
PROVIDER_ORDER = ("ollama", "groq", "openrouter", "ollama_local", "lmstudio")
LOCAL_PROVIDERS = frozenset(("ollama_local", "lmstudio"))

FALLBACK_MODELS = {
    "ollama": ["beam:cloud"],
    "groq": [
        "openai/gpt-oss-20b",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
    ],
    "openrouter": [
        "openai/gpt-4o-mini",
        "openai/gpt-oss-20b",
        "anthropic/claude-3.5-sonnet",
        "google/gemini-2.0-flash-001",
        "meta-llama/llama-3.3-70b-instruct",
    ],
    "ollama_local": ["llama3.2"],
    "lmstudio": ["local-model"],
}

ALIASES = {
    "": "",
    "auto": "",
    "default": "",
    "авто": "",
    "настройки": "",
    "как в настройках": "",
    "ollama": "ollama",
    "ollama cloud": "ollama",
    "ollama_cloud": "ollama",
    "ollama (облако)": "ollama",
    "облачная ollama": "ollama",
    "ollama_local": "ollama_local",
    "ollama local": "ollama_local",
    "ollama (локально)": "ollama_local",
    "локальная ollama": "ollama_local",
    "lmstudio": "lmstudio",
    "lm studio": "lmstudio",
    "lm-studio": "lmstudio",
    "lm studio (локально)": "lmstudio",
    "groq": "groq",
    "groq api": "groq",
    "грок": "groq",
    "openrouter": "openrouter",
    "open router": "openrouter",
    "опенроутер": "openrouter",
}

_LOCAL_CACHE: dict[str, tuple[float, dict]] = {}
_MODELS_CACHE: dict[str, tuple[float, list[str]]] = {}
_CACHE_LOCK = threading.Lock()
LOCAL_CACHE_TTL = 4.0
MODELS_CACHE_TTL = 300.0
FAILED_MODELS_TTL = 30.0


class AIProviderError(RuntimeError):
    """Понятная ошибка обращения к выбранному ИИ-провайдеру."""


def clear_cache() -> None:
    """Сбросить кэш доступности и списков моделей (для тестов/обновления)."""
    with _CACHE_LOCK:
        _LOCAL_CACHE.clear()
        _MODELS_CACHE.clear()


# ── настройки и доступы ───────────────────────────────────────────────
def _profile_path() -> str:
    return os.path.expanduser(
        os.environ.get("ASTRA_GUI_PROFILE") or DEFAULT_PROFILE)


def _secrets_path() -> str:
    return os.path.expanduser(
        os.environ.get("ASTRA_SECRETS_FILE") or DEFAULT_SECRETS)


def _read_json_dict(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (FileNotFoundError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _secrets() -> dict:
    return _read_json_dict(_secrets_path())


def _secret_value(name: str) -> str:
    return str(_secrets().get(name) or "").strip()


def _api_key(provider: str) -> str:
    spec = PROVIDERS.get(provider)
    if not spec or provider in LOCAL_PROVIDERS:
        return ""
    env_name = str(spec.get("key_env") or "")
    env_value = str(os.environ.get(env_name) or "").strip() if env_name else ""
    if env_value:
        return env_value
    return _secret_value(str(spec.get("key_secret") or ""))


def _base_url(provider: str) -> str:
    spec = PROVIDERS[provider]
    env_name = str(spec.get("base_env") or "")
    env_value = str(os.environ.get(env_name) or "").strip() if env_name else ""
    if env_value:
        return env_value.rstrip("/")
    if provider == "ollama_local":
        legacy = str(os.environ.get("ASTRA_OLLAMA_URL") or "").strip()
        if legacy:
            return legacy.rstrip("/")
    secret_name = str(spec.get("base_secret") or "")
    secret_value = _secret_value(secret_name) if secret_name else ""
    if secret_value:
        return secret_value.rstrip("/")
    return str(spec.get("base_default") or "").rstrip("/")


def normalize_provider(value, allow_auto: bool = True) -> str:
    """Привести ID/название провайдера к каноническому ID."""
    raw = str(value or "").strip().lower()
    if raw in ALIASES:
        key = ALIASES[raw]
    elif raw in PROVIDERS:
        key = raw
    else:
        for pid, spec in PROVIDERS.items():
            label = str(spec.get("label") or "").strip().lower()
            if raw == label or raw == pid.replace("_", " "):
                key = pid
                break
        else:
            raise AIProviderError(
                "неизвестный ИИ-провайдер «%s». Доступны: %s"
                % (raw, ", ".join(PROVIDER_ORDER))
            )
    if key == "" and not allow_auto:
        return "ollama"
    return key


def active_selection() -> tuple[str, str]:
    """Провайдер и модель, выбранные в настройках ассистента."""
    profile = _read_json_dict(_profile_path())
    raw_provider = str(profile.get("llm_provider") or "ollama").strip().lower()
    try:
        provider = normalize_provider(raw_provider, allow_auto=False)
    except AIProviderError:
        provider = "ollama"
    model = str(profile.get("llm_model") or "").strip()
    if not model:
        model = str(PROVIDERS[provider].get("default_model") or "")
    return provider, model


def provider_label(provider: str) -> str:
    return str((PROVIDERS.get(provider) or {}).get("label") or provider or "ИИ")


# ── обнаружение локальных моделей ──────────────────────────────────────
def _ollama_installed() -> bool:
    if shutil.which("ollama"):
        return True
    home = Path.home()
    candidates = (
        home / ".ollama",
        Path("/usr/share/ollama"),
        Path("/usr/lib/ollama"),
        Path("/usr/local/bin/ollama"),
        Path("/usr/bin/ollama"),
    )
    return any(path.exists() for path in candidates)


def _lmstudio_installed() -> bool:
    if any(shutil.which(name) for name in ("lmstudio", "lm-studio", "lms")):
        return True
    home = Path.home()
    candidates = (
        home / ".lmstudio" / "bin" / "lms",
        home / ".lmstudio" / "LM Studio.AppImage",
        home / ".local" / "bin" / "lm-studio",
        Path("/opt/LM Studio/lm-studio"),
        Path("/opt/lm-studio/lm-studio"),
    )
    return any(path.exists() for path in candidates)


def _http_json(url: str, headers: dict | None = None, timeout: float = 2.0):
    req_headers = {
        "Accept": "application/json",
        "User-Agent": "astra-ai-request/1.0",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4_000_000)
    except urllib.error.HTTPError as exc:
        try:
            exc.read(65536)
        except Exception:  # noqa: BLE001
            pass
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        raise
    data = json.loads(raw.decode("utf-8", "replace"))
    if not isinstance(data, dict):
        raise ValueError("ответ не является JSON-объектом")
    return data


def _local_models(provider: str) -> list[str]:
    base = _base_url(provider)
    models: list[str] = []
    if provider == "ollama_local":
        data = _http_json(base + "/api/tags", timeout=1.2)
        for item in data.get("models") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("model") or "").strip()
            if not name:
                continue
            # Облачные теги к локальному рантайму не относятся.
            if item.get("remote_host") or name.endswith(":cloud") or "-cloud" in name:
                continue
            if name not in models:
                models.append(name)
    else:
        data = _http_json(base + "/models", timeout=1.2)
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("id") or item.get("name") or "").strip()
            if name and name not in models:
                models.append(name)
    return sorted(models, key=str.lower)


def _local_status(provider: str, force: bool = False) -> dict:
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _LOCAL_CACHE.get(provider)
        if cached and not force and now - cached[0] < LOCAL_CACHE_TTL:
            return copy.deepcopy(cached[1])
    installed = (
        _ollama_installed() if provider == "ollama_local"
        else _lmstudio_installed()
    )
    running = False
    models: list[str] = []
    error = ""
    try:
        models = _local_models(provider)
        running = True
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
    available = bool(running and models)
    if available:
        reason = ""
    elif running:
        reason = "нет моделей"
    elif installed:
        reason = "не запущен"
    else:
        reason = "не установлен"
    status = {
        "installed": bool(installed or running),
        "running": running,
        "available": available,
        "reason": reason,
        "models": models,
        "error": error,
    }
    with _CACHE_LOCK:
        _LOCAL_CACHE[provider] = (now, copy.deepcopy(status))
    return status


# ── списки моделей облачных провайдеров ────────────────────────────────
def _merge_models(*groups) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for item in group or []:
            name = str(item or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            out.append(name)
    return out


def _remote_model_list(provider: str, key: str) -> list[str]:
    spec = PROVIDERS[provider]
    base = _base_url(provider)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if spec.get("kind") == "ollama":
        data = _http_json(base + "/api/tags", headers=headers, timeout=2.5)
        items = data.get("models") or data.get("data") or []
        names = []
        for item in items:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("model") or item.get("id") or "").strip()
            else:
                name = str(item or "").strip()
            if name:
                names.append(name)
        return names
    data = _http_json(base + "/models", headers=headers, timeout=2.5)
    items = data.get("data") or []
    names = []
    for item in items:
        if isinstance(item, dict):
            name = str(item.get("id") or item.get("name") or "").strip()
        else:
            name = str(item or "").strip()
        if name:
            names.append(name)
    return names


def _cloud_models(provider: str, active_provider: str, active_model: str,
                  force: bool = False) -> list[str]:
    spec = PROVIDERS[provider]
    fallback = list(FALLBACK_MODELS.get(provider) or [])
    default_model = str(spec.get("default_model") or "")
    if default_model and default_model not in fallback:
        fallback.insert(0, default_model)
    extras = [active_model] if provider == active_provider and active_model else []

    key = _api_key(provider)
    if not key:
        return _merge_models(extras, fallback)

    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _MODELS_CACHE.get(provider)
        if cached and not force:
            ttl = MODELS_CACHE_TTL if cached[1] else FAILED_MODELS_TTL
            if now - cached[0] < ttl:
                return _merge_models(extras, cached[1] or fallback)

    remote: list[str] = []
    try:
        remote = _remote_model_list(provider, key)
    except Exception:  # noqa: BLE001
        remote = []
    remote = _merge_models(remote)
    if provider == "openrouter":
        remote = remote[:150]
    models = _merge_models(extras, remote, fallback)
    with _CACHE_LOCK:
        _MODELS_CACHE[provider] = (now, list(remote))
    return models


def list_providers(force: bool = False) -> dict:
    """Список всех ИИ-провайдеров, их доступность и модели (без ключей)."""
    active_provider, active_model = active_selection()
    items: list[dict] = []
    for pid in PROVIDER_ORDER:
        spec = PROVIDERS[pid]
        label = str(spec.get("label") or pid)
        entry: dict = {
            "id": pid,
            "label": label,
            "local": pid in LOCAL_PROVIDERS,
            "default_model": str(spec.get("default_model") or ""),
            "available": False,
            "reason": "",
            "models": [],
        }
        if pid in LOCAL_PROVIDERS:
            status = _local_status(pid, force=force)
            entry.update({
                "available": bool(status.get("available")),
                "reason": str(status.get("reason") or ""),
                "installed": bool(status.get("installed")),
                "running": bool(status.get("running")),
                "models": _merge_models(
                    [active_model] if pid == active_provider and active_model else [],
                    status.get("models") or [],
                ),
            })
        else:
            key = _api_key(pid)
            if key:
                entry["available"] = True
                entry["reason"] = ""
            else:
                entry["available"] = False
                entry["reason"] = "нет ключа"
            entry["models"] = _cloud_models(
                pid, active_provider, active_model, force=force)
        items.append(entry)
    return {
        "ok": True,
        "active": {
            "provider": active_provider,
            "label": provider_label(active_provider),
            "model": active_model,
        },
        "providers": items,
        "updated": int(time.time()),
    }


# ── выполнение запроса ─────────────────────────────────────────────────
def _extract_error_detail(body: str) -> str:
    text = str(body or "").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    message = ""
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            message = str(err.get("message") or err.get("detail") or err.get("code") or "")
        elif isinstance(err, str):
            message = err
        if not message:
            for key in ("detail", "message"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    message = val
                    break
    if not message:
        message = text
    return " ".join(str(message).split())[:300]


def _http_error(provider: str, model: str, code: int, body: str, key: str) -> AIProviderError:
    label = provider_label(provider)
    detail = _extract_error_detail(body)
    if key:
        detail = detail.replace(key, "***")
    hint = ""
    if code in (401, 403):
        hint = "проверь ключ доступа"
    elif code == 402:
        hint = "закончились кредиты или лимит провайдера"
    elif code == 429:
        hint = "превышен лимит запросов"
    message = f"{label} / {model}: HTTP {code}"
    if hint:
        message += f" — {hint}"
    if detail:
        message += f": {detail}"
    return AIProviderError(message)


def _resolve_model(provider: str, raw_model: str,
                   active_provider: str, active_model: str) -> str:
    model = str(raw_model or "").strip()
    if model:
        if len(model) > 200 or "\n" in model or "\r" in model:
            raise AIProviderError("некорректное имя модели")
        return model
    if provider == active_provider and active_model:
        return active_model
    if provider in LOCAL_PROVIDERS:
        status = _local_status(provider)
        models = status.get("models") or []
        if models:
            return str(models[0])
        reason = status.get("reason") or "модели не найдены"
        raise AIProviderError(
            f"{provider_label(provider)}: нет доступных моделей ({reason})"
        )
    return str(PROVIDERS[provider].get("default_model") or "")


def _chat_completion_openai(provider: str, base: str, key: str,
                            model: str, messages: list[dict],
                            timeout: float) -> str:
    url = base + "/chat/completions"
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "stream": False,
    }, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "astra-ai-request/1.0",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(500_000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        finally:
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
        raise _http_error(provider, model, exc.code, body, key) from None
    except urllib.error.URLError as exc:
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: сервер недоступен: {exc.reason}"
        ) from None
    except Exception as exc:  # noqa: BLE001
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: ошибка сети: {exc}"
        ) from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: сервер вернул не JSON"
        ) from None
    if isinstance(data, dict) and data.get("error"):
        detail = _extract_error_detail(raw)
        if key:
            detail = detail.replace(key, "***")
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: {detail or 'ошибка провайдера'}"
        )
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: провайдер не вернул ответ"
        )
    message = choices[0].get("message") if isinstance(choices[0], dict) else {}
    content = message.get("content") if isinstance(message, dict) else ""
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("text"):
                parts.append(str(part["text"]))
            elif isinstance(part, str):
                parts.append(part)
        content = "".join(parts)
    answer = str(content or "").strip()
    if not answer:
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: пустой ответ модели"
        )
    return answer


def _chat_completion_ollama(provider: str, base: str, key: str,
                            model: str, messages: list[dict],
                            timeout: float) -> str:
    url = base + "/api/chat"
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "stream": False,
    }, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "astra-ai-request/1.0",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(500_000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        finally:
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
        raise _http_error(provider, model, exc.code, body, key) from None
    except urllib.error.URLError as exc:
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: сервер недоступен: {exc.reason}"
        ) from None
    except Exception as exc:  # noqa: BLE001
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: ошибка сети: {exc}"
        ) from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: сервер вернул не JSON"
        ) from None
    if isinstance(data, dict) and data.get("error"):
        detail = _extract_error_detail(raw)
        if key:
            detail = detail.replace(key, "***")
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: {detail or 'ошибка провайдера'}"
        )
    answer = ""
    if isinstance(data, dict):
        message = data.get("message")
        if isinstance(message, dict):
            answer = str(message.get("content") or "")
        if not answer:
            answer = str(data.get("response") or "")
    answer = answer.strip()
    if not answer:
        raise AIProviderError(
            f"{provider_label(provider)} / {model}: пустой ответ модели"
        )
    return answer


def complete(prompt: str, system: str = "", provider: str = "",
             model: str = "", timeout: float | int = 90) -> dict:
    """Отправить один запрос выбранному провайдеру и вернуть ответ."""
    prompt_text = str(prompt or "").strip()
    if not prompt_text:
        raise AIProviderError("не указан запрос к ИИ")
    active_provider, active_model = active_selection()
    try:
        pid = normalize_provider(provider, allow_auto=True)
    except AIProviderError:
        raise
    if not pid:
        pid = active_provider
    spec = PROVIDERS[pid]
    model_name = _resolve_model(pid, model, active_provider, active_model)
    key = _api_key(pid)
    if pid not in LOCAL_PROVIDERS and not key:
        raise AIProviderError(
            f"{provider_label(pid)}: нет ключа доступа — добавь "
            f"{spec.get('key_env')} или {spec.get('key_secret')} "
            "в окружение/~/.jarvis_secrets.json"
        )
    base = _base_url(pid)
    if not base:
        raise AIProviderError(f"{provider_label(pid)}: не задан адрес API")
    try:
        timeout_value = float(timeout)
    except (TypeError, ValueError):
        timeout_value = 90.0
    if timeout_value != timeout_value:  # NaN
        timeout_value = 90.0
    timeout_value = min(300.0, max(1.0, timeout_value))

    messages: list[dict] = []
    system_text = str(system or "").strip()
    if system_text:
        messages.append({"role": "system", "content": system_text})
    messages.append({"role": "user", "content": prompt_text})

    if spec.get("kind") == "ollama":
        answer = _chat_completion_ollama(
            pid, base, key, model_name, messages, timeout_value)
    else:
        answer = _chat_completion_openai(
            pid, base, key, model_name, messages, timeout_value)
    return {
        "ok": True,
        "answer": answer,
        "provider": pid,
        "provider_label": provider_label(pid),
        "model": model_name,
    }


if __name__ == "__main__":
    # Небольшая диагностика без раскрытия ключей.
    print(json.dumps(list_providers(), ensure_ascii=False, indent=2))
