"""Минимальный WebSocket-клиент для OBS WebSocket (только stdlib)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import urllib.parse

from mcp_http import ToolFailure


class WSClosed(ToolFailure):
    pass


class WSClient:
    def __init__(self, url, timeout=8.0):
        parts = urllib.parse.urlsplit(str(url or "").strip())
        if parts.scheme not in ("ws", "wss") or not parts.hostname:
            raise ToolFailure("Адрес OBS WebSocket должен начинаться с ws:// или wss://")
        self.timeout = timeout
        self._buf = bytearray()
        self._fragments = []
        port = parts.port or (443 if parts.scheme == "wss" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        try:
            sock = socket.create_connection((parts.hostname, port), timeout=timeout)
        except OSError as exc:
            raise ToolFailure(f"OBS WebSocket недоступен: {exc}") from None
        if parts.scheme == "wss":
            try:
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(sock, server_hostname=parts.hostname)
            except Exception as exc:  # noqa: BLE001
                sock.close()
                raise ToolFailure(f"Не удалось установить TLS для OBS: {exc}") from None
        self.sock = sock
        self._buf = bytearray()
        self._fragments = []
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = parts.hostname if not parts.port else f"{parts.hostname}:{parts.port}"
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        try:
            self.sock.sendall(req.encode("ascii"))
        except OSError as exc:
            self.close()
            raise ToolFailure(f"OBS WebSocket недоступен: {exc}") from None
        try:
            head = self._read_http_head()
        except ToolFailure:
            self.close()
            raise
        if b"\r\n\r\n" not in head:
            self.close()
            raise ToolFailure("OBS WebSocket закрыл соединение во время рукопожатия")
        headers, _, rest = head.partition(b"\r\n\r\n")
        lines = headers.decode("iso-8859-1", "replace").split("\r\n")
        status = lines[0] if lines else ""
        if " 101 " not in status + " ":
            self.close()
            if " 400 " in status + " ":
                raise ToolFailure("Пароль OBS WebSocket неверный")
            if " 401 " in status + " ":
                raise ToolFailure("Нужна авторизация OBS WebSocket: проверь пароль")
            raise ToolFailure(f"OBS WebSocket отклонил подключение ({status.strip()})")
        expected = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
        ).digest()).decode("ascii")
        accept = ""
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                if name.strip().lower() == "sec-websocket-accept":
                    accept = value.strip()
        if accept and accept != expected:
            self.close()
            raise ToolFailure("OBS WebSocket вернул некорректный ответ рукопожатия")
        self._buf.extend(rest)

    def _read_http_head(self):
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 65536:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                raise ToolFailure("OBS WebSocket не ответил вовремя") from None
            except OSError as exc:
                raise ToolFailure(f"OBS WebSocket недоступен: {exc}") from None
            if not chunk:
                break
            data += chunk
        return data

    def _read_exact(self, n):
        while len(self._buf) < n:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                raise ToolFailure("OBS WebSocket не ответил вовремя") from None
            except OSError as exc:
                raise ToolFailure(f"Соединение с OBS прервано: {exc}") from None
            if not chunk:
                raise WSClosed("OBS WebSocket закрыл соединение")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _read_frame(self):
        first = self._read_exact(2)
        fin = bool(first[0] & 0x80)
        opcode = first[0] & 0x0F
        masked = bool(first[1] & 0x80)
        length = first[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        if length > 8_000_000:
            raise ToolFailure("OBS WebSocket прислал слишком большое сообщение")
        mask = self._read_exact(4) if masked else None
        payload = bytearray(self._read_exact(length)) if length else bytearray()
        if mask:
            for i in range(len(payload)):
                payload[i] ^= mask[i % 4]
        return fin, opcode, bytes(payload)

    def _send_frame(self, opcode, payload=b""):
        payload = payload or b""
        mask = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytearray(payload)
        for i in range(len(masked)):
            masked[i] ^= mask[i % 4]
        try:
            self.sock.sendall(bytes(header) + bytes(masked))
        except OSError as exc:
            raise ToolFailure(f"Соединение с OBS прервано: {exc}") from None

    def send_text(self, text):
        self._send_frame(1, str(text).encode("utf-8"))

    def send_json(self, obj):
        self.send_text(json.dumps(obj, ensure_ascii=False))

    def recv_text(self):
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x8:  # close
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 0
                if code in (4008, 4009, 4003):
                    raise WSClosed("Пароль OBS WebSocket неверный")
                if code == 4004:
                    raise WSClosed("OBS не распознал запрос WebSocket")
                raise WSClosed("OBS WebSocket закрыл соединение")
            if opcode == 0x1:
                self._fragments = [payload]
            elif opcode == 0x0 and self._fragments:
                self._fragments.append(payload)
            else:
                continue
            if fin:
                data = b"".join(self._fragments)
                self._fragments = []
                return data.decode("utf-8", "replace")

    def recv_json(self):
        text = self.recv_text()
        try:
            return json.loads(text)
        except Exception:
            raise ToolFailure("OBS WebSocket прислал некорректный JSON") from None

    def close(self):
        sock = getattr(self, "sock", None)
        if not sock:
            return
        try:
            self._send_frame(0x8, struct.pack("!H", 1000))
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass
        self.sock = None
