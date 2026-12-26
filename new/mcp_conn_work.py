"""Рабочие сервисы: Notion, GitHub, Slack, Todoist, Figma, Home Assistant, Obsidian, Википедия."""
from __future__ import annotations

import os
import re
from pathlib import Path

from mcp_http import (
    ApiError, ToolFailure, clamp_int, listify, quote, request, require, truncate_text,
)


# ── Notion ───────────────────────────────────────────────────────────
NOTION_BASE = "https://api.notion.com/v1"


def _notion(token, method, path, params=None, body=None):
    headers = {
        "Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28",
        "Content-Type": "application/json",
    }
    return request(method, NOTION_BASE + path, headers=headers, params=params, json_body=body) or {}


def _rich_plain(rich):
    out = []
    for item in rich or []:
        if not isinstance(item, dict):
            continue
        out.append(str(item.get("plain_text") or (item.get("text") or {}).get("content") or ""))
    return "".join(out)


def _notion_title(obj):
    if not isinstance(obj, dict):
        return ""
    if obj.get("object") == "database":
        return _rich_plain(obj.get("title"))
    for prop in (obj.get("properties") or {}).values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            return _rich_plain(prop.get("title"))
    return str(obj.get("title") or "")


def _prop_value(prop):
    if not isinstance(prop, dict):
        return None
    t = prop.get("type")
    if t in ("title", "rich_text"):
        return _rich_plain(prop.get(t))
    if t == "select":
        return (prop.get("select") or {}).get("name")
    if t == "multi_select":
        return [x.get("name") for x in prop.get("multi_select") or []]
    if t == "date":
        d = prop.get("date") or {}
        return {"start": d.get("start"), "end": d.get("end")} if d else None
    if t == "number":
        return prop.get("number")
    if t == "checkbox":
        return prop.get("checkbox")
    if t == "url":
        return prop.get("url")
    if t == "email":
        return prop.get("email")
    if t == "phone_number":
        return prop.get("phone_number")
    if t == "people":
        return [p.get("name") or p.get("id") for p in prop.get("people") or []]
    if t == "status":
        return (prop.get("status") or {}).get("name")
    if t == "formula":
        f = prop.get("formula") or {}
        return f.get(f.get("type")) if f.get("type") else None
    if t == "relation":
        return [x.get("id") for x in prop.get("relation") or []]
    raw = prop.get(t)
    return str(raw)[:300] if raw is not None else None


def _notion_row(page):
    props = {name: _prop_value(prop) for name, prop in (page.get("properties") or {}).items()}
    return {"id": page.get("id"), "title": _notion_title(page), "url": page.get("url"),
            "last_edited_time": page.get("last_edited_time"), "properties": props}


def _block_text(block):
    t = block.get("type")
    if not t:
        return ""
    data = block.get(t) or {}
    rich = data.get("rich_text")
    if rich is not None:
        text = _rich_plain(rich)
    elif t == "child_database":
        text = str(data.get("title") or "")
    elif t in ("image", "video", "file", "pdf"):
        text = str((data.get("external") or {}).get("url") or (data.get("file") or {}).get("url") or "")
    elif t in ("bookmark", "embed", "link_preview"):
        text = str(data.get("url") or "")
    else:
        text = ""
    return text.strip()


def notion_search(args, c):
    token = require(c, "token", "Integration token")
    query = str(args.get("query") or "").strip()
    body = {"page_size": clamp_int(args.get("limit"), 10, 1, 50)}
    if query:
        body["query"] = query
    data = _notion(token, "POST", "/search", body=body)
    results = []
    for item in data.get("results") or []:
        results.append({
            "object": item.get("object"), "id": item.get("id"), "title": _notion_title(item),
            "url": item.get("url"), "last_edited_time": item.get("last_edited_time"),
        })
    return {"results": results, "has_more": bool(data.get("has_more"))}


def notion_get_page(args, c):
    token = require(c, "token", "Integration token")
    pid = str(args.get("page_id") or "").strip()
    if not pid:
        raise ToolFailure("Укажи page_id")
    page = _notion(token, "GET", f"/pages/{quote(pid)}")
    lines = []
    cursor = None
    for _ in range(4):
        params = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor
        blocks = _notion(token, "GET", f"/blocks/{quote(pid)}/children", params=params)
        for block in blocks.get("results") or []:
            text = _block_text(block)
            if text:
                t = block.get("type")
                prefix = {"heading_1": "# ", "heading_2": "## ", "heading_3": "### ",
                          "bulleted_list_item": "• ", "numbered_list_item": "1. ",
                          "to_do": "[x] " if (block.get("to_do") or {}).get("checked") else "[ ] "}.get(t, "")
                lines.append(prefix + text)
        cursor = blocks.get("next_cursor")
        if not blocks.get("has_more") or not cursor:
            break
    return {**_notion_row(page), "content": "\n".join(lines) or "(страница без текстовых блоков)"}


def notion_create_page(args, c):
    token = require(c, "token", "Integration token")
    parent_id = str(args.get("parent_id") or "").strip()
    title = str(args.get("title") or "").strip()
    if not parent_id or not title:
        raise ToolFailure("Нужны parent_id и title")
    parent_type = str(args.get("parent_type") or "page")
    if parent_type == "database":
        title_prop = str(args.get("title_property") or "Name").strip() or "Name"
        body = {"parent": {"database_id": parent_id},
                "properties": {title_prop: {"title": [{"text": {"content": title[:2000]}}]}}}
    else:
        body = {"parent": {"page_id": parent_id},
                "properties": {"title": {"title": [{"text": {"content": title[:2000]}}]}}}
    content = str(args.get("content") or "").strip()
    if content:
        children = []
        for para in re.split(r"\n\s*\n", content)[:80]:
            para = para.strip()
            if para:
                children.append({"object": "block", "type": "paragraph", "paragraph": {
                    "rich_text": [{"type": "text", "text": {"content": para[:2000]}}]}})
        if children:
            body["children"] = children
    data = _notion(token, "POST", "/pages", body=body)
    return {"ok": True, "id": data.get("id"), "url": data.get("url"), "title": title}


def notion_query_database(args, c):
    token = require(c, "token", "Integration token")
    did = str(args.get("database_id") or "").strip()
    if not did:
        raise ToolFailure("Укажи database_id")
    data = _notion(token, "POST", f"/databases/{quote(did)}/query",
                   body={"page_size": clamp_int(args.get("limit"), 20, 1, 50)})
    rows = [_notion_row(p) for p in data.get("results") or [] if p.get("object") == "page"]
    return {"rows": rows, "has_more": bool(data.get("has_more")), "next_cursor": data.get("next_cursor")}


def notion_health(c):
    token = require(c, "token", "Integration token")
    data = _notion(token, "GET", "/users/me")
    name = data.get("name") or "интеграция"
    typ = data.get("type") or "bot"
    return f"Notion: {name} ({typ})"


# ── GitHub ───────────────────────────────────────────────────────────
GH_BASE = "https://api.github.com"


def _gh(token, method, path, params=None, body=None):
    headers = {
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Astra-MCP/1.0",
    }
    return request(method, GH_BASE + path, headers=headers, params=params, json_body=body)


def gh_search_repos(args, c):
    token = require(c, "token", "GitHub token")
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи поисковый запрос")
    data = _gh(token, "GET", "/search/repositories", {
        "q": q, "per_page": clamp_int(args.get("limit"), 10, 1, 20),
    }) or {}
    repos = [{
        "full_name": r.get("full_name"), "description": r.get("description"),
        "stars": r.get("stargazers_count"), "language": r.get("language"),
        "url": r.get("html_url"), "updated_at": r.get("updated_at"),
        "default_branch": r.get("default_branch"),
    } for r in data.get("items") or []]
    return {"total_count": data.get("total_count"), "repositories": repos}


def gh_get_file(args, c):
    token = require(c, "token", "GitHub token")
    owner, repo = str(args.get("owner") or "").strip(), str(args.get("repo") or "").strip()
    if not owner or not repo:
        raise ToolFailure("Нужны owner и repo")
    path = str(args.get("path") or "").strip().strip("/")
    endpoint = f"/repos/{quote(owner)}/{quote(repo)}/contents"
    if path:
        endpoint += "/" + quote(path, safe="/")
    params = {}
    if str(args.get("ref") or "").strip():
        params["ref"] = str(args.get("ref")).strip()
    data = _gh(token, "GET", endpoint, params=params)
    if isinstance(data, dict) and data.get("__error__"):
        raise ToolFailure(str(data["__error__"]))
    if isinstance(data, list):
        entries = [{
            "name": x.get("name"), "path": x.get("path"), "type": x.get("type"),
            "size": x.get("size"), "sha": x.get("sha"),
        } for x in data]
        return {"kind": "dir", "path": path or "/", "entries": entries}
    if not isinstance(data, dict):
        raise ToolFailure("GitHub вернул неожиданный ответ")
    content = data.get("content")
    result = {"kind": "file", "name": data.get("name"), "path": data.get("path"),
              "size": data.get("size"), "sha": data.get("sha"), "url": data.get("html_url")}
    if data.get("encoding") == "base64" and content:
        try:
            raw = __import__("base64").b64decode(content)
            text = raw.decode("utf-8")
            result["text"] = text[:30000]
            result["truncated"] = len(text) > 30000
        except UnicodeDecodeError:
            result["note"] = "Бинарный файл — текст не показан"
    elif content:
        result["text"] = str(content)[:30000]
    return result


def gh_list_issues(args, c):
    token = require(c, "token", "GitHub token")
    owner, repo = str(args.get("owner") or "").strip(), str(args.get("repo") or "").strip()
    if not owner or not repo:
        raise ToolFailure("Нужны owner и repo")
    state = str(args.get("state") or "open")
    if state not in ("open", "closed", "all"):
        state = "open"
    data = _gh(token, "GET", f"/repos/{quote(owner)}/{quote(repo)}/issues", {
        "state": state, "per_page": clamp_int(args.get("limit"), 10, 1, 30), "sort": "updated",
    }) or []
    items = []
    for it in data if isinstance(data, list) else []:
        items.append({
            "number": it.get("number"), "title": it.get("title"), "state": it.get("state"),
            "user": (it.get("user") or {}).get("login"), "is_pull_request": "pull_request" in it,
            "comments": it.get("comments"), "updated_at": it.get("updated_at"), "url": it.get("html_url"),
        })
    return {"items": items}


def gh_create_issue(args, c):
    token = require(c, "token", "GitHub token")
    owner, repo = str(args.get("owner") or "").strip(), str(args.get("repo") or "").strip()
    title = str(args.get("title") or "").strip()
    if not owner or not repo or not title:
        raise ToolFailure("Нужны owner, repo и title")
    body = {"title": title, "body": str(args.get("body") or "")}
    data = _gh(token, "POST", f"/repos/{quote(owner)}/{quote(repo)}/issues", body=body) or {}
    return {"ok": True, "number": data.get("number"), "url": data.get("html_url"),
            "state": data.get("state"), "title": data.get("title")}


def gh_list_commits(args, c):
    token = require(c, "token", "GitHub token")
    owner, repo = str(args.get("owner") or "").strip(), str(args.get("repo") or "").strip()
    if not owner or not repo:
        raise ToolFailure("Нужны owner и repo")
    params = {"per_page": clamp_int(args.get("limit"), 10, 1, 20)}
    if str(args.get("sha") or "").strip():
        params["sha"] = str(args.get("sha")).strip()
    data = _gh(token, "GET", f"/repos/{quote(owner)}/{quote(repo)}/commits", params=params) or []
    commits = []
    for it in data if isinstance(data, list) else []:
        cm = it.get("commit") or {}
        commits.append({
            "sha": str(it.get("sha") or "")[:10], "message": str(cm.get("message") or "").splitlines()[0],
            "author": (cm.get("author") or {}).get("name"), "date": (cm.get("author") or {}).get("date"),
            "url": it.get("html_url"),
        })
    return {"commits": commits}


def gh_list_releases(args, c):
    token = require(c, "token", "GitHub token")
    owner, repo = str(args.get("owner") or "").strip(), str(args.get("repo") or "").strip()
    if not owner or not repo:
        raise ToolFailure("Нужны owner и repo")
    data = _gh(token, "GET", f"/repos/{quote(owner)}/{quote(repo)}/releases", {
        "per_page": clamp_int(args.get("limit"), 5, 1, 10),
    }) or []
    releases = [{
        "tag": r.get("tag_name"), "name": r.get("name"), "published_at": r.get("published_at"),
        "prerelease": r.get("prerelease"), "url": r.get("html_url"),
    } for r in (data if isinstance(data, list) else [])]
    return {"releases": releases}


def gh_health(c):
    token = require(c, "token", "GitHub token")
    data = _gh(token, "GET", "/rate_limit") or {}
    core = (data.get("resources") or {}).get("core") or data.get("rate") or {}
    return f"GitHub token работает · лимит {core.get('remaining', '?')}/{core.get('limit', '?')}"


# ── Slack ────────────────────────────────────────────────────────────
def _slack(token, method, params=None, body=None, post=False):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if post:
        data = request("POST", "https://slack.com/api/" + method, headers=headers,
                       json_body=body if body is not None else {})
    else:
        data = request("GET", "https://slack.com/api/" + method, headers=headers, params=params)
    if not isinstance(data, dict):
        raise ToolFailure("Slack вернул неожиданный ответ")
    if not data.get("ok"):
        err = data.get("error") or "unknown_error"
        extra = data.get("needed") or data.get("provided") or ""
        raise ToolFailure(f"Slack API: {err}" + (f" ({extra})" if extra else ""))
    return data


def slack_list_channels(args, c):
    token = require(c, "token", "Токен Slack")
    data = _slack(token, "conversations.list", {
        "types": "public_channel,private_channel", "exclude_archived": "true",
        "limit": clamp_int(args.get("limit"), 50, 1, 200),
    })
    channels = [{
        "id": ch.get("id"), "name": ch.get("name"), "is_private": ch.get("is_private"),
        "is_member": ch.get("is_member"), "num_members": ch.get("num_members"),
    } for ch in data.get("channels") or []]
    return {"channels": channels}


def slack_read(args, c):
    token = require(c, "token", "Токен Slack")
    channel = str(args.get("channel_id") or "").strip()
    if not channel:
        raise ToolFailure("Укажи channel_id")
    data = _slack(token, "conversations.history", {
        "channel": channel, "limit": clamp_int(args.get("limit"), 20, 1, 50),
    })
    messages = [{
        "ts": m.get("ts"), "user": m.get("user") or m.get("bot_id"),
        "text": m.get("text"), "thread_ts": m.get("thread_ts"),
        "reply_count": m.get("reply_count"), "subtype": m.get("subtype"),
    } for m in data.get("messages") or []]
    return {"channel_id": channel, "messages": messages, "has_more": data.get("has_more")}


def slack_send(args, c):
    token = require(c, "token", "Токен Slack")
    channel, text = str(args.get("channel") or "").strip(), str(args.get("text") or "")
    if not channel or not text.strip():
        raise ToolFailure("Нужны channel и text")
    body = {"channel": channel, "text": text}
    if str(args.get("thread_ts") or "").strip():
        body["thread_ts"] = str(args.get("thread_ts")).strip()
    data = _slack(token, "chat.postMessage", body=body, post=True)
    return {"ok": True, "channel": data.get("channel"), "ts": data.get("ts"),
            "thread_ts": data.get("message", {}).get("thread_ts")}


def slack_search(args, c):
    token = require(c, "token", "Токен Slack")
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи поисковый запрос")
    data = _slack(token, "search.messages", {
        "query": q, "count": clamp_int(args.get("limit"), 10, 1, 20), "sort": "score",
    })
    messages = (data.get("messages") or {})
    matches = [{
        "text": m.get("text"), "user": m.get("user"), "username": m.get("username"),
        "channel": (m.get("channel") or {}).get("name"), "channel_id": (m.get("channel") or {}).get("id"),
        "ts": m.get("ts"), "permalink": m.get("permalink"),
    } for m in messages.get("matches") or []]
    return {"total": messages.get("total"), "matches": matches}


def slack_health(c):
    token = require(c, "token", "Токен Slack")
    data = _slack(token, "auth.test", post=True, body={})
    return f"Slack: {data.get('team') or 'workspace'} / {data.get('user') or 'бот'}"


# ── Todoist ──────────────────────────────────────────────────────────
def _todoist(token, method, path, params=None, body=None):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    try:
        return request(method, "https://api.todoist.com/api/v1" + path, headers=headers,
                       params=params, json_body=body)
    except ApiError as exc:
        if exc.status in (404, 405, 410):
            return request(method, "https://api.todoist.com/rest/v2" + path, headers=headers,
                           params=params, json_body=body)
        raise


def _todoist_list(data):
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        return data["results"]
    if isinstance(data, list):
        return data
    return []


def _todoist_project(p):
    return {"id": p.get("id"), "name": p.get("name") or p.get("content"),
            "color": p.get("color"), "is_favorite": p.get("is_favorite"),
            "is_inbox_project": p.get("is_inbox_project")}


def _todoist_task(t):
    due = t.get("due")
    if isinstance(due, dict):
        due = due.get("string") or due.get("date")
    return {
        "id": t.get("id"), "content": t.get("content"), "description": t.get("description"),
        "project_id": t.get("project_id") or t.get("projectId"),
        "priority": t.get("priority"), "due": due, "labels": t.get("labels"),
        "is_completed": t.get("is_completed", t.get("checked")), "url": t.get("url"),
    }


def todoist_list_projects(args, c):
    token = require(c, "token", "API token Todoist")
    data = _todoist(token, "GET", "/projects")
    return {"projects": [_todoist_project(p) for p in _todoist_list(data)]}


def todoist_list_tasks(args, c):
    token = require(c, "token", "API token Todoist")
    params = {"limit": clamp_int(args.get("limit"), 50, 1, 100)}
    if str(args.get("project_id") or "").strip():
        params["project_id"] = str(args.get("project_id")).strip()
    data = _todoist(token, "GET", "/tasks", params=params)
    return {"tasks": [_todoist_task(t) for t in _todoist_list(data)]}


def todoist_create(args, c):
    token = require(c, "token", "API token Todoist")
    content = str(args.get("content") or "").strip()
    if not content:
        raise ToolFailure("Укажи content задачи")
    body = {"content": content}
    for key in ("description", "project_id", "due_string"):
        val = str(args.get(key) or "").strip()
        if val:
            body[key] = val
    try:
        if args.get("priority") is not None:
            pr = int(args.get("priority"))
            if 1 <= pr <= 4:
                body["priority"] = pr
    except (TypeError, ValueError):
        pass
    data = _todoist(token, "POST", "/tasks", body=body) or {}
    return {"ok": True, **_todoist_task(data)}


def todoist_close(args, c):
    token = require(c, "token", "API token Todoist")
    tid = str(args.get("task_id") or "").strip()
    if not tid:
        raise ToolFailure("Укажи task_id")
    _todoist(token, "POST", f"/tasks/{quote(tid)}/close")
    return {"ok": True, "task_id": tid}


def todoist_health(c):
    token = require(c, "token", "API token Todoist")
    data = _todoist(token, "GET", "/projects")
    projects = _todoist_list(data)
    return f"Todoist: проектов {len(projects)} · токен работает"


# ── Figma ────────────────────────────────────────────────────────────
FIGMA_BASE = "https://api.figma.com"


def _figma(token, method, path, body=None):
    headers = {"X-Figma-Token": token, "Accept": "application/json"}
    return request(method, FIGMA_BASE + path, headers=headers, json_body=body)


def _figma_frame(node, page_name=None, path=None):
    box = node.get("absoluteBoundingBox") or node.get("size") or {}
    return {
        "id": node.get("id"), "name": node.get("name"), "type": node.get("type"),
        "page": page_name, "path": "/".join((path or []) + [str(node.get("name") or "?")]),
        "x": box.get("x"), "y": box.get("y"), "width": box.get("width"), "height": box.get("height"),
    }


def figma_get_file(args, c):
    token = require(c, "token", "Figma token")
    key = str(args.get("file_key") or "").strip()
    if not key:
        raise ToolFailure("Укажи file_key")
    data = _figma(token, "GET", f"/v1/files/{quote(key)}", ) or {}
    doc = data.get("document") or {}
    pages = []
    for page in doc.get("children") or []:
        frames = []
        for child in page.get("children") or []:
            if child.get("type") in ("FRAME", "SECTION", "COMPONENT", "COMPONENT_SET"):
                frames.append(_figma_frame(child, page.get("name"), [page.get("name") or "?"]))
        pages.append({"id": page.get("id"), "name": page.get("name"), "frames": frames[:80]})
    return {"name": data.get("name"), "key": key, "version": data.get("version"),
            "lastModified": data.get("lastModified"), "editorType": data.get("editorType"),
            "thumbnailUrl": data.get("thumbnailUrl"), "pages": pages}


def figma_list_frames(args, c):
    token = require(c, "token", "Figma token")
    key = str(args.get("file_key") or "").strip()
    if not key:
        raise ToolFailure("Укажи file_key")
    data = _figma(token, "GET", f"/v1/files/{quote(key)}", ) or {}
    frames = []
    truncated = False

    def walk(node, page_name, path, depth):
        nonlocal truncated
        if truncated or depth > 12 or not isinstance(node, dict):
            return
        typ = node.get("type")
        if typ in ("FRAME", "COMPONENT", "COMPONENT_SET", "SECTION"):
            if len(frames) >= 150:
                truncated = True
                return
            frames.append(_figma_frame(node, page_name, path))
        for child in node.get("children") or []:
            walk(child, page_name, path + [str(node.get("name") or "?")], depth + 1)

    doc = data.get("document") or {}
    for page in doc.get("children") or []:
        walk(page, page.get("name"), [], 0)
    return {"name": data.get("name"), "key": key, "frames": frames, "truncated": truncated}


def figma_comments(args, c):
    token = require(c, "token", "Figma token")
    key = str(args.get("file_key") or "").strip()
    if not key:
        raise ToolFailure("Укажи file_key")
    data = _figma(token, "GET", f"/v1/files/{quote(key)}/comments") or {}
    comments = [{
        "id": cm.get("id"), "message": cm.get("message"),
        "user": (cm.get("user") or {}).get("handle"), "created_at": cm.get("created_at"),
        "resolved_at": cm.get("resolved_at"), "parent_id": cm.get("parent_id"),
    } for cm in data.get("comments") or []]
    return {"file_key": key, "comments": comments}


def figma_post_comment(args, c):
    token = require(c, "token", "Figma token")
    key = str(args.get("file_key") or "").strip()
    message = str(args.get("message") or "").strip()
    node_id = str(args.get("node_id") or "").strip()
    if not key or not message:
        raise ToolFailure("Нужны file_key и message")
    meta = {"node_id": node_id, "node_offset": {"x": 0, "y": 0}} if node_id else {"x": 0, "y": 0}
    data = _figma(token, "POST", f"/v1/files/{quote(key)}/comments", body={
        "message": message, "client_meta": meta,
    }) or {}
    return {"ok": True, "id": data.get("id"), "message": data.get("message")}


def figma_health(c):
    token = require(c, "token", "Figma token")
    data = _figma(token, "GET", "/v1/me") or {}
    return f"Figma: {data.get('handle') or data.get('email') or 'аккаунт подключён'}"


# ── Home Assistant ───────────────────────────────────────────────────
def _ha_base(c):
    base = require(c, "base_url", "Адрес Home Assistant").rstrip("/")
    if not re.match(r"^https?://", base):
        base = "http://" + base
    return base


def _ha_req(c, method, path, body=None, raw=False):
    base = _ha_base(c).rstrip("/")
    token = require(c, "token", "Токен Home Assistant")
    return request(method, base + path, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
    }, json_body=body, raw=raw)


def ha_list_states(args, c):
    data = _ha_req(c, "GET", "/api/states") or []
    domain = str(args.get("domain") or "").strip().lower()
    limit = clamp_int(args.get("limit"), 50, 1, 200)
    states = []
    total = 0
    for st in data if isinstance(data, list) else []:
        eid = str(st.get("entity_id") or "")
        if domain and not eid.startswith(domain + "."):
            continue
        total += 1
        if len(states) < limit:
            attrs = st.get("attributes") or {}
            states.append({
                "entity_id": eid, "state": st.get("state"),
                "name": attrs.get("friendly_name"), "unit": attrs.get("unit_of_measurement"),
                "device_class": attrs.get("device_class"),
                "last_changed": st.get("last_changed"),
            })
    return {"total": total, "states": states, "truncated": total > len(states)}


def ha_get_state(args, c):
    eid = str(args.get("entity_id") or "").strip()
    if not eid:
        raise ToolFailure("Укажи entity_id")
    st = _ha_req(c, "GET", f"/api/states/{quote(eid)}") or {}
    return {"entity_id": st.get("entity_id"), "state": st.get("state"),
            "attributes": st.get("attributes") or {}, "last_changed": st.get("last_changed"),
            "last_updated": st.get("last_updated")}


def ha_call_service(args, c):
    domain = str(args.get("domain") or "").strip()
    service = str(args.get("service") or "").strip()
    if not domain or not service:
        raise ToolFailure("Нужны domain и service")
    body = args.get("data") if isinstance(args.get("data"), dict) else {}
    body = dict(body)
    if str(args.get("entity_id") or "").strip():
        body["entity_id"] = str(args.get("entity_id")).strip()
    data = _ha_req(c, "POST", f"/api/services/{quote(domain)}/{quote(service)}", body=body)
    changed = []
    if isinstance(data, list):
        changed = [{"entity_id": x.get("entity_id"), "state": x.get("state")} for x in data[:20]]
    return {"ok": True, "domain": domain, "service": service,
            "changed": changed, "response": data if isinstance(data, dict) else None}


def ha_health(c):
    data = _ha_req(c, "GET", "/api/config") or {}
    return f"Home Assistant: {data.get('location_name') or 'дом'} · версия {data.get('version') or '?'}"


# ── Obsidian ─────────────────────────────────────────────────────────
def _vault(c):
    raw = require(c, "vault_path", "Путь к хранилищу Obsidian")
    root = Path(os.path.expanduser(raw)).resolve()
    if not root.exists() or not root.is_dir():
        raise ToolFailure(f"Хранилище Obsidian не найдено: {root}")
    return root


def _note_rel(raw, must_have_suffix=True, add_suffix=True):
    rel = str(raw or "").strip().replace("\\", "/")
    if rel.startswith("/"):
        rel = rel.lstrip("/")
    if not rel:
        raise ToolFailure("Укажи путь заметки внутри хранилища")
    parts = Path(rel).parts
    if any(p == ".." for p in parts):
        raise ToolFailure("Путь не может выходить за пределы хранилища")
    if not rel.lower().endswith(".md"):
        if must_have_suffix and not add_suffix:
            raise ToolFailure("Заметка должна быть файлом .md")
        rel += ".md"
    return rel


def _note_target(root, rel):
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        raise ToolFailure("Путь выходит за пределы хранилища")
    return target


def _iter_notes(root, max_files=4000):
    count = 0
    for path in root.rglob("*.md"):
        if count >= max_files:
            break
        rel_parts = path.relative_to(root).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        if not path.is_file():
            continue
        count += 1
        yield path, "/".join(rel_parts)


def obsidian_search(args, c):
    root = _vault(c)
    query = str(args.get("query") or "").strip()
    limit = clamp_int(args.get("limit"), 10, 1, 20)
    q = query.lower()
    matches = []
    for path, rel in _iter_notes(root):
        try:
            if not q:
                matches.append((path.stat().st_mtime, {"path": rel, "title": path.stem, "snippet": ""}))
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        hay = (rel + "\n" + text).lower()
        pos = hay.find(q)
        if pos < 0:
            continue
        snippet = ""
        if pos < len(text) + len(rel):
            idx = max(0, min(len(text), pos - 60))
            snippet = " ".join(text[idx:idx + 180].split())
        matches.append((path.stat().st_mtime, {"path": rel, "title": path.stem, "snippet": snippet}))
        if len(matches) >= limit * 5:
            break
    matches.sort(key=lambda item: item[0], reverse=True)
    return {"query": query, "notes": [m[1] for m in matches[:limit]]}


def obsidian_read(args, c):
    root = _vault(c)
    rel = _note_rel(args.get("path"), must_have_suffix=True, add_suffix=True)
    target = _note_target(root, rel)
    if not target.exists() or not target.is_file():
        raise ToolFailure(f"Заметка не найдена: {rel}")
    if target.stat().st_size > 2_000_000:
        raise ToolFailure("Заметка слишком большая (>2 МБ)")
    text = target.read_text(encoding="utf-8", errors="replace")
    limited, truncated = truncate_text(text, 50000)
    return {"path": rel, "title": target.stem, "size": target.stat().st_size,
            "content": limited, "truncated": truncated}


def obsidian_create(args, c):
    root = _vault(c)
    rel = _note_rel(args.get("path"), must_have_suffix=True, add_suffix=True)
    target = _note_target(root, rel)
    content = str(args.get("content") or "")
    if target.exists() and not args.get("overwrite"):
        raise ToolFailure(f"Заметка уже существует: {rel}. Передай overwrite=true, чтобы перезаписать")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".tmp-{os.urandom(4).hex()}")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)
    return {"ok": True, "path": rel, "size": len(content.encode("utf-8"))}


def obsidian_links_tags(args, c):
    root = _vault(c)
    limit = clamp_int(args.get("limit"), 50, 1, 100)
    note_path = str(args.get("note_path") or "").strip()
    targets = []
    if note_path:
        rel = _note_rel(note_path)
        target = _note_target(root, rel)
        if not target.exists():
            raise ToolFailure(f"Заметка не найдена: {rel}")
        targets.append((target, rel))
    else:
        for path, rel in _iter_notes(root, max_files=limit):
            targets.append((path, rel))
    link_re = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
    tag_re = re.compile(r"(?<![\w#])#([A-Za-zА-Яа-яЁё0-9_][A-Za-zА-Яа-яЁё0-9_/-]*)")
    notes, all_tags, all_links = [], set(), set()
    for path, rel in targets[:limit]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        links = sorted(set(m.strip() for m in link_re.findall(text) if m.strip()))[:80]
        tags = sorted(set(tag_re.findall(text)))[:80]
        all_links.update(links)
        all_tags.update(tags)
        notes.append({"path": rel, "links": links, "tags": tags})
    return {"notes": notes, "unique_links": sorted(all_links)[:200],
            "unique_tags": sorted(all_tags)[:200]}


def obsidian_health(c):
    root = _vault(c)
    return f"Хранилище Obsidian доступно: {root}"


# ── Википедия ────────────────────────────────────────────────────────
WIKI_UA = "AstraMCP/1.0 (local personal assistant)"
_WIKI_LANG_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z]{2,8})?$")


def _lang(value):
    lang = str(value or "ru").strip().lower()
    return lang if _WIKI_LANG_RE.match(lang) else "ru"


def _strip_html(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(text or ""))).strip()


def wikipedia_search(args, c):
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolFailure("Укажи поисковый запрос")
    lang = _lang(args.get("language"))
    data = request("GET", f"https://{lang}.wikipedia.org/w/api.php", headers={"User-Agent": WIKI_UA}, params={
        "action": "query", "list": "search", "srsearch": q, "srlimit": clamp_int(args.get("limit"), 5, 1, 10),
        "format": "json", "utf8": 1,
    }) or {}
    results = []
    for item in (data.get("query") or {}).get("search") or []:
        results.append({
            "title": item.get("title"), "pageid": item.get("pageid"),
            "snippet": _strip_html(item.get("snippet")), "size": item.get("size"),
            "url": f"https://{lang}.wikipedia.org/wiki/" + quote(str(item.get("title") or "").replace(" ", "_")),
        })
    return {"language": lang, "query": q, "results": results}


def wikipedia_summary(args, c):
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolFailure("Укажи название статьи")
    lang = _lang(args.get("language"))
    data = request("GET", f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'), safe='')}",
                   headers={"User-Agent": WIKI_UA, "Accept": "application/json"}) or {}
    if not data.get("extract"):
        raise ToolFailure("Статья не найдена или у неё нет краткого описания")
    return {
        "title": data.get("title"), "description": data.get("description"),
        "extract": data.get("extract"), "language": lang,
        "url": (data.get("content_urls") or {}).get("desktop", {}).get("page"),
    }


def wikipedia_related(args, c):
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolFailure("Укажи название статьи")
    lang = _lang(args.get("language"))
    data = request("GET", f"https://{lang}.wikipedia.org/w/api.php", headers={"User-Agent": WIKI_UA}, params={
        "action": "query", "titles": title, "prop": "links", "plnamespace": 0,
        "pllimit": clamp_int(args.get("limit"), 10, 1, 20), "redirects": 1, "format": "json", "utf8": 1,
    }) or {}
    pages = (data.get("query") or {}).get("pages") or {}
    links, actual = [], title
    for page in pages.values():
        actual = page.get("title") or title
        links = [l.get("title") for l in page.get("links") or [] if l.get("title")]
    return {"title": actual, "language": lang, "links": links}


def wikipedia_health(c):
    data = request("GET", "https://ru.wikipedia.org/w/api.php", headers={"User-Agent": WIKI_UA}, params={
        "action": "query", "meta": "siteinfo", "siprop": "general", "format": "json",
    }) or {}
    info = (data.get("query") or {}).get("general") or {}
    if not info:
        raise ToolFailure("Википедия не вернула данные")
    return f"Википедия доступна: {info.get('sitename') or 'ru.wikipedia.org'}"


HANDLERS = {
    "notion": {
        "search": notion_search, "get_page": notion_get_page, "create_page": notion_create_page,
        "query_database": notion_query_database,
    },
    "github": {
        "search_repositories": gh_search_repos, "get_file": gh_get_file,
        "list_issues": gh_list_issues, "create_issue": gh_create_issue,
        "list_commits": gh_list_commits, "list_releases": gh_list_releases,
    },
    "slack": {
        "list_channels": slack_list_channels, "read_messages": slack_read,
        "send_message": slack_send, "search_messages": slack_search,
    },
    "todoist": {
        "list_projects": todoist_list_projects, "list_tasks": todoist_list_tasks,
        "create_task": todoist_create, "close_task": todoist_close,
    },
    "figma": {
        "get_file": figma_get_file, "list_frames": figma_list_frames,
        "get_comments": figma_comments, "post_comment": figma_post_comment,
    },
    "homeassistant": {
        "list_states": ha_list_states, "get_state": ha_get_state, "call_service": ha_call_service,
    },
    "obsidian": {
        "search_notes": obsidian_search, "read_note": obsidian_read,
        "create_note": obsidian_create, "list_links_tags": obsidian_links_tags,
    },
    "wikipedia": {
        "search_articles": wikipedia_search, "get_summary": wikipedia_summary,
        "get_related": wikipedia_related,
    },
}

HEALTH = {
    "notion": notion_health, "github": gh_health, "slack": slack_health,
    "todoist": todoist_health, "figma": figma_health, "homeassistant": ha_health,
    "obsidian": obsidian_health, "wikipedia": wikipedia_health,
}
