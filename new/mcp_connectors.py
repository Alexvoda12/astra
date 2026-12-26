"""Реестр обработчиков инструментов 26 MCP-сервисов (Telegram Боты, Telegram Аккаунт и Discord Аккаунт — отдельно)."""
from __future__ import annotations

import mcp_conn_google as _google
import mcp_conn_social as _social
import mcp_conn_work as _work
from mcp_catalog import BY_ID, SERVICES
from mcp_http import AuthMissing, ToolFailure


HANDLERS = {}
HEALTH = {}
for _mod in (_google, _work, _social):
    for _sid, _tools in _mod.HANDLERS.items():
        HANDLERS.setdefault(_sid, {}).update(_tools)
    HEALTH.update(_mod.HEALTH)


def _validate_catalog():
    ids = {s["id"] for s in SERVICES}
    assert set(HANDLERS) == ids, f"handlers != catalog: {ids ^ set(HANDLERS)}"
    assert set(HEALTH) == ids, f"health != catalog: {ids ^ set(HEALTH)}"
    for service in SERVICES:
        expected = {t["name"] for t in service["tools"]}
        actual = set(HANDLERS[service["id"]])
        assert expected == actual, f"{service['id']}: {expected ^ actual}"


_validate_catalog()


def required_fields(service_id):
    service = BY_ID.get(service_id)
    if not service:
        return []
    return [f for f in service.get("fields") or [] if f.get("required")]


def missing_required(service_id, creds):
    creds = creds or {}
    missing = []
    for field in required_fields(service_id):
        if not str(creds.get(field["key"]) or "").strip():
            missing.append(field["key"])
    return missing


def call_tool(service_id, tool_name, args, creds):
    service = BY_ID.get(service_id)
    if not service:
        raise ToolFailure(f"Неизвестный MCP-сервис: {service_id}")
    handler = (HANDLERS.get(service_id) or {}).get(tool_name)
    if handler is None:
        raise ToolFailure(f"У сервиса {service['name']} нет инструмента {tool_name}")
    missing = missing_required(service_id, creds)
    if missing:
        labels = [next((f["label"] for f in service["fields"] if f["key"] == k), k) for k in missing]
        raise AuthMissing(missing, "Нужна авторизация: заполни «" + "», «".join(labels) + "»")
    tool = next((t for t in service["tools"] if t["name"] == tool_name), None)
    schema = (tool or {}).get("inputSchema") or {}
    if not isinstance(args, dict):
        raise ToolFailure("Аргументы инструмента должны быть объектом")
    for key in schema.get("required") or []:
        if key not in args or args[key] is None or (isinstance(args[key], str) and not args[key].strip()):
            raise ToolFailure(f"Не хватает обязательного параметра: {key}")
    return handler(args, creds or {})


def health(service_id, creds):
    service = BY_ID.get(service_id)
    if not service:
        return {"ok": False, "status": "error", "detail": f"Неизвестный сервис: {service_id}", "missing": []}
    missing = missing_required(service_id, creds)
    if missing:
        labels = [next((f["label"] for f in service["fields"] if f["key"] == k), k) for k in missing]
        return {"ok": False, "status": "needs_auth", "missing": missing,
                "detail": "Нужна авторизация: " + ", ".join(labels)}
    fn = HEALTH.get(service_id)
    if fn is None:
        return {"ok": False, "status": "error", "detail": "Проверка подключения не реализована", "missing": []}
    try:
        detail = fn(creds or {})
        return {"ok": True, "status": "connected", "detail": str(detail or "Подключение работает"), "missing": []}
    except AuthMissing as exc:
        return {"ok": False, "status": "needs_auth", "missing": list(exc.missing),
                "detail": str(exc)}
    except ToolFailure as exc:
        return {"ok": False, "status": "error", "detail": str(exc), "missing": []}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "error", "detail": f"Ошибка проверки: {type(exc).__name__}: {exc}", "missing": []}
