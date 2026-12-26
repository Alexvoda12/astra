"""HTTP-помощники коннекторов MCP (только стандартная библиотека)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


class ToolFailure(Exception):
    """Ошибка инструмента/сервиса, показываемая пользователю."""


class ApiError(ToolFailure):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = int(status or 0)


class AuthMissing(ToolFailure):
    def __init__(self, missing=None, message=None):
        self.missing = list(missing or [])
        if message is None:
            message = "Нужна авторизация: заполни " + ", ".join(self.missing or ["данные доступа"])
        super().__init__(message)


def require(creds, key, label=None):
    val = str((creds or {}).get(key) or "").strip()
    if not val:
        raise AuthMissing([key], f"Нужна авторизация: не заполнено поле «{label or key}»")
    return val


def _extract_error(text):
    text = (text or "").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return " ".join(text.split())[:300]
    if not isinstance(data, dict):
        return str(data)[:300]
    err = data.get("error")
    if isinstance(err, dict):
        for key in ("message", "error_msg", "description", "detail", "code"):
            val = err.get(key)
            if val:
                if key == "code" and err.get("message"):
                    continue
                return str(val)[:300]
    if isinstance(err, str) and err:
        msg = data.get("error_description") or data.get("message") or err
        return str(msg)[:300]
    for key in ("message", "error_msg", "description", "error_summary", "detail"):
        val = data.get(key)
        if isinstance(val, str) and val:
            return val[:300]
    if isinstance(data.get("errors"), list) and data["errors"]:
        first = data["errors"][0]
        return str(first)[:300] if not isinstance(first, dict) else str(
            first.get("message") or first.get("detail") or first)[:300]
    return " ".join(text.split())[:300]


def request(method, url, headers=None, params=None, json_body=None, form=None,
            data=None, raw=False, timeout=25, max_bytes=4_000_000):
    """Выполнить HTTP-запрос. Возвращает bytes (raw=True) или JSON/None.

    Токены и параметры никогда не попадают в текст ошибки: показываем только
    статус и сообщение провайдера.
    """
    hdrs = dict(headers or {})
    if params:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        if clean:
            sep = "&" if "?" in url else "?"
            url = url + sep + urllib.parse.urlencode(clean, doseq=True)
    body = None
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif form is not None:
        body = urllib.parse.urlencode(form, doseq=True).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif data is not None:
        body = data if isinstance(data, bytes) else str(data).encode("utf-8")
    if body is None and method.upper() in ("POST", "PUT", "PATCH"):
        body = b""
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            chunks = []
            got = 0
            while got <= max_bytes:
                chunk = resp.read(min(65536, max_bytes + 1 - got))
                if not chunk:
                    break
                chunks.append(chunk)
                got += len(chunk)
            payload = b"".join(chunks)
            status = resp.status
            resp_headers = dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        try:
            text = exc.read(8192).decode("utf-8", "replace")
        except Exception:
            text = ""
        detail = _extract_error(text) or str(exc.reason or "").strip() or "ошибка запроса"
        raise ApiError(f"HTTP {exc.code}: {detail}", exc.code) from None
    except (socket.timeout, TimeoutError):
        raise ToolFailure("Сервис не ответил вовремя (таймаут)") from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise ToolFailure("Сервис не ответил вовремя (таймаут)") from None
        raise ToolFailure(f"Нет связи с сервисом: {reason}") from None
    except Exception as exc:  # noqa: BLE001
        raise ToolFailure(f"Ошибка сети: {exc}") from None
    if raw:
        return payload
    if not payload:
        return None
    try:
        return json.loads(payload.decode("utf-8"))
    except Exception:
        if raw is False:
            text = payload.decode("utf-8", "replace")
            return {"text": text}
        return payload


def request_checked(method, url, **kwargs):
    result = request(method, url, **kwargs)
    if isinstance(result, dict) and result.get("__error__"):
        raise ToolFailure(result["__error__"])
    return result


def quote(value, safe=""):
    return urllib.parse.quote(str(value), safe=safe)


def basic_auth(user, password):
    raw = f"{user}:{password}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


# ── кэш OAuth-токенов ───────────────────────────────────────────────
_token_lock = threading.Lock()
_token_cache = {}


def _cache_get(key):
    with _token_lock:
        hit = _token_cache.get(key)
        if hit and time.time() < hit[0]:
            return hit[1]
    return None


def _cache_set(key, value, expires_in):
    ttl = max(30, int(expires_in or 3600) - 60)
    with _token_lock:
        _token_cache[key] = (time.time() + ttl, value)
    return value


def _cache_key(*parts):
    return hashlib.sha256("|".join(str(p or "") for p in parts).encode("utf-8")).hexdigest()


def google_token(creds):
    c = creds or {}
    refresh = str(c.get("refresh_token") or "").strip()
    cid = str(c.get("client_id") or "").strip()
    secret = str(c.get("client_secret") or "").strip()
    if refresh and cid and secret:
        key = _cache_key("google", refresh, cid, secret)
        hit = _cache_get(key)
        if hit:
            return hit
        try:
            data = request("POST", "https://oauth2.googleapis.com/token", form={
                "client_id": cid, "client_secret": secret,
                "refresh_token": refresh, "grant_type": "refresh_token",
            }, timeout=15)
            token = (data or {}).get("access_token")
            if token:
                return _cache_set(key, token, (data or {}).get("expires_in", 3600))
        except ToolFailure:
            if not str(c.get("access_token") or "").strip():
                raise
    token = str(c.get("access_token") or "").strip()
    if not token:
        raise AuthMissing(["access_token"], "Нужна авторизация: вставь Google OAuth access token (или refresh_token + client_id + client_secret)")
    return token


def dropbox_token(creds):
    c = creds or {}
    refresh = str(c.get("refresh_token") or "").strip()
    key = str(c.get("app_key") or "").strip()
    secret = str(c.get("app_secret") or "").strip()
    if refresh and key and secret:
        ck = _cache_key("dropbox", refresh, key, secret)
        hit = _cache_get(ck)
        if hit:
            return hit
        try:
            data = request("POST", "https://api.dropboxapi.com/oauth2/token", headers={
                "Authorization": basic_auth(key, secret),
            }, form={"grant_type": "refresh_token", "refresh_token": refresh}, timeout=15)
            token = (data or {}).get("access_token")
            if token:
                return _cache_set(ck, token, (data or {}).get("expires_in", 14400))
        except ToolFailure:
            if not str(c.get("access_token") or "").strip():
                raise
    token = str(c.get("access_token") or "").strip()
    if not token:
        raise AuthMissing(["access_token"], "Нужна авторизация: вставь Dropbox access token (или refresh_token + app_key + app_secret)")
    return token


def spotify_token(creds):
    c = creds or {}
    refresh = str(c.get("refresh_token") or "").strip()
    cid = str(c.get("client_id") or "").strip()
    secret = str(c.get("client_secret") or "").strip()
    if refresh and cid and secret:
        ck = _cache_key("spotify", refresh, cid, secret)
        hit = _cache_get(ck)
        if hit:
            return hit
        try:
            data = request("POST", "https://accounts.spotify.com/api/token", headers={
                "Authorization": basic_auth(cid, secret),
            }, form={"grant_type": "refresh_token", "refresh_token": refresh}, timeout=15)
            token = (data or {}).get("access_token")
            if token:
                return _cache_set(ck, token, (data or {}).get("expires_in", 3600))
        except ToolFailure:
            if not str(c.get("access_token") or "").strip():
                raise
    token = str(c.get("access_token") or "").strip()
    if not token:
        raise AuthMissing(["access_token"], "Нужна авторизация: вставь Spotify OAuth access token (или refresh_token + client_id + client_secret)")
    return token


def twitch_token(creds):
    c = creds or {}
    cid = require(c, "client_id", "Client ID")
    secret = require(c, "client_secret", "Client Secret")
    ck = _cache_key("twitch", cid, secret)
    hit = _cache_get(ck)
    if hit:
        return hit
    data = request("POST", "https://id.twitch.tv/oauth2/token", form={
        "client_id": cid, "client_secret": secret, "grant_type": "client_credentials",
    }, timeout=15)
    token = (data or {}).get("access_token")
    if not token:
        raise ToolFailure("Twitch не выдал access token — проверь Client ID и Client Secret")
    return _cache_set(ck, token, (data or {}).get("expires_in", 3600))


def reddit_token(creds):
    c = creds or {}
    token = str(c.get("access_token") or "").strip()
    if token:
        return token
    cid = require(c, "client_id", "Client ID")
    secret = require(c, "client_secret", "Client secret")
    ck = _cache_key("reddit", cid, secret)
    hit = _cache_get(ck)
    if hit:
        return hit
    ua = str(c.get("user_agent") or "astra-mcp/1.0").strip()
    data = request("POST", "https://www.reddit.com/api/v1/access_token", headers={
        "Authorization": basic_auth(cid, secret), "User-Agent": ua,
    }, form={"grant_type": "client_credentials"}, timeout=15)
    token = (data or {}).get("access_token")
    if not token:
        raise ToolFailure("Reddit не выдал access token — проверь Client ID и Secret")
    return _cache_set(ck, token, (data or {}).get("expires_in", 3600))


def truncate_text(text, limit=20000):
    text = str(text or "")
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n… (обрезано, всего {len(text)} символов)", True


def clamp_int(value, default, low, high):
    try:
        num = int(value)
    except (TypeError, ValueError):
        num = default
    return max(low, min(high, num))


def listify(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [value]
