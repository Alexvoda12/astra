#!/usr/bin/env python3
"""Удерживает нативный PipeWire echo-cancel, пока работает голосовой ассистент.

Pulse-обёртка module-echo-cancel в PipeWire 1.6 не передаёт monitor.mode
в нативный модуль, поэтому загружаем libpipewire-module-echo-cancel через
pw-cli и держим его клиент открытым. При завершении helper (SIGTERM/SIGINT)
закрывает pw-cli, и загруженный модуль выгружается вместе с ним.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def main() -> int:
    args = sys.argv[1] if len(sys.argv) > 1 else ""
    if not args:
        return 2
    parent_pid = 0
    try:
        parent_pid = int(os.environ.get("JARVIS_AEC_PARENT_PID", "0"))
    except ValueError:
        parent_pid = 0

    proc = subprocess.Popen(
        ["pw-cli"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    if proc.stdin is None:
        return 1

    try:
        proc.stdin.write("load-module libpipewire-module-echo-cancel " + args + "\n")
        proc.stdin.flush()
    except (BrokenPipeError, OSError):
        return 1

    stopping = False

    def stop(*_args) -> None:
        nonlocal stopping
        if stopping:
            return
        stopping = True
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write("quit\n")
                proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    while not stopping:
        if proc.poll() is not None:
            return 1
        # Если голосовой процесс исчез (в том числе kill -9), не оставляем
        # виртуальный источник и захват микрофона висеть в графе.
        if parent_pid > 0 and not Path(f"/proc/{parent_pid}").exists():
            stop()
        time.sleep(0.2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
