#!/usr/bin/env python3
"""Безопасный fake-CLI для демонстрации и интеграционных тестов Agent Manager.

Пишет NDJSON-события в stdout. Не требует сети и не запускает реальные команды.
Режимы: demo, echo, slow, permission, error, auth, quota, hang, secret, env.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--version", action="store_true")
    parser.add_argument("--mode", default="demo")
    parser.add_argument("--resume", default="")
    parser.add_argument("--provider", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--prompt", default="")
    parser.add_argument("prompt_pos", nargs="*")
    args, _unknown = parser.parse_known_args()

    if args.version:
        print("mock-agent 1.0.0")
        return 0

    prompt = (args.prompt or " ".join(args.prompt_pos) or "").strip()
    session_id = args.resume or f"mock-{os.getpid()}-{int(time.time())}"
    mode = args.mode

    emit({"type": "session", "session_id": session_id})

    if mode == "error":
        emit({"type": "error", "message": "Mock failure: тестовая ошибка CLI", "code": 2})
        print("mock stderr: подробности ошибки", file=sys.stderr, flush=True)
        return 2

    if mode == "auth":
        print("Error: Not logged in. Run `codex login` or set CODEX_API_KEY.",
              file=sys.stderr, flush=True)
        return 1

    if mode == "quota":
        emit({
            "type": "error",
            "message": "Add usage credits or subscribe to continue (provider quota).",
            "code": "provider.quota",
            "status": 402,
        })
        return 1

    if mode == "hang":
        emit({"type": "output", "text": "Mock: процесс завис и ждёт остановки..."})
        while True:
            time.sleep(1)

    if mode == "secret":
        emit({"type": "output", "text": "Authorization: Bearer testtoken1234567890"})
        emit({"type": "output", "text": "api_key=sk-test-1234567890abcdefghij"})
        if "ASTRA_TEST_TOKEN" in os.environ:
            emit({"type": "output", "text": "token=" + os.environ["ASTRA_TEST_TOKEN"]})
        emit({"type": "output", "text": "Секреты показаны только для проверки редактора."})
        emit({"type": "output", "text": "Готово."})
        return 0

    if mode == "env":
        token = os.environ.get("ASTRA_TEST_TOKEN", "")
        emit({"type": "output", "text": f"env token: {token}"})
        emit({"type": "output", "text": "Готово."})
        return 0

    if mode == "echo":
        emit({"type": "output", "text": f"Mock echo: {prompt or '(пустой промпт)'}"})
        emit({"type": "output", "text": "Готово."})
        return 0

    if mode == "slow":
        for i in range(1, 5):
            emit({"type": "output", "text": f"{prompt or 'slow'}: шаг {i}"})
            time.sleep(0.15)
        emit({"type": "output", "text": "Готово."})
        return 0

    if mode == "delete_permission":
        emit({"type": "output", "text": f"Задача принята: {prompt or 'удаление'}"})
        emit({
            "type": "permission_request",
            "request_id": "perm-delete-1",
            "tool": "shell",
            "description": "Разрешить удалить каталог: rm -rf demo-dir?",
            "input": {"command": "rm -rf demo-dir"},
        })
        try:
            line = sys.stdin.readline()
        except Exception:
            line = ""
        allowed = line.strip().lower() in {"y", "yes", "д", "да", "allow", "1"}
        emit({"type": "output", "text": "Удаление разрешено." if allowed else "Удаление запрещено."})
        return 0

    # demo / permission: показываем инструмент, запрос разрешения и изменение файла.
    emit({"type": "output", "text": f"Задача принята: {prompt or 'демо-задача'}"})
    emit({
        "type": "tool_call",
        "id": "tool-demo-1",
        "name": "shell",
        "input": {"command": "echo demo"},
        "status": "running",
    })
    emit({
        "type": "permission_request",
        "request_id": "perm-demo-1",
        "tool": "shell",
        "description": "Разрешить выполнить тестовую команду echo demo?",
        "input": {"command": "echo demo"},
    })
    line = ""
    try:
        line = sys.stdin.readline()
    except Exception:
        line = ""
    allowed = line.strip().lower() in {"y", "yes", "д", "да", "allow", "1"}
    if allowed:
        emit({
            "type": "tool_call",
            "id": "tool-demo-1",
            "name": "shell",
            "input": {"command": "echo demo"},
            "status": "completed",
            "output": "demo",
            "exit_code": 0,
        })
        emit({
            "type": "file_change",
            "status": "completed",
            "changes": [{"path": "demo.txt", "kind": "update"}],
        })
        emit({"type": "output", "text": "Разрешение получено. Демо завершено."})
    else:
        emit({
            "type": "tool_call",
            "id": "tool-demo-1",
            "name": "shell",
            "input": {"command": "echo demo"},
            "status": "cancelled",
            "output": "Разрешение отклонено",
        })
        emit({"type": "output", "text": "Разрешение отклонено. Демо завершено."})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
