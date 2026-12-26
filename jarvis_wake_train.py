#!/usr/bin/env python3
"""Подготовка данных и обучение маленького детектора имени «Джарвис».

Это отдельный инструмент, а не часть живого ассистента. Он умеет:

  record    — записать положительные примеры/негативы/фоновые испытания;
  import    — принять готовые файлы (wav/mp3/m4a/ogg/...) от пользователя;
  prepare   — разобрать inbox/ и уже лежащие в датасете файлы;
  synth     — сгенерировать синтетические примеры голосами Silero;
  train     — обучить маленькую CNN и экспортировать NumPy-модель;
  eval      — посчитать FRR, ложные срабатывания/час и AUC;
  stats     — показать состав датасета.

Данные по умолчанию: ~/.jarvis_wake_data (700/600).
Модель по умолчанию:   ~/.jarvis_models/wake_dzharvis.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

import jarvis_wake_common as wc

try:
    import torch
    from torch import nn
    from torch.utils.data import DataLoader, Dataset
except Exception:                                  # noqa: BLE001
    torch = None
    nn = None
    DataLoader = None
    Dataset = object


POSITIVE_TEXTS = (
    "Джарвис", "Джарвис!", "Джарвис?", "Джарвис,",
    "Эй, Джарвис", "Слушай, Джарвис", "Джарвис, привет",
    "Джарвис, ты тут", "Джарвис, слушай",
)
NEGATIVE_TEXTS = (
    "Сегодня хорошая погода, но вечером обещают дождь.",
    "Надо не забыть купить хлеб и молоко по дороге домой.",
    "Открой, пожалуйста, окно — здесь немного душно.",
    "Я посмотрел новый фильм, он оказался интереснее, чем я думал.",
    "Давай встретимся завтра в три часа у метро.",
    "Сколько времени осталось до конца рабочего дня?",
    "Проверь, пожалуйста, расписание на следующую неделю.",
    "Этот компьютер работает немного медленнее, чем обычно.",
    "В комнате стало прохладно, стоит включить отопление.",
    "Я забыл, где оставил ключи от машины.",
    "Нужно позвонить родителям и узнать, как у них дела.",
    "В магазине на углу снова появились свежие фрукты.",
    "Поставь будильник на семь часов утра.",
    "Мне нравится, как звучит эта песня по радио.",
    "Пожалуйста, напомни мне о встрече через полчаса.",
    "Сегодня пробки на дорогах хуже, чем вчера.",
    "Давай приготовим что-нибудь простое на ужин.",
    "Я не уверен, что успею закончить эту задачу сегодня.",
    "Где находится ближайшая аптека?",
    "Включи, пожалуйста, свет в коридоре.",
    "Какие планы на выходные?",
    "Этот документ нужно распечатать в двух экземплярах.",
    "Я слышал, что завтра будет сильный ветер.",
    "Можно мне чашку чая без сахара?",
    "Проверь, пожалуйста, баланс на карте.",
    "Мы давно не виделись, надо как-нибудь встретиться.",
    "Не забудь выключить компьютер перед уходом.",
    "В парке сегодня очень много людей.",
    "Мне нужно немного времени, чтобы всё обдумать.",
    "Напиши, пожалуйста, список покупок на завтра.",
)

KIND_DIRS = {
    "positive": "positives",
    "negative": "negatives",
    "trial": "trials",
    "noise": "noise",
}
KIND_ALIASES = {
    "positives": "positive", "positive": "positive", "pos": "positive",
    "negatives": "negative", "negative": "negative", "neg": "negative",
    "trials": "trial", "trial": "trial", "test": "trial",
    "noise": "noise", "background": "noise",
}


@dataclass
class Item:
    path: Path
    kind: str
    source: str = "user"
    speaker: str = "user"
    session: str = "default"
    group: str = ""
    text: str = ""
    style: str = ""
    imported_sha1: str = ""

    def __post_init__(self) -> None:
        if not self.group:
            self.group = self.session or self.path.stem


@dataclass
class Prepared:
    train_pos: list[np.ndarray] = field(default_factory=list)
    train_neg: list[np.ndarray] = field(default_factory=list)
    val_pos: list[np.ndarray] = field(default_factory=list)
    val_neg: list[np.ndarray] = field(default_factory=list)
    test_pos: list[np.ndarray] = field(default_factory=list)
    test_neg: list[np.ndarray] = field(default_factory=list)
    noise: list[np.ndarray] = field(default_factory=list)


def _now() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _slug(text: str, limit: int = 48) -> str:
    s = re.sub(r"[^0-9A-Za-zА-Яа-яЁё_-]+", "_", (text or "").strip())
    return (s[:limit].strip("_") or "item")


def _sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _unique_path(folder: Path, stem: str, suffix: str = ".wav") -> Path:
    folder = wc.private_dir(folder)
    base = _slug(stem)
    path = folder / f"{base}{suffix}"
    n = 2
    while path.exists():
        path = folder / f"{base}_{n}{suffix}"
        n += 1
    return path


def _resolve(path: str | Path, root: Path) -> Path:
    p = Path(path).expanduser()
    return p if p.is_absolute() else root / p


def _item_from_entry(entry: dict, root: Path) -> Item | None:
    try:
        p = _resolve(entry["path"], root)
    except (KeyError, TypeError):
        return None
    if not p.is_file():
        return None
    kind = KIND_ALIASES.get(str(entry.get("kind", "")), str(entry.get("kind", "")))
    if kind not in KIND_DIRS:
        return None
    return Item(
        path=p,
        kind=kind,
        source=str(entry.get("source") or "user"),
        speaker=str(entry.get("speaker") or "user"),
        session=str(entry.get("session") or "default"),
        group=str(entry.get("group") or entry.get("session") or p.stem),
        text=str(entry.get("text") or ""),
        style=str(entry.get("style") or ""),
        imported_sha1=str(entry.get("imported_sha1") or ""),
    )


def load_items(root: Path) -> list[Item]:
    items: list[Item] = []
    seen: set[Path] = set()
    for entry in wc.read_manifest(root):
        item = _item_from_entry(entry, root)
        if item is None or item.path in seen:
            continue
        seen.add(item.path)
        items.append(item)
    # Файлы, положенные в папки вручную, тоже подхватываем: иначе легко
    # записать голос, забыть manifest и удивляться пустому датасету.
    for kind, dirname in KIND_DIRS.items():
        folder = root / dirname
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in wc.AUDIO_SUFFIXES:
                continue
            if path in seen:
                continue
            seen.add(path)
            items.append(Item(path=path, kind=kind, source="imported",
                              speaker="user", session=path.parent.name,
                              group=path.parent.name or path.stem,
                              text="", style=""))
    return items


def _append_item(item: Item, root: Path) -> None:
    rel = item.path
    try:
        rel = item.path.relative_to(root)
    except ValueError:
        pass
    wc.append_manifest({
        "path": str(rel),
        "kind": item.kind,
        "source": item.source,
        "speaker": item.speaker,
        "session": item.session,
        "group": item.group,
        "text": item.text,
        "style": item.style,
        "imported_sha1": item.imported_sha1,
        "created": _now(),
    }, root)


def _already_imported(root: Path, sha1: str) -> bool:
    if not sha1:
        return False
    return any(str(e.get("imported_sha1") or "") == sha1
               for e in wc.read_manifest(root))


def import_file(root: Path, src: Path, kind: str, *, speaker: str = "user",
                session: str = "", group: str = "", source: str = "user",
                text: str = "", style: str = "",
                split_above: float = 2.2) -> list[Item]:
    """Добавить один файл в датасет. Положительные длинные файлы режутся."""
    src = src.expanduser()
    if not src.is_file():
        raise FileNotFoundError(src)
    kind = KIND_ALIASES.get(kind, kind)
    if kind not in KIND_DIRS:
        raise ValueError(f"неизвестный kind: {kind}")
    session = session or f"{kind}-{src.stem}"
    group = group or session
    sha1 = _sha1_file(src)
    if _already_imported(root, sha1):
        print(f"  уже импортирован: {src.name}")
        return []
    try:
        audio = wc.load_audio(src)
    except Exception as e:                          # noqa: BLE001
        print(f"  пропускаю {src.name}: {e}")
        return []
    if audio.size == 0:
        print(f"  пустой файл: {src.name}")
        return []
    folder = wc.private_dir(root / KIND_DIRS[kind])
    stamp = _now()
    made: list[Item] = []
    if kind == "positive":
        segments = wc.segment_speech(audio) if audio.size > int(
            split_above * wc.SAMPLE_RATE) else []
        if not segments:
            trimmed = wc.trim_speech(audio)
            segments = [trimmed] if trimmed.size else []
        if not segments:
            print(f"  в {src.name} не найдено речи — пропускаю")
            return []
        for i, seg in enumerate(segments):
            if i == 0 and len(segments) == 1:
                out = _unique_path(folder, f"pos_{session}_{stamp}_{src.stem}")
            else:
                out = _unique_path(
                    folder, f"pos_{session}_{stamp}_{src.stem}_{i:03d}")
            wc.save_wav(out, seg)
            item = Item(out, kind, source, speaker, session, group,
                        text, style, sha1)
            _append_item(item, root)
            made.append(item)
        print(f"  + {len(made)} поз. из {src.name}")
    else:
        out = _unique_path(folder, f"{kind}_{session}_{stamp}_{src.stem}")
        wc.save_wav(out, audio)
        item = Item(out, kind, source, speaker, session, group,
                    text, style, sha1)
        _append_item(item, root)
        made.append(item)
        print(f"  + {kind}: {src.name} -> {out.name}")
    return made


def _infer_meta(path: Path, inbox: Path) -> tuple[str, str, str]:
    """Достать speaker/session из inbox/positive/<speaker>/<session>/..."""
    rel = path.relative_to(inbox)
    parts = rel.parts
    speaker = parts[1] if len(parts) >= 3 else "user"
    session = parts[2] if len(parts) >= 4 else f"{parts[0]}-{path.stem}"
    # Одна сессия = одна группа: иначе куски одной длинной записи могут
    # попасть и в train, и в test, и метрика станет слишком оптимистичной.
    return speaker, session, session


def cmd_prepare(args) -> int:
    root = wc.private_dir(Path(args.data).expanduser())
    for name in ("positives", "negatives", "trials", "noise"):
        wc.private_dir(root / name)
    inbox = wc.private_dir(root / "inbox")
    for name in ("positive", "negative", "trial", "noise"):
        wc.private_dir(inbox / name)
    made = 0
    if inbox.is_dir():
        for folder in sorted(inbox.iterdir()):
            if not folder.is_dir() or folder.name not in KIND_ALIASES:
                continue
            kind = KIND_ALIASES[folder.name]
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or path.suffix.lower() not in wc.AUDIO_SUFFIXES:
                    continue
                speaker, session, group = _infer_meta(path, inbox)
                made += len(import_file(
                    root, path, kind, speaker=speaker, session=session,
                    group=group, source="user", split_above=args.split_above))
    # Уже лежащие в папках файлы без manifest тоже добавляем в manifest.
    registered = set()
    for entry in wc.read_manifest(root):
        try:
            registered.add(str(_resolve(entry.get("path", ""), root)))
        except Exception:                        # noqa: BLE001
            pass
    for item in load_items(root):
        if str(item.path) not in registered:
            _append_item(item, root)
    counts: dict[str, int] = {}
    for item in load_items(root):
        counts[f"{item.kind}/{item.source}"] = counts.get(
            f"{item.kind}/{item.source}", 0) + 1
    print(f"Готово. Датасет: {root}")
    for key in sorted(counts):
        print(f"  {key}: {counts[key]}")
    if not made and not counts:
        print("  Пока пусто. Положите файлы в inbox/positive, "
              "inbox/negative, inbox/trial или запустите record.")
    return 0


def cmd_import(args) -> int:
    root = wc.private_dir(Path(args.data).expanduser())
    made = 0
    for raw in args.paths:
        p = Path(raw).expanduser()
        files = ([p] if p.is_file() else
                 sorted(q for q in p.rglob("*")
                        if q.is_file() and q.suffix.lower() in wc.AUDIO_SUFFIXES)
                 if p.is_dir() else [])
        if not files:
            print(f"Не найден аудиофайл: {raw}")
            continue
        for path in files:
            made += len(import_file(
                root, path, args.kind, speaker=args.speaker,
                session=args.session, group=args.group, source=args.source,
                text=args.text, style=args.style,
                split_above=args.split_above))
    print(f"Импортировано записей: {made}")
    return 0 if made else 1


def _assistant_pids() -> list[str]:
    try:
        import subprocess
        out = subprocess.run(["pgrep", "-af", "voice.py"],
                             capture_output=True, text=True, timeout=2)
        return [line for line in out.stdout.splitlines()
                if "voice.py" in line and "pgrep" not in line]
    except Exception:                              # noqa: BLE001
        return []


def _list_devices() -> None:
    import sounddevice as sd
    print(sd.query_devices())
    try:
        print(f"По умолчанию вход: {sd.query_devices(kind='input')['name']}")
    except Exception as e:                        # noqa: BLE001
        print(f"Вход по умолчанию недоступен: {e}")


def _record_block(duration: float, sr: int, device) -> np.ndarray:
    import sounddevice as sd
    try:
        rec = sd.rec(int(duration * sr), samplerate=sr, channels=1,
                     dtype="float32", device=device)
        sd.wait()
        return np.asarray(rec, dtype=np.float32).reshape(-1)
    except Exception:
        # Некоторые USB-микрофоны не умеют 16 кГц; берём их частоту.
        info = sd.query_devices(device, "input")
        native = int(round(float(info["default_samplerate"])))
        rec = sd.rec(int(duration * native), samplerate=native, channels=1,
                     dtype="float32", device=device)
        sd.wait()
        x = np.asarray(rec, dtype=np.float32).reshape(-1)
        return wc.resample_audio(x, native, sr)


def cmd_record(args) -> int:
    if args.list_devices:
        _list_devices()
        return 0
    pids = _assistant_pids()
    if pids and not args.force:
        print("Ассистент сейчас слушает микрофон:")
        for line in pids:
            print("  " + line)
        print("Остановите его, иначе он будет просыпаться на ваши «Джарвис».")
        print("Можно продолжить с --force, но качество записи будет хуже.")
        return 2
    root = wc.private_dir(Path(args.data).expanduser())
    kind = KIND_ALIASES.get(args.kind, args.kind)
    if kind not in KIND_DIRS:
        print(f"Неизвестный kind: {args.kind}")
        return 2
    folder = wc.private_dir(root / KIND_DIRS[kind])
    session = args.session or f"record-{_now()}"
    speaker = args.speaker or "user"
    sr = wc.SAMPLE_RATE
    if kind == "positive":
        styles = ("обычно", "тихо", "громко", "быстро", "медленно",
                  "издалека", "вопросительно", "с лёгким шумом")
        duration = args.duration or 1.7
        default_text = "Джарвис"
    elif kind == "negative":
        styles = ("обычная фраза", "тихо", "быстро", "фон комнаты",
                  "речь без имени", "шум/музыка")
        duration = args.duration or 4.0
        default_text = "без имени"
    else:
        styles = ("фон/речь без имени", "музыка/телевизор", "тишина комнаты")
        duration = args.duration or 30.0
        default_text = "без имени"
    if args.count <= 0:
        print("--count должен быть > 0")
        return 2
    print(f"Запись: {kind}, {args.count} шт. по {duration:.1f} с, "
          f"устройство: {args.device or 'по умолчанию'}")
    print("Не произносите имя, если это негатив/испытание. "
          "Говорите в обычном темпе.")
    made = 0
    for i in range(args.count):
        style = styles[i % len(styles)]
        if args.auto:
            if i:
                time.sleep(max(0.0, args.gap))
        else:
            try:
                input(f"[{i + 1}/{args.count}] {style}. "
                      f"Enter — запись, Ctrl+C — выход... ")
            except EOFError:
                break
        print(f"  говорите: {default_text}  ({style})", flush=True)
        time.sleep(0.18)
        try:
            audio = _record_block(duration, sr, args.device)
        except Exception as e:                    # noqa: BLE001
            print(f"  ошибка записи: {e}")
            return 1
        if audio.size == 0:
            print("  пустая запись — пропускаю")
            continue
        out = _unique_path(folder, f"{kind}_{session}_{i:03d}_{style}")
        wc.save_wav(out, audio)
        item = Item(out, kind, "user", speaker, session, session,
                    default_text, style)
        _append_item(item, root)
        print(f"  + {out.name}  ({wc.rms_db(audio):.0f} dBFS)")
        made += 1
    print(f"Записано: {made}. Каталог: {root / KIND_DIRS[kind]}")
    return 0


def _time_change(x: np.ndarray, factor: float) -> np.ndarray:
    """factor > 1 — быстрее; меняет длину, а не частоту дискретизации."""
    if abs(factor - 1.0) < 1e-3 or x.size < 10:
        return np.asarray(x, dtype=np.float32)
    n = max(1, int(round(x.size / factor)))
    return np.interp(np.linspace(0, x.size - 1, n),
                     np.arange(x.size, dtype=np.float64),
                     x).astype(np.float32)


def cmd_synth(args) -> int:
    try:
        import tts
    except Exception as e:                        # noqa: BLE001
        print(f"TTS недоступен: {e}")
        return 1
    root = wc.private_dir(Path(args.data).expanduser())
    voices = args.voices or tts.list_silero_voices()
    if not voices:
        print("Нет доступных голосов Silero.")
        return 1
    if args.per_voice < 0:
        print("--per-voice должен быть >= 0")
        return 2
    rng = np.random.default_rng(args.seed)
    made = 0
    tmp = wc.private_dir(Path("/tmp/opencode/wake_synth"))
    for vi, voice in enumerate(voices, 1):
        print(f"[{vi}/{len(voices)}] {voice}")
        for i in range(args.per_voice):
            text = str(POSITIVE_TEXTS[(i + vi) % len(POSITIVE_TEXTS)])
            factor = float(rng.choice([0.9, 1.0, 1.0, 1.1]))
            out = root / "positives" / (
                f"pos_synth_{_slug(voice)}_{i:03d}_"
                f"{_slug(text)}_{factor:.2f}.wav")
            if out.exists() and not args.force:
                continue
            try:
                tts.render_silero(text, voice, path=str(tmp / "take.wav"))
                audio = wc.load_audio(tmp / "take.wav")
                audio = _time_change(audio, factor)
                wc.save_wav(out, audio)
            except Exception as e:                # noqa: BLE001
                print(f"  ошибка {voice} #{i}: {e}")
                continue
            _append_item(Item(
                out, "positive", "synthetic", voice, f"synth-{voice}",
                f"synth-{voice}", text, f"synth-{factor:.2f}"), root)
            made += 1
            if made % 20 == 0:
                print(f"  готово {made}...")
        for i in range(args.negatives):
            text = NEGATIVE_TEXTS[(i + vi * 3) % len(NEGATIVE_TEXTS)]
            out = root / "negatives" / (
                f"neg_synth_{_slug(voice)}_{i:03d}.wav")
            if out.exists() and not args.force:
                continue
            try:
                tts.render_silero(text, voice, path=str(tmp / "take.wav"))
                wc.save_wav(out, wc.load_audio(tmp / "take.wav"))
            except Exception as e:                # noqa: BLE001
                print(f"  ошибка neg {voice} #{i}: {e}")
                continue
            _append_item(Item(
                out, "negative", "synthetic", voice, f"synth-{voice}",
                f"synth-{voice}", text, "synth-negative"), root)
            made += 1
    print(f"Синтезировано записей: {made}. Каталог: {root}")
    return 0


# --- Обучение ---------------------------------------------------------------

if nn is not None:
    class WakeCNN(nn.Module):
        """Маленькая CNN: ~80k параметров, вход 1x40x98."""

        def __init__(self, channels: tuple[int, ...] = (16, 32, 64, 96)):
            super().__init__()
            self.channels = tuple(channels)
            self.convs = nn.ModuleList()
            self.bns = nn.ModuleList()
            prev = 1
            for c in self.channels:
                self.convs.append(nn.Conv2d(prev, c, 3, padding=1, bias=False))
                self.bns.append(nn.BatchNorm2d(c))
                prev = c
            self.dropout = nn.Dropout(0.20)
            self.fc = nn.Linear(prev, 1)

        def forward(self, x):
            for i, (conv, bn) in enumerate(zip(self.convs, self.bns)):
                x = torch.relu(bn(conv(x)))
                if i < len(self.channels) - 1:
                    x = torch.max_pool2d(x, 2)
            x = x.mean(dim=(2, 3))
            return self.fc(self.dropout(x))
else:
    WakeCNN = None


def _torch_ready() -> bool:
    if torch is None:
        print("PyTorch не установлен. Нужен: "
              "~/.venvs/tts/bin/python -m pip install torch --index-url "
              "https://download.pytorch.org/whl/cpu")
        return False
    return True


def _load_audio_limit(path: Path, max_sec: float = 180.0) -> np.ndarray:
    x = wc.load_audio(path)
    cap = int(max_sec * wc.SAMPLE_RATE)
    if x.size > cap:
        # Не режем начало: там может быть речь; берём случайный участок
        # детерминированно по имени, чтобы eval был воспроизводим.
        seed = int(hashlib.sha1(str(path).encode()).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed)
        start = int(rng.integers(0, x.size - cap + 1))
        x = x[start:start + cap]
    return x.astype(np.float32, copy=False)


def _prepare_positive(path: Path) -> np.ndarray:
    x = wc.load_audio(path)
    y = wc.trim_speech(x)
    return y if y.size else wc.trim_speech(x[:int(3 * wc.SAMPLE_RATE)])


def _split_items(items: list[Item], seed: int,
                 val_fraction: float = 0.15,
                 test_fraction: float = 0.15) -> dict[str, str]:
    """Разбить по группам, но при малом числе групп — по файлам."""
    rng = np.random.default_rng(seed)
    out: dict[str, str] = {}
    # Отдельно для каждого kind/source: иначе синтетика может занять весь
    # тест, а реальные записи — весь train (или наоборот).
    buckets: dict[tuple[str, str], list[Item]] = {}
    for item in items:
        if item.kind in ("positive", "negative", "trial"):
            buckets.setdefault((item.kind, item.source), []).append(item)
    for key, bucket in buckets.items():
        groups = sorted({str(i.group or i.session or i.path.stem)
                         for i in bucket})
        use_groups = len(groups) >= 5
        units = groups if use_groups else [str(i.path) for i in bucket]
        rng.shuffle(units)
        n = len(units)
        n_test = max(1, int(round(n * test_fraction))) if n >= 3 else 0
        n_val = max(1, int(round(n * val_fraction))) if n - n_test >= 2 else 0
        test_units = set(units[:n_test])
        val_units = set(units[n_test:n_test + n_val])
        for item in bucket:
            unit = (str(item.group or item.session or item.path.stem)
                    if use_groups else str(item.path))
            split = ("test" if unit in test_units else
                     "val" if unit in val_units else "train")
            out[str(item.path)] = split
    # Если какой-то split пуст, перемещаем по одному файлу из train.
    for split in ("val", "test"):
        if not any(v == split for v in out.values()):
            train_paths = [p for p, v in out.items() if v == "train"]
            if len(train_paths) > 2:
                out[train_paths[-1]] = split
    return out


def _load_prepared(items: list[Item], splits: dict[str, str],
                   max_neg_sec: float = 180.0) -> Prepared:
    data = Prepared()
    for item in items:
        split = splits.get(str(item.path), "train")
        if item.kind == "noise":
            try:
                data.noise.append(_load_audio_limit(item.path, 30.0))
            except Exception as e:                # noqa: BLE001
                print(f"  шум не прочитан: {item.path.name}: {e}")
            continue
        if item.kind == "positive":
            try:
                x = _prepare_positive(item.path)
            except Exception as e:                # noqa: BLE001
                print(f"  поз. не прочитан: {item.path.name}: {e}")
                continue
            if x.size < int(0.12 * wc.SAMPLE_RATE):
                continue
            getattr(data, f"{split}_pos").append(x)
        elif item.kind in ("negative", "trial"):
            try:
                x = _load_audio_limit(item.path, max_neg_sec)
            except Exception as e:                # noqa: BLE001
                print(f"  негатив не прочитан: {item.path.name}: {e}")
                continue
            getattr(data, f"{split}_neg").append(x)
    return data


def _feature_stats(pos: list[np.ndarray], neg: list[np.ndarray],
                   seed: int = 0, max_pos: int = 400) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    feats: list[np.ndarray] = []
    if len(pos) <= max_pos:
        pos_indices = range(len(pos))
    else:
        pos_indices = rng.choice(len(pos), size=max_pos, replace=False)
    for idx in pos_indices:
        x = pos[int(idx)]
        if x.size:
            feats.append(wc.log_mel(wc.window_for_feature(x)))
    for x in neg[:max_pos]:
        wins = wc.sliding_windows(x, wc.WINDOW_SEC, 0.5)
        for w in wins[:3]:
            feats.append(wc.log_mel(wc.window_for_feature(w)))
    if not feats:
        return (np.zeros(wc.N_MELS, dtype=np.float32),
                np.ones(wc.N_MELS, dtype=np.float32))
    stack = np.stack(feats, axis=0)
    mean = stack.mean(axis=(0, 2)).astype(np.float32)
    std = stack.std(axis=(0, 2)).astype(np.float32)
    std = np.maximum(std, 1e-3)
    return mean, std


def _add_noise(x: np.ndarray, noise: list[np.ndarray],
               rng: np.random.Generator) -> np.ndarray:
    if not noise:
        n = rng.normal(0.0, 0.02, size=x.size).astype(np.float32)
    else:
        src = noise[int(rng.integers(0, len(noise)))]
        if src.size == 0:
            n = rng.normal(0.0, 0.02, size=x.size).astype(np.float32)
        else:
            if src.size < x.size:
                reps = int(math.ceil(x.size / src.size))
                src = np.tile(src, reps)
            start = int(rng.integers(0, max(1, src.size - x.size + 1)))
            n = src[start:start + x.size].astype(np.float32)
    xr = float(np.sqrt(np.mean(np.square(x, dtype=np.float64)) + 1e-12))
    nr = float(np.sqrt(np.mean(np.square(n, dtype=np.float64)) + 1e-12))
    if nr < 1e-7 or xr < 1e-7:
        return x
    snr_db = float(rng.uniform(12.0, 32.0))
    gain = xr / (nr * (10.0 ** (snr_db / 20.0)))
    return (x + n * gain).astype(np.float32)


def _fit_window(x: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Вставить слово/фразу в 1-секундное окно со случайным сдвигом."""
    x = wc.normalize_wave(x)
    target = wc.WINDOW_SAMPLES
    if x.size >= target:
        # Небольшой случайный сдвиг, но слово не должно уезжать за край.
        extra = min(int(0.10 * wc.SAMPLE_RATE), x.size - target)
        start = int(rng.integers(0, extra + 1)) if extra > 0 else 0
        return x[start:start + target].astype(np.float32)
    # Не ровные нули: на цифровой тишине mel-картинка постоянна, и CNN
    # иногда выучивает её как «своё» положительное смещение. Лёгкий шум
    # сохраняет окно «тихим», но не даёт вырожденного входа.
    out = rng.normal(0.0, 0.0008, size=target).astype(np.float32)
    margin = min(int(0.08 * wc.SAMPLE_RATE), target - x.size)
    start = int(rng.integers(margin, target - x.size - margin + 1)) \
        if target - x.size - margin >= margin else max(0, (target - x.size) // 2)
    out[start:start + x.size] = x
    return out


def _augment_positive(x: np.ndarray, noise: list[np.ndarray],
                      rng: np.random.Generator) -> np.ndarray:
    y = wc.trim_speech(x)
    if y.size < int(0.10 * wc.SAMPLE_RATE):
        y = x
    y = _time_change(y, float(rng.uniform(0.88, 1.12)))
    trimmed = wc.trim_speech(y)
    y = trimmed if trimmed.size else y
    y = _fit_window(y, rng)
    y = _add_noise(y, noise, rng)
    return wc.normalize_wave(y)


def _random_negative(x: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    target = wc.WINDOW_SAMPLES
    if x.size <= target:
        return wc.window_for_feature(x)
    start = int(rng.integers(0, x.size - target + 1))
    return x[start:start + target].astype(np.float32)


def _spec_augment(feat: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    n_mels, frames = feat.shape
    for _ in range(int(rng.integers(0, 3))):
        width = int(rng.integers(1, 5))
        start = int(rng.integers(0, max(1, frames - width)))
        feat[:, start:start + width] = 0.0
    for _ in range(int(rng.integers(0, 3))):
        width = int(rng.integers(1, 7))
        start = int(rng.integers(0, max(1, n_mels - width)))
        feat[start:start + width, :] = 0.0
    return feat


class _TrainDataset(Dataset):
    def __init__(self, pos: list[np.ndarray], neg: list[np.ndarray],
                 mean: np.ndarray, std: np.ndarray,
                 noise: list[np.ndarray], seed: int = 0):
        self.pos = pos
        self.neg = neg
        self.mean, self.std = mean, std
        self.noise = noise
        self.seed = seed
        self.rng = np.random.default_rng(seed)

    def __len__(self) -> int:
        return len(self.pos) + len(self.neg)

    def __getitem__(self, idx: int):
        if idx < len(self.pos):
            x = _augment_positive(self.pos[idx], self.noise, self.rng)
            y = 1.0
        else:
            # Часть отрицательных окон — тишина/очень тихий шум: сеть должна
            # уверенно отвергать и такие кандидаты, а не только чужую речь.
            draw = float(self.rng.random())
            if draw < 0.08:
                x = np.zeros(wc.WINDOW_SAMPLES, dtype=np.float32)
            elif draw < 0.18:
                x = self.rng.normal(
                    0.0, 0.0015, size=wc.WINDOW_SAMPLES).astype(np.float32)
            else:
                x = _random_negative(
                    self.neg[idx - len(self.pos)], self.rng)
                x = _add_noise(x, self.noise, self.rng)
            x = wc.normalize_wave(x)
            y = 0.0
        feat = wc.feature_window(x, self.mean, self.std)[0]
        feat = _spec_augment(feat, self.rng)
        return torch.from_numpy(feat[None, ...]), torch.tensor([y],
                                                               dtype=torch.float32)


def _eval_windows(pos: list[np.ndarray], neg: list[np.ndarray],
                  max_per_neg: int = 24) -> list[tuple[np.ndarray, float, float]]:
    """Детерминированные окна для val-loss: по одному pos и несколько neg."""
    out: list[tuple[np.ndarray, float, float]] = []
    for x in pos:
        y = wc.trim_speech(x)
        if not y.size:
            y = x
        out.append((wc.window_for_feature(y), 1.0, 0.0))
    for x in neg:
        wins = wc.sliding_windows(x, wc.WINDOW_SEC, 1.0)
        if len(wins) > max_per_neg:
            idx = np.linspace(0, len(wins) - 1, max_per_neg).astype(int)
            wins = [wins[i] for i in idx]
        for w in wins:
            out.append((w, 0.0, 0.0))
    return out


class _EvalDataset(Dataset):
    def __init__(self, windows: list[tuple[np.ndarray, float, float]],
                 mean: np.ndarray, std: np.ndarray):
        self.windows = windows
        self.mean, self.std = mean, std

    def __len__(self) -> int:
        return len(self.windows)

    def __getitem__(self, idx: int):
        x, y, _ = self.windows[idx]
        feat = wc.feature_window(x, self.mean, self.std)[0]
        return (torch.from_numpy(feat[None, ...]),
                torch.tensor([y], dtype=torch.float32))


def _batch_scores(model, audios: list[np.ndarray], mean: np.ndarray,
                  std: np.ndarray) -> np.ndarray:
    if not audios:
        return np.zeros(0, dtype=np.float32)
    # feature_window returns (1, n_mels, frames); stack gives
    # (batch, 1, n_mels, frames) — ровно вход Conv2d.
    feats = np.stack([wc.feature_window(x, mean, std) for x in audios],
                     axis=0)
    with torch.no_grad():
        logits = model(torch.from_numpy(feats)).reshape(-1)
        return torch.sigmoid(logits).cpu().numpy().astype(np.float32)


def _score_clips(model, clips: list[np.ndarray], mean: np.ndarray,
                 std: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Вернуть max-score по каждому клипу, все оконные score и секунды."""
    clip_scores: list[float] = []
    all_scores: list[np.ndarray] = []
    seconds = 0.0
    for x in clips:
        wins = wc.sliding_windows(x, wc.WINDOW_SEC, 0.25)
        # Пустые окна не должны попадать в калибровку порога: иначе CNN
        # может «услышать» имя в цифровой тишине.
        wins = [w for w in wins if wc.window_has_energy(w)]
        if not wins:
            clip_scores.append(0.0)
            all_scores.append(np.zeros(1, dtype=np.float32))
            seconds += x.size / wc.SAMPLE_RATE
            continue
        s = _batch_scores(model, wins, mean, std)
        clip_scores.append(float(np.max(s)))
        all_scores.append(s)
        seconds += x.size / wc.SAMPLE_RATE
    return (np.asarray(clip_scores, dtype=np.float32),
            np.concatenate(all_scores) if all_scores else np.zeros(0, np.float32),
            seconds)


def _auc(pos: np.ndarray, neg: np.ndarray) -> float:
    if not len(pos) or not len(neg):
        return 0.5
    scores = np.concatenate([pos, neg])
    labels = np.concatenate([np.ones_like(pos), np.zeros_like(neg)])
    order = np.argsort(scores, kind="mergesort")
    ranks = np.empty_like(order, dtype=np.float64)
    ranks[order] = np.arange(1, len(scores) + 1)
    n1 = float(np.sum(labels))
    n0 = float(len(labels) - n1)
    if n1 == 0 or n0 == 0:
        return 0.5
    return float((np.sum(ranks[labels == 1]) - n1 * (n1 + 1) / 2) / (n1 * n0))


def _metrics_at(pos_scores: np.ndarray, neg_win: np.ndarray,
                neg_clip: np.ndarray, neg_seconds: float,
                threshold: float) -> dict:
    recall = float(np.mean(pos_scores >= threshold)) if len(pos_scores) else 0.0
    fa_windows = int(np.sum(neg_win >= threshold))
    fa_hours = (fa_windows / (neg_seconds / 3600.0)
                if neg_seconds > 0 else 0.0)
    clip_far = float(np.mean(neg_clip >= threshold)) if len(neg_clip) else 0.0
    return {
        "threshold": round(float(threshold), 4),
        "recall": round(recall, 4),
        "frr": round(1.0 - recall, 4),
        "fa_per_hour": round(fa_hours, 3),
        "clip_false_accept": round(clip_far, 4),
        "auc_clip": round(_auc(pos_scores, neg_clip), 4),
    }


def _choose_threshold(pos_scores: np.ndarray, neg_win: np.ndarray,
                      neg_clip: np.ndarray, neg_seconds: float,
                      target_fa: float) -> tuple[float, dict]:
    if not len(pos_scores) or not len(neg_win):
        return 0.5, _metrics_at(pos_scores, neg_win, neg_clip,
                                neg_seconds, 0.5)
    candidates = np.unique(np.concatenate([
        np.linspace(0.02, 0.98, 97),
        np.quantile(neg_win, np.linspace(0.5, 0.999, 50)),
    ]))
    best: tuple[float, dict] | None = None
    for t in candidates:
        m = _metrics_at(pos_scores, neg_win, neg_clip, neg_seconds,
                        float(t))
        if m["fa_per_hour"] <= target_fa:
            if best is None or m["recall"] > best[1]["recall"] + 1e-9:
                best = (float(t), m)
    if best is None:
        # Целевого FA не существует: берём порог с минимальным FA, затем
        # с максимальным recall (чтобы модель хоть что-то ловила).
        scored = [_metrics_at(pos_scores, neg_win, neg_clip,
                              neg_seconds, float(t)) for t in candidates]
        best_m = min(scored, key=lambda m: (m["fa_per_hour"], -m["recall"]))
        return float(best_m["threshold"]), best_m
    return best


def _print_metrics(title: str, m: dict) -> None:
    print(f"{title}: порог {m['threshold']:.3f}, "
          f"recall {m['recall']:.3f} (FRR {m['frr']:.3f}), "
          f"FA/час {m['fa_per_hour']:.2f}, "
          f"ложных клипов {m['clip_false_accept']:.3f}, "
          f"AUC {m['auc_clip']:.3f}")


def _fold_bn(conv, bn) -> tuple[np.ndarray, np.ndarray]:
    w = conv.weight.detach().cpu().numpy().astype(np.float32)
    gamma = bn.weight.detach().cpu().numpy().astype(np.float32)
    beta = bn.bias.detach().cpu().numpy().astype(np.float32)
    mean = bn.running_mean.detach().cpu().numpy().astype(np.float32)
    var = bn.running_var.detach().cpu().numpy().astype(np.float32)
    eps = float(bn.eps)
    scale = gamma / np.sqrt(var + eps)
    w = w * scale[:, None, None, None]
    b = beta - mean * scale
    return w.astype(np.float32), b.astype(np.float32)


def _export_numpy(model, out: Path, mean: np.ndarray, std: np.ndarray,
                  threshold: float, metrics: dict, meta: dict) -> None:
    out = wc.private_dir(out)
    arrays: dict[str, np.ndarray] = {}
    for i, (conv, bn) in enumerate(zip(model.convs, model.bns), 1):
        w, b = _fold_bn(conv, bn)
        arrays[f"conv{i}_w"] = w
        arrays[f"conv{i}_b"] = b
    arrays["fc_w"] = model.fc.weight.detach().cpu().numpy().astype(np.float32)
    arrays["fc_b"] = model.fc.bias.detach().cpu().numpy().astype(np.float32)
    np.savez_compressed(out / "weights.npz", **arrays)
    wc.private_file(out / "weights.npz")
    payload = {
        "version": 1,
        "architecture": "wake_cnn_v1",
        "sample_rate": wc.SAMPLE_RATE,
        "window_sec": wc.WINDOW_SEC,
        "inference_hop_sec": 0.20,
        "n_fft": wc.N_FFT,
        "hop_length": wc.HOP_LENGTH,
        "n_mels": wc.N_MELS,
        "fmin": wc.FMIN,
        "fmax": wc.FMAX,
        "channels": list(model.channels),
        "feature_mean": np.asarray(mean, dtype=np.float32).tolist(),
        "feature_std": np.asarray(std, dtype=np.float32).tolist(),
        "threshold": round(float(threshold), 5),
        # Широкая серая зона: спорные окна лучше отдать прежнему каскаду
        # Vosk/Whisper, чем уверенно принять чужую речь или потерять тихое
        # «Джарвис». Уверенные «да/нет» по-прежнему экономят Whisper.
        "reject_below": round(max(0.02, float(threshold) - 0.30), 5),
        "metrics": metrics,
        **meta,
    }
    (out / "model.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    wc.private_file(out / "model.json")


def _train_epoch(model, loader, optimizer, criterion, device) -> float:
    model.train()
    total = 0.0
    count = 0
    for xb, yb in loader:
        xb = xb.to(device)
        yb = yb.to(device)
        optimizer.zero_grad(set_to_none=True)
        logits = model(xb)
        loss = criterion(logits, yb)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 3.0)
        optimizer.step()
        total += float(loss.detach()) * xb.size(0)
        count += xb.size(0)
    return total / max(1, count)


def _val_epoch(model, loader, criterion, device) -> float:
    model.eval()
    total = 0.0
    count = 0
    with torch.no_grad():
        for xb, yb in loader:
            xb = xb.to(device)
            yb = yb.to(device)
            loss = criterion(model(xb), yb)
            total += float(loss) * xb.size(0)
            count += xb.size(0)
    return total / max(1, count)


def cmd_train(args) -> int:
    if not _torch_ready():
        return 1
    root = wc.private_dir(Path(args.data).expanduser())
    items = load_items(root)
    if not items:
        print(f"Датасет пуст: {root}")
        print("Сначала record/import/prepare или synth.")
        return 2
    splits = _split_items(items, args.seed, args.val_fraction,
                          args.test_fraction)
    data = _load_prepared(items, splits, args.max_neg_sec)
    print(f"Датасет: train pos={len(data.train_pos)} neg={len(data.train_neg)}; "
          f"val pos={len(data.val_pos)} neg={len(data.val_neg)}; "
          f"test pos={len(data.test_pos)} neg={len(data.test_neg)}; "
          f"noise={len(data.noise)}")
    if len(data.train_pos) < 3 or len(data.train_neg) < 3:
        print("Слишком мало данных: нужно хотя бы 3 положительных и 3 "
              "отрицательных записи. Лучше 100+ и 100+.")
        return 2
    if not data.val_pos or not data.val_neg:
        print("В validation не попали и положительные, и отрицательные. "
              "Добавьте записи или измените --val-fraction.")
        return 2
    mean, std = _feature_stats(data.train_pos, data.train_neg, args.seed)
    train_ds = _TrainDataset(data.train_pos, data.train_neg, mean, std,
                             data.noise, args.seed)
    val_windows = _eval_windows(data.val_pos, data.val_neg)
    val_ds = _EvalDataset(val_windows, mean, std)
    train_loader = DataLoader(train_ds, batch_size=args.batch_size,
                              shuffle=True, num_workers=0, drop_last=False)
    val_loader = DataLoader(val_ds, batch_size=args.batch_size,
                            shuffle=False, num_workers=0)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    model = WakeCNN(tuple(args.channels)).to(device)
    pos_weight = min(10.0, len(data.train_neg) / max(1, len(data.train_pos)))
    criterion = nn.BCEWithLogitsLoss(
        pos_weight=torch.tensor([pos_weight], device=device))
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr,
                                  weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
        optimizer, mode="min", factor=0.5, patience=3)
    best_loss = float("inf")
    best_state = None
    stale = 0
    out = wc.private_dir(Path(args.out).expanduser() if args.out
                         else wc.model_root())
    print(f"Модель: {sum(p.numel() for p in model.parameters()):,} "
          f"параметров, device={device}, pos_weight={pos_weight:.2f}")
    for epoch in range(1, args.epochs + 1):
        t0 = time.time()
        train_loss = _train_epoch(model, train_loader, optimizer, criterion,
                                  device)
        val_loss = _val_epoch(model, val_loader, criterion, device)
        scheduler.step(val_loss)
        improved = val_loss < best_loss - 1e-4
        if improved:
            best_loss = val_loss
            best_state = {k: v.detach().cpu().clone()
                          for k, v in model.state_dict().items()}
            stale = 0
        else:
            stale += 1
        print(f"  эпоха {epoch:3d}/{args.epochs}: train {train_loss:.4f}  "
              f"val {val_loss:.4f}  lr {optimizer.param_groups[0]['lr']:.2e}  "
              f"{time.time() - t0:.1f}s")
        if stale >= args.patience:
            print(f"  ранняя остановка: {stale} эпох без улучшения")
            break
    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()

    # Калибровка на validation: max по клипу для поз., все окна для негативов.
    val_pos_scores, _, _ = _score_clips(model, data.val_pos, mean, std)
    _, val_neg_win, val_neg_sec = _score_clips(
        model, data.val_neg, mean, std)
    val_neg_clip, _, _ = _score_clips(model, data.val_neg, mean, std)
    threshold, val_metrics = _choose_threshold(
        val_pos_scores, val_neg_win, val_neg_clip, val_neg_sec,
        args.target_fa)
    _print_metrics("Validation", val_metrics)

    test_metrics = None
    if data.test_pos and data.test_neg:
        test_pos_scores, _, _ = _score_clips(model, data.test_pos, mean, std)
        _, test_neg_win, test_sec = _score_clips(
            model, data.test_neg, mean, std)
        test_neg_clip, _, _ = _score_clips(
            model, data.test_neg, mean, std)
        test_metrics = _metrics_at(test_pos_scores, test_neg_win,
                                   test_neg_clip, test_sec, threshold)
        _print_metrics("Test", test_metrics)
    else:
        print("Test-набор пуст — итоговые цифры только по validation.")

    # Сохраняем checkpoint и NumPy-модель.
    ckpt = {
        "state": model.state_dict(),
        "channels": list(model.channels),
        "mean": mean,
        "std": std,
        "threshold": threshold,
        "args": vars(args),
    }
    torch.save(ckpt, out / "checkpoint.pt")
    wc.private_file(out / "checkpoint.pt")
    meta = {
        "data_root": str(root),
        "trained_at": _now(),
        "train": {"pos": len(data.train_pos), "neg": len(data.train_neg)},
        "val": {"pos": len(data.val_pos), "neg": len(data.val_neg)},
        "test": {"pos": len(data.test_pos), "neg": len(data.test_neg)},
        "target_fa_per_hour": args.target_fa,
        "val_metrics": val_metrics,
        "test_metrics": test_metrics,
    }
    _export_numpy(model, out, mean, std, threshold, val_metrics, meta)

    # Проверяем, что NumPy-инференс совпал с torch на случайном окне.
    try:
        import jarvis_wake_model as wm
        nm = wm.load_model(out)
        test_x = wc.window_for_feature(data.val_pos[0])
        feat = wc.feature_window(test_x, mean, std)
        with torch.no_grad():
            t_score = float(torch.sigmoid(model(
                torch.from_numpy(feat[None, ...]))).item())
        n_score = nm.score_window(test_x)
        print(f"Проверка экспорта: torch={t_score:.5f}, numpy={n_score:.5f}")
        if abs(t_score - n_score) > 2e-4:
            print("ВНИМАНИЕ: NumPy и torch расходятся — проверьте экспорт.")
    except Exception as e:                          # noqa: BLE001
        print(f"Проверка экспорта не удалась: {e}")
    print(f"Готово: {out}")
    print("Включить в ассистенте: --wake-model " + str(out))
    return 0


def _score_items_with_model(model, items: list[Item], splits: dict[str, str],
                            split: str, max_neg_sec: float = 120.0) -> dict:
    pos: list[np.ndarray] = []
    neg: list[np.ndarray] = []
    for item in items:
        if splits.get(str(item.path)) != split or item.kind == "noise":
            continue
        try:
            if item.kind == "positive":
                x = _prepare_positive(item.path)
                if x.size:
                    pos.append(x)
            elif item.kind in ("negative", "trial"):
                neg.append(_load_audio_limit(item.path, max_neg_sec))
        except Exception as e:                    # noqa: BLE001
            print(f"  пропуск {item.path.name}: {e}")
    pos_scores = np.asarray([model.score(x) for x in pos], dtype=np.float32)
    neg_clip = np.asarray([model.score(x) for x in neg], dtype=np.float32)
    neg_win_list: list[np.ndarray] = []
    sec = 0.0
    for x in neg:
        wins = wc.sliding_windows(x, wc.WINDOW_SEC, 0.25)
        if wins:
            vals = np.asarray([model.score_window(w) for w in wins],
                              dtype=np.float32)
            neg_win_list.append(vals)
        sec += x.size / wc.SAMPLE_RATE
    neg_win = (np.concatenate(neg_win_list)
               if neg_win_list else np.zeros(0, np.float32))
    return {"pos": pos_scores, "neg_clip": neg_clip,
            "neg_win": neg_win, "seconds": sec,
            "n_pos": len(pos), "n_neg": len(neg)}


def cmd_eval(args) -> int:
    try:
        import jarvis_wake_model as wm
    except Exception as e:                        # noqa: BLE001
        print(f"Нет модуля инференса: {e}")
        return 1
    root = wc.private_dir(Path(args.data).expanduser())
    items = load_items(root)
    splits = _split_items(items, args.seed, args.val_fraction,
                          args.test_fraction)
    split = args.split
    if split == "test" and not any(v == "test" for v in splits.values()):
        split = "val"
    model = wm.load_model(args.model or wc.model_root())
    print(model.describe())
    by_source: dict[str, list[Item]] = {}
    for item in items:
        by_source.setdefault(item.source, []).append(item)
    for source, subset in sorted(by_source.items()):
        sub_splits = {str(i.path): splits.get(str(i.path), "train")
                      for i in subset}
        r = _score_items_with_model(model, subset, sub_splits, split,
                                    args.max_neg_sec)
        if not r["n_pos"] and not r["n_neg"]:
            continue
        m = _metrics_at(r["pos"], r["neg_win"], r["neg_clip"],
                        r["seconds"], args.threshold or model.threshold)
        print(f"\n[{source}] {split}: pos={r['n_pos']} neg={r['n_neg']} "
              f"neg_sec={r['seconds']:.1f}")
        _print_metrics(source, m)
    return 0


def cmd_stats(args) -> int:
    root = wc.private_dir(Path(args.data).expanduser())
    items = load_items(root)
    print(f"Датасет: {root}")
    counts: dict[tuple[str, str], int] = {}
    groups: dict[tuple[str, str], set[str]] = {}
    for item in items:
        k = (item.kind, item.source)
        counts[k] = counts.get(k, 0) + 1
        groups.setdefault(k, set()).add(item.group)
    for key in sorted(counts):
        print(f"  {key[0]:9s} {key[1]:10s} {counts[key]:5d}  "
              f"групп: {len(groups[key])}")
    print(f"Всего файлов: {len(items)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Данные и обучение детектора «Джарвис»")
    p.add_argument("--data", default=str(wc.data_root()),
                   help="каталог датасета")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("record", help="записать примеры с микрофона")
    r.add_argument("--kind", default="positive",
                   choices=("positive", "negative", "trial", "noise"))
    r.add_argument("--count", type=int, default=50)
    r.add_argument("--duration", type=float, default=0.0,
                   help="длина одной записи, с (по умолчанию 1.7/4/30)")
    r.add_argument("--session", default="")
    r.add_argument("--speaker", default="user")
    r.add_argument("--device", default=None)
    r.add_argument("--auto", action="store_true",
                   help="писать подряд без Enter перед каждым примером")
    r.add_argument("--gap", type=float, default=0.8)
    r.add_argument("--force", action="store_true",
                   help="писать даже при запущенном ассистенте")
    r.add_argument("--list-devices", action="store_true")
    r.set_defaults(func=cmd_record)

    im = sub.add_parser("import", help="импортировать готовые аудиофайлы")
    im.add_argument("paths", nargs="+")
    im.add_argument("--kind", default="positive",
                    choices=("positive", "negative", "trial", "noise"))
    im.add_argument("--speaker", default="user")
    im.add_argument("--session", default="")
    im.add_argument("--group", default="")
    im.add_argument("--source", default="user")
    im.add_argument("--text", default="Джарвис")
    im.add_argument("--style", default="")
    im.add_argument("--split-above", type=float, default=2.2,
                    help="длинные positive резать по паузам, с")
    im.set_defaults(func=cmd_import)

    pr = sub.add_parser("prepare", help="разобрать inbox/ и папки датасета")
    pr.add_argument("--split-above", type=float, default=2.2)
    pr.set_defaults(func=cmd_prepare)

    sy = sub.add_parser("synth", help="синтезировать примеры Silero")
    sy.add_argument("--voices", nargs="*", default=None)
    sy.add_argument("--per-voice", type=int, default=12)
    sy.add_argument("--negatives", type=int, default=3)
    sy.add_argument("--seed", type=int, default=7)
    sy.add_argument("--force", action="store_true")
    sy.set_defaults(func=cmd_synth)

    tr = sub.add_parser("train", help="обучить модель")
    tr.add_argument("--out", default="", help="каталог модели")
    tr.add_argument("--epochs", type=int, default=35)
    tr.add_argument("--patience", type=int, default=8)
    tr.add_argument("--batch-size", type=int, default=32)
    tr.add_argument("--lr", type=float, default=1e-3)
    tr.add_argument("--seed", type=int, default=13)
    tr.add_argument("--channels", type=int, nargs="+",
                    default=[16, 32, 64, 96])
    tr.add_argument("--val-fraction", type=float, default=0.15)
    tr.add_argument("--test-fraction", type=float, default=0.15)
    tr.add_argument("--target-fa", type=float, default=0.5,
                    help="целевое число ложных окон в час на validation")
    tr.add_argument("--max-neg-sec", type=float, default=180.0)
    tr.set_defaults(func=cmd_train)

    ev = sub.add_parser("eval", help="оценить готовую модель")
    ev.add_argument("--model", default="")
    ev.add_argument("--split", choices=("val", "test", "train"),
                    default="test")
    ev.add_argument("--threshold", type=float, default=None)
    ev.add_argument("--seed", type=int, default=13)
    ev.add_argument("--val-fraction", type=float, default=0.15)
    ev.add_argument("--test-fraction", type=float, default=0.15)
    ev.add_argument("--max-neg-sec", type=float, default=120.0)
    ev.set_defaults(func=cmd_eval)

    st = sub.add_parser("stats", help="состав датасета")
    st.set_defaults(func=cmd_stats)
    return p


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\nПрервано.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
