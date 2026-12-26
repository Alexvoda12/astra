#!/usr/bin/env python3
"""Настоящий MCP-сервер (stdio, JSON-RPC 2.0) для одного сервиса Астры.

Запускается как дочерний процесс MCP-клиентом Астры:
  ASTRA_MCP_SERVICE=wikipedia python3 mcp_service_server.py

Поддерживает initialize, notifications/initialized, ping, tools/list,
tools/call и внутренний метод astra/health для проверки подключения.
"""
from __future__ import annotations

import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from mcp_catalog import BY_ID  # noqa: E402
from mcp_connectors import call_tool, health  # noqa: E402
from mcp_http import AuthMissing, ToolFailure  # noqa: E402

SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")


def _load_creds(service_id):
    raw = os.environ.get("ASTRA_MCP_CREDENTIALS")
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                # Допускаем как плоский объект полей, так и карту {service_id: {...}}
                inner = data.get(service_id)
                if isinstance(inner, dict):
                    return inner
                return data
        except Exception:
            pass
    home = os.path.expanduser(os.environ.get("ASTRA_MCP_HOME") or "~/.astra_mcp")
    try:
        with open(os.path.join(home, "credentials.json"), encoding="utf-8") as f:
            data = json.load(f)
        value = data.get(service_id)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": str(text)}], "isError": bool(is_error)}


def _format_result(result):
    if isinstance(result, str):
        return result
    try:
        text = json.dumps(result, ensure_ascii=False, indent=2)
    except Exception:
        text = str(result)
    if len(text) > 90000:
        text = text[:90000] + "\n… (ответ обрезан)"
    return text


def build_server(service_id):
    service = BY_ID.get(service_id)
    if not service:
        raise SystemExit(f"Неизвестный MCP-сервис: {service_id}")

    mcp_tools = []
    for tool in service.get("tools") or []:
        item = {
            "name": tool["name"],
            "description": tool.get("description") or tool.get("title") or "",
            "inputSchema": tool.get("inputSchema") or {"type": "object", "properties": {}},
        }
        if tool.get("title"):
            item["title"] = tool["title"]
        mcp_tools.append(item)

    def handle(msg):
        method = msg.get("method")
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        if method == "initialize":
            req_ver = str(params.get("protocolVersion") or "")
            version = req_ver if req_ver in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            return {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": f"astra-mcp-{service_id}", "title": service["name"], "version": "1.0.0"},
                "instructions": service.get("desc") or "",
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": mcp_tools}
        if method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            if name not in {t["name"] for t in (service.get("tools") or [])}:
                return _text_result(f"Ошибка: неизвестный инструмент {name}", True)
            creds = _load_creds(service_id)
            try:
                result = call_tool(service_id, name, args, creds)
                return _text_result(_format_result(result), False)
            except AuthMissing as exc:
                return _text_result(str(exc), True)
            except ToolFailure as exc:
                return _text_result(f"Ошибка: {exc}", True)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"[{service_id}/{name}] {type(exc).__name__}: {exc}\n")
                sys.stderr.flush()
                return _text_result(f"Внутренняя ошибка инструмента: {type(exc).__name__}: {exc}", True)
        if method == "astra/health":
            return health(service_id, _load_creds(service_id))
        return None

    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if not isinstance(msg, dict):
            continue
        has_id = "id" in msg
        method = msg.get("method")
        if not isinstance(method, str):
            if has_id:
                send({"jsonrpc": "2.0", "id": msg.get("id"),
                      "error": {"code": -32600, "message": "Invalid Request"}})
            continue
        if method == "notifications/initialized" or method.startswith("notifications/"):
            continue
        try:
            result = handle(msg)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"[{service_id}] ошибка {method}: {exc}\n")
            if has_id:
                send({"jsonrpc": "2.0", "id": msg.get("id"),
                      "error": {"code": -32603, "message": f"Internal error: {type(exc).__name__}"}})
            continue
        if result is None:
            if has_id:
                send({"jsonrpc": "2.0", "id": msg.get("id"),
                      "error": {"code": -32601, "message": f"Method not found: {method}"}})
            continue
        if has_id:
            send({"jsonrpc": "2.0", "id": msg.get("id"), "result": result})


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    service_id = (argv[0] if argv else os.environ.get("ASTRA_MCP_SERVICE") or "").strip()
    if not service_id:
        raise SystemExit("Укажи id сервиса аргументом или в ASTRA_MCP_SERVICE")
    build_server(service_id)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc(file=sys.stderr)
        sys.exit(1)
