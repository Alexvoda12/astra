"""Google-сервисы и YouTube: настоящие REST-вызовы."""
from __future__ import annotations

import base64
import json
import os
import re
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from mcp_http import (
    AuthMissing, ToolFailure, bearer, clamp_int, google_token, listify, quote, request, require,
)


def _g_headers(token, extra=None):
    h = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if extra:
        h.update(extra)
    return h


def _iso_z(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_dt(value):
    raw = str(value or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        raise ToolFailure(f"Некорректная дата/время: {value}") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# ── Google Карты ─────────────────────────────────────────────────────
def maps_search_places(args, c):
    key = require(c, "api_key", "API-ключ Google Maps")
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи, что искать (query)")
    limit = clamp_int(args.get("limit"), 5, 1, 10)
    data = request("POST", "https://places.googleapis.com/v1/places:searchText", headers={
        "X-Goog-Api-Key": key,
        "X-Goog-FieldMask": ("places.id,places.displayName,places.formattedAddress,"
                             "places.location,places.rating,places.googleMapsUri"),
    }, json_body={"textQuery": q, "pageSize": limit, "languageCode": "ru"}) or {}
    out = []
    for p in data.get("places") or []:
        loc = p.get("location") or {}
        out.append({
            "id": p.get("id"),
            "name": (p.get("displayName") or {}).get("text"),
            "address": p.get("formattedAddress"),
            "rating": p.get("rating"),
            "lat": loc.get("latitude"),
            "lng": loc.get("longitude"),
            "url": p.get("googleMapsUri"),
        })
    return {"query": q, "places": out}


def maps_get_route(args, c):
    key = require(c, "api_key", "API-ключ Google Maps")
    origin = str(args.get("origin") or "").strip()
    destination = str(args.get("destination") or "").strip()
    if not origin or not destination:
        raise ToolFailure("Нужны origin и destination")
    mode = str(args.get("mode") or "driving").lower()
    if mode not in ("driving", "walking", "bicycling", "transit"):
        mode = "driving"
    body = {
        "origin": {"address": origin},
        "destination": {"address": destination},
        "travelMode": mode.upper(),
        "languageCode": "ru",
        "units": "METRIC",
    }
    data = request("POST", "https://routes.googleapis.com/directions/v2:computeRoutes", headers={
        "X-Goog-Api-Key": key,
        "X-Goog-FieldMask": ("routes.duration,routes.distanceMeters,routes.polyline.encodedPolyline,"
                             "routes.legs.duration,routes.legs.steps.distanceMeters,"
                             "routes.legs.steps.navigationInstruction,routes.legs.steps.travelMode"),
    }, json_body=body) or {}
    routes = data.get("routes") or []
    if not routes:
        raise ToolFailure("Маршрут не найден")
    route = routes[0]
    duration_sec = 0.0
    dur = str(route.get("duration") or "0s")
    m = re.match(r"^([0-9.]+)s$", dur)
    if m:
        duration_sec = float(m.group(1))
    steps = []
    for leg in route.get("legs") or []:
        for step in leg.get("steps") or []:
            nav = step.get("navigationInstruction") or {}
            steps.append({
                "instruction": nav.get("instructions") or nav.get("maneuver"),
                "distance_m": step.get("distanceMeters"),
                "mode": step.get("travelMode"),
            })
    return {
        "origin": origin,
        "destination": destination,
        "mode": mode,
        "distance_km": round((route.get("distanceMeters") or 0) / 1000, 1),
        "duration_min": round(duration_sec / 60, 1),
        "steps": steps[:30],
        "polyline": route.get("polyline", {}).get("encodedPolyline"),
    }


def maps_geocode(args, c):
    key = require(c, "api_key", "API-ключ Google Maps")
    address = str(args.get("address") or "").strip()
    if not address:
        raise ToolFailure("Укажи адрес (address)")
    data = request("GET", "https://maps.googleapis.com/maps/api/geocode/json", params={
        "address": address, "key": key, "language": "ru",
    }) or {}
    if data.get("status") not in ("OK", "ZERO_RESULTS"):
        raise ToolFailure(f"Geocoding API: {data.get('error_message') or data.get('status')}")
    results = []
    for item in (data.get("results") or [])[:5]:
        loc = item.get("geometry", {}).get("location", {})
        results.append({
            "address": item.get("formatted_address"),
            "lat": loc.get("lat"), "lng": loc.get("lng"),
            "place_id": item.get("place_id"),
        })
    return {"query": address, "results": results}


def maps_health(c):
    maps_geocode({"address": "Москва, Красная площадь"}, c)
    return "Google Maps API отвечает"


# ── Gmail ────────────────────────────────────────────────────────────
def _gmail_get(token, path, params=None):
    return request("GET", "https://gmail.googleapis.com/gmail/v1/users/me" + path,
                   headers=_g_headers(token), params=params) or {}


def _headers_map(payload):
    out = {}
    for h in payload.get("headers") or []:
        out[str(h.get("name") or "").lower()] = h.get("value")
    return out


def _b64url_decode(data):
    raw = str(data or "")
    pad = "=" * ((4 - len(raw) % 4) % 4)
    return base64.urlsafe_b64decode((raw + pad).encode("ascii"))


def _decode_part_body(part):
    mime = str(part.get("mimeType") or "").lower()
    data = (part.get("body") or {}).get("data")
    if not data:
        return ""
    try:
        raw = _b64url_decode(data)
        text = raw.decode("utf-8", "replace")
    except Exception:
        return ""
    if mime == "text/html":
        text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        text = re.sub(r"&nbsp;", " ", text)
        return " ".join(text.split())
    return text


def _collect_text(part, out, depth=0):
    if depth > 8 or not isinstance(part, dict):
        return
    mime = str(part.get("mimeType") or "").lower()
    if mime.startswith("text/"):
        body = _decode_part_body(part)
        if body:
            out.setdefault(mime, []).append(body)
        return
    for child in part.get("parts") or []:
        _collect_text(child, out, depth + 1)


def gmail_search(args, c):
    token = google_token(c)
    q = str(args.get("query") or "").strip()
    limit = clamp_int(args.get("limit"), 10, 1, 15)
    listing = _gmail_get(token, "/messages", {"q": q, "maxResults": limit})
    ids = [m.get("id") for m in listing.get("messages") or [] if m.get("id")]
    messages = []
    for mid in ids:
        meta = _gmail_get(token, f"/messages/{quote(mid)}", {
            "format": "metadata", "metadataHeaders": ["From", "To", "Subject", "Date"],
        })
        h = _headers_map(meta.get("payload") or {})
        messages.append({
            "id": mid, "threadId": meta.get("threadId"),
            "from": h.get("from"), "to": h.get("to"), "subject": h.get("subject"),
            "date": h.get("date"), "snippet": meta.get("snippet"),
            "unread": "UNREAD" in (meta.get("labelIds") or []),
        })
    return {"query": q, "total_estimate": listing.get("resultSizeEstimate"), "messages": messages}


def gmail_read(args, c):
    token = google_token(c)
    mid = str(args.get("message_id") or "").strip()
    if not mid:
        raise ToolFailure("Укажи message_id письма")
    data = _gmail_get(token, f"/messages/{quote(mid)}", {"format": "full"})
    payload = data.get("payload") or {}
    headers = _headers_map(payload)
    parts = {}
    _collect_text(payload, parts)
    bodies = parts.get("text/plain") or parts.get("text/html") or []
    body = "\n\n".join(b for b in bodies if b.strip())
    attachments = []

    def walk(part, depth=0):
        if depth > 8 or not isinstance(part, dict):
            return
        fn = part.get("filename")
        if fn:
            attachments.append({"filename": fn, "mimeType": part.get("mimeType"),
                                "size": (part.get("body") or {}).get("size")})
        for child in part.get("parts") or []:
            walk(child, depth + 1)
    walk(payload)
    return {
        "id": mid, "threadId": data.get("threadId"), "from": headers.get("from"),
        "to": headers.get("to"), "cc": headers.get("cc"), "subject": headers.get("subject"),
        "date": headers.get("date"), "snippet": data.get("snippet"),
        "body": body or "(текст не найден)", "attachments": attachments,
        "labels": data.get("labelIds") or [],
    }


def gmail_send(args, c):
    token = google_token(c)
    to = str(args.get("to") or "").strip()
    subject = str(args.get("subject") or "").strip()
    body = str(args.get("body") or "")
    if not to or not subject:
        raise ToolFailure("Нужны поля to и subject")
    msg = EmailMessage()
    msg["To"] = to
    if str(args.get("cc") or "").strip():
        msg["Cc"] = str(args.get("cc")).strip()
    msg["Subject"] = subject
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    sent = request("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                   headers=_g_headers(token), json_body={"raw": raw}) or {}
    return {"ok": True, "id": sent.get("id"), "threadId": sent.get("threadId"),
            "to": to, "subject": subject}


def _gmail_labels(token):
    data = _gmail_get(token, "/labels")
    return data.get("labels") or []


def gmail_list_labels(args, c):
    token = google_token(c)
    out = [{"id": l.get("id"), "name": l.get("name"), "type": l.get("type")}
           for l in _gmail_labels(token)]
    return {"labels": out}


def gmail_modify(args, c):
    token = google_token(c)
    mid = str(args.get("message_id") or "").strip()
    if not mid:
        raise ToolFailure("Укажи message_id")
    labels = _gmail_labels(token)
    by_name = {str(l.get("name") or "").lower(): l.get("id") for l in labels}
    by_id = {str(l.get("id") or "").upper(): l.get("id") for l in labels}

    def resolve(value):
        val = str(value or "").strip()
        if not val:
            return None
        return by_id.get(val.upper()) or by_name.get(val.lower()) or val

    add = [resolve(x) for x in listify(args.get("add_labels"))]
    remove = [resolve(x) for x in listify(args.get("remove_labels"))]
    add = [x for x in add if x]
    remove = [x for x in remove if x]
    if not add and not remove:
        raise ToolFailure("Укажи, какие метки добавить или снять")
    data = request("POST", f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{quote(mid)}/modify",
                   headers=_g_headers(token), json_body={"addLabelIds": add, "removeLabelIds": remove}) or {}
    return {"id": data.get("id"), "labels": data.get("labelIds") or []}


def gmail_health(c):
    token = google_token(c)
    data = _gmail_get(token, "/profile")
    return f"Gmail: {data.get('emailAddress') or 'аккаунт подключён'} · писем {data.get('messagesTotal', '?')}"


# ── Google Календарь ─────────────────────────────────────────────────
CAL_BASE = "https://www.googleapis.com/calendar/v3"


def _cal_req(token, method, path, params=None, body=None):
    return request(method, CAL_BASE + path, headers=_g_headers(token),
                   params=params, json_body=body) or {}


def _event_brief(ev):
    return {
        "id": ev.get("id"), "summary": ev.get("summary") or "(без названия)",
        "start": (ev.get("start") or {}).get("dateTime") or (ev.get("start") or {}).get("date"),
        "end": (ev.get("end") or {}).get("dateTime") or (ev.get("end") or {}).get("date"),
        "location": ev.get("location"), "description": (ev.get("description") or "")[:500],
        "htmlLink": ev.get("htmlLink"), "status": ev.get("status"),
        "meet": ev.get("hangoutLink") or next((
            p.get("uri") for p in (ev.get("conferenceData") or {}).get("entryPoints") or []
            if p.get("entryPointType") == "video"), None),
    }


def cal_list_events(args, c):
    token = google_token(c)
    cal = quote(args.get("calendar_id") or "primary")
    now = datetime.now(timezone.utc)
    time_min = str(args.get("time_min") or "").strip() or _iso_z(now - timedelta(days=1))
    params = {
        "singleEvents": "true", "orderBy": "startTime",
        "maxResults": clamp_int(args.get("limit"), 10, 1, 50),
        "timeMin": time_min, "q": str(args.get("query") or "").strip() or None,
    }
    if str(args.get("time_max") or "").strip():
        params["timeMax"] = str(args.get("time_max")).strip()
    data = _cal_req(token, "GET", f"/calendars/{cal}/events", params=params)
    return {"calendar": args.get("calendar_id") or "primary",
            "events": [_event_brief(ev) for ev in data.get("items") or [] if ev.get("status") != "cancelled"]}


def _cal_time_part(value):
    raw = str(value or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
        return {"date": raw}
    _parse_dt(raw)
    return {"dateTime": raw}


def cal_create_event(args, c):
    token = google_token(c)
    summary = str(args.get("summary") or "").strip()
    start = str(args.get("start") or "").strip()
    end = str(args.get("end") or "").strip()
    if not summary or not start or not end:
        raise ToolFailure("Нужны summary, start и end")
    cal = quote(args.get("calendar_id") or "primary")
    body = {"summary": summary, "start": _cal_time_part(start), "end": _cal_time_part(end)}
    if str(args.get("description") or "").strip():
        body["description"] = str(args.get("description"))
    if str(args.get("location") or "").strip():
        body["location"] = str(args.get("location"))
    params = {}
    if args.get("add_google_meet"):
        params["conferenceDataVersion"] = 1
        body["conferenceData"] = {"createRequest": {
            "requestId": f"astra-{os.urandom(6).hex()}",
            "conferenceSolutionKey": {"type": "hangoutsMeet"},
        }}
    data = _cal_req(token, "POST", f"/calendars/{cal}/events", params=params, body=body)
    return {"ok": True, **_event_brief(data)}


def cal_find_free_time(args, c):
    token = google_token(c)
    t_min = str(args.get("time_min") or "").strip()
    t_max = str(args.get("time_max") or "").strip()
    if not t_min or not t_max:
        raise ToolFailure("Нужны time_min и time_max в ISO 8601")
    d_min, d_max = _parse_dt(t_min), _parse_dt(t_max)
    if d_max <= d_min:
        raise ToolFailure("time_max должна быть позже time_min")
    raw_ids = listify(args.get("calendar_ids")) or ["primary"]
    ids = [str(x) for x in raw_ids][:10]
    data = _cal_req(token, "POST", "/freeBusy", body={
        "timeMin": _iso_z(d_min), "timeMax": _iso_z(d_max),
        "items": [{"id": cid} for cid in ids],
    })
    busy = []
    for cal in (data.get("calendars") or {}).values():
        for b in (cal.get("busy") or []):
            busy.append((_parse_dt(b.get("start")), _parse_dt(b.get("end"))))
        for err in cal.get("errors") or []:
            raise ToolFailure(f"Календарь недоступен: {err.get('reason') or err}")
    busy.sort()
    merged = []
    for b in busy:
        if merged and b[0] <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b[1]))
        else:
            merged.append(b)
    min_slot = timedelta(minutes=clamp_int(args.get("min_slot_minutes"), 30, 15, 480))
    free = []
    cursor = d_min
    for start, end in merged:
        if start - cursor >= min_slot:
            free.append((cursor, start))
        cursor = max(cursor, end)
    if d_max - cursor >= min_slot:
        free.append((cursor, d_max))
    return {
        "busy": [{"start": _iso_z(s), "end": _iso_z(e)} for s, e in merged],
        "free": [{"start": _iso_z(s), "end": _iso_z(e)} for s, e in free],
    }


def cal_health(c):
    token = google_token(c)
    data = _cal_req(token, "GET", "/calendars/primary", params={"fields": "id,summary,timeZone"})
    return f"Google Календарь: {data.get('summary') or data.get('id') or 'доступен'}"


# ── YouTube ──────────────────────────────────────────────────────────
YT_BASE = "https://www.googleapis.com/youtube/v3"


def _yt_get(path, params, c):
    key = require(c, "api_key", "API-ключ YouTube")
    p = dict(params or {})
    p["key"] = key
    return request("GET", YT_BASE + path, params=p) or {}


def yt_search(args, c):
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи поисковый запрос")
    order = str(args.get("order") or "relevance")
    if order not in ("relevance", "date", "viewCount", "rating"):
        order = "relevance"
    data = _yt_get("/search", {
        "part": "snippet", "type": "video", "q": q,
        "maxResults": clamp_int(args.get("limit"), 5, 1, 10),
        "order": order, "regionCode": "RU", "relevanceLanguage": "ru",
    }, c)
    out = []
    for item in data.get("items") or []:
        sn = item.get("snippet") or {}
        vid = (item.get("id") or {}).get("videoId")
        out.append({
            "videoId": vid, "title": sn.get("title"), "channel": sn.get("channelTitle"),
            "publishedAt": sn.get("publishedAt"), "description": (sn.get("description") or "")[:400],
            "url": f"https://www.youtube.com/watch?v={vid}" if vid else None,
        })
    return {"query": q, "videos": out}


def _yt_channel_by_id(cid, c):
    data = _yt_get("/channels", {"part": "snippet,statistics,contentDetails", "id": cid}, c)
    items = data.get("items") or []
    if not items:
        return None
    ch = items[0]
    sn, st = ch.get("snippet") or {}, ch.get("statistics") or {}
    return {
        "id": ch.get("id"), "title": sn.get("title"), "handle": sn.get("customUrl"),
        "description": (sn.get("description") or "")[:500],
        "subscribers": st.get("subscriberCount"), "videos": st.get("videoCount"),
        "views": st.get("viewCount"),
        "url": f"https://www.youtube.com/channel/{ch.get('id')}",
    }


def yt_channel(args, c):
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи название канала или @handle")
    cid = None
    if re.match(r"^UC[\w-]{20,}$", q):
        cid = q
    elif q.startswith("@") and " " not in q:
        data = _yt_get("/channels", {"part": "snippet,statistics,contentDetails", "forHandle": q[1:]}, c)
        if data.get("items"):
            cid = data["items"][0].get("id")
    if not cid:
        data = _yt_get("/search", {"part": "snippet", "type": "channel", "q": q, "maxResults": 1}, c)
        items = data.get("items") or []
        cid = ((items[0].get("id") or {}).get("channelId")) if items else None
    if not cid:
        raise ToolFailure("Канал не найден")
    ch = _yt_channel_by_id(cid, c)
    if not ch:
        raise ToolFailure("Канал не найден")
    return ch


def yt_playlist(args, c):
    pid = str(args.get("playlist_id") or "").strip()
    if not pid:
        raise ToolFailure("Укажи playlist_id")
    meta = _yt_get("/playlists", {"part": "snippet,contentDetails", "id": pid}, c)
    items = meta.get("items") or []
    if not items:
        raise ToolFailure("Плейлист не найден или закрыт")
    title = (items[0].get("snippet") or {}).get("title")
    data = _yt_get("/playlistItems", {
        "part": "snippet,contentDetails", "playlistId": pid,
        "maxResults": clamp_int(args.get("limit"), 10, 1, 25),
    }, c)
    videos = []
    for item in data.get("items") or []:
        sn = item.get("snippet") or {}
        videos.append({
            "videoId": (sn.get("resourceId") or {}).get("videoId"), "title": sn.get("title"),
            "position": sn.get("position"), "channel": sn.get("videoOwnerChannelTitle"),
            "publishedAt": (item.get("contentDetails") or {}).get("videoPublishedAt"),
            "url": f"https://www.youtube.com/watch?v={(sn.get('resourceId') or {}).get('videoId')}",
        })
    return {"playlist": title, "id": pid, "videos": videos}


def yt_video(args, c):
    vid = str(args.get("video_id") or "").strip()
    if not vid:
        raise ToolFailure("Укажи video_id")
    data = _yt_get("/videos", {"part": "snippet,contentDetails,statistics", "id": vid}, c)
    items = data.get("items") or []
    if not items:
        raise ToolFailure("Видео не найдено")
    v = items[0]
    return {
        "id": v.get("id"), "title": (v.get("snippet") or {}).get("title"),
        "channel": (v.get("snippet") or {}).get("channelTitle"),
        "publishedAt": (v.get("snippet") or {}).get("publishedAt"),
        "duration": (v.get("contentDetails") or {}).get("duration"),
        "views": (v.get("statistics") or {}).get("viewCount"),
        "likes": (v.get("statistics") or {}).get("likeCount"),
        "comments": (v.get("statistics") or {}).get("commentCount"),
        "description": ((v.get("snippet") or {}).get("description") or "")[:2000],
        "url": f"https://www.youtube.com/watch?v={v.get('id')}",
    }


def yt_health(c):
    data = _yt_get("/videos", {"part": "id", "id": "dQw4w9WgXcQ"}, c)
    if not data.get("items"):
        return "YouTube API отвечает (проверочное видео не найдено)"
    return "YouTube Data API v3: ключ работает"


# ── Google Таблицы ───────────────────────────────────────────────────
SHEETS_BASE = "https://sheets.googleapis.com/v4/spreadsheets"


def _sheets_values(args, c, method, suffix, params=None, body=None):
    token = google_token(c)
    sid = str(args.get("spreadsheet_id") or "").strip()
    rng = str(args.get("range") or "").strip()
    if not sid or not rng:
        raise ToolFailure("Нужны spreadsheet_id и range")
    url = f"{SHEETS_BASE}/{quote(sid)}/values/{quote(rng)}{suffix}"
    return request(method, url, headers=_g_headers(token), params=params, json_body=body) or {}


def sheets_read(args, c):
    data = _sheets_values(args, c, "GET", "", {"valueRenderOption": "FORMATTED_VALUE"})
    return {"range": data.get("range"), "majorDimension": data.get("majorDimension"),
            "values": data.get("values") or []}


def _validate_rows(args):
    values = args.get("values")
    if not isinstance(values, list) or not all(isinstance(row, list) for row in values):
        raise ToolFailure("values должен быть массивом строк (массив массивов)")
    return values


def sheets_update(args, c):
    values = _validate_rows(args)
    data = _sheets_values(args, c, "PUT", "", {"valueInputOption": "USER_ENTERED"}, {"values": values})
    return {"updatedRange": data.get("updatedRange"), "updatedRows": data.get("updatedRows"),
            "updatedColumns": data.get("updatedColumns"), "updatedCells": data.get("updatedCells")}


def sheets_append(args, c):
    values = _validate_rows(args)
    data = _sheets_values(args, c, "POST", ":append",
                          {"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
                          {"values": values})
    return {"tableRange": data.get("tableRange"), "updates": data.get("updates")}


def sheets_health(c):
    token = google_token(c)
    info = request("GET", "https://oauth2.googleapis.com/tokeninfo", params={"access_token": token}) or {}
    if not info or info.get("error"):
        raise ToolFailure("Google OAuth token не принят")
    return f"Google OAuth token действителен · scopes: {str(info.get('scope') or '')[:200]}"


# ── Google Диск ──────────────────────────────────────────────────────
DRIVE_BASE = "https://www.googleapis.com/drive/v3"


def _drive_req(token, method, path, params=None, **kwargs):
    return request(method, DRIVE_BASE + path, headers=_g_headers(token),
                   params=params, **kwargs)


def _drive_escape(value):
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def drive_search(args, c):
    token = google_token(c)
    q = str(args.get("query") or "").strip()
    clauses = ["trashed = false"]
    if q:
        clauses.append(f"name contains '{_drive_escape(q)}'")
    data = _drive_req(token, "GET", "/files", {
        "q": " and ".join(clauses),
        "pageSize": clamp_int(args.get("limit"), 10, 1, 20),
        "fields": "files(id,name,mimeType,size,modifiedTime,webViewLink,iconLink)",
        "orderBy": "modifiedTime desc",
    }) or {}
    return {"query": q, "files": data.get("files") or []}


def drive_read(args, c):
    token = google_token(c)
    fid = str(args.get("file_id") or "").strip()
    if not fid:
        raise ToolFailure("Укажи file_id")
    max_chars = clamp_int(args.get("max_chars"), 20000, 500, 50000)
    meta = _drive_req(token, "GET", f"/files/{quote(fid)}", {
        "fields": "id,name,mimeType,size",
    }) or {}
    mime = str(meta.get("mimeType") or "")
    name = meta.get("name")
    if mime.startswith("application/vnd.google-apps."):
        export_map = {
            "application/vnd.google-apps.document": "text/plain",
            "application/vnd.google-apps.spreadsheet": "text/csv",
            "application/vnd.google-apps.presentation": "text/plain",
        }
        target = export_map.get(mime)
        if not target:
            raise ToolFailure("Этот тип Google-файла не экспортируется в текст (рисунок/форма/сайт)")
        raw = _drive_req(token, "GET", f"/files/{quote(fid)}/export", params={"mimeType": target}, raw=True) or b""
        text = raw.decode("utf-8", "replace")
        if len(text) > max_chars:
            return {"name": name, "mimeType": mime, "text": text[:max_chars], "truncated": True,
                    "total_chars": len(text)}
        return {"name": name, "mimeType": mime, "text": text, "truncated": False}
    raw = _drive_req(token, "GET", f"/files/{quote(fid)}", params={"alt": "media"}, raw=True) or b""
    try:
        if b"\x00" not in raw[:4096]:
            text = raw.decode("utf-8")
            return {"name": name, "mimeType": mime, "text": text[:max_chars], "truncated": len(text) > max_chars}
    except UnicodeDecodeError:
        pass
    encoded = base64.b64encode(raw[:30000]).decode("ascii")
    return {"name": name, "mimeType": mime, "base64": encoded, "truncated": len(raw) > 30000,
            "size": len(raw)}


def drive_permissions(args, c):
    token = google_token(c)
    fid = str(args.get("file_id") or "").strip()
    if not fid:
        raise ToolFailure("Укажи file_id")
    data = _drive_req(token, "GET", f"/files/{quote(fid)}/permissions", {
        "fields": "permissions(id,type,role,emailAddress,domain,displayName)",
    }) or {}
    return {"file_id": fid, "permissions": data.get("permissions") or []}


def drive_upload(args, c):
    token = google_token(c)
    name = str(args.get("name") or "").strip()
    content = str(args.get("content") or "")
    if not name:
        raise ToolFailure("Укажи имя файла (name)")
    mime = str(args.get("mime_type") or "text/plain")
    meta = {"name": name, "mimeType": mime}
    if str(args.get("parent_id") or "").strip():
        meta["parents"] = [str(args.get("parent_id")).strip()]
    boundary = "astra" + os.urandom(12).hex()
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{json.dumps(meta, ensure_ascii=False)}\r\n"
        f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n{content}\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    data = request("POST", "https://www.googleapis.com/upload/drive/v3/files", headers=_g_headers(
        token, {"Content-Type": f"multipart/related; boundary={boundary}"},
    ), params={"uploadType": "multipart", "fields": "id,name,webViewLink,mimeType,size"},
        data=body) or {}
    return {"ok": True, "id": data.get("id"), "name": data.get("name"),
            "url": data.get("webViewLink"), "mimeType": data.get("mimeType")}


def drive_health(c):
    token = google_token(c)
    data = _drive_req(token, "GET", "/about", {"fields": "user,storageQuota"}) or {}
    quota = data.get("storageQuota") or {}
    used = int(quota.get("usage") or 0)
    limit = int(quota.get("limit") or 0)
    user = (data.get("user") or {}).get("emailAddress") or "аккаунт Google"
    tail = f" · {used / 1e9:.1f} ГБ" + (f" из {limit / 1e9:.0f} ГБ" if limit else "")
    return f"Google Диск: {user}{tail}"


HANDLERS = {
    "googlemaps": {
        "search_places": maps_search_places,
        "get_route": maps_get_route,
        "geocode": maps_geocode,
    },
    "gmail": {
        "search_messages": gmail_search,
        "read_message": gmail_read,
        "send_message": gmail_send,
        "list_labels": gmail_list_labels,
        "modify_message": gmail_modify,
    },
    "googlecalendar": {
        "list_events": cal_list_events,
        "create_event": cal_create_event,
        "find_free_time": cal_find_free_time,
    },
    "youtube": {
        "search_videos": yt_search,
        "get_channel": yt_channel,
        "list_playlist": yt_playlist,
        "get_video": yt_video,
    },
    "googlesheets": {
        "read_range": sheets_read,
        "update_range": sheets_update,
        "append_row": sheets_append,
    },
    "googledrive": {
        "search_files": drive_search,
        "read_file": drive_read,
        "list_permissions": drive_permissions,
        "upload_file": drive_upload,
    },
}

HEALTH = {
    "googlemaps": maps_health,
    "gmail": gmail_health,
    "googlecalendar": cal_health,
    "youtube": yt_health,
    "googlesheets": sheets_health,
    "googledrive": drive_health,
}
