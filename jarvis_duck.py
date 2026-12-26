#!/usr/bin/env python3
"""Приглушение чужого звука на время речи JARVIS.

Работает через pactl/PipeWire: запоминает громкость уже играющих sink-input
(музыка, видео, браузер) и опускает её до duck-level. Поток самой озвучки
создаётся уже после старта, поэтому под приглушение не попадает. После
окончания речи исходные значения возвращаются.
"""
from __future__ import annotations

import atexit
import re
import shutil
import subprocess
import threading


class DuckController:
    def __init__(self, level: int = 30):
        self.level = max(1, min(100, int(level)))
        self._lock = threading.RLock()
        self._depth = 0
        self._saved: dict[int, int] = {}

    @staticmethod
    def parse_sink_inputs(text: str) -> dict[int, int]:
        """Разобрать `pactl list sink-inputs` -> {id: громкость в %}.

        В разных версиях pactl формат немного отличается, но заголовок
        «Sink Input #N» и Volume: ... / NN% / ... стабильны.
        """
        result: dict[int, int] = {}
        current: int | None = None
        for line in (text or "").splitlines():
            match = re.match(r"\s*Sink Input #(\d+)\b", line)
            if match:
                current = int(match.group(1))
                continue
            if current is None or "Volume:" not in line:
                continue
            vol = re.search(r"/\s*(\d+)%", line)
            if vol is None:
                vol = re.search(r"(\d+)%", line)
            if vol is not None:
                # Не срезаем >100 %: в PulseAudio допустимо усиление, и
                # после речи громкость должна вернуться ровно как была.
                result[current] = max(0, int(vol.group(1)))
        return result

    def _pactl(self, args: list[str]) -> subprocess.CompletedProcess | None:
        exe = shutil.which("pactl")
        if not exe:
            return None
        try:
            return subprocess.run(
                [exe, *args], capture_output=True, text=True, timeout=4)
        except (OSError, subprocess.TimeoutExpired):
            return None

    def _sink_inputs(self) -> dict[int, int]:
        proc = self._pactl(["list", "sink-inputs"])
        if proc is None or proc.returncode != 0:
            return {}
        return self.parse_sink_inputs(proc.stdout)

    def _set_volume(self, stream_id: int, percent: int) -> None:
        # При восстановлении сохраняем и усиление >100 %, если оно было.
        self._pactl(["set-sink-input-volume", str(stream_id),
                     f"{max(0, int(percent))}%"])

    def start(self, level: int | None = None) -> bool:
        """Начать сессию приглушения; True — сессия открыта."""
        with self._lock:
            if self._depth:
                self._depth += 1
                return True
            self._depth = 1
            if level is not None:
                self.level = max(1, min(100, int(level)))
            try:
                self._saved = self._sink_inputs()
                for stream_id, original in self._saved.items():
                    # Только приглушаем: уже тихий поток не должен стать
                    # громче из-за фиксированного duck-level.
                    self._set_volume(stream_id, min(original, self.level))
            except Exception:
                self._saved = {}
                self._depth = 0
                raise
            return True

    def stop(self) -> None:
        """Закрыть одну сессию; на последней вернуть исходную громкость."""
        with self._lock:
            if self._depth <= 0:
                return
            self._depth -= 1
            if self._depth:
                return
            saved, self._saved = self._saved, {}
            for stream_id, percent in saved.items():
                self._set_volume(stream_id, percent)

    def restore_all(self) -> None:
        """Аварийное восстановление (atexit/перезапуск)."""
        with self._lock:
            self._depth = 0
            saved, self._saved = self._saved, {}
            for stream_id, percent in saved.items():
                self._set_volume(stream_id, percent)


DUCK = DuckController()
atexit.register(DUCK.restore_all)
