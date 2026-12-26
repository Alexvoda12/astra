#!/usr/bin/env python3
"""Общие аудио-функции для маленького детектора имени «Джарвис».

Модуль намеренно не импортирует torch, whisper или TTS: его используют и
обучающий скрипт, и лёгкий NumPy-инференс в ассистенте. Все размеры окна и
параметры mel-спектрограммы хранятся в model.json, поэтому обучение и
предсказание не могут незаметно разойтись.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
WINDOW_SEC = 1.0
WINDOW_SAMPLES = int(SAMPLE_RATE * WINDOW_SEC)
N_FFT = 400                 # 25 мс
HOP_LENGTH = 160            # 10 мс
N_MELS = 40
FMIN = 80.0
FMAX = 7600.0
TARGET_RMS_DB = -23.0
MEL_EPS = 1e-10

AUDIO_SUFFIXES = {".wav", ".flac", ".ogg", ".opus", ".mp3", ".m4a",
                  ".aac", ".wma", ".aiff", ".aif"}


def data_root() -> Path:
    """Каталог датасета. Можно переопределить через JARVIS_WAKE_DATA."""
    raw = os.environ.get("JARVIS_WAKE_DATA")
    return Path(raw).expanduser() if raw else Path.home() / ".jarvis_wake_data"


def model_root() -> Path:
    """Каталог готовых моделей. Можно переопределить JARVIS_WAKE_MODEL_DIR."""
    raw = os.environ.get("JARVIS_WAKE_MODEL_DIR")
    return (Path(raw).expanduser() if raw
            else Path.home() / ".jarvis_models" / "wake_dzharvis")


def private_dir(path: Path) -> Path:
    """Создать каталог с правами 700 (в датасете бывает голос пользователя)."""
    path = Path(path).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def private_file(path: Path) -> Path:
    try:
        Path(path).chmod(0o600)
    except OSError:
        pass
    return Path(path)


def _ffmpeg_decode(path: Path, sr: int) -> np.ndarray | None:
    """Декодировать любой формат в mono float32 через ffmpeg."""
    try:
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path),
             "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "1",
             "-ar", str(sr), "-"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    data = np.frombuffer(proc.stdout, dtype="<f4").astype(np.float32, copy=True)
    if data.size == 0:
        return None
    return data


def _wave_decode(path: Path, sr: int) -> np.ndarray | None:
    """Запасной декодер для WAV, если ffmpeg недоступен."""
    try:
        with wave.open(str(path), "rb") as w:
            channels = w.getnchannels()
            width = w.getsampwidth()
            src_rate = w.getframerate()
            raw = w.readframes(w.getnframes())
    except (OSError, wave.Error):
        return None
    if width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
                - 128.0) / 128.0
    elif width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        return None
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    if src_rate != sr:
        data = resample_audio(data, src_rate, sr)
    return data.astype(np.float32, copy=False)


def load_audio(path: str | Path, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Прочитать аудиофайл как mono float32 с частотой sr.

    ffmpeg — основной путь: он понимает wav/mp3/m4a/ogg и сам делает
    качественный ресемплинг. Если его нет, WAV читается стандартной wave.
    """
    path = Path(path).expanduser()
    data = _ffmpeg_decode(path, sr)
    if data is None:
        data = _wave_decode(path, sr)
    if data is None:
        raise ValueError(f"не удалось прочитать аудио: {path}")
    data = np.nan_to_num(data, nan=0.0, posinf=0.0, neginf=0.0)
    return data.astype(np.float32, copy=False)


def save_wav(path: str | Path, audio: np.ndarray,
             sr: int = SAMPLE_RATE) -> Path:
    """Записать mono float32 в 16-битный WAV с правами 600."""
    path = Path(path).expanduser()
    private_dir(path.parent)
    x = np.asarray(audio, dtype=np.float32)
    if x.ndim > 1:
        x = x.mean(axis=1)
    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    x = np.clip(x, -1.0, 1.0)
    pcm = np.round(x * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm.tobytes())
    return private_file(path)


def resample_audio(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    """Линейный ресемплинг для массивов; для файлов используется ffmpeg."""
    x = np.asarray(x, dtype=np.float32)
    if src == dst or x.size == 0:
        return x.astype(np.float32, copy=False)
    n = max(1, int(round(x.size * dst / src)))
    return np.interp(np.linspace(0, x.size - 1, n),
                     np.arange(x.size, dtype=np.float64),
                     x).astype(np.float32)


def highpass(x: np.ndarray, sr: int = SAMPLE_RATE,
             cutoff: float = 70.0) -> np.ndarray:
    """Убрать гул/DC, не трогая форму речи."""
    x = np.asarray(x, dtype=np.float32)
    if x.size < 128:
        return x
    spec = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(x.size, d=1.0 / sr)
    spec[freqs < cutoff] = 0.0
    return np.fft.irfft(spec, n=x.size).astype(np.float32)


def rms_db(x: np.ndarray) -> float:
    x = np.asarray(x, dtype=np.float64)
    if x.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(x)) + 1e-20))
    return 20.0 * math.log10(max(rms, 1e-10))


def window_has_energy(x: np.ndarray, min_rms_db: float = -60.0,
                      min_peak: float = 0.006) -> bool:
    """Есть ли в окне сигнал, а не цифровая тишина/шумовой пол.

    Детектор не должен принимать решение по «пустому» окну: у CNN бывает
    смещённый выход на постоянной mel-картинке тишины. Порог намеренно
    низкий, чтобы не отсечь тихую, но настоящую речь.
    """
    x = np.asarray(x, dtype=np.float32)
    if x.size == 0:
        return False
    peak = float(np.max(np.abs(x)))
    return peak >= min_peak and rms_db(x) >= min_rms_db


def normalize_wave(x: np.ndarray, target_db: float = TARGET_RMS_DB) -> np.ndarray:
    """Выровнять громкость, но не усиливать цифровую тишину."""
    x = np.asarray(x, dtype=np.float32)
    if x.size == 0:
        return x
    x = x - float(np.mean(x))
    level = rms_db(x)
    if level < -80.0:
        return x
    gain = 10.0 ** ((target_db - level) / 20.0)
    peak = float(np.max(np.abs(x)))
    if peak > 0.0:
        gain = min(gain, 0.98 / peak)
    return (x * gain).astype(np.float32)


def frame_db(x: np.ndarray, frame: int = N_FFT,
             hop: int = HOP_LENGTH) -> np.ndarray:
    """RMS-уровень кадров в дБ; используется для trim/segment."""
    x = np.asarray(x, dtype=np.float32)
    if x.size == 0:
        return np.zeros(0, dtype=np.float32)
    if x.size < frame:
        x = np.pad(x, (0, frame - x.size))
    count = 1 + (x.size - frame) // hop
    idx = (np.arange(count)[:, None] * hop
           + np.arange(frame)[None, :])
    frames = x[idx]
    rms = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1)
                  + 1e-20)
    return (20.0 * np.log10(np.maximum(rms, 1e-10))).astype(np.float32)


def _speech_mask(x: np.ndarray, threshold_db: float | None = None) -> np.ndarray:
    db = frame_db(x)
    if db.size == 0:
        return np.zeros(0, dtype=bool)
    noise = float(np.percentile(db, 20))
    peak = float(np.percentile(db, 95))
    if threshold_db is None:
        threshold_db = max(noise + 7.0, peak - 30.0, -52.0)
    return db > threshold_db


def _close_short_gaps(mask: np.ndarray, max_gap: int) -> np.ndarray:
    """Склеить участки речи, разделённые паузой не длиннее max_gap кадров."""
    if mask.size == 0 or max_gap <= 0:
        return mask
    out = mask.copy()
    i = 0
    while i < out.size:
        if out[i]:
            i += 1
            continue
        j = i
        while j < out.size and not out[j]:
            j += 1
        if i > 0 and j < out.size and (j - i) <= max_gap:
            out[i:j] = True
        i = j
    return out


def trim_speech(x: np.ndarray, pad: float = 0.12,
                min_speech: float = 0.12) -> np.ndarray:
    """Обрезать тишину вокруг слова/фразы.

    Возвращает пустой массив, если речи нет. Не делает VAD на основе модели:
    обучающий скрипт должен работать быстро и без whisper.
    """
    x = np.asarray(x, dtype=np.float32)
    if x.size == 0:
        return x
    x = highpass(x)
    mask = _close_short_gaps(_speech_mask(x), int(0.12 * SAMPLE_RATE
                                                / HOP_LENGTH))
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        return np.zeros(0, dtype=np.float32)
    # Кадр idx[-1] начинается на idx[-1]*hop и длится N_FFT.
    start = max(0, int(idx[0] * HOP_LENGTH - pad * SAMPLE_RATE))
    end = min(x.size, int((idx[-1] + 1) * HOP_LENGTH + N_FFT
                          + pad * SAMPLE_RATE))
    out = x[start:end]
    if out.size < int(min_speech * SAMPLE_RATE):
        return np.zeros(0, dtype=np.float32)
    return out.astype(np.float32, copy=False)


def segment_speech(x: np.ndarray, min_gap: float = 0.28,
                   pad: float = 0.10, max_len: float = 2.2
                   ) -> list[np.ndarray]:
    """Разбить длинную запись на отдельные слова/фразы по паузам."""
    x = np.asarray(x, dtype=np.float32)
    if x.size == 0:
        return []
    x = highpass(x)
    mask = _speech_mask(x)
    if not np.any(mask):
        return []
    runs: list[tuple[int, int]] = []
    i = 0
    while i < mask.size:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < mask.size and mask[j]:
            j += 1
        runs.append((i, j))
        i = j
    # Склеиваем короткие паузы.
    merged: list[list[int]] = []
    for a, b in runs:
        if merged and (a - merged[-1][1]) * HOP_LENGTH / SAMPLE_RATE < min_gap:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    out: list[np.ndarray] = []
    for a, b in merged:
        start = max(0, int(a * HOP_LENGTH - pad * SAMPLE_RATE))
        end = min(x.size, int(b * HOP_LENGTH + N_FFT + pad * SAMPLE_RATE))
        part = x[start:end]
        if part.size < int(0.12 * SAMPLE_RATE):
            continue
        max_samples = int(max_len * SAMPLE_RATE)
        if part.size <= max_samples:
            out.append(part)
        else:
            # Очень длинный непрерывный файл: режем, чтобы не тащить минуты
            # в одну положительную запись. Для датасета лучше отдельные слова.
            step = int(max_len * 0.8 * SAMPLE_RATE)
            for off in range(0, part.size, step):
                chunk = part[off:off + max_samples]
                if chunk.size >= int(0.12 * SAMPLE_RATE):
                    out.append(chunk)
    return out


def _mel_filterbank(sr: int = SAMPLE_RATE, n_fft: int = N_FFT,
                    n_mels: int = N_MELS, fmin: float = FMIN,
                    fmax: float = FMAX) -> np.ndarray:
    def hz_to_mel(hz: float) -> float:
        return 2595.0 * math.log10(1.0 + hz / 700.0)

    def mel_to_hz(mel: float) -> float:
        return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)

    n_bins = n_fft // 2 + 1
    mel_points = np.linspace(hz_to_mel(fmin), hz_to_mel(fmax), n_mels + 2)
    hz_points = np.array([mel_to_hz(float(m)) for m in mel_points])
    bins = np.floor((n_fft + 1) * hz_points / sr).astype(int)
    bins = np.clip(bins, 0, n_bins - 1)
    fb = np.zeros((n_mels, n_bins), dtype=np.float32)
    for i in range(n_mels):
        left, center, right = int(bins[i]), int(bins[i + 1]), int(bins[i + 2])
        if center <= left:
            center = min(left + 1, n_bins)
        if right <= center:
            right = min(center + 1, n_bins)
        if center > left:
            fb[i, left:center] = np.linspace(
                0.0, 1.0, center - left, endpoint=False, dtype=np.float32)
        if right > center:
            fb[i, center:right] = np.linspace(
                1.0, 0.0, right - center, endpoint=False, dtype=np.float32)
    return fb


_MEL_FB: np.ndarray | None = None


def log_mel(x: np.ndarray, sr: int = SAMPLE_RATE,
            n_fft: int = N_FFT, hop: int = HOP_LENGTH,
            n_mels: int = N_MELS, fmin: float = FMIN,
            fmax: float = FMAX) -> np.ndarray:
    """Log-mel спектрограмма окна; shape (n_mels, frames)."""
    global _MEL_FB
    x = np.asarray(x, dtype=np.float32)
    if x.size == 0:
        x = np.zeros(n_fft, dtype=np.float32)
    x = highpass(x, sr)
    x = normalize_wave(x)
    if x.size < n_fft:
        x = np.pad(x, (0, n_fft - x.size))
    count = 1 + (x.size - n_fft) // hop
    idx = (np.arange(count)[:, None] * hop
           + np.arange(n_fft)[None, :])
    frames = x[idx]
    window = np.hanning(n_fft).astype(np.float32)
    spec = np.fft.rfft(frames * window, n=n_fft, axis=1)
    power = (np.abs(spec) ** 2 / float(n_fft)).astype(np.float32)
    if (_MEL_FB is None or _MEL_FB.shape[0] != n_mels
            or _MEL_FB.shape[1] != n_fft // 2 + 1):
        _MEL_FB = _mel_filterbank(sr, n_fft, n_mels, fmin, fmax)
    mel = power @ _MEL_FB.T
    return np.log(np.maximum(mel, MEL_EPS)).T.astype(np.float32)


def window_for_feature(x: np.ndarray,
                       n_samples: int = WINDOW_SAMPLES) -> np.ndarray:
    """Ровно одно окно: короткое дополнить нулями, длинное — центр."""
    x = np.asarray(x, dtype=np.float32)
    if x.size == n_samples:
        return x.copy()
    if x.size > n_samples:
        start = max(0, (x.size - n_samples) // 2)
        return x[start:start + n_samples].copy()
    return np.pad(x, (0, n_samples - x.size)).astype(np.float32)


def feature_window(x: np.ndarray, mean: np.ndarray | None = None,
                   std: np.ndarray | None = None) -> np.ndarray:
    """Признаки одного 1-секундного окна для CNN: (1, n_mels, frames)."""
    mel = log_mel(window_for_feature(x))
    if mean is not None and std is not None:
        mel = (mel - np.asarray(mean, dtype=np.float32)[:, None]) / (
            np.asarray(std, dtype=np.float32)[:, None] + 1e-6)
    return mel[None, :, :].astype(np.float32)


def sliding_windows(x: np.ndarray, window_sec: float = WINDOW_SEC,
                    hop_sec: float = 0.25) -> list[np.ndarray]:
    """Окна для score: по возможности покрыть весь буфер кандидата."""
    x = np.asarray(x, dtype=np.float32)
    win = int(window_sec * SAMPLE_RATE)
    hop = max(1, int(hop_sec * SAMPLE_RATE))
    if x.size <= win:
        return [window_for_feature(x, win)]
    starts = list(range(0, x.size - win + 1, hop))
    if starts[-1] != x.size - win:
        starts.append(x.size - win)
    return [x[s:s + win] for s in starts]


def manifest_path(root: Path | None = None) -> Path:
    return (root or data_root()) / "manifest.jsonl"


def append_manifest(entry: dict, root: Path | None = None) -> None:
    root = private_dir(root or data_root())
    path = manifest_path(root)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    private_file(path)


def read_manifest(root: Path | None = None) -> list[dict]:
    path = manifest_path(root)
    if not path.is_file():
        return []
    out: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                out.append(entry)
    except OSError:
        return []
    return out
