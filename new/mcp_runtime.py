"""MCP-клиент и менеджер сервисов Астры.

Умеет:
  • запускать настоящие MCP-серверы по stdio, Streamable HTTP и старому SSE;
  • устанавливать/удалять пакеты сервисов из магазина (предустановлены gmail,
    telegram, telegramuser, discord);
  • хранить токены локально (файл 0600), проверять подключение реальным
    вызовом astra/health и отдавать инструменты ассистенту.

Только стандартная библиотека Python.
"""
from __future__ import annotations

import copy
import http.client
import json
import os
import re
import shlex
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path

from mcp_catalog import BY_ID as CATALOG_BY_ID, PREINSTALLED, SERVICES, public_catalog
from mcp_connectors import missing_required

APP_DIR = Path(__file__).resolve().parent
PACKAGE_VERSION = "1.1.2"
PACKAGE_FILES = (
    "mcp_http.py", "mcp_ws.py", "mcp_catalog.py", "mcp_conn_google.py",
    "mcp_conn_work.py", "mcp_conn_social.py", "mcp_connectors.py", "mcp_service_server.py",
)
LOCAL_BUILTIN_NAMES = ("Команды Астры", "Система и плеер", "Таймеры Астры", "Настройки Астры")
PROTOCOL_VERSION = "2025-03-26"


class MCPError(Exception):
    def __init__(self, message, code=None):
        super().__init__(str(message))
        self.code = code
        self.detail = str(message)


# ════════════════════════════════════════════════════════════════════
#  stdio транспорт
# ════════════════════════════════════════════════════════════════════
class StdioConnection:
    def __init__(self, command, env=None, label="MCP-сервер"):
        self.command = list(command)
        self.env = env
        self.label = label
        self.proc = None
        self._write_lock = threading.Lock()
        self._pending = {}
        self._pending_lock = threading.Lock()
        self._closed = False
        self._close_reason = ""
        self._stderr = deque(maxlen=80)
        self._stdout_thread = None
        self._stderr_thread = None

    def _stderr_tail(self, lines=8):
        items = [x for x in list(self._stderr)[-lines:] if x]
        return " | ".join(items)[-700:]

    def _closed_message(self, base="MCP-сервер закрыл соединение"):
        tail = self._stderr_tail()
        return f"{base}{': ' + tail if tail else ''}"

    def start(self):
        env = dict(os.environ if self.env is None else self.env)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUNBUFFERED", "1")
        try:
            self.proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                bufsize=1, env=env, start_new_session=True,
            )
        except FileNotFoundError:
            raise MCPError(f"Команда не найдена: {self.command[0]}") from None
        except PermissionError:
            raise MCPError(f"Нет прав на запуск: {self.command[0]}") from None
        except Exception as exc:  # noqa: BLE001
            raise MCPError(f"Не удалось запустить {self.label}: {exc}") from None
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True,
                                               name="mcp-stdout")
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True,
                                               name="mcp-stderr")
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stderr(self):
        proc = self.proc
        if not proc or not proc.stderr:
            return
        try:
            for line in proc.stderr:
                line = line.strip()
                if line:
                    self._stderr.append(line[:500])
        except Exception:
            pass

    def _fail_pending(self, message):
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for holder in pending:
            if not holder["done"]:
                holder["error"] = message
                holder["done"] = True
                holder["event"].set()

    def _read_stdout(self):
        proc = self.proc
        if not proc or not proc.stdout:
            return
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "id" in msg and ("result" in msg or "error" in msg):
                    mid = msg.get("id")
                    with self._pending_lock:
                        holder = self._pending.pop(mid, None)
                    if holder:
                        holder["msg"] = msg
                        holder["done"] = True
                        holder["event"].set()
                elif "method" in msg and "id" in msg:
                    # Запрос сервера к клиенту: отвечаем method not found.
                    try:
                        self.send({"jsonrpc": "2.0", "id": msg.get("id"),
                                   "error": {"code": -32601, "message": "Method not found"}})
                    except Exception:
                        pass
        finally:
            self._closed = True
            if self.proc is not None:
                try:
                    rc = self.proc.poll()
                    if rc is None:
                        time.sleep(0.06)
                        rc = self.proc.poll()
                except Exception:
                    rc = None
            else:
                rc = None
            time.sleep(0.05)
            base = "MCP-сервер завершился"
            if rc is not None:
                base += f" (код {rc})"
            self._close_reason = self._closed_message(base)
            self._fail_pending(self._close_reason)

    def send(self, payload):
        if self._closed or not self.proc or self.proc.poll() is not None:
            raise MCPError(self._close_reason or self._closed_message("MCP-сервер не запущен"))
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            try:
                self.proc.stdin.write(raw)
                self.proc.stdin.flush()
            except Exception as exc:  # noqa: BLE001
                raise MCPError(self._closed_message(f"Не удалось отправить запрос: {exc}")) from None

    def request(self, payload, timeout=30):
        mid = payload.get("id")
        holder = {"event": threading.Event(), "done": False, "msg": None, "error": None}
        with self._pending_lock:
            if self._closed:
                raise MCPError(self._close_reason or self._closed_message())
            self._pending[mid] = holder
        try:
            self.send(payload)
        except Exception:
            with self._pending_lock:
                self._pending.pop(mid, None)
            raise
        if not holder["event"].wait(timeout):
            with self._pending_lock:
                self._pending.pop(mid, None)
            raise MCPError(f"Таймаут ответа MCP-сервера ({int(timeout)} с)" + (
                f": {self._stderr_tail()}" if self._stderr_tail() else ""))
        if holder["error"]:
            raise MCPError(holder["error"])
        return holder["msg"]

    def notify(self, payload):
        self.send(payload)

    def close(self):
        self._closed = True
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        try:
            if proc and proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        self._fail_pending("MCP-сервер остановлен")


# ════════════════════════════════════════════════════════════════════
#  SSE (старый транспорт MCP) и HTTP
# ════════════════════════════════════════════════════════════════════
class SSEConnection:
    def __init__(self, url, timeout=20):
        self.url = url
        self.timeout = timeout
        self._conn = None
        self._resp = None
        self._thread = None
        self._ready = threading.Event()
        self._endpoint = None
        self._error = None
        self._closed = False
        self._pending = {}
        self._pending_lock = threading.Lock()

    def start(self):
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise MCPError("SSE-адрес должен начинаться с http:// или https://")
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        try:
            if parts.scheme == "https":
                conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443,
                                                   timeout=self.timeout, context=ssl.create_default_context())
            else:
                conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=self.timeout)
            self._conn = conn
            conn.request("GET", path, headers={
                "Accept": "text/event-stream", "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            })
            resp = conn.getresponse()
            self._resp = resp
            if resp.status != 200:
                detail = resp.read(2048).decode("utf-8", "replace")
                raise MCPError(f"HTTP {resp.status}: {' '.join(detail.split())[:250]}")
            try:
                conn.sock.settimeout(None)
            except Exception:
                pass
        except MCPError:
            self.close()
            raise
        except Exception as exc:  # noqa: BLE001
            self.close()
            raise MCPError(f"Не удалось открыть SSE-поток: {exc}") from None
        self._thread = threading.Thread(target=self._reader, daemon=True, name="mcp-sse")
        self._thread.start()
        if not self._ready.wait(min(self.timeout, 15)):
            self.close()
            raise MCPError("SSE-сервер не прислал endpoint")
        if self._error:
            err = self._error
            self.close()
            raise MCPError(err)
        if not self._endpoint:
            self.close()
            raise MCPError("SSE-сервер не прислал endpoint")

    def _set_pending(self, mid, msg=None, error=None):
        with self._pending_lock:
            holder = self._pending.pop(mid, None)
        if holder:
            if error:
                holder["error"] = error
            else:
                holder["msg"] = msg
            holder["event"].set()

    def _dispatch(self, event, data):
        payload = "\n".join(data).strip()
        if not payload:
            return
        if event == "endpoint" or (not self._endpoint and not payload.startswith("{")):
            self._endpoint = urllib.parse.urljoin(self.url, payload)
            self._ready.set()
            return
        try:
            msg = json.loads(payload)
        except Exception:
            return
        if isinstance(msg, dict) and "id" in msg and ("result" in msg or "error" in msg):
            self._set_pending(msg.get("id"), msg=msg)

    def _reader(self):
        event = ""
        data = []
        try:
            while not self._closed:
                raw = self._resp.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line == "":
                    if data:
                        self._dispatch(event, data)
                    event, data = "", []
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip(" "))
        except Exception as exc:  # noqa: BLE001
            if not self._closed:
                self._error = self._error or f"SSE-поток прерван: {exc}"
        finally:
            if not self._closed:
                if not self._endpoint and not self._error:
                    self._error = "SSE-сервер закрыл поток до отправки endpoint"
                self._ready.set()
                self._closed = True
                with self._pending_lock:
                    ids = list(self._pending)
                for mid in ids:
                    self._set_pending(mid, error=self._error or "SSE-соединение закрыто")

    def post(self, payload, wait=False, timeout=30):
        if self._closed or not self._endpoint:
            raise MCPError("SSE-соединение не установлено")
        mid = payload.get("id")
        holder = None
        if wait and mid is not None:
            holder = {"event": threading.Event(), "msg": None, "error": None}
            with self._pending_lock:
                self._pending[mid] = holder
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            parts = urllib.parse.urlsplit(self._endpoint)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
            conn = conn_cls(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                            timeout=min(timeout, 20))
            try:
                conn.request("POST", path, body=body, headers={
                    "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                })
                resp = conn.getresponse()
                resp_body = resp.read(2048)
                if resp.status >= 400:
                    raise MCPError(f"HTTP {resp.status}: {' '.join(resp_body.decode('utf-8', 'replace').split())[:250]}")
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        except Exception:
            if holder is not None:
                self._set_pending(mid, error="Не удалось отправить запрос в SSE-endpoint")
            raise
        if not wait:
            return None
        if not holder["event"].wait(timeout):
            self._set_pending(mid, error="SSE: таймаут ответа")
            raise MCPError(f"Таймаут ответа MCP-сервера ({int(timeout)} с)")
        if holder["error"]:
            raise MCPError(holder["error"])
        return holder["msg"]

    def close(self):
        self._closed = True
        try:
            if self._resp:
                self._resp.close()
        except Exception:
            pass
        try:
            if self._conn:
                self._conn.close()
        except Exception:
            pass
        self._ready.set()
        with self._pending_lock:
            ids = list(self._pending)
        for mid in ids:
            holder = self._pending.pop(mid, None)
            if holder:
                holder["error"] = "SSE-соединение закрыто"
                holder["event"].set()


class HttpClient:
    """Streamable HTTP MCP: POST JSON-RPC, ответ JSON или text/event-stream."""

    def __init__(self, url, timeout=20):
        self.url = url
        self.timeout = timeout
        self.session_id = None
        self.protocol_version = None

    def _headers(self):
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            h["MCP-Protocol-Version"] = self.protocol_version
        return h

    @staticmethod
    def _error_from_body(raw, code):
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")
        detail = ""
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                err = obj.get("error")
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("code") or "")
                elif err:
                    detail = str(err)
                detail = detail or str(obj.get("message") or obj.get("detail") or "")
        except Exception:
            detail = " ".join(text.split())[:300]
        return MCPError(f"HTTP {code}: {detail or 'ошибка MCP-сервера'}")

    def post(self, payload, timeout=30):
        expect_id = payload.get("id")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, headers=self._headers(), method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read(8192)
            except Exception:
                raw = b""
            # 404/400 с JSON-RPC ошибкой внутри тела
            if raw.strip().startswith(b"{"):
                try:
                    obj = json.loads(raw.decode("utf-8", "replace"))
                    if isinstance(obj, dict) and obj.get("error") and obj.get("id") == expect_id:
                        return obj
                except Exception:
                    pass
            raise self._error_from_body(raw, exc.code) from None
        except (socket.timeout, TimeoutError):
            raise MCPError("MCP-сервер не ответил вовремя (таймаут)") from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise MCPError("MCP-сервер не ответил вовремя (таймаут)") from None
            raise MCPError(f"Нет связи с MCP-сервером: {reason}") from None
        except Exception as exc:  # noqa: BLE001
            raise MCPError(f"Ошибка HTTP-подключения MCP: {exc}") from None
        with resp:
            sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
            if sid:
                self.session_id = sid
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if expect_id is None:
                try:
                    resp.read(8192)
                except Exception:
                    pass
                if resp.status >= 400:
                    raise MCPError(f"HTTP {resp.status}: MCP-сервер отклонил уведомление")
                return None
            if "text/event-stream" in ctype:
                event = ""
                data = []
                try:
                    for raw in resp:
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line == "":
                            if data:
                                payload_text = "\n".join(data).strip()
                                event, data = "", []
                                if payload_text.startswith("{"):
                                    try:
                                        obj = json.loads(payload_text)
                                    except Exception:
                                        obj = None
                                    if isinstance(obj, dict) and obj.get("id") == expect_id and (
                                            "result" in obj or "error" in obj):
                                        return obj
                            continue
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip(" "))
                except (socket.timeout, TimeoutError):
                    raise MCPError("MCP-сервер не завершил SSE-ответ вовремя") from None
                if data:
                    try:
                        obj = json.loads("\n".join(data).strip())
                        if isinstance(obj, dict) and obj.get("id") == expect_id:
                            return obj
                    except Exception:
                        pass
                raise MCPError("MCP-сервер закрыл SSE-поток без ответа")
            raw = resp.read()
            if not raw:
                if resp.status >= 400:
                    raise MCPError(f"HTTP {resp.status}: пустой ответ MCP-сервера")
                return None
            try:
                obj = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                raise MCPError("MCP-сервер вернул некорректный JSON") from None
            if isinstance(obj, list):
                for item in obj:
                    if isinstance(item, dict) and item.get("id") == expect_id:
                        return item
                raise MCPError("MCP-сервер не вернул ответ на запрос")
            if isinstance(obj, dict):
                return obj
            raise MCPError("MCP-сервер вернул неожиданный ответ")

    def close(self):
        # Streamable HTTP не требует закрытия; можно отправить DELETE сессии.
        if self.session_id:
            try:
                req = urllib.request.Request(self.url, headers=self._headers(), method="DELETE")
                with urllib.request.urlopen(req, timeout=2):
                    pass
            except Exception:
                pass
        self.session_id = None


# ════════════════════════════════════════════════════════════════════
#  MCP-клиент
# ════════════════════════════════════════════════════════════════════
class MCPClient:
    def __init__(self, transport, command=None, url=None, env=None, label="MCP"):
        self.transport = transport
        self.command = command
        self.url = url
        self.env = env
        self.label = label
        self._next_id = 0
        self._id_lock = threading.Lock()
        self.conn = None  # StdioConnection | SSEConnection
        self.http = None
        self.protocol_version = PROTOCOL_VERSION
        self.server_info = {}
        self.tools = []
        self.initialized = False

    def _rid(self):
        with self._id_lock:
            self._next_id += 1
            return self._next_id

    def connect(self):
        if self.transport == "stdio":
            self.conn = StdioConnection(self.command, env=self.env, label=self.label)
            self.conn.start()
        elif self.transport == "http":
            self.http = HttpClient(self.url)
        elif self.transport == "sse":
            self.conn = SSEConnection(self.url)
            self.conn.start()
        else:
            raise MCPError(f"Неизвестный транспорт: {self.transport}")

    def _rpc(self, method, params=None, timeout=30):
        rid = self._rid()
        payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        if self.transport == "stdio":
            msg = self.conn.request(payload, timeout)
        elif self.transport == "http":
            msg = self.http.post(payload, timeout)
        else:
            msg = self.conn.post(payload, wait=True, timeout=timeout)
        if not isinstance(msg, dict):
            raise MCPError("MCP-сервер не прислал ответ")
        if msg.get("error"):
            err = msg["error"] or {}
            raise MCPError(str(err.get("message") or err), code=err.get("code"))
        return msg.get("result")

    def _notify(self, method, params=None):
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if self.transport == "stdio":
            self.conn.notify(payload)
        elif self.transport == "http":
            self.http.post(payload, timeout=15)
        else:
            self.conn.post(payload, wait=False, timeout=15)

    def initialize(self, timeout=20):
        self.connect()
        if self.transport == "http":
            try:
                result = self._rpc("initialize", {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "astra-mcp-client", "version": "1.0.0"},
                }, timeout)
                self.protocol_version = str((result or {}).get("protocolVersion") or PROTOCOL_VERSION)
                self.http.protocol_version = self.protocol_version
            except Exception:
                self.close()
                raise
        else:
            try:
                result = self._rpc("initialize", {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "astra-mcp-client", "version": "1.0.0"},
                }, timeout)
                self.protocol_version = str((result or {}).get("protocolVersion") or PROTOCOL_VERSION)
            except Exception:
                self.close()
                raise
        self.server_info = (result or {}).get("serverInfo") or {}
        try:
            self._notify("notifications/initialized")
            self.tools = self._list_tools()
            self.initialized = True
        except Exception:
            self.close()
            raise
        return self

    def _list_tools(self):
        tools = []
        cursor = None
        seen = set()
        for _ in range(30):
            params = {"cursor": cursor} if cursor else {}
            result = self._rpc("tools/list", params, timeout=20) or {}
            for tool in result.get("tools") or []:
                if not isinstance(tool, dict):
                    continue
                name = str(tool.get("name") or "").strip()
                if not name or name in seen:
                    continue
                seen.add(name)
                schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {"type": "object", "properties": {}}
                tools.append({
                    "name": name,
                    "title": str(tool.get("title") or (tool.get("annotations") or {}).get("title") or name),
                    "description": str(tool.get("description") or ""),
                    "inputSchema": schema,
                })
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name, arguments=None, timeout=60):
        result = self._rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout)
        content = (result or {}).get("content") or []
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text") or ""))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
        text = "\n".join(p for p in parts if p != "").strip()
        is_error = bool((result or {}).get("isError"))
        if is_error:
            raise MCPError(text or "Инструмент MCP вернул ошибку")
        return {"ok": True, "text": text, "raw": result}

    def health(self, timeout=20):
        try:
            result = self._rpc("astra/health", {}, timeout)
            return result if isinstance(result, dict) else {"ok": True, "status": "connected", "detail": str(result or "")}
        except MCPError as exc:
            if exc.code in (-32601, -32600):
                return None
            raise

    def close(self):
        self.initialized = False
        try:
            if self.conn:
                self.conn.close()
        except Exception:
            pass
        try:
            if self.http:
                self.http.close()
        except Exception:
            pass
        self.conn = None
        self.http = None


# ════════════════════════════════════════════════════════════════════
#  Персистентность и менеджер
# ════════════════════════════════════════════════════════════════════
def _atomic_json(path, data, mode=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except Exception:
            pass
    os.replace(tmp, path)


def _atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class RuntimeErrorMCP(Exception):
    """Ошибка менеджера с HTTP-кодом для API."""
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = str(message)
        self.status = int(status)


class MCPRuntime:
    def __init__(self, data_dir=None, app_dir=None):
        self.lock = threading.RLock()
        self.data_dir = Path(os.path.expanduser(str(data_dir or os.environ.get("ASTRA_MCP_HOME") or "~/.astra_mcp"))).resolve()
        self.app_dir = Path(app_dir or APP_DIR).resolve()
        self.installed_dir = self.data_dir / "installed"
        self.state_path = self.data_dir / "state.json"
        self.creds_path = self.data_dir / "credentials.json"
        self.installed_dir.mkdir(parents=True, exist_ok=True)
        self.state = self._load_state()
        self.creds = self._load_creds()
        self._instances = {}       # sid -> {client,status,detail,tools,missing}
        self._custom_instances = {}  # cid -> {client,status,detail,tools}
        changed = False
        for sid in PREINSTALLED:
            if sid not in self.state["installed"]:
                self._package_install(sid, preinstalled=True)
                self.state["installed"][sid] = {
                    "installed": True, "enabled": False, "preinstalled": True,
                    "installedAt": time.time(), "version": PACKAGE_VERSION,
                }
                changed = True
            else:
                self._ensure_package_files(sid)
                self.state["installed"][sid]["preinstalled"] = True
        for sid in list(self.state["installed"]):
            if sid not in CATALOG_BY_ID:
                self.state["installed"].pop(sid, None)
                changed = True
                continue
            self._ensure_package_files(sid)
        if changed:
            self._save_state()

    # ── файлы ──────────────────────────────────────────────────────
    def _default_state(self):
        return {"version": 1, "enabled": True, "installed": {}, "custom": []}

    def _load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError
            state = self._default_state()
            state["enabled"] = bool(data.get("enabled", True))
            installed = data.get("installed")
            state["installed"] = installed if isinstance(installed, dict) else {}
            custom = data.get("custom")
            state["custom"] = [c for c in custom if isinstance(c, dict)] if isinstance(custom, list) else []
            return state
        except Exception:
            return self._default_state()

    def _save_state(self):
        _atomic_json(self.state_path, self.state)

    def _load_creds(self):
        try:
            with open(self.creds_path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_creds(self):
        _atomic_json(self.creds_path, self.creds, mode=0o600)

    def _runner_code(self, sid):
        return (
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "HERE = os.path.dirname(os.path.abspath(__file__))\n"
            "sys.path.insert(0, os.path.join(HERE, 'lib'))\n"
            "from mcp_service_server import main\n"
            f"main([{sid!r}])\n"
        )

    def _copy_vendor_files(self, lib_dir):
        """Копирует vendored-зависимости (Telethon) в пакет Telegram Аккаунта."""
        vendor = self.app_dir / "vendor_py"
        if not vendor.is_dir():
            return
        lib_dir = Path(lib_dir)
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        for entry in vendor.iterdir():
            target = lib_dir / entry.name
            if entry.is_dir():
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(entry, target, ignore=ignore)
            elif entry.is_file():
                shutil.copy2(entry, target)

    def _copy_package_files(self, lib_dir, sid=None):
        lib_dir = Path(lib_dir)
        lib_dir.mkdir(parents=True, exist_ok=True)
        for name in PACKAGE_FILES:
            src = self.app_dir / name
            if src.exists():
                shutil.copy2(src, lib_dir / name)
        if sid == "telegramuser":
            self._copy_vendor_files(lib_dir)

    def _package_install(self, sid, preinstalled=False):
        service = CATALOG_BY_ID[sid]
        dest = self.installed_dir / sid
        if dest.exists():
            shutil.rmtree(dest)
        tmp = self.installed_dir / f".{sid}-{os.urandom(5).hex()}"
        try:
            lib = tmp / "lib"
            self._copy_package_files(lib, sid)
            _atomic_text(tmp / "server.py", self._runner_code(sid))
            manifest = {
                "id": sid, "name": service["name"], "version": service.get("version", PACKAGE_VERSION),
                "libVersion": PACKAGE_VERSION, "preinstalled": bool(preinstalled),
                "installedAt": time.time(), "toolCount": len(service.get("tools") or []),
                "auth": service.get("auth"),
            }
            _atomic_json(tmp / "manifest.json", manifest)
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)

    def _ensure_package_files(self, sid):
        dest = self.installed_dir / sid
        manifest = {}
        try:
            with open(dest / "manifest.json", encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception:
            manifest = {}
        if not dest.exists() or not (dest / "lib" / "mcp_service_server.py").exists() or not (dest / "server.py").exists():
            self._package_install(sid, preinstalled=manifest.get("preinstalled", sid in PREINSTALLED))
        elif (manifest.get("libVersion") != PACKAGE_VERSION
              or (sid == "telegramuser" and not (dest / "lib" / "telethon").exists())):
            self._copy_package_files(dest / "lib", sid)
            _atomic_text(dest / "server.py", self._runner_code(sid))
            manifest["libVersion"] = PACKAGE_VERSION
            _atomic_json(dest / "manifest.json", manifest)

    # ── запуск и остановка процессов ──────────────────────────────
    def _make_service_client(self, sid, creds):
        runner = self.installed_dir / sid / "server.py"
        env = dict(os.environ)
        env.update({
            "ASTRA_MCP_SERVICE": sid,
            "ASTRA_MCP_HOME": str(self.data_dir),
            "ASTRA_MCP_CREDENTIALS": json.dumps(creds or {}, ensure_ascii=False),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
        })
        return MCPClient("stdio", command=[sys.executable, str(runner)], env=env,
                         label=f"MCP-сервис {CATALOG_BY_ID[sid]['name']}")

    def _start_service_locked(self, sid):
        inst = {"client": None, "status": "error", "detail": "", "tools": [], "missing": []}
        creds = self.creds.get(sid) or {}
        client = None
        try:
            client = self._make_service_client(sid, creds)
            client.initialize()
            try:
                health = client.health(timeout=25)
            except MCPError as exc:
                raise MCPError(f"Проверка подключения не удалась: {exc}") from None
            inst["client"] = client
            inst["tools"] = copy.deepcopy(client.tools)
            if health is None:
                inst["status"] = "connected"
                inst["detail"] = f"MCP-сервер запущен · инструментов: {len(client.tools)}"
            else:
                status = str(health.get("status") or ("connected" if health.get("ok") else "error"))
                if status not in ("connected", "needs_auth", "error"):
                    status = "connected" if health.get("ok") else "error"
                inst["status"] = status
                inst["detail"] = str(health.get("detail") or "")
                inst["missing"] = list(health.get("missing") or [])
            self._instances[sid] = inst
        except MCPError as exc:
            try:
                if client is not None:
                    client.close()
            except Exception:
                pass
            inst["detail"] = str(exc.detail if isinstance(exc, Exception) and hasattr(exc, "detail") else exc)
            self._instances[sid] = inst
        except Exception as exc:  # noqa: BLE001
            try:
                if client is not None:
                    client.close()
            except Exception:
                pass
            inst["detail"] = f"Не удалось запустить MCP-сервер: {type(exc).__name__}: {exc}"
            self._instances[sid] = inst

    def _stop_service_locked(self, sid):
        inst = self._instances.pop(sid, None)
        if inst and inst.get("client"):
            try:
                inst["client"].close()
            except Exception:
                pass

    def _refresh_service_locked(self, sid):
        self._stop_service_locked(sid)
        info = self.state["installed"].get(sid)
        if self.state.get("enabled") and info and info.get("enabled"):
            self._start_service_locked(sid)

    def _make_custom_client(self, item):
        transport = item.get("transport")
        target = str(item.get("target") or "")
        label = f"MCP-сервер {item.get('name') or item.get('id')}"
        if transport == "stdio":
            try:
                command = shlex.split(target)
            except ValueError as exc:
                raise MCPError(f"Некорректная команда запуска: {exc}") from None
            if not command:
                raise MCPError("Пустая команда запуска")
            return MCPClient("stdio", command=command, env=dict(os.environ), label=label)
        if transport == "http":
            if not re.match(r"^https?://", target):
                raise MCPError("URL HTTP-сервера должен начинаться с http:// или https://")
            return MCPClient("http", url=target, label=label)
        if transport == "sse":
            if not re.match(r"^https?://", target):
                raise MCPError("URL SSE-сервера должен начинаться с http:// или https://")
            return MCPClient("sse", url=target, label=label)
        raise MCPError(f"Неизвестный транспорт: {transport}")

    def _start_custom_locked(self, item):
        cid = item["id"]
        inst = {"client": None, "status": "error", "detail": "", "tools": []}
        client = None
        try:
            client = self._make_custom_client(item)
            client.initialize()
            inst["client"] = client
            inst["tools"] = copy.deepcopy(client.tools)
            inst["status"] = "connected"
            inst["detail"] = f"MCP-сервер отвечает · инструментов: {len(client.tools)}"
        except MCPError as exc:
            try:
                if client is not None:
                    client.close()
            except Exception:
                pass
            inst["detail"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            try:
                if client is not None:
                    client.close()
            except Exception:
                pass
            inst["detail"] = f"Ошибка запуска MCP-сервера: {type(exc).__name__}: {exc}"
        self._custom_instances[cid] = inst

    def _stop_custom_locked(self, cid):
        inst = self._custom_instances.pop(cid, None)
        if inst and inst.get("client"):
            try:
                inst["client"].close()
            except Exception:
                pass

    def _ensure_connections_locked(self):
        if not self.state.get("enabled"):
            return
        for sid, info in list(self.state["installed"].items()):
            if info.get("enabled") and sid not in self._instances:
                self._start_service_locked(sid)
        for item in self.state.get("custom") or []:
            if item.get("enabled") and item.get("id") not in self._custom_instances:
                self._start_custom_locked(item)

    def _stop_all_locked(self):
        for sid in list(self._instances):
            self._stop_service_locked(sid)
        for cid in list(self._custom_instances):
            self._stop_custom_locked(cid)

    # ── публичное состояние ────────────────────────────────────────
    def _creds_public_locked(self, sid):
        service = CATALOG_BY_ID[sid]
        creds = self.creds.get(sid) or {}
        out = {}
        for f in service.get("fields") or []:
            key = f["key"]
            val = str(creds.get(key) or "")
            if f.get("secret"):
                out[key] = {"saved": bool(val), "value": None}
            else:
                out[key] = {"saved": bool(val), "value": val if val else ""}
        return out

    def _service_public_locked(self, sid):
        info = self.state["installed"][sid]
        service = CATALOG_BY_ID[sid]
        inst = self._instances.get(sid)
        master_on = bool(self.state.get("enabled"))
        if not info.get("enabled"):
            status, detail, tools, inst_missing = "off", "Сервис выключен", [], []
        elif not master_on:
            status, detail, tools, inst_missing = "off", "MCP выключен общим переключателем", [], []
        elif inst is None:
            status, detail, tools, inst_missing = "error", "MCP-сервер не запущен", [], []
        else:
            status = inst.get("status") or "error"
            detail = inst.get("detail") or ""
            tools = inst.get("tools") or []
            inst_missing = list(inst.get("missing") or [])
        creds = self.creds.get(sid) or {}
        missing = missing_required(sid, creds)
        return {
            "id": sid,
            "installed": True,
            "enabled": bool(info.get("enabled")),
            "preinstalled": bool(info.get("preinstalled")),
            "status": status,
            "detail": detail,
            "missing": inst_missing or missing,
            "configured": not missing,
            "credentials": self._creds_public_locked(sid),
            "tools": [{"name": t.get("name"), "title": t.get("title"),
                       "description": t.get("description"),
                       "inputSchema": copy.deepcopy(t.get("inputSchema") or {"type": "object", "properties": {}})}
                      for t in tools] if tools else [],
            "installedAt": info.get("installedAt"),
        }

    def _custom_public_locked(self, item):
        cid = item["id"]
        inst = self._custom_instances.get(cid)
        enabled = bool(item.get("enabled"))
        master_on = bool(self.state.get("enabled"))
        if not enabled:
            status, detail, tools = "off", "Сервер выключен", []
        elif not master_on:
            status, detail, tools = "off", "MCP выключен общим переключателем", []
        elif inst is None:
            status, detail, tools = "error", "MCP-сервер не запущен", []
        else:
            status = inst.get("status") or "error"
            detail = inst.get("detail") or ""
            tools = [{"name": t.get("name"), "title": t.get("title"),
                      "description": t.get("description"),
                      "inputSchema": copy.deepcopy(t.get("inputSchema") or {"type": "object", "properties": {}})}
                     for t in inst.get("tools") or []]
        return {
            "id": cid, "name": item.get("name"), "transport": item.get("transport"),
            "target": item.get("target"), "enabled": enabled, "status": status,
            "detail": detail, "tools": tools,
        }

    def snapshot(self):
        with self.lock:
            self._ensure_connections_locked()
            installed = {}
            for sid in self.state["installed"]:
                if sid in CATALOG_BY_ID:
                    installed[sid] = self._service_public_locked(sid)
            custom = [self._custom_public_locked(item) for item in self.state.get("custom") or []]
            return {
                "ok": True,
                "enabled": bool(self.state.get("enabled")),
                "preinstalled": list(PREINSTALLED),
                "catalogCount": len(SERVICES),
                "installedCount": len(installed),
                "installed": installed,
                "custom": custom,
            }

    def catalog(self):
        out = []
        for service in public_catalog():
            item = copy.deepcopy(service)
            item["tools"] = [{
                "name": t["name"], "title": t["title"], "description": t["description"],
                "inputSchema": copy.deepcopy(t.get("inputSchema") or {"type": "object", "properties": {}}),
            } for t in service.get("tools") or []]
            out.append(item)
        return {"ok": True, "services": out, "preinstalled": list(PREINSTALLED)}

    # ── мастер-переключатель, установка, магазин ───────────────────
    def set_master(self, enabled):
        with self.lock:
            self.state["enabled"] = bool(enabled)
            self._save_state()
            if enabled:
                self._ensure_connections_locked()
            else:
                self._stop_all_locked()
            return self.snapshot()

    def install_service(self, sid):
        sid = str(sid or "").strip()
        with self.lock:
            if sid not in CATALOG_BY_ID:
                raise RuntimeErrorMCP("Неизвестный сервис магазина", 404)
            if sid in self.state["installed"]:
                return {"ok": True, "already": True, "service": self._service_public_locked(sid),
                        "state": self.snapshot()}
            self._package_install(sid, preinstalled=False)
            self.state["installed"][sid] = {
                "installed": True, "enabled": False, "preinstalled": False,
                "installedAt": time.time(), "version": PACKAGE_VERSION,
            }
            self._save_state()
            return {"ok": True, "already": False, "service": self._service_public_locked(sid),
                    "state": self.snapshot()}

    def uninstall_service(self, sid):
        sid = str(sid or "").strip()
        with self.lock:
            if sid not in self.state["installed"]:
                raise RuntimeErrorMCP("Сервис не установлен", 404)
            if sid in PREINSTALLED or self.state["installed"][sid].get("preinstalled"):
                raise RuntimeErrorMCP("Предустановленный сервис нельзя удалить", 400)
            self._stop_service_locked(sid)
            self.state["installed"].pop(sid, None)
            self.creds.pop(sid, None)
            self._save_creds()
            shutil.rmtree(self.installed_dir / sid, ignore_errors=True)
            self._save_state()
            return {"ok": True, "state": self.snapshot()}

    # ── сервисы: тумблер, доступы, проверка ───────────────────────
    def toggle_service(self, sid, enabled):
        sid = str(sid or "").strip()
        with self.lock:
            info = self.state["installed"].get(sid)
            if not info or sid not in CATALOG_BY_ID:
                raise RuntimeErrorMCP("Сервис не установлен", 404)
            info["enabled"] = bool(enabled)
            self._save_state()
            if enabled and self.state.get("enabled"):
                self._start_service_locked(sid)
            else:
                self._stop_service_locked(sid)
            return {"ok": True, "service": self._service_public_locked(sid), "state": self.snapshot()}

    def save_credentials(self, sid, values, clear=None):
        sid = str(sid or "").strip()
        with self.lock:
            info = self.state["installed"].get(sid)
            service = CATALOG_BY_ID.get(sid)
            if not info or not service:
                raise RuntimeErrorMCP("Сервис не установлен", 404)
            current = dict(self.creds.get(sid) or {})
            allowed = {f["key"] for f in service.get("fields") or []}
            values = values if isinstance(values, dict) else {}
            for key, val in values.items():
                if key not in allowed:
                    continue
                text = str(val if val is not None else "").strip()
                if text:
                    current[key] = text
                elif key in (clear or []):
                    current.pop(key, None)
            for key in (clear or []):
                if key in allowed:
                    current.pop(key, None)
            if current:
                self.creds[sid] = current
            else:
                self.creds.pop(sid, None)
            self._save_creds()
            check = None
            if info.get("enabled") and self.state.get("enabled"):
                self._refresh_service_locked(sid)
                inst = self._instances.get(sid)
                if inst:
                    check = {"status": inst.get("status"), "detail": inst.get("detail"),
                             "missing": inst.get("missing") or []}
            else:
                check = self._test_service_temp_locked(sid)
            return {"ok": True, "check": check, "service": self._service_public_locked(sid),
                    "state": self.snapshot() if info.get("enabled") and self.state.get("enabled") else None}

    def _test_service_temp_locked(self, sid):
        client = None
        try:
            client = self._make_service_client(sid, self.creds.get(sid) or {})
            client.initialize()
            health = client.health(timeout=25)
            if health is None:
                return {"status": "connected", "detail": f"MCP-сервер запущен · инструментов: {len(client.tools)}", "missing": []}
            return {"status": str(health.get("status") or ("connected" if health.get("ok") else "error")),
                    "detail": str(health.get("detail") or ""), "missing": list(health.get("missing") or [])}
        except MCPError as exc:
            return {"status": "error", "detail": str(exc), "missing": []}
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "detail": f"{type(exc).__name__}: {exc}", "missing": []}
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def test_service(self, sid):
        sid = str(sid or "").strip()
        with self.lock:
            info = self.state["installed"].get(sid)
            if not info or sid not in CATALOG_BY_ID:
                raise RuntimeErrorMCP("Сервис не установлен", 404)
            if info.get("enabled") and self.state.get("enabled"):
                self._refresh_service_locked(sid)
                inst = self._instances.get(sid) or {}
                check = {"status": inst.get("status") or "error", "detail": inst.get("detail") or "",
                         "missing": inst.get("missing") or []}
                return {"ok": True, "check": check, "service": self._service_public_locked(sid),
                        "state": self.snapshot()}
            check = self._test_service_temp_locked(sid)
            return {"ok": True, "check": check, "service": self._service_public_locked(sid), "state": None}

    # ── свои MCP-серверы ──────────────────────────────────────────
    def add_custom(self, name, transport, target):
        with self.lock:
            name = str(name or "").strip()
            transport = str(transport or "").strip().lower()
            target = str(target or "").strip()
            if not name or len(name) > 60:
                raise RuntimeErrorMCP("Название сервера должно быть от 1 до 60 символов")
            if transport not in ("stdio", "http", "sse"):
                raise RuntimeErrorMCP("Транспорт должен быть stdio, http или sse")
            if not target or len(target) > 2000:
                raise RuntimeErrorMCP("Укажи команду запуска или URL MCP-сервера")
            lower = name.casefold()
            taken = list(LOCAL_BUILTIN_NAMES) + [s["name"] for s in SERVICES]
            taken += [str(c.get("name") or "") for c in self.state.get("custom") or []]
            if any(lower == str(t).casefold() for t in taken):
                raise RuntimeErrorMCP("Сервер с таким названием уже есть")
            if transport == "stdio":
                try:
                    if not shlex.split(target):
                        raise ValueError
                except ValueError:
                    raise RuntimeErrorMCP("Некорректная команда запуска для stdio") from None
            else:
                if not re.match(r"^https?://", target):
                    raise RuntimeErrorMCP("URL должен начинаться с http:// или https://")
            cid = "custom-" + os.urandom(4).hex()
            item = {"id": cid, "name": name, "transport": transport, "target": target,
                    "enabled": False, "createdAt": time.time()}
            self.state.setdefault("custom", []).append(item)
            self._save_state()
            return {"ok": True, "server": self._custom_public_locked(item), "state": self.snapshot()}

    def toggle_custom(self, cid, enabled):
        with self.lock:
            item = next((c for c in self.state.get("custom") or [] if c.get("id") == cid), None)
            if not item:
                raise RuntimeErrorMCP("Свой MCP-сервер не найден", 404)
            item["enabled"] = bool(enabled)
            self._save_state()
            if enabled and self.state.get("enabled"):
                self._start_custom_locked(item)
            else:
                self._stop_custom_locked(cid)
            return {"ok": True, "server": self._custom_public_locked(item), "state": self.snapshot()}

    def delete_custom(self, cid):
        with self.lock:
            custom = self.state.get("custom") or []
            item = next((c for c in custom if c.get("id") == cid), None)
            if not item:
                raise RuntimeErrorMCP("Свой MCP-сервер не найден", 404)
            self._stop_custom_locked(cid)
            self.state["custom"] = [c for c in custom if c.get("id") != cid]
            self._save_state()
            return {"ok": True, "state": self.snapshot()}

    # ── инструменты для ассистента ────────────────────────────────
    def _assistant_registry_locked(self):
        reg = {}
        if not self.state.get("enabled"):
            return reg
        for sid, info in self.state["installed"].items():
            service = CATALOG_BY_ID.get(sid)
            if not service or not info.get("enabled"):
                continue
            for tool in service.get("tools") or []:
                full = f"mcp__{sid}__{tool['name']}"
                schema = copy.deepcopy(tool.get("inputSchema") or {"type": "object", "properties": {}})
                reg[full] = {
                    "kind": "service", "id": sid, "tool": tool["name"], "orig_name": tool["name"],
                    "service": service["name"], "title": tool.get("title") or tool["name"],
                    "description": tool.get("description") or "",
                    "parameters": schema,
                }
        for item in self.state.get("custom") or []:
            if not item.get("enabled"):
                continue
            inst = self._custom_instances.get(item["id"])
            if not inst or inst.get("status") != "connected" or not inst.get("client"):
                continue
            short = re.sub(r"[^a-z0-9]", "", str(item["id"]).lower())[:10]
            for tool in inst.get("tools") or []:
                tname = re.sub(r"[^A-Za-z0-9_-]", "_", str(tool.get("name") or "tool"))[:36]
                full = f"mcp__custom_{short}__{tname}"
                reg[full] = {
                    "kind": "custom", "id": item["id"], "tool": tool["name"],
                    "orig_name": tool["name"], "service": str(item.get("name") or "Свой MCP"),
                    "title": tool.get("title") or tool.get("name") or "tool",
                    "description": tool.get("description") or "",
                    "parameters": copy.deepcopy(tool.get("inputSchema") or {"type": "object", "properties": {}}),
                }
        return reg

    def assistant_tools(self):
        with self.lock:
            self._ensure_connections_locked()
            reg = self._assistant_registry_locked()
            out = []
            for full, meta in reg.items():
                desc = f"[{meta['service']} · {meta['title']}] {meta['description']}".strip()
                if len(desc) > 1000:
                    desc = desc[:997] + "…"
                out.append({
                    "type": "function",
                    "function": {"name": full, "description": desc, "parameters": meta["parameters"]},
                })
            return out

    def assistant_call(self, full_name, arguments):
        full_name = str(full_name or "").strip()
        args = arguments if isinstance(arguments, dict) else {}
        with self.lock:
            self._ensure_connections_locked()
            reg = self._assistant_registry_locked()
            meta = reg.get(full_name)
            if not meta:
                return {"ok": False, "error": f"MCP-инструмент недоступен или не включён: {full_name}"}
            if meta["kind"] == "service":
                inst = self._instances.get(meta["id"])
                client = inst.get("client") if inst else None
                if not client:
                    detail = (inst or {}).get("detail") or "MCP-сервер не запущен"
                    return {"ok": False, "error": f"{meta['service']}: {detail}"}
                try:
                    result = client.call_tool(meta["tool"], args, timeout=90)
                    return {"ok": True, "service": meta["service"], "tool": meta["tool"],
                            "orig_name": meta["orig_name"], "text": result.get("text") or ""}
                except MCPError as exc:
                    return {"ok": False, "error": str(exc)}
            inst = self._custom_instances.get(meta["id"])
            client = inst.get("client") if inst else None
            if not client:
                return {"ok": False, "error": "Свой MCP-сервер не подключён"}
            try:
                result = client.call_tool(meta["tool"], args, timeout=90)
                return {"ok": True, "service": meta["service"], "tool": meta["tool"],
                        "orig_name": meta["orig_name"], "text": result.get("text") or ""}
            except MCPError as exc:
                return {"ok": False, "error": str(exc)}

    def call_mcp_tool(self, target, tool, arguments=None):
        """Вызов MCP-инструмента из блока команды по id сервиса или custom-сервера."""
        target = str(target or "").strip()
        tool = str(tool or "").strip()
        args = arguments if isinstance(arguments, dict) else {}
        if not target:
            return {"ok": False, "error": "не выбран MCP-сервис"}
        if not tool:
            return {"ok": False, "error": "не выбран инструмент MCP"}
        if target in CATALOG_BY_ID:
            with self.lock:
                service = CATALOG_BY_ID[target]
                name = service.get("name") or target
                if target not in self.state.get("installed", {}):
                    return {"ok": False, "error": f"MCP-сервис «{name}» не установлен"}
                if not self.state.get("enabled"):
                    return {"ok": False, "error": "MCP выключен общим переключателем"}
                info = self.state["installed"].get(target) or {}
                if not info.get("enabled"):
                    return {"ok": False, "error": f"MCP-сервис «{name}» выключен"}
                known = {t.get("name") for t in service.get("tools") or []}
                if tool not in known:
                    return {"ok": False, "error": f"у сервиса «{name}» нет инструмента «{tool}»"}
            return self.assistant_call(f"mcp__{target}__{tool}", args)
        with self.lock:
            item = next((c for c in self.state.get("custom") or []
                         if c.get("id") == target), None)
            if not item:
                return {"ok": False, "error": f"MCP-сервис «{target}» не найден"}
            name = str(item.get("name") or target)
            if not self.state.get("enabled"):
                return {"ok": False, "error": "MCP выключен общим переключателем"}
            if not item.get("enabled"):
                return {"ok": False, "error": f"свой MCP-сервер «{name}» выключен"}
            self._ensure_connections_locked()
            full = None
            for key, meta in self._assistant_registry_locked().items():
                if (meta.get("kind") == "custom" and meta.get("id") == target
                        and meta.get("tool") == tool):
                    full = key
                    break
            if not full:
                inst = self._custom_instances.get(target) or {}
                detail = str(inst.get("detail") or "").strip()
                if not detail:
                    known = {t.get("name") for t in inst.get("tools") or []}
                    detail = ("у сервера нет инструмента «" + tool + "»") if known else "сервер не подключён"
                return {"ok": False, "error": f"MCP-сервер «{name}»: {detail}"}
        return self.assistant_call(full, args)

    def shutdown(self):
        with self.lock:
            self._stop_all_locked()
