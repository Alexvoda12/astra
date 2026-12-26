#!/usr/bin/env python3
"""Озвучка текста на Python — бесплатно.

Движки:
  edge    — Edge TTS (Microsoft neural), бесплатно, мужские и женские голоса,
            нужен интернет.  pip install edge-tts
  silero  — Silero TTS, офлайн, 34 русских голоса (sil-xenia, sil-oksana…),
            нужен torch.  pip install torch --index-url https://download.pytorch.org/whl/cpu
  piper   — Piper TTS, офлайн (ru/en/de).
  gtts    — Google Translate TTS, только женский голос.  pip install gTTS
  pyttsx3 — офлайн (eSpeak), pip install pyttsx3  (Linux: pacman -S espeak-ng)

Примеры (нужен только python3 — зависимости ставятся сами при первом запуске):
  python3 tts.py "Привет, мир!"                              # мужской голос по умолчанию
  python3 tts.py "Привет" --voice ru-RU-SvetlanaNeural       # женский
  python3 tts.py chapter.txt --save out.mp3
  python3 tts.py --voices --lang ru                          # голоса для языка
  python3 tts.py "Hello" --rate=-10% --pitch=-5Hz
"""

import argparse
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

# имя модуля -> пакет для pip (общий список — см. _deps.py)
DEPS = {"edge_tts": "edge-tts", "gtts": "gTTS", "pyttsx3": "pyttsx3",
        "piper": "piper-tts"}

# тайминги последнего воспроизведения: synth (синтез), audio (длина дорожки),
# play (фактическое проигрывание) — их читает voice.py для логов
LAST_TIMINGS: dict[str, float] = {}


def _bootstrap() -> None:
    """Поднять окружение и перезапуститься, если пакетов нет."""
    from _deps import ensure
    ensure(DEPS, __file__)

# Мужской голос по умолчанию для каждого языка
DEFAULT_MALE_VOICE = {
    "ru": "ru-RU-DmitryNeural",
    "en": "en-US-AndrewNeural",
    "de": "de-DE-ConradNeural",
    "fr": "fr-FR-HenriNeural",
    "es": "es-ES-AlvaroNeural",
    "it": "it-IT-DiegoNeural",
    "pt": "pt-BR-AntonioNeural",
    "zh": "zh-CN-YunxiNeural",
    "ja": "ja-JP-KeitaNeural",
    "uk": "uk-UA-OstapNeural",
    "kk": "kk-KZ-DauletNeural",
    "tr": "tr-TR-AhmetNeural",
    "pl": "pl-PL-MarekNeural",
}


# --- Piper: локальный синтез ------------------------------------------------
# Работает офлайн и без лимитов: edge-tts отдаёт пустой поток голос-специфично
# и непредсказуемо (волны сбоев), а Piper считает на своём компьютере за
# доли секунды. Модель скачивается один раз при первом запуске.
PIPER_DIR = Path.home() / ".cache" / "piper"
PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
# локальное имя голоса -> путь в репозитории.
# «ru» — языковой псевдоним основного голоса; «ru-<имя» — конкретный голос
PIPER_VOICES = {
    "ru": "ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium",
    "ru-dmitri": "ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium",
    "ru-ruslan": "ru/ru_RU/ruslan/medium/ru_RU-ruslan-medium",
    "ru-denis": "ru/ru_RU/denis/medium/ru_RU-denis-medium",
    "ru-irina": "ru/ru_RU/irina/medium/ru_RU-irina-medium",
    "en": "en/en_US/lessac/medium/en_US-lessac-medium",
    "de": "de/de_DE/thorsten/medium/de_DE-thorsten-medium",
}
_PIPER_LOADED: dict[str, object] = {}   # загруженные модели по имени
_PIPER_LOCK = threading.Lock()


def _piper_model_path(name: str) -> Path:
    """Путь к файлу модели, при необходимости — скачать.

    name — путь в репозитории вида «ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium»;
    локально файлы лежат плоско, по последнему компоненту.
    """
    base = name.rsplit("/", 1)[-1]
    onnx = PIPER_DIR / f"{base}.onnx"
    meta = PIPER_DIR / f"{base}.onnx.json"
    if onnx.exists() and meta.exists() and onnx.stat().st_size > 1_000_000:
        return onnx
    PIPER_DIR.mkdir(parents=True, exist_ok=True)
    remote = f"{PIPER_BASE}/{name}.onnx"
    for path, url in ((meta, f"{remote}.json"), (onnx, remote)):
        tmp = str(path) + ".part"
        subprocess.run(["curl", "-sL", "--max-time", "240", "-o", tmp, url],
                       check=True)
        size = Path(tmp).stat().st_size
        if size < 1_000_000:                # вместо модели пришла «Entry not found»
            Path(tmp).unlink(missing_ok=True)
            raise RuntimeError(f"модель {name} не скачалась: {url}")
        os.replace(tmp, path)
    return onnx


def _piper_voice(name: str = "ru"):
    """Загрузить модель голоса (один раз на процесс, потокобезопасно)."""
    with _PIPER_LOCK:
        if name not in _PIPER_LOADED:
            from piper import PiperVoice
            _PIPER_LOADED[name] = PiperVoice.load(
                str(_piper_model_path(PIPER_VOICES[name])))
    return _PIPER_LOADED[name]


def piper_available(name: str = "ru") -> bool:
    """Есть ли локальная модель (без скачивания и загрузки)."""
    onnx = PIPER_DIR / f"{PIPER_VOICES[name].rsplit('/', 1)[-1]}.onnx"
    return onnx.exists() and onnx.stat().st_size > 1_000_000


def list_piper_voices() -> list[str]:
    """Имена локальных голосов, которые уже скачаны на диск."""
    out = []
    for name, path in PIPER_VOICES.items():
        base = path.rsplit("/", 1)[-1]
        onnx = PIPER_DIR / f"{base}.onnx"
        if onnx.exists() and onnx.stat().st_size > 1_000_000:
            out.append(name)
    return out


def resolve_voice(name: str) -> str | None:
    """Свести имя голоса к ключу PIPER_VOICES или SILERO_SPEAKERS.

    Пишут по-разному: «ruslan», «ru-ruslan», «ru_RU-ruslan-medium» — всё
    это один и тот же голос. Для silero — «ксения», «sil-oksana», «sil».
    Незнакомое имя даёт None.
    """
    n = (name or "").strip().lower()
    n = SILERO_RU_ALIAS.get(n, n)
    if n in PIPER_VOICES:
        return n
    for key, path in PIPER_VOICES.items():
        base = path.rsplit("/", 1)[-1].lower()   # напр. ru_ruslan_medium
        if n and (n in base or base.endswith(n) or base.startswith(n)):
            return key
    if n in SILERO_SPEAKERS:
        return n
    bare = n
    for p in ("sil-", "sil_"):
        if bare.startswith(p):                    # «sil-oksana» -> «oksana»
            bare = bare[len(p):]
            break
    bare = SILERO_RU_ALIAS.get(bare, bare)
    key = bare if bare in SILERO_SPEAKERS else f"sil-{bare}"
    if key in SILERO_SPEAKERS:                    # голые имена: «igor», «oksana»
        return key
    if n in ("sil", "silero"):                    # просто «голос silero»
        return SILERO_DEFAULT
    return None


def render_piper(text: str, voice: str = "", rate: str = "+0%", pitch: str = "+0Hz",
                 volume: str = "+0%", path: str = "", deadline: float = 30.0) -> int:
    """Синтез Piper в файл path (wav). Возвращает число попыток (обычно 1).

    voice — имя голоса («ru», «ru-ruslan») либо просто язык («ru», «en»):
    имя берётся как есть, а незнакомое имя сокращается до языка.
    rate «+15%» у Piper — это length_scale 1/1.15.
    Считается локально, поэтому тут нет волн сбоев: подвести может только
    сама загрузка модели при первом обращении.
    """
    from piper.config import SynthesisConfig
    import wave
    v = (voice or "ru").strip().lower()
    if v not in PIPER_VOICES:
        # напр. пришло «ru-RU-DmitryNeural» — берём просто русский язык
        v = v.split("-")[0].split("_")[0]
    if v not in PIPER_VOICES:
        raise RuntimeError(f"нет локального голоса {voice}")
    try:
        vs = _piper_voice(v)
    except Exception as e:                      # noqa: BLE001
        raise RuntimeError(f"локальный голос не загрузился: {e}")

    length_scale = 1.0
    if rate and rate not in ("+0%", "0%"):
        try:
            length_scale = 1.0 / (1.0 + float(rate.strip("+%")) / 100.0)
        except ValueError:
            pass
    attempt = 0
    t0 = time.time()
    while True:
        attempt += 1
        try:
            with wave.open(path, "wb") as w:
                vs.synthesize_wav(text, w,
                                  syn_config=SynthesisConfig(
                                      length_scale=length_scale))
            trim_audio(path)                         # piper тоже оставляет хвост
            if Path(path).stat().st_size > 44:      # wav-заголовок 44 байта
                return attempt
            raise RuntimeError("пустой аудиофайл")
        except Exception as e:                      # noqa: BLE001
            if attempt >= 2 or time.time() - t0 > deadline:
                Path(path).unlink(missing_ok=True)
                raise RuntimeError(f"piper не синтезировал: {e}")
        time.sleep(0.2)


# --- Silero TTS: второй локальный движок, много русских голосов --------------
# https://github.com/snakers4/silero-models. Две модели (скачиваются один раз
# в ~/.jarvis_models/silero — не в кэш, который чистится):
#   v5_6_ru  — 5 «имённых» голосов с автоударениями (CC BY-NC, личное ок);
#   v5_cis_base_nostress — ещё 31 голос, говорящий по-русски (MIT, Silero Team).
# Нужен torch: pip install torch --index-url https://download.pytorch.org/whl/cpu
SILERO_DIR = Path.home() / ".jarvis_models" / "silero"
SILERO_URLS = {
    "v5":  ("v5_6_ru.pt", "https://models.silero.ai/models/tts/ru/v5_6_ru.pt"),
    "cis": ("v5_cis_base_nostress.pt",
            "https://models.silero.ai/models/tts/ru/v5_cis_base_nostress.pt"),
}
SILERO_V5 = ("aidar", "baya", "kseniya", "xenia", "eugene")
# в модели каждый доступен под ключом ru_<имя>: 29 из 31 CIS-спикеров
# говорят по-русски (ru_anatoliy/ru_larisa в модели нет — вычеркнуты)
SILERO_CIS = ("gamat", "zara", "aigul", "alfia", "alfia2", "miyau", "ramilia",
              "dmitriy", "vika", "eduard", "zhadyra", "zhazira", "kejilgan",
              "kermen", "nurgul", "oksana", "onaoy", "safarhuja", "albina",
              "marat", "bogdan", "saida", "igor", "roman", "karina", "sibday",
              "ekaterina", "alexandr", "zinaida")
# публичное имя «sil-<спикер>» -> (какая модель, спикер внутри модели)
SILERO_SPEAKERS = {f"sil-{s}": ("v5", s) for s in SILERO_V5}
SILERO_SPEAKERS.update({f"sil-{s}": ("cis", s) for s in SILERO_CIS})
SILERO_DEFAULT = "sil-xenia"
# русские варианты написания имён (STT и пользователь пишут по-разному)
SILERO_RU_ALIAS = {
    "ксения": "sil-kseniya", "ксенья": "sil-kseniya", "ксюша": "sil-kseniya",
    "сения": "sil-xenia", "хения": "sil-xenia", "ксантия": "sil-xenia",
    "бая": "sil-baya", "байа": "sil-baya", "байя": "sil-baya",
    "айдар": "sil-aidar", "евгений": "sil-eugene", "юджин": "sil-eugene",
    "оксана": "sil-oksana", "охрана": "sil-oksana",
    "вика": "sil-vika", "виктория": "sil-vika",
    "зинаида": "sil-zinaida", "екатерина": "sil-ekaterina",
    "катя": "sil-ekaterina", "игорь": "sil-igor", "роман": "sil-roman",
    "марат": "sil-marat", "александр": "sil-alexandr", "саша": "sil-alexandr",
    "эдуард": "sil-eduard", "айгуль": "sil-aigul", "дмитрий": "sil-dmitriy",
    "саида": "sil-saida", "рамиля": "sil-ramilia", "нургуль": "sil-nurgul",
}
_SIL_LOCK = threading.Lock()
_SIL_LOADED: dict[str, tuple] = {}      # model_id -> (модель, sample_rate)


def _sil_keys(model_id: str) -> tuple[str, str]:
    """(имя файла, url) модели; при слове «sil» — голос по умолчанию."""
    return SILERO_URLS[model_id]


def silero_available() -> bool:
    """Файлы обеих/любой модели уже на диске? (без скачивания и torch)"""
    return any((SILERO_DIR / f).exists() for f, _u in SILERO_URLS.values())


def list_silero_voices() -> list[str]:
    """Ключи sil-голосов, чьи модели уже скачаны на диск."""
    loaded_model_ids = {k for k, t in SILERO_SPEAKERS.values()}
    downloaded = {mid for mid, (f, _u) in SILERO_URLS.items()
                  if (SILERO_DIR / f).exists() and
                  (SILERO_DIR / f).stat().st_size > 1_000_000}
    return [k for k, (mid, _s) in SILERO_SPEAKERS.items()
            if mid in downloaded] if loaded_model_ids & downloaded else []


def _silero_model(model_id: str):
    """Загрузить модель (один раз на процесс, потокобезопасно); при нужде
    скачать. Возвращает (модель, sample_rate)."""
    with _SIL_LOCK:
        if model_id not in _SIL_LOADED:
            import torch                    # лениво: только у sil-голосов
            fname, url = _sil_keys(model_id)
            pt = SILERO_DIR / fname
            if not (pt.exists() and pt.stat().st_size > 1_000_000):
                SILERO_DIR.mkdir(parents=True, exist_ok=True)
                tmp = str(pt) + ".part"
                subprocess.run(["curl", "-sL", "--max-time", "600",
                                "-o", tmp, url], check=True)
                if Path(tmp).stat().st_size < 1_000_000:
                    Path(tmp).unlink(missing_ok=True)
                    raise RuntimeError(f"модель {model_id} не скачалась: {url}")
                os.replace(tmp, pt)
            torch.set_num_threads(4)
            torch.set_grad_enabled(False)
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")   # пакет шипит SyntaxWarning
                model = torch.package.PackageImporter(str(pt)).load_pickle(
                    "tts_models", "model")
            _SIL_LOADED[model_id] = (model, 48000)
    return _SIL_LOADED[model_id]


def _sil_real_speaker(model, speaker: str) -> str:
    """Имя спикера внутри модели: у CIS он записан как «ru_<имя>»."""
    names = list(getattr(model, "speakers", []) or [])
    for cand in (f"ru_{speaker}", speaker):
        if cand in names:
            return cand
    return SILERO_DEFAULT.split("-", 1)[1]     # надёжный голос из v5


def _trim_wav_silence(path: str, thresh: int | None = None,
                      keep_tail: float = 0.18) -> float:
    """Обрезать тишину по краям WAV и вернуть длину слышимой части.

    Синтезаторы (особенно облачные и piper) любят оставлять в конце файла
    паузу. Плеер честно проигрывает её целиком, а пульт всё это время
    показывает «говорит» и не пускает микрофон. Поэтому режем пустые края
    прямо после синтеза. Порог берём от пика: тихую речь не задеваем.
    """
    import array
    import wave
    path = str(path)
    try:
        with wave.open(path, "rb") as w:
            params = w.getparams()
            raw = w.readframes(params.nframes)
        if params.sampwidth != 2 or not params.nframes:
            return params.nframes / params.framerate if params.framerate else 0.0
        samples = array.array("h")
        samples.frombytes(raw)
        if sys.byteorder != "little":
            samples.byteswap()
        peak = max(abs(min(samples)), abs(max(samples))) if samples else 0
        if not peak:
            threshold = 1
        elif thresh is not None:
            threshold = max(1, int(thresh))
        else:
            # 0.7% пика: речевые согласные и тихие окончания остаются,
            # цифровой/комнатный хвост ниже порога уходит.
            threshold = max(64, min(1000, int(peak * .007)))
        channels = max(1, params.nchannels)
        frames = len(samples) // channels
        step = max(1, int(params.framerate * .02))
        first = last = None
        for start in range(0, frames, step):
            block = samples[start * channels:(start + step) * channels]
            if block and max(abs(v) for v in block) > threshold:
                if first is None:
                    first = start
                last = min(frames, start + step)
        if first is None:
            first = last = 0
        else:
            first = max(0, first - int(params.framerate * .04))
            last = min(frames, last + int(params.framerate * keep_tail))
        if first == 0 and last == frames:
            return frames / params.framerate if params.framerate else 0.0
        bpf = params.sampwidth * channels
        trimmed = raw[first * bpf:last * bpf]
        with wave.open(path, "wb") as w:
            w.setnchannels(params.nchannels)
            w.setsampwidth(params.sampwidth)
            w.setframerate(params.framerate)
            w.writeframes(trimmed)
        return (last - first) / params.framerate if params.framerate else 0.0
    except Exception:                            # noqa: BLE001
        return 0.0                               # не смогли — файл не трогаем


def _trim_wav_tail(path: str, thresh: int = 400, keep: float = 0.25) -> None:
    """Совместимость: обрезать хвост WAV (старые вызовы)."""
    _trim_wav_silence(path, thresh=thresh, keep_tail=keep)


def _trim_compressed(path: str) -> float:
    """Убрать тишину в mp3/другом сжатом файле через ffmpeg.

    Для WAV есть точный путь без перекодирования; сюда попадают edge/gTTS.
    Фильтр снимает ведущую и хвостовую тишину, оставляя 0.2 с после речи.
    """
    p = Path(path)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not p.exists():
        return audio_duration(str(p))
    suffix = p.suffix.lower() or ".mp3"
    codec = (["-c:a", "libmp3lame", "-q:a", "4"] if suffix == ".mp3"
             else ["-c:a", "pcm_s16le"] if suffix == ".wav"
             else ["-c:a", "libmp3lame", "-q:a", "4"])
    fd, tmp = tempfile.mkstemp(suffix=suffix, dir=str(p.parent))
    os.close(fd)
    try:
        af = ("silenceremove=start_periods=1:start_duration=0.02:"
              "start_threshold=-50dB:stop_periods=1:stop_duration=0.20:"
              "stop_threshold=-50dB")
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(p), "-af", af, *codec, tmp],
            check=True, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=25)
        if Path(tmp).stat().st_size > 0:
            os.replace(tmp, p)
    except Exception:                            # noqa: BLE001
        pass
    finally:
        Path(tmp).unlink(missing_ok=True)
    return audio_duration(str(p))


def trim_audio(path: str, keep_tail: float = 0.18) -> float:
    """Обрезать пустые края TTS-файла; вернуть слышимую длительность."""
    try:
        with wave.open(path, "rb"):
            pass
        return _trim_wav_silence(str(path), keep_tail=keep_tail)
    except Exception:                            # noqa: BLE001
        return _trim_compressed(str(path))


def render_silero(text: str, voice: str = "sil-xenia", rate: str = "+0%",
                  pitch: str = "+0Hz", volume: str = "+0%", path: str = "",
                  deadline: float = 60.0) -> int:
    """Синтез Silero в файл path (wav). Возвращает число попыток (обычно 1).

    voice — ключ «sil-xenia»/«sil-oksana» и т.п. (resolve_voice приводит
    к нему сам; голое «sil» — голос по умолчанию). Считается локально.
    rate игнорируется: у silero нет регулировки скорости.
    """
    n = (voice or SILERO_DEFAULT).strip().lower()
    n = SILERO_RU_ALIAS.get(n, n)
    if n not in SILERO_SPEAKERS:
        bare = n
        for p in ("sil-", "sil_"):
            if bare.startswith(p):
                bare = bare[len(p):]
                break
        bare = SILERO_RU_ALIAS.get(bare, bare)
        n = bare if bare in SILERO_SPEAKERS else SILERO_DEFAULT
    model_id, speaker = SILERO_SPEAKERS[n]
    model, sr = _silero_model(model_id)
    spk = _sil_real_speaker(model, speaker)
    attempt = 0
    t0 = time.time()
    while True:
        attempt += 1
        try:
            try:
                model.save_wav(text=text, speaker=spk, sample_rate=sr,
                               audio_path=path)
            except TypeError:                  # у части версий нет audio_path
                ret = model.save_wav(text=text, speaker=spk, sample_rate=sr)
                ret = str(ret) if ret else ""
                if ret and path != ret:
                    os.replace(ret, path)      # модель пишет свой "test.wav"
            trim_audio(path)
            if Path(path).stat().st_size > 44:
                return attempt
        except Exception as e:                  # noqa: BLE001
            if attempt >= 2 or time.time() - t0 > deadline:
                Path(path).unlink(missing_ok=True)
                raise RuntimeError(f"silero не синтезировал: {e}")
            time.sleep(0.2)


# --- Прерываемое воспроизведение --------------------------------------------
_PLAYER = None        # текущий процесс плеера — чтобы можно было прервать
_STOPPED = False      # плеер остановили вручную
_PLAY_LOCK = threading.RLock()   # не даём двум репликам делить PortAudio


def stop_playback() -> None:
    """Прервать текущее воспроизведение, если оно идёт.

    Важно: sounddevice/PortAudio нельзя останавливать из чужого потока.
    ``sd.stop()`` и ``sd.wait()`` одновременно закрывают один и тот же
    поток, что на PortAudio приводит к повреждению кучи и SIGABRT. Поэтому
    здесь только поднимаем флаг; поток воспроизведения сам увидит его и
    закроет PortAudio в своём собственном потоке.
    """
    global _PLAYER, _STOPPED
    _STOPPED = True
    proc, _PLAYER = _PLAYER, None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:                        # noqa: BLE001
            try:
                proc.kill()
            except Exception:                    # noqa: BLE001
                pass


def prepare_playback(path: str, keep_tail: float = .08) -> float:
    """Обрезать хвост WAV прямо перед воспроизведением и вернуть слышимую длительность.

    Трим у синтезаторов работает, но плеер принимает файл, пока он
    физически не будет укорочен. Для WAV это дёшево и не перекодирует файл;
    для сжатых форматов активный трим идёт там, где файл синтезируется.
    Возвращаем 0 для целиком тихого файла — его нужно просто не играть.
    """
    p = Path(path)
    try:
        # дешёвый путь без перекодирования: только WAV
        with wave.open(str(p), "rb"):
            pass
        audible = _trim_wav_silence(str(p), keep_tail=keep_tail)
        if p.exists() and p.stat().st_size <= 44:
            return 0.0
        if audible > .05:
            return audible
    except Exception:                            # noqa: BLE001
        pass
    return audio_duration(str(p))


def _is_wav(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(12)
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    except OSError:
        return False


def _pick_default_output() -> int | None:
    """Живой выход PipeWire, а не «голое» аналоговое гнездо ALSA.

    На этой машине sounddevice по умолчанию выбирает HDA Intel PCH, хотя
    системный sink — USB-колонка Creative. Поэтому звук уходил не туда.
    Плагины pipewire/pulse следуют за системным выводом.
    """
    try:
        import sounddevice as sd
        for name in ("pipewire", "pulse", "pulseaudio"):
            for n, d in enumerate(sd.query_devices()):
                if d["max_output_channels"] and d["name"] == name:
                    return n
    except Exception:                            # noqa: BLE001
        pass
    return None


def _play_wav_fast(path: str) -> bool:
    """Проиграть WAV через PortAudio без запуска внешнего плеера.

    mpv/ffplay стартуют 80–200 мс — на коротких репликах это заметная
    часть задержки. sounddevice уже есть в окружении для микрофона.
    """
    try:
        import wave
        import numpy as np
        import sounddevice as sd
        with wave.open(str(path), "rb") as w:
            if w.getsampwidth() != 2:
                return False
            sr = w.getframerate()
            ch = w.getnchannels()
            raw = w.readframes(w.getnframes())
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if ch > 1:
            data = data.reshape(-1, ch)
        if not len(data):
            return True
        dev = _pick_default_output()
        if dev is None:
            return False
        sd.play(data, sr, device=dev, blocking=False)
        stream = sd.get_stream()
        try:
            # sd.wait() нельзя прервать без гонки с другим потоком; ждём
            # сами и закрываем PortAudio только здесь, в потоке-владельце.
            while stream.active:
                if _STOPPED:
                    break
                time.sleep(0.02)
        finally:
            try:
                sd.stop()
            except Exception:                    # noqa: BLE001
                pass
        return True
    except Exception:                            # noqa: BLE001
        return False


def play_file(path: str) -> None:
    """Проиграть файл. Процесс виден stop_playback() — можно остановить."""
    # Заполнитель и финальный ответ иногда готовы одновременно. Два
    # PortAudio-потока на одном устройстве легко ломают звук, поэтому
    # реплики играем строго по очереди.
    with _PLAY_LOCK:
        _play_file_locked(path)


def _play_file_locked(path: str) -> None:
    global _PLAYER, _STOPPED
    _STOPPED = False
    duration = prepare_playback(path)
    # Если после синтеза/обрезки не осталось речи — не запускаем плеер:
    # именно такой «пустой» файл раньше держал микрофон закрытым.
    if shutil.which("ffprobe") and duration <= .05:
        return
    # WAV от Silero/Piper играем напрямую: без spawn процесса.
    wav = _is_wav(path)
    if wav and _play_wav_fast(path):
        return
    if _STOPPED:                    # ответ перебили, пока готовили звук
        return
    # Плеер обязан закончиться вместе с речью (плюс запас на вывод звука).
    timeout = (max(6.0, duration * 1.25 + 3.0)
               if duration > .05 else 30.0)
    if wav:
        players = [
            ["pw-play", path],
            ["paplay", path],
            ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", path],
            ["mpv", "--no-config", "--really-quiet", path],
        ]
    else:
        players = [
            ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", path],
            ["mpv", "--no-config", "--really-quiet", path],
            ["pw-play", path],
            ["paplay", path],
        ]
    for cmd in players:
        if not shutil.which(cmd[0]):
            continue
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        _PLAYER = proc
        # Перебили ровно между проверкой флага и запуском плеера.
        if _STOPPED:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:                    # noqa: BLE001
                proc.kill()
            _PLAYER = None
            return
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            _PLAYER = None
            print(f"Таймаут плеера ({timeout:.0f} с) — останавливаю",
                  file=sys.stderr)
            return
        stopped, _PLAYER = _STOPPED, None
        if stopped:
            return
        if proc.returncode == 0:
            return
    if shutil.which("xdg-open"):
        subprocess.run(["xdg-open", path], check=False, timeout=60)
        return
    print("Не найден плеер (mpv/ffplay/paplay). Используйте --save out.mp3",
          file=sys.stderr)


def _with_temp_play(render) -> None:
    """render(path) -> сохранить во временный файл, проиграть, удалить."""
    fd, path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        t0 = time.perf_counter()
        render(path)
        synth = time.perf_counter() - t0
        attempts = LAST_TIMINGS.get("attempts", 1.0)   # render записал её
        duration = audio_duration(path)
        t0 = time.perf_counter()
        play_file(path)
        play = time.perf_counter() - t0
        # last timings — их читает voice.py для логов
        LAST_TIMINGS.clear()
        LAST_TIMINGS.update(synth=synth, play=play, audio=duration,
                            attempts=attempts)
    finally:
        Path(path).unlink(missing_ok=True)


def audio_duration(path: str) -> float:
    """Длительность аудиофайла в секундах (0, если не удалось)."""
    if not shutil.which("ffprobe"):
        return 0.0
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=15).stdout.strip()
        return float(out)
    except Exception:                           # noqa: BLE001
        return 0.0


async def _edge_save(text: str, voice: str, rate: str, pitch: str,
                     volume: str, tmp: str) -> None:
    """Одна попытка синтеза во временный файл (свой на каждую попытку)."""
    import edge_tts
    await edge_tts.Communicate(text, voice, rate=rate, pitch=pitch,
                               volume=volume).save(tmp)
    if not Path(tmp).stat().st_size:
        raise RuntimeError("пустой аудиофайл")


async def _edge_round(text: str, voice: str, rate: str, pitch: str,
                      volume: str, path: str, grace: float,
                      attempt_timeout: float, deadline: float | None = None) -> None:
    """Одна волна попыток синтеза.

    Каждая попытка ограничена по времени: в волне сбоев edge-tts запросы не
    падают, а висят, и без ограничителя такая попытка держит нас бесконечно.
    Первая попытка стартует сразу; если за grace секунд аудио не пришло или
    попытка умерла, запускаем дубль параллельно — кто первый готов, тот и
    выигрывает. Так волна сбоев стоит одну паузу, а не каскад подряд.

    deadline — жёсткая граница всей волны, секунд. Без неё волна, начатая
    в последний момент, ещё крутит попытки уже за дедлайном вызывающего,
    и «пять секунд на кусок» превращаются в пятнадцать.
    """

    async def once(tag: str) -> None:
        tmp = f"{path}.{tag}"
        try:
            await asyncio.wait_for(
                _edge_save(text, voice, rate, pitch, volume, tmp),
                attempt_timeout)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    loop = asyncio.get_event_loop()
    t0 = loop.time()
    seq = 0
    tasks: set = set()
    dup = False
    last_err: BaseException = RuntimeError("не было ни одной попытки")
    try:
        while True:
            if deadline is not None and loop.time() - t0 >= deadline:
                break                        # волна вышла за общий дедлайн
            if not tasks:
                if not dup:                  # первая попытка
                    seq += 1
                    tasks.add(asyncio.ensure_future(once(str(seq))))
                    continue
                break                        # волна кончилась без успеха
            # до появления дубля ждём grace, дальше — до таймаута попытки
            wait = (grace - (loop.time() - t0)) if not dup else attempt_timeout
            if deadline is not None:
                wait = min(wait, deadline - (loop.time() - t0))
            done, tasks = await asyncio.wait(tasks, timeout=max(0.05, wait),
                                             return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t.cancelled():
                    continue
                exc = t.exception()
                if exc is None:
                    return
                last_err = exc
            if dup:
                continue                      # ждём оставшиеся попытки
            seq += 1                          # умерла или зависла — дубль
            tasks.add(asyncio.ensure_future(once(str(seq))))
            dup = True
    finally:
        for t in tasks:
            t.cancel()
    if isinstance(last_err, RuntimeError) and "ни одной попытки" in str(last_err):
        # попытки шли, но не уложились в дедлайн — смысла в этом тексте нет
        raise RuntimeError("синтез не уложился в дедлайн")
    raise last_err                            # недостижимо, для mypy


def render_edge(text: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz",
                volume: str = "+0%", path: str = "", deadline: float = 150.0) -> int:
    """Синтезировать edge-tts в файл path. Возвращает число волн попыток."""
    # нормальная скорость ~150-400 зн/с, но в волне сбоев запросы висят,
    # поэтому каждая попытка ограничена по времени, а волны крутятся
    # по общему дедлайну
    grace = max(2.0, min(15.0, len(text) / 120.0))
    attempt_timeout = max(8.0, len(text) / 20.0)
    end = time.time() + deadline
    attempt = 0
    last_err: Exception | None = None
    while time.time() < end:
        attempt += 1
        try:
            # волне отдаём только остаток дедлайна: иначе последняя волна
            # уводит общее время далеко за обещанное
            asyncio.run(_edge_round(text, voice, rate, pitch, volume, path,
                                    grace, attempt_timeout,
                                    deadline=end - time.time()))
            trim_audio(path)
            LAST_TIMINGS["attempts"] = float(attempt)
            return attempt
        except Exception as e:  # noqa: BLE001
            last_err = e
        time.sleep(0.3)
    Path(path).unlink(missing_ok=True)
    raise RuntimeError(f"edge-tts не ответил за {deadline:.0f} c "
                       f"({attempt} волн): {last_err}")


def render_gtts(text: str, lang: str = "ru", path: str = "",
                deadline: float = 12.0, attempt_timeout: float = 6.0) -> int:
    """Синтез через gTTS — запасной путь, когда edge-tts молчит.

    Для русского у gTTS только женский голос, но реплика с чужим голосом
    лучше полной тишины. Как и edge, gTTS может висеть в сети, поэтому
    каждая попытка идёт в своём потоке и ограничена по времени.
    Возвращает число попыток.
    """
    from gtts import gTTS

    def once(tmp: str) -> None:
        gTTS(text=text, lang=lang).save(tmp)
        if not Path(tmp).stat().st_size:
            raise RuntimeError("пустой аудиофайл")

    end = time.time() + deadline
    attempt = 0
    last_err: Exception | None = None
    while time.time() < end:
        attempt += 1
        tmp = f"{path}.g{attempt}"
        th = threading.Thread(target=lambda: once(tmp), daemon=True)
        th.start()
        th.join(timeout=attempt_timeout)
        if th.is_alive():
            last_err = TimeoutError(f"висит дольше {attempt_timeout:.0f} c")
        else:
            try:
                if Path(tmp).stat().st_size:
                    os.replace(tmp, path)
                    trim_audio(path)
                    return attempt
            except Exception as e:                  # noqa: BLE001
                last_err = e
        Path(tmp).unlink(missing_ok=True)
        time.sleep(0.5)
    raise RuntimeError(f"gTTS не ответил за {deadline:.0f} c "
                       f"({attempt} попыток): {last_err}")


def speak_silero(text: str, voice: str | None = None, save: str | None = None,
                 rate: str = "+0%") -> None:
    """Озвучить через silero (локально): ключи «sil-xenia», «sil-oksana»…

    Список: python3 tts.py --voices --engine silero
    """
    v = resolve_voice(voice or "") or SILERO_DEFAULT
    if save:
        t0 = time.perf_counter()
        attempts = render_silero(text, v, rate=rate, path=save)
        LAST_TIMINGS.clear()
        LAST_TIMINGS.update(synth=time.perf_counter() - t0,
                            audio=audio_duration(save), play=0.0,
                            attempts=float(attempts))
        print(f"Сохранено: {save}  (голос: {v})")
    else:
        _with_temp_play(lambda path: render_silero(text, v, rate=rate, path=path))


def speak_edge(text: str, lang: str, save: str | None = None,
               voice: str | None = None, rate: str = "+0%",
               pitch: str = "+0Hz", volume: str = "+0%") -> None:
    voice = voice or DEFAULT_MALE_VOICE.get(lang.split("-")[0].split("_")[0], "ru-RU-DmitryNeural")

    if save:
        t0 = time.perf_counter()
        attempts = render_edge(text, voice, rate, pitch, volume, save)
        synth = time.perf_counter() - t0
        LAST_TIMINGS.clear()
        LAST_TIMINGS.update(synth=synth, audio=audio_duration(save), play=0.0,
                            attempts=float(attempts))
        print(f"Сохранено: {save}  (голос: {voice})")
    else:
        def render(path: str) -> None:
            render_edge(text, voice, rate, pitch, volume, path)

        _with_temp_play(render)


def speak_gtts(text: str, lang: str, save: str | None = None) -> None:
    from gtts import gTTS

    def render(path: str) -> None:
        deadline = time.time() + 90
        last_err: Exception | None = None
        while time.time() < deadline:
            try:
                gTTS(text=text, lang=lang).save(path)
                if Path(path).stat().st_size > 0:
                    return
                last_err = RuntimeError("пустой аудиофайл")
            except Exception as e:  # noqa: BLE001
                last_err = e
            time.sleep(3)
        Path(path).unlink(missing_ok=True)
        raise RuntimeError(f"gTTS не ответил за 90 c: {last_err}")

    if save:
        render(save)
        print(f"Сохранено: {save}")
    else:
        _with_temp_play(render)
    if lang.startswith("ru"):
        print("Внимание: у gTTS для русского только женский голос. "
              "Для мужского используйте --engine edge", file=sys.stderr)


def speak_pyttsx3(text: str, lang: str, save: str | None = None,
                  rate: int = 200, voice: str | None = None) -> None:
    import pyttsx3

    engine = pyttsx3.init()
    engine.setProperty("rate", rate)

    if voice:
        engine.setProperty("voice", voice)
    else:
        base = lang.replace("-", "_").split("_")[0].lower()
        for v in engine.getProperty("voices"):
            if base in (v.id or "").lower() or base in (v.name or "").lower():
                engine.setProperty("voice", v.id)
                break

    if save:
        engine.save_to_file(text, save)
        engine.runAndWait()
        print(f"Сохранено: {save}")
    else:
        engine.say(text)
        engine.runAndWait()


def list_voices(lang: str, engine: str) -> None:
    if engine == "silero":
        on_disk = set(list_silero_voices())
        for key in SILERO_SPEAKERS:
            mark = "" if key in on_disk else "   (модель ещё не скачана)"
            print(f"{key:24}{mark}")
        if not on_disk:
            print("Ни одной модели silero на диске: будет скачана при "
                  "первом запуске (интернет)", file=sys.stderr)
        return
    if engine == "piper":
        on_disk = set(list_piper_voices())
        for key in PIPER_VOICES:
            mark = "" if key in on_disk else "   (модель ещё не скачана)"
            print(f"{key:24}{mark}")
        return
    if engine == "edge":
        import edge_tts
        voices = asyncio.run(edge_tts.list_voices())
        base = lang.split("-")[0].split("_")[0].lower()
        for v in voices:
            if v["Locale"].lower().startswith(base):
                mark = " <== мужской" if v["Gender"] == "Male" else ""
                print(f"{v['ShortName']:32} {v['Gender']:7}{mark}")
    else:
        import pyttsx3
        for v in pyttsx3.init().getProperty("voices"):
            print(f"{v.id}  |  {v.name}")


def main() -> int:
    _bootstrap()
    p = argparse.ArgumentParser(description="Бесплатная озвучка текста")
    p.add_argument("text", nargs="?", help="Текст или путь к .txt файлу")
    p.add_argument("--engine", choices=["edge", "gtts", "pyttsx3", "silero",
                                        "piper"], default="edge",
                   help="edge — нейро-голоса (по умолчанию, онлайн), "
                        "piper/silero — офлайн локальные голоса, "
                        "gtts, pyttsx3")
    p.add_argument("--lang", default="ru", help="Язык: ru, en, de, ...")
    p.add_argument("--voice", help="ID голоса, напр. ru-RU-DmitryNeural (муж.) "
                                   "ru-RU-SvetlanaNeural (жен.)")
    p.add_argument("--save", help="Сохранить в файл (.mp3) вместо воспроизведения")
    p.add_argument("--rate", default="+0%",
                   help="Скорость: edge: '+20%%'/-10%%, pyttsx3: число (200)")
    p.add_argument("--pitch", default="+0Hz", help="Тон голоса, edge: '+5Hz'/'-10Hz'")
    p.add_argument("--volume", default="+0%", help="Громкость, edge: '+50%%'/'-50%%'")
    p.add_argument("--voices", action="store_true", help="Показать доступные голоса")
    args = p.parse_args()

    if args.voices:
        list_voices(args.lang, args.engine)
        return 0

    if not args.text:
        p.error("Укажите текст или путь к файлу")

    path = Path(args.text)
    text = path.read_text(encoding="utf-8") if path.is_file() else args.text

    try:
        if args.engine == "edge":
            speak_edge(text, args.lang, args.save, args.voice,
                       args.rate, args.pitch, args.volume)
        elif args.engine == "gtts":
            speak_gtts(text, args.lang, args.save)
        elif args.engine == "silero":
            speak_silero(text, args.voice, args.save, args.rate)
        elif args.engine == "piper":
            v = resolve_voice(args.voice or "") or "ru"

            def render(path: str) -> None:
                render_piper(text, v, rate=args.rate, path=path)

            if args.save:
                render(args.save)
                print(f"Сохранено: {args.save}  (голос: {v})")
            else:
                _with_temp_play(render)
        else:
            speak_pyttsx3(text, args.lang, args.save, int(args.rate), args.voice)
    except Exception as e:  # noqa: BLE001
        print(f"Ошибка: {e}", file=sys.stderr)
        if args.engine == "silero":
            print("Подсказка: pip install torch "
                  "--index-url https://download.pytorch.org/whl/cpu",
                  file=sys.stderr)
        else:
            print("Подсказка: pip install edge-tts", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
