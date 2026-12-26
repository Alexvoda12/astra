"""Мессенджеры, медиа, файлы и соцсети: Dropbox, Telegram (боты и аккаунт), Discord,
Twitch, Spotify, WhatsApp, Reddit, VK, Steam, OBS Studio."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

from mcp_http import (
    ApiError, AuthMissing, ToolFailure, basic_auth, bearer, clamp_int, dropbox_token,
    listify, quote, request, require, spotify_token, reddit_token, truncate_text,
    twitch_token,
)


# ── Dropbox ─────────────────────────────────────────────────────────
def _dbx_path(value):
    path = str(value or "").strip().replace("\\", "/")
    if not path or path == "/":
        return ""
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/") or ""


def _dbx_headers(token, extra=None):
    h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if extra:
        h.update(extra)
    return h


def _dbx_rpc(token, endpoint, body=None):
    data = request("POST", "https://api.dropboxapi.com/2/" + endpoint,
                   headers=_dbx_headers(token), json_body=body if body is not None else None)
    return data if data is not None else {}


def _dbx_unwrap(item):
    obj = item if isinstance(item, dict) else {}
    for _ in range(3):
        if isinstance(obj, dict) and (obj.get(".tag") or obj.get("tag")) == "metadata" and isinstance(obj.get("metadata"), dict):
            obj = obj["metadata"]
        else:
            break
    return obj if isinstance(obj, dict) else {}


def _dbx_entry(meta):
    meta = _dbx_unwrap(meta)
    kind = meta.get(".tag") or meta.get("tag") or meta.get("type") or "file"
    return {
        "name": meta.get("name"), "path": meta.get("path_display") or meta.get("path_lower"),
        "type": str(kind), "size": meta.get("size"), "modified": meta.get("server_modified") or meta.get("client_modified"),
        "id": meta.get("id"),
    }


def dropbox_search(args, c):
    token = dropbox_token(c)
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolFailure("Укажи поисковый запрос")
    body = {"query": query, "options": {"max_results": 20, "filename_only": False}}
    path = _dbx_path(args.get("path"))
    if path:
        body["options"]["path"] = path
    data = _dbx_rpc(token, "files/search_v2", body)
    out = []
    for m in data.get("matches") or []:
        entry = _dbx_entry(m.get("metadata"))
        entry["match_type"] = (m.get("match_type") or {}).get(".tag") if isinstance(m.get("match_type"), dict) else m.get("match_type")
        out.append(entry)
    return {"query": query, "matches": out, "has_more": bool(data.get("has_more"))}


def dropbox_list_folder(args, c):
    token = dropbox_token(c)
    path = _dbx_path(args.get("path"))
    data = _dbx_rpc(token, "files/list_folder", {
        "path": path, "recursive": False, "include_deleted": False, "limit": 100,
    })
    return {"path": path or "/", "entries": [_dbx_entry(e) for e in data.get("entries") or []],
            "has_more": bool(data.get("has_more"))}


def dropbox_read_file(args, c):
    token = dropbox_token(c)
    path = _dbx_path(args.get("path"))
    if not path:
        raise ToolFailure("Укажи путь к файлу в Dropbox")
    raw = request("POST", "https://content.dropboxapi.com/2/files/download", headers={
        "Authorization": f"Bearer {token}", "Dropbox-API-Arg": json.dumps({"path": path}),
        "Content-Type": "application/octet-stream",
    }, data=b"", raw=True) or b""
    result = {"path": path, "size": len(raw)}
    try:
        if b"\x00" not in raw[:4096]:
            text = raw.decode("utf-8")
            limited, truncated = truncate_text(text, 30000)
            return {**result, "text": limited, "truncated": truncated}
    except UnicodeDecodeError:
        pass
    sample = raw[:30000]
    return {**result, "base64": base64.b64encode(sample).decode("ascii"),
            "truncated": len(raw) > len(sample), "note": "Бинарный файл показан в base64"}


def dropbox_upload_file(args, c):
    token = dropbox_token(c)
    path = _dbx_path(args.get("path"))
    if not path:
        raise ToolFailure("Укажи путь, куда загрузить файл")
    content = str(args.get("content") or "").encode("utf-8")
    data = request("POST", "https://content.dropboxapi.com/2/files/upload", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream",
        "Dropbox-API-Arg": json.dumps({"path": path, "mode": "overwrite", "autorename": False, "mute": False}),
    }, data=content) or {}
    return {"ok": True, "path": data.get("path_display") or path, "size": data.get("size"), "id": data.get("id")}


def dropbox_shared_links(args, c):
    token = dropbox_token(c)
    path = _dbx_path(args.get("path"))
    body = {"path": path} if path else {}
    data = _dbx_rpc(token, "sharing/list_shared_links", body)
    links = [{
        "url": l.get("url"), "name": l.get("name"), "path": l.get("path_lower"),
        "expires": l.get("expires"), "visibility": (l.get("link_permissions") or {}).get("resolved_visibility", {}).get(".tag")
        if isinstance((l.get("link_permissions") or {}).get("resolved_visibility"), dict) else None,
    } for l in data.get("links") or []]
    return {"path": path or "/", "links": links}


def dropbox_health(c):
    token = dropbox_token(c)
    data = request("POST", "https://api.dropboxapi.com/2/users/get_current_account", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
    }) or {}
    return f"Dropbox: {data.get('email') or data.get('display_name') or 'аккаунт подключён'}"


# ── Telegram ────────────────────────────────────────────────────────
def _tg(token, method, payload=None):
    data = request("POST", f"https://api.telegram.org/bot{token}/{method}", json_body=payload or {})
    if isinstance(data, dict) and data.get("ok") is False:
        raise ToolFailure(f"Telegram API: {data.get('description') or 'ошибка'}")
    return data if isinstance(data, dict) else {}


def _tg_text(msg):
    for key in ("text", "caption"):
        if msg.get(key):
            return str(msg[key])
    if msg.get("sticker"):
        return "[стикер]"
    if msg.get("photo"):
        return "[фото]"
    if msg.get("document"):
        return f"[файл: {(msg.get('document') or {}).get('file_name') or 'документ'}]"
    if msg.get("voice"):
        return "[голосовое]"
    if msg.get("location"):
        loc = msg["location"]
        return f"[геолокация {loc.get('latitude')}, {loc.get('longitude')}]"
    return "[сообщение]"


def telegram_read(args, c):
    token = require(c, "bot_token", "Токен бота Telegram")
    data = _tg(token, "getUpdates", {
        "timeout": 0, "limit": clamp_int(args.get("limit"), 20, 1, 50),
        "allowed_updates": ["message", "edited_message", "channel_post"],
    })
    out = []
    for upd in data.get("result") or []:
        msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post")
        if not isinstance(msg, dict):
            continue
        chat = msg.get("chat") or {}
        frm = msg.get("from") or {}
        out.append({
            "update_id": upd.get("update_id"), "message_id": msg.get("message_id"),
            "chat_id": chat.get("id"), "chat_title": chat.get("title") or chat.get("username")
            or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x),
            "from": frm.get("username") or " ".join(x for x in (frm.get("first_name"), frm.get("last_name")) if x) or frm.get("id"),
            "date": msg.get("date"), "text": _tg_text(msg),
        })
    return {"messages": out, "note": "Неподтверждённые обновления бота (getUpdates)"}


def telegram_send(args, c):
    token = require(c, "bot_token", "Токен бота Telegram")
    chat_raw = str(args.get("chat_id") or "").strip()
    text = str(args.get("text") or "")
    if not chat_raw or not text.strip():
        raise ToolFailure("Нужны chat_id и text")
    chat_id = int(chat_raw) if re.match(r"^-?\d+$", chat_raw) else chat_raw
    payload = {"chat_id": chat_id, "text": text}
    if args.get("reply_to_message_id") is not None:
        try:
            payload["reply_to_message_id"] = int(args.get("reply_to_message_id"))
        except (TypeError, ValueError):
            pass
    data = _tg(token, "sendMessage", payload)
    msg = data.get("result") or {}
    return {"ok": True, "message_id": msg.get("message_id"), "chat_id": (msg.get("chat") or {}).get("id"),
            "date": msg.get("date")}


def telegram_get_chat(args, c):
    token = require(c, "bot_token", "Токен бота Telegram")
    chat_raw = str(args.get("chat_id") or "").strip()
    if not chat_raw:
        raise ToolFailure("Укажи chat_id")
    chat_id = int(chat_raw) if re.match(r"^-?\d+$", chat_raw) else chat_raw
    res = _tg(token, "getChat", {"chat_id": chat_id}).get("result") or {}
    return {"id": res.get("id"), "type": res.get("type"), "title": res.get("title"),
            "username": res.get("username"), "first_name": res.get("first_name"),
            "last_name": res.get("last_name"), "bio": res.get("bio"),
            "description": res.get("description"), "members_count": res.get("member_count")}


def telegram_health(c):
    token = require(c, "bot_token", "Токен бота Telegram")
    me = _tg(token, "getMe").get("result") or {}
    if not me.get("is_bot"):
        raise ToolFailure("Токен не принадлежит боту Telegram")
    return f"Telegram: @{me.get('username') or '?'} · {me.get('first_name') or 'бот'}"


# ── Telegram Аккаунт (MTProto / Telethon) ─────────────────────────
_TG_VENDOR_READY = False


def _tg_account_telethon():
    global _TG_VENDOR_READY
    if not _TG_VENDOR_READY:
        vendor = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor_py")
        if os.path.isdir(vendor) and vendor not in sys.path:
            sys.path.append(vendor)
        _TG_VENDOR_READY = True
    try:
        from telethon import TelegramClient, errors, functions, utils
        from telethon.sessions import StringSession
        from telethon.tl import types
        return TelegramClient, errors, functions, utils, StringSession, types
    except Exception:
        raise ToolFailure(
            "Для Telegram Аккаунта не найден модуль Telethon. Переустанови сервис из Мастерской."
        ) from None


def _tg_account_home():
    return os.path.expanduser(os.environ.get("ASTRA_MCP_HOME") or "~/.astra_mcp")


def _tg_account_session_path():
    return os.path.join(_tg_account_home(), "telegramuser.session")


def _tg_account_pending_path():
    return os.path.join(_tg_account_home(), "telegramuser.pending.json")


def _tg_account_read_private(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _tg_account_write_private(path, text):
    home = os.path.dirname(path)
    os.makedirs(home, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _tg_account_load_session():
    return _tg_account_read_private(_tg_account_session_path())


def _tg_account_save_session(client):
    try:
        value = client.session.save()
    except Exception:
        value = ""
    if value:
        _tg_account_write_private(_tg_account_session_path(), value)
    return value


def _tg_account_load_pending():
    raw = _tg_account_read_private(_tg_account_pending_path())
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _tg_account_save_pending(data):
    _tg_account_write_private(
        _tg_account_pending_path(), json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    )


def _tg_account_clear_pending():
    try:
        os.remove(_tg_account_pending_path())
    except OSError:
        pass


def _tg_account_require_base(c):
    api_id_raw = require(c, "api_id", "API ID").strip()
    if not re.fullmatch(r"\d+", api_id_raw) or int(api_id_raw) <= 0:
        raise ToolFailure("API ID должен состоять только из цифр — возьми его на my.telegram.org")
    api_hash = require(c, "api_hash", "API Hash").strip()
    phone = require(c, "phone", "Телефон аккаунта").strip()
    return int(api_id_raw), api_hash, phone


def _tg_account_make_client(c, session_value=""):
    TelegramClient, _errors, _functions, _utils, StringSession, _types = _tg_account_telethon()
    api_id, api_hash, _phone = _tg_account_require_base(c)
    try:
        session = StringSession(session_value) if session_value else StringSession()
        client = TelegramClient(
            session, api_id, api_hash,
            timeout=10, connection_retries=1, retry_delay=1,
            auto_reconnect=False, request_retries=2,
        )
    except ToolFailure:
        raise
    except Exception as exc:
        raise ToolFailure(_tg_account_error_text(exc)) from None
    return client


def _tg_account_error_text(exc):
    if isinstance(exc, ToolFailure):
        return str(exc)
    name = type(exc).__name__
    if name == "FloodWaitError":
        secs = getattr(exc, "seconds", None)
        return f"Telegram просит подождать {secs or '?'} с перед следующим действием"
    if name in ("ApiIdInvalidError", "ApiIdPublishedFloodError"):
        return "Неверный или заблокированный API ID / API Hash — проверь данные на my.telegram.org"
    if name == "PhoneNumberInvalidError":
        return "Неверный номер телефона — укажи номер в международном формате, например +7 999 123-45-67"
    if name in ("PhoneNumberBannedError", "PhoneNumberFloodError"):
        return "Telegram временно ограничил вход для этого номера — попробуй позже"
    if name == "PhoneCodeInvalidError":
        return "Неверный код подтверждения из Telegram"
    if name == "PhoneCodeExpiredError":
        return "Код подтверждения истёк — запроси новый"
    if name == "PhoneCodeEmptyError":
        return "Введи код подтверждения из Telegram"
    if name == "PasswordHashInvalidError":
        return "Неверный пароль двухэтапной аутентификации"
    if name == "SessionPasswordNeededError":
        return "Включён пароль двухэтапной аутентификации — укажи password"
    if name in ("AuthKeyError", "AuthKeyUnregisteredError", "SessionRevokedError",
                "UserDeactivatedError", "UserDeactivatedBanError"):
        return "Сессия Telegram недействительна — сбрось вход и войди заново"
    if name in ("UsernameInvalidError", "UsernameNotOccupiedError", "PeerIdInvalidError",
                "ChannelInvalidError", "ChannelPrivateError", "ChatIdInvalidError"):
        return "Чат не найден или недоступен для этого аккаунта"
    if name == "ChatWriteForbiddenError":
        return "В этом чате нельзя писать от имени аккаунта"
    if name == "UserBlockedError":
        return "Пользователь заблокировал этот аккаунт"
    if name == "PeerFloodError":
        return "Telegram временно ограничил отправку сообщений (PeerFlood)"
    if name == "MessageTooLongError":
        return "Слишком длинное сообщение для Telegram"
    if name == "MessageIdInvalidError":
        return "Сообщение для ответа не найдено"
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return "Не удалось связаться с Telegram: проверь интернет и доступ к серверам Telegram"
    msg = " ".join(str(exc).split())
    if msg:
        return f"Ошибка Telegram ({name}): {msg[:220]}"
    return f"Ошибка Telegram ({name})"


def _tg_account_guard(coro):
    try:
        return asyncio.run(coro)
    except ToolFailure:
        raise
    except Exception as exc:
        raise ToolFailure(_tg_account_error_text(exc)) from None


def _tg_account_entity_title(entity):
    if entity is None:
        return ""
    title = getattr(entity, "title", None)
    if title:
        return str(title)
    first = str(getattr(entity, "first_name", "") or "").strip()
    last = str(getattr(entity, "last_name", "") or "").strip()
    name = " ".join(x for x in (first, last) if x)
    if name:
        return name
    username = getattr(entity, "username", None)
    return f"@{username}" if username else "Без имени"


def _tg_account_account_info(me):
    first = str(getattr(me, "first_name", "") or "").strip()
    last = str(getattr(me, "last_name", "") or "").strip()
    name = " ".join(x for x in (first, last) if x) or _tg_account_entity_title(me)
    return {
        "id": getattr(me, "id", None),
        "username": getattr(me, "username", None),
        "name": name,
        "first_name": first,
        "last_name": last,
        "phone": getattr(me, "phone", None),
        "premium": bool(getattr(me, "premium", False)),
    }


def _tg_account_label(info):
    uname = f"@{info['username']}" if info.get("username") else ""
    parts = [
        uname,
        info.get("name") or "",
        f"id {info.get('id')}" if info.get("id") is not None else "",
    ]
    return " · ".join(p for p in parts if p) or "аккаунт Telegram"


def _tg_account_chat_info(entity, dialog=None):
    title = _tg_account_entity_title(entity)
    username = getattr(entity, "username", None)
    if dialog is not None:
        if getattr(dialog, "is_user", False):
            ctype = "user"
        elif getattr(dialog, "is_group", False):
            ctype = "group"
        elif getattr(dialog, "is_channel", False):
            ctype = "channel"
        else:
            ctype = "chat"
    elif getattr(entity, "bot", False):
        ctype = "bot"
    elif getattr(entity, "broadcast", False):
        ctype = "channel"
    elif getattr(entity, "megagroup", False):
        ctype = "supergroup"
    elif getattr(entity, "title", None):
        ctype = "group"
    else:
        ctype = "user"
    return {
        "id": getattr(dialog, "id", None) if dialog is not None else getattr(entity, "id", None),
        "title": title,
        "username": username,
        "type": ctype,
    }


def _tg_account_msg_out(msg):
    text = getattr(msg, "message", None)
    if text is None:
        text = getattr(msg, "text", None)
    text = str(text or "")
    media = getattr(msg, "media", None)
    if not text:
        if media is not None:
            text = f"[медиа: {type(media).__name__}]"
        elif getattr(msg, "action", None) is not None:
            text = "[служебное сообщение]"
    date = getattr(msg, "date", None)
    if date is not None:
        try:
            date = date.isoformat()
        except Exception:
            date = str(date)
    body, truncated = truncate_text(text, 4000)
    out = {
        "id": getattr(msg, "id", None),
        "date": date,
        "outgoing": bool(getattr(msg, "out", False)),
        "sender_id": getattr(msg, "sender_id", None),
        "text": body,
    }
    if truncated:
        out["truncated"] = True
    reply = getattr(msg, "reply_to_msg_id", None)
    if reply:
        out["reply_to"] = reply
    if media is not None:
        out["media"] = type(media).__name__
    return out


async def _tg_account_resolve(client, chat):
    raw = str(chat or "").strip()
    if not raw:
        raise ToolFailure("Укажи чат: @username, ссылку, телефон или ID из list_chats")
    if re.fullmatch(r"-?\d+", raw):
        target = int(raw)
        try:
            return await client.get_entity(target)
        except Exception:
            async for dialog in client.iter_dialogs():
                entity = getattr(dialog, "entity", None)
                if getattr(dialog, "id", None) == target or getattr(entity, "id", None) == target:
                    return entity
        raise ToolFailure(f"Чат с ID {target} не найден среди диалогов аккаунта")
    if raw.startswith(("http://", "https://")):
        match = re.search(r"t\.me/(?:joinchat/)?([A-Za-z0-9_+-]+)", raw)
        if match and not match.group(1).startswith("+"):
            raw = "@" + match.group(1)
        elif match:
            raise ToolFailure(
                "Пригласительную ссылку joinchat нельзя открыть по ID — сначала вступи в чат, "
                "затем укажи его ID из list_chats"
            )
    try:
        return await client.get_entity(raw)
    except Exception as exc:
        name = type(exc).__name__
        if name in ("ValueError", "UsernameInvalidError", "UsernameNotOccupiedError", "PeerIdInvalidError"):
            raise ToolFailure(
                f"Не удалось найти чат «{chat}» — проверь @username, ссылку или ID из list_chats"
            ) from None
        raise


def _tg_account_authorized(c, runner):
    _tg_account_require_base(c)
    session = _tg_account_load_session()
    if not session:
        raise ToolFailure(
            "Аккаунт Telegram не авторизован. Открой Мастерскую → Telegram Аккаунт: сохрани доступы, "
            "включи сервис и нажми «Запросить код»."
        )

    async def go():
        client = _tg_account_make_client(c, session)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                raise ToolFailure(
                    "Аккаунт Telegram не авторизован. Запроси код входа и заверши вход заново."
                )
            return await runner(client)
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    return _tg_account_guard(go())


def telegram_account_get_me(args, c):
    async def run(client):
        me = await client.get_me()
        return {"ok": True, "account": _tg_account_account_info(me)}

    return _tg_account_authorized(c, run)


def telegram_account_list_chats(args, c):
    limit = clamp_int(args.get("limit"), 20, 1, 50)
    unread_only = bool(args.get("unread_only"))

    async def run(client):
        fetch_limit = 50 if unread_only else limit
        dialogs = await client.get_dialogs(limit=fetch_limit)
        chats = []
        for dialog in dialogs or []:
            unread = int(getattr(dialog, "unread_count", 0) or 0)
            if unread_only and not unread:
                continue
            entity = getattr(dialog, "entity", None)
            item = _tg_account_chat_info(entity, dialog)
            item.update({
                "unread": unread,
                "pinned": bool(getattr(dialog, "pinned", False)),
                "archived": bool(getattr(dialog, "archived", False)),
            })
            if unread:
                item["unread_count"] = unread
            msg = getattr(dialog, "message", None)
            if msg is not None:
                item["last_message"] = _tg_account_msg_out(msg)
            chats.append(item)
            if len(chats) >= limit:
                break
        return {"chats": chats, "count": len(chats)}

    return _tg_account_authorized(c, run)


def telegram_account_read_messages(args, c):
    chat = str(args.get("chat") or "").strip()
    if not chat:
        raise ToolFailure("Укажи чат: @username, ссылку, телефон или ID из list_chats")
    limit = clamp_int(args.get("limit"), 20, 1, 50)
    search = str(args.get("search") or "").strip()

    async def run(client):
        entity = await _tg_account_resolve(client, chat)
        messages = await client.get_messages(entity, limit=limit, search=search or None)
        return {
            "chat": _tg_account_chat_info(entity),
            "messages": [_tg_account_msg_out(msg) for msg in (messages or [])],
            "search": search or None,
        }

    return _tg_account_authorized(c, run)


def telegram_account_search_messages(args, c):
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolFailure("Укажи поисковый запрос")
    chat = str(args.get("chat") or "").strip()
    limit = clamp_int(args.get("limit"), 20, 1, 30)

    async def run(client):
        if chat:
            entity = await _tg_account_resolve(client, chat)
            messages = await client.get_messages(entity, limit=limit, search=query)
            return {
                "query": query,
                "chat": _tg_account_chat_info(entity),
                "messages": [_tg_account_msg_out(msg) for msg in (messages or [])],
            }
        _TelegramClient, _errors, functions, _utils, _StringSession, types = _tg_account_telethon()
        res = await client(functions.messages.SearchGlobalRequest(
            q=query, filter=types.InputMessagesFilterEmpty(),
            min_date=None, max_date=None, offset_rate=0,
            offset_peer=types.InputPeerEmpty(), offset_id=0, limit=limit,
        ))
        chats_by_id = {getattr(item, "id", None): item for item in (getattr(res, "chats", None) or [])}
        users_by_id = {getattr(item, "id", None): item for item in (getattr(res, "users", None) or [])}
        out = []
        for msg in getattr(res, "messages", None) or []:
            item = _tg_account_msg_out(msg)
            peer = getattr(msg, "peer_id", None)
            entity = None
            if peer is not None:
                if getattr(peer, "user_id", None):
                    entity = users_by_id.get(peer.user_id)
                elif getattr(peer, "chat_id", None):
                    entity = chats_by_id.get(peer.chat_id)
                elif getattr(peer, "channel_id", None):
                    entity = chats_by_id.get(peer.channel_id)
            if entity is not None:
                item["chat"] = _tg_account_chat_info(entity)
            out.append(item)
        return {"query": query, "messages": out, "count": len(out)}

    return _tg_account_authorized(c, run)


def telegram_account_send(args, c):
    chat = str(args.get("chat") or "").strip()
    if not chat:
        raise ToolFailure("Укажи чат: @username, ссылку, телефон или ID из list_chats")
    text = str(args.get("text") or "")
    if not text.strip():
        raise ToolFailure("Укажи текст сообщения")
    reply_to = args.get("reply_to")
    if reply_to is not None and str(reply_to).strip() != "":
        try:
            reply_to = int(reply_to)
        except (TypeError, ValueError):
            raise ToolFailure("reply_to должен быть числом — ID сообщения из read_messages") from None
    else:
        reply_to = None

    async def run(client):
        entity = await _tg_account_resolve(client, chat)
        msg = await client.send_message(entity, text, reply_to=reply_to)
        return {
            "ok": True,
            "chat": _tg_account_chat_info(entity),
            "message": _tg_account_msg_out(msg),
        }

    return _tg_account_authorized(c, run)


def telegram_account_mark_read(args, c):
    chat = str(args.get("chat") or "").strip()
    if not chat:
        raise ToolFailure("Укажи чат: @username, ссылку, телефон или ID из list_chats")

    async def run(client):
        entity = await _tg_account_resolve(client, chat)
        await client.send_read_acknowledge(entity)
        return {"ok": True, "chat": _tg_account_chat_info(entity)}

    return _tg_account_authorized(c, run)


def telegram_account_request_code(args, c):
    _api_id, _api_hash, phone = _tg_account_require_base(c)
    force_sms = bool(args.get("force_sms"))

    async def go():
        client = _tg_account_make_client(c, _tg_account_load_session())
        try:
            await client.connect()
            if await client.is_user_authorized():
                _tg_account_save_session(client)
                _tg_account_clear_pending()
                info = _tg_account_account_info(await client.get_me())
                return {
                    "ok": True, "already": True,
                    "detail": f"Аккаунт уже авторизован: {_tg_account_label(info)}",
                    "account": info,
                }
            sent = await client.send_code_request(phone, force_sms=force_sms)
            _tg_account_save_session(client)
            _tg_account_save_pending({
                "phone": phone,
                "phone_code_hash": getattr(sent, "phone_code_hash", "") or "",
                "needs_password": False,
            })
            stype = type(getattr(sent, "type", None)).__name__ if getattr(sent, "type", None) is not None else ""
            how = {
                "SentCodeTypeApp": "в приложение Telegram",
                "SentCodeTypeSms": "по SMS",
                "SentCodeTypeCall": "звонком",
                "SentCodeTypeFlashCall": "звонком",
                "SentCodeTypeMissedCall": "пропущенным звонком",
                "SentCodeTypeFragmentSms": "через Fragment",
            }.get(stype, "в Telegram")
            return {
                "ok": True, "sent": True, "delivery": stype or "telegram",
                "detail": f"Код отправлен {how}. Введи его в поле «Код из Telegram» и нажми «Войти».",
            }
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    return _tg_account_guard(go())


def telegram_account_sign_in(args, c):
    _api_id, _api_hash, phone = _tg_account_require_base(c)
    code = str(args.get("code") or "").strip()
    password = str(args.get("password") or "")
    pending = _tg_account_load_pending()
    session = _tg_account_load_session()
    if not session or not pending:
        raise ToolFailure("Сначала запроси код входа (request_code), затем подтверди вход.")
    phone_saved = str(pending.get("phone") or phone).strip()
    needs_password = bool(pending.get("needs_password"))
    if needs_password and not password:
        raise ToolFailure(
            "Введи пароль двухэтапной аутентификации в поле «Пароль 2FA» и нажми «Войти»."
        )
    if not needs_password and not code:
        raise ToolFailure("Укажи код из Telegram (поле code)")

    async def go():
        _TelegramClient, errors, _functions, _utils, _StringSession, _types = _tg_account_telethon()
        client = _tg_account_make_client(c, session)
        try:
            await client.connect()
            if await client.is_user_authorized():
                _tg_account_save_session(client)
                _tg_account_clear_pending()
                info = _tg_account_account_info(await client.get_me())
                return {
                    "ok": True, "already": True,
                    "detail": f"Аккаунт уже авторизован: {_tg_account_label(info)}",
                    "account": info,
                }
            if needs_password:
                await client.sign_in(password=password)
            else:
                try:
                    await client.sign_in(
                        phone=phone_saved, code=code,
                        phone_code_hash=pending.get("phone_code_hash") or None,
                    )
                except errors.SessionPasswordNeededError:
                    _tg_account_save_session(client)
                    pending["needs_password"] = True
                    _tg_account_save_pending(pending)
                    if not password:
                        raise ToolFailure(
                            "Включена двухэтапная аутентификация. Введи пароль в поле «Пароль 2FA» "
                            "и нажми «Войти» ещё раз."
                        ) from None
                    await client.sign_in(password=password)
            _tg_account_save_session(client)
            _tg_account_clear_pending()
            info = _tg_account_account_info(await client.get_me())
            return {"ok": True, "detail": f"Вход выполнен: {_tg_account_label(info)}", "account": info}
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    return _tg_account_guard(go())


def telegram_account_reset_session(args, c):
    _tg_account_clear_pending()
    try:
        os.remove(_tg_account_session_path())
    except OSError:
        pass
    return {
        "ok": True,
        "detail": "Локальная сессия Telegram удалена. Теперь можно войти в аккаунт заново.",
    }


def telegram_account_health(c):
    _tg_account_require_base(c)
    session = _tg_account_load_session()
    if not session:
        raise AuthMissing(
            [],
            "Вход не выполнен: нажми «Запросить код» в Мастерской и подтверди вход",
        )

    async def check():
        client = _tg_account_make_client(c, session)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                raise AuthMissing([], "Сессия не авторизована — запроси код и войди заново")
            return _tg_account_account_info(await client.get_me())
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    info = _tg_account_guard(check())
    return "Telegram-аккаунт: " + _tg_account_label(info)


# ── Discord ─────────────────────────────────────────────────────────
DISCORD_BASE = "https://discord.com/api/v10"
_DISCORD_CHANNEL_TYPES = {
    0: "text", 2: "voice", 4: "category", 5: "announcement", 10: "announcement_thread",
    11: "public_thread", 12: "private_thread", 13: "stage", 15: "forum", 16: "media",
}


def _discord(token, method, path, params=None, body=None):
    headers = {
        "Authorization": f"Bot {token}", "User-Agent": "DiscordBot (https://astra.local, 1.0)",
        "Accept": "application/json", "Content-Type": "application/json",
    }
    return request(method, DISCORD_BASE + path, headers=headers, params=params, json_body=body)


def discord_list_guilds(args, c):
    token = require(c, "bot_token", "Токен бота Discord")
    data = _discord(token, "GET", "/users/@me/guilds") or []
    guilds = [{
        "id": g.get("id"), "name": g.get("name"), "icon": g.get("icon"),
        "owner": g.get("owner"), "permissions": g.get("permissions"),
    } for g in data[:clamp_int(args.get("limit"), 50, 1, 100)] if isinstance(g, dict)]
    return {"guilds": guilds}


def discord_list_channels(args, c):
    token = require(c, "bot_token", "Токен бота Discord")
    gid = str(args.get("guild_id") or "").strip()
    if not gid:
        raise ToolFailure("Укажи guild_id")
    data = _discord(token, "GET", f"/guilds/{quote(gid)}/channels") or []
    channels = []
    for ch in data if isinstance(data, list) else []:
        ctype = _DISCORD_CHANNEL_TYPES.get(ch.get("type"), f"type_{ch.get('type')}")
        channels.append({
            "id": ch.get("id"), "name": ch.get("name"), "type": ctype,
            "parent_id": ch.get("parent_id"), "position": ch.get("position"),
            "topic": (ch.get("topic") or "")[:300],
        })
    channels.sort(key=lambda x: (x.get("position") if x.get("position") is not None else 0, str(x.get("name") or "")))
    return {"guild_id": gid, "channels": channels}


def discord_read(args, c):
    token = require(c, "bot_token", "Токен бота Discord")
    cid = str(args.get("channel_id") or "").strip()
    if not cid:
        raise ToolFailure("Укажи channel_id")
    data = _discord(token, "GET", f"/channels/{quote(cid)}/messages", {
        "limit": clamp_int(args.get("limit"), 20, 1, 100),
    }) or []
    out = []
    for m in data if isinstance(data, list) else []:
        a = m.get("author") or {}
        out.append({
            "id": m.get("id"), "author": a.get("global_name") or a.get("username") or a.get("id"),
            "author_id": a.get("id"), "bot": bool(a.get("bot")), "content": m.get("content"),
            "timestamp": m.get("timestamp"), "edited_timestamp": m.get("edited_timestamp"),
            "reply_to": (m.get("message_reference") or {}).get("message_id"),
            "attachments": [x.get("filename") for x in m.get("attachments") or []][:10],
        })
    return {"channel_id": cid, "messages": out}


def discord_send(args, c):
    token = require(c, "bot_token", "Токен бота Discord")
    cid = str(args.get("channel_id") or "").strip()
    content = str(args.get("content") or "")
    if not cid or not content.strip():
        raise ToolFailure("Нужны channel_id и content")
    if len(content) > 2000:
        raise ToolFailure("Discord не принимает сообщения длиннее 2000 символов")
    body = {"content": content}
    if str(args.get("reply_to") or "").strip():
        body["message_reference"] = {"message_id": str(args.get("reply_to")).strip(), "fail_if_not_exists": False}
    data = _discord(token, "POST", f"/channels/{quote(cid)}/messages", body=body) or {}
    return {"ok": True, "id": data.get("id"), "channel_id": data.get("channel_id"), "timestamp": data.get("timestamp")}


def discord_list_members(args, c):
    token = require(c, "bot_token", "Токен бота Discord")
    gid = str(args.get("guild_id") or "").strip()
    if not gid:
        raise ToolFailure("Укажи guild_id")
    data = _discord(token, "GET", f"/guilds/{quote(gid)}/members", {
        "limit": clamp_int(args.get("limit"), 50, 1, 100),
    }) or []
    members = []
    for m in data if isinstance(data, list) else []:
        u = m.get("user") or {}
        members.append({
            "id": u.get("id"), "username": u.get("username"), "global_name": u.get("global_name"),
            "nick": m.get("nick"), "bot": bool(u.get("bot")), "roles": m.get("roles") or [],
            "joined_at": m.get("joined_at"),
        })
    return {"guild_id": gid, "members": members}


def discord_health(c):
    token = require(c, "bot_token", "Токен бота Discord")
    me = _discord(token, "GET", "/users/@me") or {}
    return f"Discord: {me.get('username') or '?'}{('#' + str(me.get('discriminator'))) if me.get('discriminator') not in (None, '0') else ''} · {me.get('id')}"


# ── Discord: личный аккаунт (токен пользователя, не бот) ───────────
_DISCORD_USER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _discord_user_token(c):
    token = str(require(c, "user_token", "Токен аккаунта Discord") or "").strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()
    elif token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        raise ToolFailure("Токен аккаунта Discord пуст — вставь токен пользователя")
    return token


def _discord_user(token, method, path, params=None, body=None):
    headers = {
        "Authorization": token, "User-Agent": _DISCORD_USER_UA,
        "Accept": "application/json", "Content-Type": "application/json",
    }
    try:
        data = request(method, DISCORD_BASE + path, headers=headers,
                       params=params, json_body=body)
    except ApiError as exc:
        if exc.status in (401, 403):
            raise ToolFailure(
                "Discord отклонил токен аккаунта: проверь, что вставлен токен "
                "пользователя (не бота) и что он не просрочен") from None
        raise
    if isinstance(data, dict) and data.get("error") and "code" in data:
        raise ToolFailure(f"Discord: {data.get('error')}")
    return data


def _discord_user_channel(ch):
    ctype = _DISCORD_CHANNEL_TYPES.get(ch.get("type"), f"type_{ch.get('type')}")
    recipients = [{
        "id": u.get("id"), "username": u.get("username"),
        "global_name": u.get("global_name") or u.get("display_name"),
    } for u in (ch.get("recipients") or []) if isinstance(u, dict)]
    return {
        "id": ch.get("id"), "name": ch.get("name"), "type": ctype,
        "parent_id": ch.get("parent_id"), "position": ch.get("position"),
        "topic": (ch.get("topic") or "")[:300],
        "recipients": recipients,
        "last_message_id": ch.get("last_message_id"),
    }


def discord_user_get_me(args, c):
    token = _discord_user_token(c)
    me = _discord_user(token, "GET", "/users/@me") or {}
    if not isinstance(me, dict) or not me.get("id"):
        raise ToolFailure("Discord не вернул данные аккаунта — проверь токен")
    disc = str(me.get("discriminator") or "0")
    return {
        "id": me.get("id"),
        "username": me.get("username"),
        "global_name": me.get("global_name") or me.get("display_name"),
        "discriminator": None if disc == "0" else disc,
        "bot": False,
        "verified": bool(me.get("verified")),
        "mfa_enabled": bool(me.get("mfa_enabled")),
        "avatar": me.get("avatar"),
        "accent_color": me.get("accent_color"),
        "public_flags": me.get("public_flags"),
    }


def discord_user_list_guilds(args, c):
    token = _discord_user_token(c)
    data = _discord_user(token, "GET", "/users/@me/guilds") or []
    guilds = [{
        "id": g.get("id"), "name": g.get("name"), "icon": g.get("icon"),
        "owner": g.get("owner"), "permissions": g.get("permissions"),
        "features": (g.get("features") or [])[:12],
    } for g in data[:clamp_int(args.get("limit"), 50, 1, 100)] if isinstance(g, dict)]
    return {"guilds": guilds}


def discord_user_list_channels(args, c):
    token = _discord_user_token(c)
    gid = str(args.get("guild_id") or "").strip()
    if not gid:
        raise ToolFailure("Укажи guild_id")
    data = _discord_user(token, "GET", f"/guilds/{quote(gid)}/channels") or []
    channels = [_discord_user_channel(ch) for ch in data if isinstance(ch, dict)]
    channels.sort(key=lambda x: (x.get("position") if x.get("position") is not None else 0,
                                 str(x.get("name") or "")))
    return {"guild_id": gid, "channels": channels}


def discord_user_read(args, c):
    token = _discord_user_token(c)
    cid = str(args.get("channel_id") or "").strip()
    if not cid:
        raise ToolFailure("Укажи channel_id")
    data = _discord_user(token, "GET", f"/channels/{quote(cid)}/messages", {
        "limit": clamp_int(args.get("limit"), 20, 1, 100),
    }) or []
    out = []
    for m in data if isinstance(data, list) else []:
        a = m.get("author") or {}
        out.append({
            "id": m.get("id"), "author": a.get("global_name") or a.get("username") or a.get("id"),
            "author_id": a.get("id"), "bot": bool(a.get("bot")), "content": m.get("content"),
            "timestamp": m.get("timestamp"), "edited_timestamp": m.get("edited_timestamp"),
            "reply_to": (m.get("message_reference") or {}).get("message_id"),
            "attachments": [x.get("filename") for x in m.get("attachments") or []][:10],
        })
    return {"channel_id": cid, "messages": out}


def _discord_user_send(token, args):
    cid = str(args.get("channel_id") or "").strip()
    content = str(args.get("content") or "")
    if not cid or not content.strip():
        raise ToolFailure("Нужны channel_id и content")
    if len(content) > 2000:
        raise ToolFailure("Discord не принимает сообщения длиннее 2000 символов")
    body = {"content": content}
    if str(args.get("reply_to") or "").strip():
        body["message_reference"] = {
            "message_id": str(args.get("reply_to")).strip(),
            "fail_if_not_exists": False,
        }
    data = _discord_user(token, "POST", f"/channels/{quote(cid)}/messages",
                         body=body) or {}
    if not isinstance(data, dict) or not data.get("id"):
        raise ToolFailure("Discord не подтвердил отправку сообщения")
    return {"ok": True, "id": data.get("id"),
            "channel_id": data.get("channel_id") or cid,
            "timestamp": data.get("timestamp")}


def discord_user_send_message(args, c):
    return _discord_user_send(_discord_user_token(c), args)


def discord_user_send_dm(args, c):
    return _discord_user_send(_discord_user_token(c), args)


def discord_user_list_members(args, c):
    token = _discord_user_token(c)
    gid = str(args.get("guild_id") or "").strip()
    if not gid:
        raise ToolFailure("Укажи guild_id")
    data = _discord_user(token, "GET", f"/guilds/{quote(gid)}/members", {
        "limit": clamp_int(args.get("limit"), 50, 1, 100),
    }) or []
    members = []
    for m in data if isinstance(data, list) else []:
        u = m.get("user") or {}
        members.append({
            "id": u.get("id"), "username": u.get("username"),
            "global_name": u.get("global_name"), "nick": m.get("nick"),
            "bot": bool(u.get("bot")), "roles": m.get("roles") or [],
            "joined_at": m.get("joined_at"),
        })
    return {"guild_id": gid, "members": members}


def discord_user_list_dms(args, c):
    token = _discord_user_token(c)
    data = _discord_user(token, "GET", "/users/@me/channels") or []
    out = []
    for ch in data if isinstance(data, list) else []:
        if not isinstance(ch, dict) or ch.get("type") not in (1, 3):
            continue
        item = _discord_user_channel(ch)
        rec = item.get("recipients") or []
        if not item.get("name"):
            item["name"] = (", ".join(r.get("global_name") or r.get("username") or ""
                                      for r in rec).strip(", ")
                            or "Личный чат")
        item["type"] = "group_dm" if ch.get("type") == 3 else "dm"
        out.append(item)
    return {"dms": out[:clamp_int(args.get("limit"), 50, 1, 100)]}


def discord_user_health(c):
    me = discord_user_get_me({}, c)
    label = str(me.get("global_name") or me.get("username") or "?")
    disc = str(me.get("discriminator") or "")
    if disc and disc != "0":
        label += f"#{disc}"
    return f"Discord-аккаунт: {label} · {me.get('id')}"


# ── Twitch ──────────────────────────────────────────────────────────
TWITCH_BASE = "https://api.twitch.tv/helix"


def _twitch_headers(c):
    token = twitch_token(c)
    cid = require(c, "client_id", "Client ID")
    return {"Client-Id": cid, "Authorization": f"Bearer {token}", "Accept": "application/json"}


def _twitch_get(path, params, c):
    return request("GET", TWITCH_BASE + path, headers=_twitch_headers(c), params=params) or {}


def twitch_check_channels(args, c):
    raw = listify(args.get("logins"))
    logins = []
    for item in raw:
        login = str(item or "").strip().lower().replace("https://www.twitch.tv/", "").strip("/")
        if login and login not in logins:
            logins.append(login[:40])
    if not logins:
        raise ToolFailure("Укажи хотя бы один логин канала")
    logins = logins[:20]
    users = _twitch_get("/users", {"login": logins}, c).get("data") or []
    streams = _twitch_get("/streams", {"user_login": logins, "first": 100}, c).get("data") or []
    by_login = {str(u.get("login") or "").lower(): u for u in users}
    by_stream = {}
    for s in streams:
        by_stream[str(s.get("user_login") or "").lower()] = s
        by_stream[str(s.get("user_id") or "")] = s
    out = []
    for login in logins:
        user = by_login.get(login) or {}
        stream = by_stream.get(login) or (by_stream.get(str(user.get("id"))) if user else None)
        out.append({
            "login": login, "exists": bool(user), "display_name": user.get("display_name"),
            "live": bool(stream), "title": (stream or {}).get("title"),
            "game": (stream or {}).get("game_name"), "viewers": (stream or {}).get("viewer_count"),
            "started_at": (stream or {}).get("started_at"), "language": (stream or {}).get("language"),
            "url": f"https://www.twitch.tv/{login}" if user else None,
        })
    return {"channels": out}


def _twitch_stream_item(s):
    return {
        "user_login": s.get("user_login"), "user_name": s.get("user_name"),
        "title": s.get("title"), "game": s.get("game_name"), "game_id": s.get("game_id"),
        "viewers": s.get("viewer_count"), "language": s.get("language"),
        "started_at": s.get("started_at"), "url": f"https://www.twitch.tv/{s.get('user_login')}",
    }


def twitch_top_streams(args, c):
    params = {"first": clamp_int(args.get("limit"), 5, 1, 20)}
    lang = str(args.get("language") or "").strip()
    if lang:
        params["language"] = lang
    category = str(args.get("category") or "").strip()
    if category:
        found = _twitch_get("/games", {"name": category}, c).get("data") or []
        if not found:
            found = _twitch_get("/search/categories", {"query": category, "first": 1}, c).get("data") or []
        if not found:
            raise ToolFailure(f"Категория Twitch не найдена: {category}")
        params["game_id"] = found[0].get("id")
    streams = _twitch_get("/streams", params, c).get("data") or []
    return {"category": category or None, "streams": [_twitch_stream_item(s) for s in streams]}


def twitch_search_categories(args, c):
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи название игры или категории")
    data = _twitch_get("/search/categories", {"query": q, "first": clamp_int(args.get("limit"), 5, 1, 20)}, c)
    return {"categories": [{
        "id": g.get("id"), "name": g.get("name"), "box_art_url": g.get("box_art_url"),
    } for g in data.get("data") or []]}


def twitch_health(c):
    data = _twitch_get("/users", {"login": ["twitch"]}, c)
    if not data.get("data"):
        raise ToolFailure("Twitch не вернул пользователя twitch — проверь ключи")
    return "Twitch Helix API: Client ID и Secret работают"


# ── Spotify ─────────────────────────────────────────────────────────
SPOTIFY_BASE = "https://api.spotify.com/v1"


def _sp(token, method, path, params=None, body=None, raw=False):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    return request(method, SPOTIFY_BASE + path, headers=headers, params=params, json_body=body, raw=raw)


def spotify_search(args, c):
    token = spotify_token(c)
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи, что искать")
    typ = str(args.get("type") or "track").lower()
    if typ not in ("track", "artist", "album", "playlist"):
        typ = "track"
    data = _sp(token, "GET", "/search", {
        "q": q, "type": typ, "limit": clamp_int(args.get("limit"), 5, 1, 10), "market": "from_token",
    }) or {}
    items = []
    for it in ((data.get(typ + "s") or {}).get("items") or []):
        if not isinstance(it, dict):
            continue
        base = {"id": it.get("id"), "name": it.get("name"), "url": (it.get("external_urls") or {}).get("spotify")}
        if typ == "track":
            base.update({"artists": [a.get("name") for a in it.get("artists") or []],
                         "album": (it.get("album") or {}).get("name"),
                         "duration_ms": it.get("duration_ms"), "preview_url": it.get("preview_url")})
        elif typ == "artist":
            base.update({"genres": it.get("genres") or [], "followers": (it.get("followers") or {}).get("total"),
                         "image": (it.get("images") or [{}])[0].get("url") if it.get("images") else None})
        elif typ == "album":
            base.update({"artists": [a.get("name") for a in it.get("artists") or []],
                         "release_date": it.get("release_date"), "total_tracks": it.get("total_tracks")})
        else:
            base.update({"owner": (it.get("owner") or {}).get("display_name"),
                         "total_tracks": (it.get("tracks") or {}).get("total")})
        items.append(base)
    return {"query": q, "type": typ, "items": items}


def spotify_playlists(args, c):
    token = spotify_token(c)
    data = _sp(token, "GET", "/me/playlists", {"limit": clamp_int(args.get("limit"), 20, 1, 50)}) or {}
    raw_items = data.get("items") if isinstance(data, dict) else None
    if raw_items is None:
        raw_items = data.get("playlists") or [] if isinstance(data, dict) else []
    out = []
    for pl in raw_items:
        if not isinstance(pl, dict):
            continue
        out.append({
            "id": pl.get("id"), "name": pl.get("name"),
            "owner": (pl.get("owner") or {}).get("display_name"),
            "total_tracks": (pl.get("tracks") or {}).get("total"),
            "public": pl.get("public"), "collaborative": pl.get("collaborative"),
            "url": (pl.get("external_urls") or {}).get("spotify"),
        })
    return {"playlists": out}


def spotify_playback(args, c):
    token = spotify_token(c)
    action = str(args.get("action") or "status").lower()
    if action not in ("status", "play", "pause", "next", "previous"):
        action = "status"
    if action == "status":
        data = _sp(token, "GET", "/me/player") or {}
        if not isinstance(data, dict) or not data:
            return {"active": False, "detail": "Нет активного устройства воспроизведения Spotify"}
        item = data.get("item") or {}
        artists = [a.get("name") for a in item.get("artists") or []] if item else []
        return {
            "active": True, "is_playing": bool(data.get("is_playing")),
            "track": item.get("name") if item else (data.get("currently_playing_type") or "неизвестно"),
            "artists": artists, "album": (item.get("album") or {}).get("name") if item else None,
            "progress_ms": data.get("progress_ms"), "duration_ms": item.get("duration_ms") if item else None,
            "device": (data.get("device") or {}).get("name"),
            "volume_percent": (data.get("device") or {}).get("volume_percent"),
            "shuffle": data.get("shuffle_state"), "repeat": data.get("repeat_state"),
            "url": ((item.get("external_urls") or {}).get("spotify")) if item else None,
        }
    if action == "play":
        _sp(token, "PUT", "/me/player/play")
    elif action == "pause":
        _sp(token, "PUT", "/me/player/pause")
    elif action == "next":
        _sp(token, "POST", "/me/player/next")
    else:
        _sp(token, "POST", "/me/player/previous")
    return {"ok": True, "action": action}


def spotify_health(c):
    token = spotify_token(c)
    me = _sp(token, "GET", "/me") or {}
    return f"Spotify: {me.get('display_name') or me.get('id') or 'аккаунт'} · тариф {me.get('product') or '?'}"


# ── WhatsApp Cloud API ──────────────────────────────────────────────
WA_BASE = "https://graph.facebook.com/v21.0"


def _wa(token, method, path, params=None, body=None):
    return request(method, WA_BASE + path, headers={"Authorization": f"Bearer {token}"}, params=params, json_body=body)


def _wa_pid(c):
    return require(c, "phone_number_id", "Phone number ID")


def _wa_to(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if not (7 <= len(digits) <= 15):
        raise ToolFailure("Номер WhatsApp должен содержать 7–15 цифр в международном формате (без +)")
    return digits


def _wa_parse_sent(data):
    data = data if isinstance(data, dict) else {}
    msgs = data.get("messages") or []
    contacts = data.get("contacts") or []
    return {
        "ok": True, "message_id": (msgs[0] or {}).get("id") if msgs else None,
        "wa_id": (contacts[0] or {}).get("wa_id") if contacts else None,
        "input": (contacts[0] or {}).get("input") if contacts else None,
    }


def whatsapp_send(args, c):
    token = require(c, "access_token", "Токен Meta WhatsApp Cloud API")
    pid = _wa_pid(c)
    to = _wa_to(args.get("to"))
    text = str(args.get("text") or "")
    if not text.strip():
        raise ToolFailure("Укажи текст сообщения")
    if len(text) > 4096:
        raise ToolFailure("Текст WhatsApp длиннее 4096 символов")
    data = _wa(token, "POST", f"/{quote(pid)}/messages", body={
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
        "type": "text", "text": {"body": text, "preview_url": bool(args.get("preview_url"))},
    }) or {}
    return _wa_parse_sent(data)


def whatsapp_template(args, c):
    token = require(c, "access_token", "Токен Meta WhatsApp Cloud API")
    pid = _wa_pid(c)
    to = _wa_to(args.get("to"))
    name = str(args.get("template_name") or "").strip()
    lang = str(args.get("language_code") or "ru").strip() or "ru"
    if not name:
        raise ToolFailure("Укажи имя шаблона")
    template = {"name": name, "language": {"code": lang}}
    params = [str(x) for x in (args.get("body_params") or []) if str(x) != ""]
    if params:
        template["components"] = [{
            "type": "body", "parameters": [{"type": "text", "text": p[:1000]} for p in params[:10]],
        }]
    data = _wa(token, "POST", f"/{quote(pid)}/messages", body={
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
        "type": "template", "template": template,
    }) or {}
    return _wa_parse_sent(data)


def whatsapp_phone_info(args, c):
    token = require(c, "access_token", "Токен Meta WhatsApp Cloud API")
    pid = _wa_pid(c)
    data = _wa(token, "GET", f"/{quote(pid)}", {
        "fields": "display_phone_number,verified_name,quality_rating,platform_type",
    }) or {}
    return {k: data.get(k) for k in ("id", "display_phone_number", "verified_name", "quality_rating", "platform_type")}


def whatsapp_list_templates(args, c):
    token = require(c, "access_token", "Токен Meta WhatsApp Cloud API")
    pid = _wa_pid(c)
    waba = str(c.get("business_account_id") or "").strip()
    if not waba:
        raise AuthMissing(["business_account_id"], "Для списка шаблонов укажи WhatsApp Business Account ID")
    data = _wa(token, "GET", f"/{quote(waba)}/message_templates", {
        "limit": clamp_int(args.get("limit"), 20, 1, 50),
        "fields": "name,status,language,category,components",
    }) or {}
    return {"templates": [{
        "name": t.get("name"), "status": t.get("status"), "language": t.get("language"),
        "category": t.get("category"), "components": [c0.get("type") for c0 in t.get("components") or []],
    } for t in data.get("data") or []]}


def whatsapp_health(c):
    info = whatsapp_phone_info({}, c)
    return f"WhatsApp: {info.get('display_phone_number') or 'номер'} · {info.get('verified_name') or 'аккаунт'}"


# ── Reddit ─────────────────────────────────────────────────────────
def _rd_headers(c):
    token = reddit_token(c)
    ua = str(c.get("user_agent") or "astra-mcp/1.0").strip() or "astra-mcp/1.0"
    return {"Authorization": f"Bearer {token}", "User-Agent": ua, "Accept": "application/json"}


def _rd_post(d):
    permalink = str(d.get("permalink") or "")
    return {
        "id": d.get("id"), "title": d.get("title"), "author": d.get("author"),
        "subreddit": d.get("subreddit"), "score": d.get("score"),
        "upvote_ratio": d.get("upvote_ratio"), "comments": d.get("num_comments"),
        "created_utc": d.get("created_utc"), "url": d.get("url"),
        "permalink": "https://www.reddit.com" + permalink if permalink.startswith("/") else permalink,
        "selftext": str(d.get("selftext") or "")[:1200], "is_self": d.get("is_self"),
    }


def reddit_posts(args, c):
    sub = str(args.get("subreddit") or "popular").strip().lstrip("/")
    if sub.lower().startswith("r/"):
        sub = sub[2:]
    if not re.match(r"^[A-Za-z0-9_]+$", sub):
        sub = "popular"
    sort = str(args.get("sort") or "hot").lower()
    if sort not in ("hot", "new", "top", "rising"):
        sort = "hot"
    data = request("GET", f"https://oauth.reddit.com/r/{sub}/{sort}", headers=_rd_headers(c), params={
        "limit": clamp_int(args.get("limit"), 10, 1, 25), "raw_json": 1,
    }) or {}
    children = ((data.get("data") or {}).get("children") or []) if isinstance(data, dict) else []
    return {"subreddit": sub, "sort": sort,
            "posts": [_rd_post(ch.get("data") or {}) for ch in children if ch.get("kind") == "t3"]}


def reddit_search(args, c):
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи поисковый запрос")
    sub = str(args.get("subreddit") or "").strip().lstrip("/")
    if sub.lower().startswith("r/"):
        sub = sub[2:]
    if sub and not re.match(r"^[A-Za-z0-9_]+$", sub):
        sub = ""
    sort = str(args.get("sort") or "relevance").lower()
    if sort not in ("relevance", "hot", "top", "new", "comments"):
        sort = "relevance"
    path = f"/r/{sub}/search" if sub else "/search"
    params = {"q": q, "limit": clamp_int(args.get("limit"), 10, 1, 25), "sort": sort, "raw_json": 1}
    if sub:
        params["restrict_sr"] = 1
    data = request("GET", "https://oauth.reddit.com" + path, headers=_rd_headers(c), params=params) or {}
    children = ((data.get("data") or {}).get("children") or []) if isinstance(data, dict) else []
    return {"query": q, "subreddit": sub or None, "sort": sort,
            "posts": [_rd_post(ch.get("data") or {}) for ch in children if ch.get("kind") == "t3"]}


def reddit_comments(args, c):
    pid = str(args.get("post_id") or "").strip().replace("t3_", "")
    if not pid:
        raise ToolFailure("Укажи post_id")
    data = request("GET", f"https://oauth.reddit.com/comments/{quote(pid)}", headers=_rd_headers(c), params={
        "limit": clamp_int(args.get("limit"), 20, 1, 50), "raw_json": 1, "sort": "top",
    }) or []
    if not isinstance(data, list) or not data:
        return {"post_id": pid, "comments": []}
    post_children = ((data[0] or {}).get("data") or {}).get("children") or []
    post = _rd_post((post_children[0] or {}).get("data") or {}) if post_children else {"id": pid}
    out = []

    def walk(children, depth=0):
        if depth > 5 or len(out) >= 60:
            return
        for ch in children or []:
            if len(out) >= 60 or ch.get("kind") != "t1":
                continue
            d = ch.get("data") or {}
            out.append({
                "id": d.get("id"), "author": d.get("author"), "score": d.get("score"),
                "body": str(d.get("body") or "")[:1500], "depth": depth,
                "created_utc": d.get("created_utc"),
            })
            replies = ((d.get("replies") or {}).get("data") or {}).get("children") if isinstance(d.get("replies"), dict) else []
            walk(replies, depth + 1)

    comments_listing = ((data[1] or {}).get("data") or {}).get("children") if len(data) > 1 else []
    walk(comments_listing)
    return {"post": post, "comments": out}


def _rd_write(args, path, form, c):
    token = str((c or {}).get("access_token") or "").strip()
    if not token:
        raise AuthMissing(["access_token"], "Для ответов и голосов в Reddit нужен user OAuth access_token (client_credentials не может писать)")
    ua = str(c.get("user_agent") or "astra-mcp/1.0").strip() or "astra-mcp/1.0"
    data = request("POST", "https://oauth.reddit.com" + path, headers={
        "Authorization": f"Bearer {token}", "User-Agent": ua,
    }, form=form) or {}
    if isinstance(data, dict):
        errors = (data.get("json") or {}).get("errors") or data.get("errors")
        if errors:
            raise ToolFailure(f"Reddit API: {errors}")
    return data


def reddit_comment(args, c):
    parent = str(args.get("parent_id") or "").strip()
    text = str(args.get("text") or "")
    if not parent or not text.strip():
        raise ToolFailure("Нужны parent_id и text")
    if not re.match(r"^t[13]_[A-Za-z0-9]+$", parent):
        raise ToolFailure("parent_id должен быть вида t3_<пост> или t1_<комментарий>")
    data = _rd_write(args, "/api/comment", {"api_type": "json", "parent_id": parent, "text": text}, c)
    things = (((data.get("json") or {}).get("data") or {}).get("things") or []) if isinstance(data, dict) else []
    first = (things[0] or {}).get("data") or {} if things else {}
    return {"ok": True, "id": first.get("id"), "permalink": ("https://www.reddit.com" + first.get("permalink")) if first.get("permalink") else None}


def reddit_vote(args, c):
    ident = str(args.get("id") or "").strip()
    if not re.match(r"^t[13]_[A-Za-z0-9]+$", ident):
        raise ToolFailure("id должен быть вида t3_<пост> или t1_<комментарий>")
    try:
        direction = int(args.get("direction"))
    except (TypeError, ValueError):
        raise ToolFailure("direction должен быть -1, 0 или 1") from None
    if direction not in (-1, 0, 1):
        raise ToolFailure("direction должен быть -1, 0 или 1")
    _rd_write(args, "/api/vote", {"id": ident, "dir": direction}, c)
    return {"ok": True, "id": ident, "direction": direction}


def reddit_health(c):
    data = request("GET", "https://oauth.reddit.com/r/pics/hot", headers=_rd_headers(c), params={
        "limit": 1, "raw_json": 1,
    }) or {}
    posts = ((data.get("data") or {}).get("children") or []) if isinstance(data, dict) else []
    return f"Reddit API отвечает · пример поста: {((posts[0] or {}).get('data') or {}).get('title', '—')[:80]}" if posts else "Reddit API отвечает"


# ── ВКонтакте ──────────────────────────────────────────────────────
VK_BASE = "https://api.vk.com/method"


def _vk(c, method, params=None):
    token = require(c, "access_token", "Access token VK")
    form = {"access_token": token, "v": "5.199"}
    for key, val in (params or {}).items():
        if val is not None and val != "":
            form[key] = val
    data = request("POST", f"{VK_BASE}/{method}", form=form) or {}
    if not isinstance(data, dict):
        raise ToolFailure("VK API вернул неожиданный ответ")
    if data.get("error"):
        err = data["error"] or {}
        raise ToolFailure(f"VK API {err.get('error_code', '?')}: {err.get('error_msg') or 'ошибка'}")
    return data.get("response")


def _vk_items(response):
    if isinstance(response, list):
        return response
    if isinstance(response, dict):
        if isinstance(response.get("items"), list):
            return response["items"]
        if isinstance(response.get("profiles"), list) and isinstance(response.get("groups"), list):
            return response["profiles"] + response["groups"]
    return []


def vk_posts(args, c):
    params = {"count": clamp_int(args.get("count"), 10, 1, 30), "filter": "all"}
    owner = str(args.get("owner_id") or "").strip()
    if owner:
        params["owner_id"] = owner
    response = _vk(c, "wall.get", params) or {}
    items = response.get("items") if isinstance(response, dict) else _vk_items(response)
    posts = []
    for p in items or []:
        oid = p.get("owner_id") or owner
        posts.append({
            "id": p.get("id"), "owner_id": oid, "from_id": p.get("from_id"), "date": p.get("date"),
            "text": str(p.get("text") or "")[:2000],
            "likes": (p.get("likes") or {}).get("count"), "comments": (p.get("comments") or {}).get("count"),
            "reposts": (p.get("reposts") or {}).get("count"),
            "url": f"https://vk.com/wall{oid}_{p.get('id')}",
        })
    return {"count": (response or {}).get("count") if isinstance(response, dict) else len(posts), "posts": posts}


def vk_conversations(args, c):
    response = _vk(c, "messages.getConversations", {
        "count": clamp_int(args.get("count"), 20, 1, 20), "extended": 1, "fields": "photo_100",
    }) or {}
    items = response.get("items") if isinstance(response, dict) else []
    out = []
    for item in items or []:
        conv = item.get("conversation") or {}
        peer = conv.get("peer") or {}
        last = item.get("last_message") or conv.get("last_message") or {}
        out.append({
            "peer_id": peer.get("id"), "type": peer.get("type"), "unread": conv.get("unread_count", 0),
            "last_text": str(last.get("text") or "")[:500], "last_date": last.get("date"),
            "last_from_id": last.get("from_id"), "last_out": last.get("out"),
        })
    return {"conversations": out}


def vk_read(args, c):
    peer = str(args.get("peer_id") or "").strip()
    if not peer:
        raise ToolFailure("Укажи peer_id")
    response = _vk(c, "messages.getHistory", {
        "peer_id": peer, "count": clamp_int(args.get("count"), 20, 1, 50),
    }) or {}
    items = response.get("items") if isinstance(response, dict) else []
    msgs = []
    for m in items or []:
        msgs.append({
            "id": m.get("id"), "from_id": m.get("from_id"), "date": m.get("date"),
            "text": str(m.get("text") or "")[:2000], "out": bool(m.get("out")),
            "read_state": m.get("read_state"),
            "attachments": [a.get("type") for a in m.get("attachments") or []],
        })
    return {"peer_id": peer, "messages": msgs}


def vk_send(args, c):
    peer = str(args.get("peer_id") or "").strip()
    message = str(args.get("message") or "")
    if not peer or not message.strip():
        raise ToolFailure("Нужны peer_id и message")
    response = _vk(c, "messages.send", {"peer_id": peer, "message": message, "random_id": 0})
    return {"ok": True, "peer_id": peer, "message_id": response if isinstance(response, int) else None}


def vk_search_communities(args, c):
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи запрос")
    response = _vk(c, "groups.search", {"q": q, "count": clamp_int(args.get("count"), 10, 1, 20)}) or {}
    groups = []
    for g in _vk_items(response):
        if g.get("type") == "group" or "members_count" in g:
            groups.append({
                "id": g.get("id"), "name": g.get("name"), "screen_name": g.get("screen_name"),
                "members_count": g.get("members_count"), "photo": g.get("photo_200") or g.get("photo_100"),
                "url": f"https://vk.com/{g.get('screen_name') or ('club' + str(g.get('id')))}",
            })
    return {"groups": groups}


def vk_friends(args, c):
    response = _vk(c, "friends.get", {
        "count": clamp_int(args.get("count"), 20, 1, 50), "fields": "nickname,photo_100,online",
    }) or {}
    out = []
    for f in _vk_items(response):
        out.append({
            "id": f.get("id"), "name": " ".join(x for x in (f.get("first_name"), f.get("last_name")) if x),
            "nickname": f.get("nickname"), "online": bool(f.get("online")),
            "url": f"https://vk.com/id{f.get('id')}",
        })
    return {"friends": out}


def vk_health(c):
    response = _vk(c, "users.get", {"fields": "screen_name"})
    users = _vk_items(response)
    if not users:
        raise ToolFailure("VK API не вернул пользователя")
    u = users[0]
    name = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or str(u.get("id"))
    return f"ВКонтакте: {name} · токен работает"


# ── Steam ───────────────────────────────────────────────────────────
STEAM_BASE = "https://api.steampowered.com"


def _steam_get(path, params, c):
    key = require(c, "api_key", "Steam Web API key")
    p = dict(params or {})
    p["key"] = key
    return request("GET", STEAM_BASE + path, params=p) or {}


def _steam_id(args, c):
    raw = str(args.get("steam_id") or (c or {}).get("steam_id") or "").strip()
    if not re.match(r"^\d{17}$", raw):
        raise ToolFailure("Нужен SteamID64 из 17 цифр (поля steam_id или настройки сервиса)")
    return raw


def steam_summary(args, c):
    sid = _steam_id(args, c)
    data = _steam_get("/ISteamUser/GetPlayerSummaries/v2/", {"steamids": sid}, c) or {}
    players = ((data.get("response") or {}).get("players") or [])
    if not players:
        raise ToolFailure("Steam не нашёл профиль по SteamID64")
    p = players[0]
    return {
        "steamid": p.get("steamid"), "persona_name": p.get("personaname"),
        "profile_url": p.get("profileurl"), "avatar": p.get("avatarfull"),
        "persona_state": p.get("personastate"), "visibility": p.get("communityvisibilitystate"),
        "last_logoff": p.get("lastlogoff"), "game": p.get("gameextrainfo"),
        "country": p.get("loccountrycode"),
    }


def steam_games(args, c):
    sid = _steam_id(args, c)
    data = _steam_get("/IPlayerService/GetOwnedGames/v1/", {
        "steamid": sid, "include_appinfo": 1, "include_played_free_games": 1,
    }, c) or {}
    response = data.get("response") or {}
    games = response.get("games") or []
    if not games and response.get("game_count") in (None, 0):
        raise ToolFailure("Steam не вернул игры: профиль скрыт или ключ/SteamID указаны неверно")
    sort = str(args.get("sort") or "playtime")
    if sort == "name":
        games.sort(key=lambda g: str(g.get("name") or "").lower())
    else:
        games.sort(key=lambda g: int(g.get("playtime_forever") or 0), reverse=True)
    limit = clamp_int(args.get("limit"), 20, 1, 100)
    out = [{
        "appid": g.get("appid"), "name": g.get("name"),
        "playtime_minutes": g.get("playtime_forever"),
        "playtime_hours": round(int(g.get("playtime_forever") or 0) / 60, 1),
        "playtime_2weeks_hours": round(int(g.get("playtime_2weeks") or 0) / 60, 1),
    } for g in games[:limit]]
    return {"total_games": response.get("game_count", len(games)), "sort": sort, "games": out}


def steam_recent(args, c):
    sid = _steam_id(args, c)
    data = _steam_get("/IPlayerService/GetRecentlyPlayedGames/v1/", {
        "steamid": sid, "count": clamp_int(args.get("limit"), 10, 1, 20),
    }, c) or {}
    response = data.get("response") or {}
    games = [{
        "appid": g.get("appid"), "name": g.get("name"),
        "playtime_2weeks_hours": round(int(g.get("playtime_2weeks") or 0) / 60, 1),
        "playtime_total_hours": round(int(g.get("playtime_forever") or 0) / 60, 1),
    } for g in response.get("games") or []]
    return {"total_recent": response.get("total_count", len(games)), "games": games}


def steam_health(c):
    info = steam_summary({}, c)
    return f"Steam: {info.get('persona_name') or info.get('steamid')} · ключ и профиль работают"


# ── OBS Studio ─────────────────────────────────────────────────────
def _obs_auth(password, salt, challenge):
    secret = base64.b64encode(hashlib.sha256((password + salt).encode("utf-8")).digest()).decode("ascii")
    return base64.b64encode(hashlib.sha256((challenge + secret).encode("utf-8")).digest()).decode("ascii")


def _obs_connect(c, timeout=8.0):
    from mcp_ws import WSClient
    url = require(c, "ws_url", "Адрес OBS WebSocket")
    password = str(c.get("password") or "")
    ws = WSClient(url, timeout=timeout)
    try:
        hello = None
        for _ in range(8):
            msg = ws.recv_json()
            if msg.get("op") == 0:
                hello = msg.get("d") or {}
                break
        if hello is None:
            raise ToolFailure("OBS WebSocket не прислал приветствие")
        ident = {"rpcVersion": hello.get("rpcVersion", 1), "clientName": "astra-mcp"}
        auth_info = hello.get("authentication")
        if auth_info:
            if not password.strip():
                raise AuthMissing(["password"], "Нужна авторизация OBS WebSocket: укажи пароль")
            ident["authentication"] = _obs_auth(password, str(auth_info.get("salt") or ""),
                                                 str(auth_info.get("challenge") or ""))
        ws.send_json({"op": 1, "d": ident})
        for _ in range(30):
            msg = ws.recv_json()
            op = msg.get("op")
            if op == 2:
                return ws, hello
            if op in (3, 4):
                raise ToolFailure("OBS отклонил Identify: неверный пароль или версия WebSocket")
            # op=5 — события, пропускаем до Identified
        raise ToolFailure("OBS не подтвердил подключение (нет Identified)")
    except Exception:
        ws.close()
        raise


def _obs_request(ws, request_type, request_data=None):
    rid = os.urandom(8).hex()
    ws.send_json({"op": 6, "d": {
        "requestType": request_type, "requestId": rid, "requestData": request_data or {},
    }})
    for _ in range(80):
        msg = ws.recv_json()
        if msg.get("op") != 7:
            continue
        d = msg.get("d") or {}
        if d.get("requestId") != rid:
            continue
        status = d.get("requestStatus") or {}
        if not status.get("result"):
            raise ToolFailure(f"OBS: {status.get('comment') or ('код ' + str(status.get('code')))}")
        return d.get("responseData") or {}
    raise ToolFailure("OBS не ответил на запрос")


def obs_list_scenes(args, c):
    ws, _ = _obs_connect(c)
    try:
        data = _obs_request(ws, "GetSceneList")
        scenes = sorted(data.get("scenes") or [], key=lambda s: s.get("sceneIndex", 0), reverse=True)
        return {"current": data.get("currentProgramSceneName"),
                "scenes": [s.get("sceneName") for s in scenes]}
    finally:
        ws.close()


def obs_set_scene(args, c):
    name = str(args.get("scene_name") or "").strip()
    if not name:
        raise ToolFailure("Укажи название сцены")
    ws, _ = _obs_connect(c)
    try:
        _obs_request(ws, "SetCurrentProgramScene", {"sceneName": name})
        return {"ok": True, "current": name}
    finally:
        ws.close()


def obs_set_mute(args, c):
    name = str(args.get("input_name") or "").strip()
    if not name:
        raise ToolFailure("Укажи название источника звука")
    muted = bool(args.get("muted"))
    ws, _ = _obs_connect(c)
    try:
        _obs_request(ws, "SetInputMute", {"inputName": name, "inputMuted": muted})
        return {"ok": True, "input": name, "muted": muted}
    finally:
        ws.close()


def _obs_status_request(ws, kind):
    if kind == "recording":
        d = _obs_request(ws, "GetRecordStatus")
        return {"recording": bool(d.get("outputActive")), "paused": bool(d.get("outputPaused")),
                "timecode": d.get("outputTimecode"), "duration_ms": d.get("outputDuration")}
    d = _obs_request(ws, "GetStreamStatus")
    return {"streaming": bool(d.get("outputActive")), "reconnecting": bool(d.get("outputReconnecting")),
            "timecode": d.get("outputTimecode"), "duration_ms": d.get("outputDuration"),
            "congestion": d.get("outputCongestion"), "skipped_frames": d.get("outputSkippedFrames")}


def obs_recording(args, c):
    action = str(args.get("action") or "status").lower()
    if action not in ("start", "stop", "status"):
        action = "status"
    ws, _ = _obs_connect(c)
    try:
        if action == "start":
            _obs_request(ws, "StartRecord")
        elif action == "stop":
            _obs_request(ws, "StopRecord")
        status = _obs_status_request(ws, "recording")
        return {"ok": True, "action": action, **status}
    finally:
        ws.close()


def obs_stream(args, c):
    action = str(args.get("action") or "status").lower()
    if action not in ("start", "stop", "status"):
        action = "status"
    ws, _ = _obs_connect(c)
    try:
        if action == "start":
            _obs_request(ws, "StartStream")
        elif action == "stop":
            _obs_request(ws, "StopStream")
        status = _obs_status_request(ws, "stream")
        return {"ok": True, "action": action, **status}
    finally:
        ws.close()


def obs_health(c):
    ws, _ = _obs_connect(c)
    try:
        data = _obs_request(ws, "GetVersion")
        return f"OBS Studio {data.get('obsVersion') or '?'} · WebSocket {data.get('obsWebSocketVersion') or '?'}"
    finally:
        ws.close()


HANDLERS = {
    "dropbox": {
        "search_files": dropbox_search, "list_folder": dropbox_list_folder,
        "read_file": dropbox_read_file, "upload_file": dropbox_upload_file,
        "shared_links": dropbox_shared_links,
    },
    "telegram": {
        "read_messages": telegram_read, "send_message": telegram_send, "get_chat": telegram_get_chat,
    },
    "telegramuser": {
        "get_me": telegram_account_get_me, "list_chats": telegram_account_list_chats,
        "read_messages": telegram_account_read_messages,
        "search_messages": telegram_account_search_messages,
        "send_message": telegram_account_send, "mark_read": telegram_account_mark_read,
        "request_code": telegram_account_request_code, "sign_in": telegram_account_sign_in,
        "reset_session": telegram_account_reset_session,
    },
    "discord": {
        "list_guilds": discord_list_guilds, "list_channels": discord_list_channels,
        "read_messages": discord_read, "send_message": discord_send, "list_members": discord_list_members,
    },
    "discorduser": {
        "get_me": discord_user_get_me, "list_guilds": discord_user_list_guilds,
        "list_channels": discord_user_list_channels, "read_messages": discord_user_read,
        "send_message": discord_user_send_message, "list_members": discord_user_list_members,
        "list_dms": discord_user_list_dms, "send_dm": discord_user_send_dm,
    },
    "twitch": {
        "check_channels": twitch_check_channels, "get_top_streams": twitch_top_streams,
        "search_categories": twitch_search_categories,
    },
    "spotify": {
        "search": spotify_search, "list_playlists": spotify_playlists, "playback": spotify_playback,
    },
    "whatsapp": {
        "send_message": whatsapp_send, "send_template": whatsapp_template,
        "get_phone_info": whatsapp_phone_info, "list_templates": whatsapp_list_templates,
    },
    "reddit": {
        "get_posts": reddit_posts, "search_posts": reddit_search, "get_comments": reddit_comments,
        "post_comment": reddit_comment, "vote": reddit_vote,
    },
    "vk": {
        "get_wall_posts": vk_posts, "list_conversations": vk_conversations, "read_messages": vk_read,
        "send_message": vk_send, "search_communities": vk_search_communities, "get_friends": vk_friends,
    },
    "steam": {
        "get_player_summary": steam_summary, "list_games": steam_games, "get_recent_games": steam_recent,
    },
    "obsstudio": {
        "list_scenes": obs_list_scenes, "set_scene": obs_set_scene, "set_source_mute": obs_set_mute,
        "control_recording": obs_recording, "control_stream": obs_stream,
    },
}

HEALTH = {
    "dropbox": dropbox_health, "telegram": telegram_health,
    "telegramuser": telegram_account_health, "discord": discord_health,
    "discorduser": discord_user_health,
    "twitch": twitch_health, "spotify": spotify_health, "whatsapp": whatsapp_health,
    "reddit": reddit_health, "vk": vk_health, "steam": steam_health, "obsstudio": obs_health,
}
