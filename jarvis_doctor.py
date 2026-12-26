#!/usr/bin/env python3
"""Диагностика и резервное копирование JARVIS.

Запуск:
  python3 jarvis_doctor.py
  python3 jarvis_doctor.py --backup
  python3 jarvis_doctor.py --json

Модуль не читает содержимое секретов и не печатает ключи/пароли.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path

import jarvis_guard
import jarvis_memory

HOME = Path.home()
MODELS = HOME / ".jarvis_models"
LOGS = HOME / ".jarvis_logs"
BACKUPS = HOME / "jarvis_backups"
SETTINGS = HOME / ".jarvis_gui.json"


def _check(name: str, ok: bool, detail: str, hint: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail, "hint": hint}


def _settings() -> dict:
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:                            # noqa: BLE001
        return {}


def _voice_check(settings: dict) -> dict:
    name = str(settings.get("voice") or "sil-baya")
    try:
        import tts
        key = tts.resolve_voice(name)
        if key is None:
            return _check("Голос", False, f"неизвестный голос: {name}",
                          "выберите sil-baya или локальный piper")
        if key.startswith("sil-"):
            ok = tts.silero_available()
            return _check("Голос", ok, f"{key}: " +
                          ("модель на диске" if ok else "модели нет"),
                          "" if ok else "модель скачается при первом синтезе")
        ok = tts.piper_available(key)
        return _check("Голос Piper", ok, f"{key}: " +
                      ("модель на диске" if ok else "модели нет"),
                      "" if ok else "будет использован локальный Silero fallback")
    except Exception as e:                       # noqa: BLE001
        return _check("Голос", False, f"ошибка проверки: {e}")


def check_all() -> list[dict]:
    """Собрать короткий отчёт о готовности без сетевых запросов."""
    out: list[dict] = []
    settings = _settings()
    chosen_voice = str(settings.get("voice") or "sil-baya")
    needs_piper = not chosen_voice.startswith("sil")
    py_ok = sys.version_info >= (3, 11)
    out.append(_check("Python", py_ok,
                      f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
                      "" if py_ok else "нужен Python 3.11+"))

    sec_ok, sec_detail = jarvis_guard.secrets_health()
    out.append(_check("Секреты", sec_ok, sec_detail,
                      "" if sec_ok else "chmod 600 ~/.jarvis_secrets.json"))

    provider = str(settings.get("llm_provider") or "ollama").strip().lower()
    if provider == "groq":
        key = (os.environ.get("GROQ_API_KEY")
               or jarvis_guard.read_secrets().get("groq_api_key") or "")
        out.append(_check("Ключ Groq", bool(str(key).strip()),
                          "есть" if key else "не найден",
                          "" if key else "добавьте groq_api_key в секреты"))
    else:
        key = (os.environ.get("OLLAMA_API_KEY")
               or jarvis_guard.read_secrets().get("ollama_api_key") or "")
        out.append(_check("Ключ Ollama", bool(str(key).strip()),
                          "есть" if key else "не найден",
                          "" if key else "добавьте ollama_api_key в секреты"))

    stt_name = str(settings.get("stt_model") or "small").strip()
    if stt_name not in ("tiny", "base", "small", "medium", "large-v3"):
        stt_name = "small"
    stt = MODELS / f"faster-whisper-{stt_name}"
    out.append(_check("Модель STT", stt.is_dir(),
                      f"{stt_name} на диске" if stt.is_dir()
                      else f"{stt_name} не скачана",
                      "" if stt.is_dir()
                      else "запустите voice.py для загрузки"))

    kws = MODELS / "vosk-model-small-ru-0.22"
    out.append(_check("Модель wake", kws.is_dir(),
                      "Vosk на диске" if kws.is_dir() else "Vosk не скачана",
                      "" if kws.is_dir() else "скачается при первом запуске"))

    hypr = shutil.which("hyprctl")
    out.append(_check(
        "STT-контекст", True,
        "окна Hyprland + недавние файлы" if hypr
        else "приложения и недавние файлы (hyprctl не найден)",
        "" if hypr else "без hyprctl подсказки по заголовкам окон недоступны"))
    pactl, playerctl = shutil.which("pactl"), shutil.which("playerctl")
    quick_ok = bool(pactl and playerctl)
    out.append(_check(
        "Короткие команды", quick_ok,
        "pactl + playerctl" if quick_ok else "нет pactl и/или playerctl",
        "" if quick_ok else "«тише», «стоп» и «продолжи» могут не сработать"))

    try:
        import tts
        out.append(_check("Silero", tts.silero_available(),
                          "модели на диске" if tts.silero_available()
                          else "моделей нет",
                          "" if tts.silero_available()
                          else "запустите синтез silero для загрузки"))
        pv = tts.list_piper_voices()
        if pv:
            out.append(_check("Piper", True, ", ".join(pv)))
        elif needs_piper:
            out.append(_check("Piper", True, "локальной модели нет — "
                              "сработает Silero fallback",
                              "можно скачать piper позже"))
        else:
            out.append(_check("Piper", True, "не нужен: выбран Silero"))
    except Exception as e:                       # noqa: BLE001
        out.append(_check("TTS", False, f"ошибка: {e}"))

    try:
        import sounddevice as sd
        dev = sd.query_devices(kind="input")
        out.append(_check("Микрофон", True, str(dev.get("name", "вход"))[:80]))
    except Exception as e:                       # noqa: BLE001
        out.append(_check("Микрофон", False, f"нет входа: {e}",
                          "проверьте PipeWire/устройство"))

    aec_mod = next(Path("/usr/lib").glob(
        "pipewire-*/libpipewire-module-echo-cancel.so"), None)
    aec_ok = bool(shutil.which("pactl") and shutil.which("parec") and aec_mod)
    out.append(_check(
        "Подавление эха", aec_ok,
        "PipeWire echo-cancel готов" if aec_ok else "нет pactl/parec или модуля",
        "" if aec_ok else "будет обычный микрофон без AEC"))

    try:
        free_gb = shutil.disk_usage(str(HOME)).free / 1024**3
        out.append(_check("Диск", free_gb >= 2.0, f"свободно {free_gb:.1f} ГБ",
                          "" if free_gb >= 2.0 else "мало места: нужно хотя бы 2 ГБ"))
    except Exception as e:                       # noqa: BLE001
        out.append(_check("Диск", False, f"не удалось: {e}"))

    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        probe = LOGS / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        out.append(_check("Логи", True, str(LOGS)))
    except Exception as e:                       # noqa: BLE001
        out.append(_check("Логи", False, f"нет записи: {e}"))

    out.append(_voice_check(settings))
    notify = shutil.which("notify-send")
    out.append(_check("Уведомления", bool(notify),
                      notify or "notify-send не найден",
                      "" if notify else "таймеры будут только озвучиваться"))

    grim = shutil.which("grim")
    tess = shutil.which("tesseract")
    langs = ""
    ocr_ok = bool(grim and tess)
    if tess:
        try:
            proc = subprocess.run(["tesseract", "--list-langs"],
                                  capture_output=True, text=True, timeout=5)
            langs = proc.stdout
            ocr_ok = ocr_ok and "rus" in langs and "eng" in langs
        except Exception:                       # noqa: BLE001
            ocr_ok = False
    out.append(_check(
        "Экран/OCR", ocr_ok,
        ("grim + tesseract (rus, eng)" if ocr_ok
         else "нужны grim и tesseract с языками rus/eng"),
        "" if ocr_ok else "понимание экрана будет недоступно"))

    paste, copy = shutil.which("wl-paste"), shutil.which("wl-copy")
    out.append(_check(
        "Буфер обмена", bool(paste and copy),
        "wl-paste + wl-copy" if paste and copy else "нет wl-paste/wl-copy",
        "" if paste and copy else "команды буфера обмена Wayland недоступны"))

    cal = shutil.which("calcurse")
    out.append(_check(
        "Календарь", bool(cal),
        "calcurse готов" if cal else "calcurse не найден",
        "" if cal else "брифинг будет без событий календаря"))

    rag_ok = False
    rag_detail = "FTS5 недоступен"
    try:
        db = sqlite3.connect(":memory:")
        db.execute("CREATE VIRTUAL TABLE probe USING fts5(text)")
        db.close()
        rag_ok = True
        dirs = [HOME / n for n in
                ("Documents", "Документы", "Notes", "notes", "Desktop",
                 "Рабочий стол")]
        found = [p.name for p in dirs if p.is_dir()]
        rag_detail = "SQLite FTS5 готов" + (
            ", папки: " + ", ".join(found) if found else ", папок пока нет")
        rag_detail += (", PDF: pdftotext" if shutil.which("pdftotext")
                       else ", PDF: без pdftotext")
    except Exception as e:                       # noqa: BLE001
        rag_detail = f"FTS5: {e}"
    out.append(_check(
        "Локальный RAG", rag_ok, rag_detail,
        "" if rag_ok else "поиск по документам будет недоступен"))

    memory_ok = False
    memory_detail = "не удалось открыть"
    try:
        # Только схема и счётчики; содержимое памяти в лог не попадает.
        store = jarvis_memory.MemoryStore(import_legacy=False)
        counts = store.counts()
        total = sum(counts.values())
        memory_detail = (f"SQLite: {total} записей "
                         f"(факты {counts['fact']}, "
                         f"предпочтения {counts['preference']}, "
                         f"умения {counts['skill']}, "
                         f"сводки {counts['summary']})")
        memory_ok = True
    except Exception as e:                       # noqa: BLE001
        memory_detail = f"ошибка: {e}"
    out.append(_check(
        "Память", memory_ok, memory_detail,
        "" if memory_ok else "проверьте права на ~/.jarvis_memory.sqlite"))
    return out


def format_report(checks: list[dict]) -> str:
    lines = ["JARVIS — проверка систем", ""]
    for c in checks:
        mark = "OK " if c["ok"] else "!! "
        lines.append(f"{mark} {c['name']}: {c['detail']}")
        if c.get("hint"):
            lines.append(f"     → {c['hint']}")
    bad = sum(1 for c in checks if not c["ok"])
    if not bad:
        summary = "всё в порядке"
    else:
        word = ("замечание" if bad % 10 == 1 and bad % 100 != 11 else
                "замечания" if 2 <= bad % 10 <= 4 and not 12 <= bad % 100 <= 14
                else "замечаний")
        summary = f"{bad} {word}"
    lines += ["", f"Итог: {summary}"]
    return "\n".join(lines)


def backup_jarvis(destination: Path | None = None) -> Path:
    """Создать архив кода, настроек, памяти и секретов с правами 600."""
    BACKUPS.mkdir(parents=True, exist_ok=True)
    try:
        BACKUPS.chmod(0o700)
    except OSError:
        pass
    if destination is None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        destination = BACKUPS / f"jarvis_backup_{stamp}.tar.gz"
    # Перед архивированием переносим WAL в основной файл, иначе свежие
    # правки памяти могли бы не попасть в резервную копию.
    for db_name in (".jarvis_memory.sqlite", ".jarvis_metrics.sqlite"):
        db = HOME / db_name
        if not db.is_file():
            continue
        try:
            conn = sqlite3.connect(str(db), timeout=5)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.close()
        except sqlite3.Error:
            pass
    files = [
        "voice.py", "tts.py", "jarvis_web.py", "jarvis_gui.py",
        "jarvis_window.py", "jarvis_guard.py", "jarvis_doctor.py",
        "jarvis_memory.py", "jarvis_metrics.py", "jarvis_duck.py",
        "_deps.py", "weather.py", "README_JARVIS.md",
        "tests/test_jarvis_safety.py", "tests/test_jarvis_close.py",
        "tests/test_diagnostics.py",
        "tests/test_new_skills.py", "tests/test_timers.py",
        "tests/test_wake_fast.py", "tests/test_memory.py", "jarvis_run.py",
        ".jarvis_gui.json", ".jarvis_memory.sqlite", ".jarvis_memory.txt",
        ".jarvis_metrics.sqlite", ".jarvis_secrets.json", ".jarvis_timers.json",
        ".jarvis_greeting.json", "autovoice_enabled.json",
        "myvoicestotext_enabled.json", "voicetoai_enabled.json",
        ".local/share/applications/jarvis-pult.desktop",
        ".local/share/applications/jarvis-settings.desktop",
        ".local/share/applications/jarvis-assistant.desktop",
    ]
    with tarfile.open(destination, "w:gz") as tar:
        for rel in files:
            path = HOME / rel
            if path.is_file():
                tar.add(path, arcname=rel)
    os.chmod(destination, 0o600)
    return destination


def main() -> int:
    ap = argparse.ArgumentParser(description="Проверка и бэкап JARVIS")
    ap.add_argument("--json", action="store_true", help="вывести JSON")
    ap.add_argument("--backup", action="store_true", help="создать архив")
    args = ap.parse_args()
    if args.backup:
        path = backup_jarvis()
        print(path)
        return 0
    checks = check_all()
    if args.json:
        print(json.dumps(checks, ensure_ascii=False, indent=1))
    else:
        print(format_report(checks))
    return 0 if all(c["ok"] for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
