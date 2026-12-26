#!/usr/bin/env python3
"""Веб-пульт J.A.R.V.I.S.: локальный сервер + окно приложения.

Работает так: поднимается HTTP-сервер на 127.0.0.1 (порт 8765 и далее),
затем открывается ОТДЕЛЬНОЕ ОКНО без вкладок и адресной строки —
chromium-браузеры умеют режим --app (vivaldi/chromium/chrome/brave/edge);
если их нет — firefox откроет обычным окном.

Страница — тот же пульт, что и tkinter-версия (jarvis_gui.py):
  слева  все голоса со ★ у одобренных и кнопкой ▶ (записанные образцы),
  справа настройки, снизу кнопки: прослушать, сказать живьём, стоп,
  запустить ассистента, сохранить, папка образцов, выключить сервер.

Профиль общий с tkinter-версией: ~/.jarvis_gui.json.

Запуск:  ~/.venvs/tts/bin/python jarvis_web.py [--no-open] [--port N]
"""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from urllib.parse import parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

HOME = Path.home()
sys.path.insert(0, str(HOME))
import jarvis_gui as gui          # voice_rows, DEFAULTS, профиль, флаги запуска
import jarvis_doctor
import jarvis_memory
import jarvis_metrics
import jarvis_local_llm

SAMPLES = HOME / "jarvis_voice_samples"
WEB_DIR = HOME / "jarvis_webui"
STATE_FILE = HOME / ".jarvis_state.json"
NATIVE_PY = HOME / ".venvs" / "webui" / "bin" / "python"
WINDOW_PY = HOME / "jarvis_window.py"
PORT0 = 8765
MARKER = "jarvis-web-pult"
PULT_PORT_FILE = HOME / ".jarvis_pult_port"

voice_mod = None                  # voice.py импортируем лениво, при /api/say
player: subprocess.Popen | None = None
player_lock = threading.Lock()
_last_say_file = {"path": None}   # последний синтезированный wav (mpv читает асинхронно)
_metrics_store_obj = None
_metrics_store_lock = threading.Lock()


def _metrics_store():
    """Ленивый доступ к локальной диагностике (метрики + транскрипт)."""
    global _metrics_store_obj
    if _metrics_store_obj is None:
        with _metrics_store_lock:
            if _metrics_store_obj is None:
                _metrics_store_obj = jarvis_metrics.MetricsStore()
    return _metrics_store_obj


def api_diagnostics(body: dict | None = None) -> dict:
    body = body or {}
    try:
        limit = int(body.get("limit") or 40)
    except (TypeError, ValueError):
        limit = 40
    try:
        return _metrics_store().snapshot(transcript_limit=limit)
    except Exception as e:                      # noqa: BLE001
        return {"ok": False, "error": f"диагностика недоступна: {e}",
                "metrics": {}, "counters": {}, "transcript": [],
                "last_errors": [], "updated": time.time()}


# --- звук --------------------------------------------------------------------
def stop_player() -> None:
    global player
    with player_lock:
        if player is not None and player.poll() is None:
            try:
                player.terminate()
            except Exception:                # noqa: BLE001
                pass
        player = None


def play_file(path: str) -> None:
    """Играть файл через mpv; предыдущее звучание глушим."""
    stop_player()
    global player
    with player_lock:
        player = subprocess.Popen(
            ["mpv", "--no-config", "--really-quiet", str(path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)


def say_live(key: str, text: str, rate: int) -> str:
    """Синтез фразы выбранным голосом и озвучка. Возвращает сообщение."""
    global voice_mod
    if voice_mod is None:
        import voice as v                   # тяжеловат — только по запросу
        voice_mod = v
    eng = "gtts" if key == "gtts" else "piper"
    # sil-ключ сам переключает движок на silero (голос главнее движка)
    cfg = SimpleNamespace(
        piper_voice=("ru" if key == "gtts" else key),
        voice="ru-RU-DmitryNeural", lang_tts="ru",
        tts_chain=[eng], rate_tts=f"{rate:+d}%",
        tts_deadline=8.0, lively=False, filler=False)
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        voice_mod._render_chunk(eng, text, cfg, f"{rate:+d}%", "+0Hz", tmp, 8.0)
        if os.path.getsize(tmp) < 800:
            raise RuntimeError("синтез вернул пустой файл")
        play_file(tmp)
        # mpv запускается асинхронно: файл держим до следующего синтеза,
        # иначе плеер не успевает его открыть и молчит
        old = _last_say_file.get("path")
        _last_say_file["path"] = tmp
        if old:
            Path(old).unlink(missing_ok=True)
        return f"говорю голосом {key}"
    except Exception as e:                  # noqa: BLE001
        Path(tmp).unlink(missing_ok=True)
        raise RuntimeError(f"синтез не удался: {e}") from e


# --- API ---------------------------------------------------------------------
def api_voices() -> dict:
    rows = gui.voice_rows()
    voices = []
    for key, label, sample in rows:
        star = "  ★ рекомендую" in label
        voices.append({
            "key": key,
            "label": label.replace("  ★ рекомендую", ""),
            "sample": sample,
            "star": star,
            "has_sample": (SAMPLES / sample).exists(),
        })
    return {"ok": True, "voices": voices}


def api_play(body: dict) -> dict:
    sample = str(body.get("sample") or "")
    if not sample or "/" in sample or ".." in sample:
        return {"ok": False, "error": "плохое имя образца"}
    path = SAMPLES / sample
    if not path.exists():
        return {"ok": False, "error": f"нет файла {sample}"}
    play_file(str(path))
    return {"ok": True, "msg": f"играю {sample}"}


def api_say(body: dict) -> dict:
    prof = gui.load_profile()
    key = str(body.get("voice") or prof.get("voice") or "ru")
    text = str(body.get("text") or "").strip() or "Сэр, все системы в норме."
    try:
        rate = int(body.get("rate", prof.get("rate", 0)))
    except (TypeError, ValueError):
        rate = 0
    msg = say_live(key, text, rate)
    return {"ok": True, "msg": msg}


def _focus_terminal(pid: int) -> None:
    """Поднять окно нового терминала поверх остальных в Hyprland."""
    if not shutil.which("hyprctl"):
        return
    deadline = time.monotonic() + 2.5
    while time.monotonic() < deadline:
        try:
            raw = subprocess.run(["hyprctl", "clients", "-j"],
                                 capture_output=True, text=True, timeout=1.2)
            clients = json.loads(raw.stdout or "[]")
        except Exception:                    # noqa: BLE001
            return
        for client in clients:
            if client.get("pid") != pid:
                continue
            address = str(client.get("address") or "")
            if address:
                try:
                    subprocess.run(
                        ["hyprctl", "repl",
                         'return hl.dispatch(hl.dsp.focus'
                         f'({{ window = "address:{address}" }}))'],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=1.2)
                except Exception:            # noqa: BLE001
                    pass
            return
        time.sleep(0.12)


def _spawn_terminal(argv: list[str]) -> subprocess.Popen:
    proc = subprocess.Popen(argv, cwd=str(HOME), start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # Hyprland не всегда отдаёт фокус окну, запущенному фоновым сервером.
    threading.Thread(target=_focus_terminal, args=(proc.pid,),
                     daemon=True).start()
    return proc


def open_console(args: list[str]) -> str | None:
    """Открыть команду в терминале по умолчанию (та же логика, что в GUI)."""
    terminal = gui.default_terminal()
    if terminal:
        argv = gui.terminal_argv(terminal, args)
        _spawn_terminal(argv)
        return Path(argv[0]).name
    return None


def api_launch(body: dict) -> dict:
    pids = assistant_pids()
    if pids:
        return {"ok": True,
                "msg": f"ассистент уже работает (pid {pids[0]})"}
    args = gui.build_launch_args(gui.load_profile())
    if body.get("inbg"):
        subprocess.Popen(args, cwd=str(HOME),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "msg": "ассистент запущен в фоне — лог в панели"}
    exe = open_console(args)
    if exe is None:
        subprocess.Popen(args, cwd=str(HOME),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "msg": "терминала не нашёл — запустил в фоне"}
    return {"ok": True, "msg": f"ассистент открывается в {exe}"}


FORCE_LISTEN_FILE = Path("/home/alex/.jarvis_force_listen")


def api_force_listen(body: dict) -> dict:
    pids = assistant_pids()
    if not pids:
        return {"ok": False, "msg": "assistant not running"}
    try:
        FORCE_LISTEN_FILE.touch()
    except OSError as e:
        return {"ok": False, "msg": f"not created: {e}"}
    return {"ok": True, "msg": "listening started"}


def api_assistant_restart(body: dict) -> dict:
    """Перезапуск: сначала честно остановить (дождавшись выхода),
    затем запустить заново тем же способом (консоль/фон)."""
    res = assistant_stop()
    if not res.get("ok"):
        return res
    time.sleep(0.4)
    return api_launch(body)


def assistant_pids() -> list[int]:
    """PID процессов ассистента. Только по argv из /proc: argv[0] — python
    из tts-venv, argv[1] — ровно /home/alex/voice.py. Никаких pgrep-масок:
    они ловят любой процесс, в тексте командной строки которого встречаются
    эти слова (даже отладочные скрипты) — отсюда ложное «работает»."""
    pids: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if len(argv) < 2:
            continue
        if argv[0].endswith(b".venvs/tts/bin/python") and \
                argv[1] == b"/home/alex/voice.py":
            pids.append(int(entry.name))
    return pids


def newest_log() -> Path | None:
    logs = sorted(Path(HOME, ".jarvis_logs").glob("jarvis_*.log"),
                  key=lambda p: p.stat().st_mtime)
    return logs[-1] if logs else None


def assistant_status() -> dict:
    """Короткий статус живого ассистента для пульта."""
    pids = assistant_pids()
    logf = newest_log()
    since = None
    if pids:
        try:
            out = subprocess.run(
                ["ps", "-o", "lstart=", "-p", str(pids[0])],
                capture_output=True, text=True, timeout=4)
            words = out.stdout.split()
            if len(words) >= 4:
                since = words[3]
        except Exception:                       # noqa: BLE001
            pass
    return {"ok": True, "running": bool(pids), "pid": pids[0] if pids else None,
            "since": since, "file": logf.name if logf else None}


def assistant_live() -> dict:
    """Текущий режим ассистента для орба: waiting/listening/thinking/speaking."""
    pids = assistant_pids()
    if not pids:
        return {"ok": True, "mode": "offline", "pid": None,
                "since": None, "detail": "", "activity": ""}
    data: dict = {}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        pass
    mode = str(data.get("mode") or "waiting")
    if mode not in ("waiting", "listening", "thinking", "speaking", "offline"):
        mode = "waiting"
    if data.get("pid") not in pids:
        mode = "waiting"
        data = {}
    since = data.get("since")
    age = time.time() - float(data.get("ts") or 0)
    # Если процесс завис/упал, но файл остался, не показываем вечное «говорю».
    if mode in ("speaking", "thinking") and age > 180:
        mode = "waiting"
        data = {}
    activities = {"waiting": "жду обращения", "listening": "слушаю",
                  "thinking": "думаю", "speaking": "говорю",
                  "offline": "выключен"}
    activity = str(data.get("activity") or activities.get(mode, ""))[:120]
    return {"ok": True, "mode": mode, "pid": pids[0],
            "since": since, "detail": str(data.get("detail") or "")[:240],
            "activity": activity,
            "age": round(age, 2) if since else None}


def assistant_log() -> dict:
    p = newest_log()
    if p is None:
        return {"ok": True, "file": None, "lines": []}
    try:
        with open(p, "rb") as f:
            f.seek(0, os.SEEK_END)
            end = f.tell()
            f.seek(max(0, end - 24000))
            data = f.read().decode("utf-8", "replace")
        lines = data.splitlines()
        if end > 24000 and lines:
            lines = lines[1:]               # оборванный хвост первой строки
        return {"ok": True, "file": p.name, "lines": lines[-90:]}
    except OSError as e:                    # noqa: BLE001
        return {"ok": False, "error": str(e)}


def assistant_stop() -> dict:
    pids = assistant_pids()
    if not pids:
        return {"ok": True, "msg": "ассистент и не был запущен"}

    def _sig(pid: int, sig: int) -> bool:
        try:                                 # вся группа (дети: плеер и т.п.)
            os.killpg(os.getpgid(pid), sig)
            return True
        except Exception:                    # noqa: BLE001
            try:
                os.kill(pid, sig)
                return True
            except Exception:                # noqa: BLE001
                return False

    for pid in pids:                        # Ctrl+C ассистенту
        _sig(pid, signal.SIGINT)
    deadline = time.monotonic() + 6.0       # он может быть внутри распознавания
    while time.monotonic() < deadline and assistant_pids():
        time.sleep(0.25)
    for pid in assistant_pids():            # совсем зажался — добиваем
        _sig(pid, signal.SIGKILL)
    time.sleep(0.5)
    alive = assistant_pids()
    return {"ok": not alive,
            "msg": "ассистент остановлен" if not alive else "не смог убить"}


def api_settings_post(body: dict) -> dict:
    body = dict(body or {})
    # Ключ API хранится отдельно от профиля. Если поле не меняли, браузер
    # его не присылает — тогда существующий ключ не трогаем.
    api_key = body.pop("llm_api_key", None)
    prof = gui.load_profile()
    allowed = set(gui.DEFAULTS)
    for k, v in body.items():
        if k in allowed:
            prof[k] = v
    if api_key is not None:
        provider = gui._llm_provider_key(prof.get("llm_provider", "ollama"))
        gui.set_api_key(provider, str(api_key))
    gui.save_profile(prof)
    return {"ok": True, "msg": f"сохранено, голос {prof.get('voice')}",
            "settings": prof}


# --- память ------------------------------------------------------------------
def _memory_store() -> jarvis_memory.MemoryStore:
    """Хранилище пульта. Оно же читается ассистентом по умолчанию."""
    return jarvis_memory.MemoryStore(jarvis_memory.DEFAULT_DB)


def api_memory(body: dict | None = None) -> dict:
    body = body or {}
    try:
        store = _memory_store()
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "error": f"память недоступна: {e}"}
    action = str(body.get("action") or "list")
    kind = str(body.get("kind") or "")
    if kind not in jarvis_memory.KINDS:
        kind = ""
    try:
        if action == "save":
            text = str(body.get("text") or "").strip()
            if not text:
                return {"ok": False, "error": "пустая запись"}
            item_id = body.get("id")
            if item_id:
                item = store.update(int(item_id), text=text,
                                    kind=kind or None, source="pult")
                msg = "запись обновлена"
            else:
                item = store.add(text, kind=kind or None, source="pult")
                msg = "запомнил"
                if item:
                    store.sync_legacy()
            if not item:
                return {"ok": False, "error": "не удалось сохранить"}
            return {"ok": True, "item": item, "msg": msg,
                    "counts": store.counts()}
        if action == "delete":
            item_id = body.get("id")
            if not item_id:
                return {"ok": False, "error": "не указан id"}
            item = store.delete(int(item_id))
            if not item:
                return {"ok": False, "error": "запись не найдена"}
            return {"ok": True, "item": item, "msg": "забыл",
                    "counts": store.counts()}
        query = str(body.get("query") or "").strip()
        if query:
            items = store.search(query, kind=kind or None, limit=200)
        else:
            items = store.all_items(kind=kind or None, limit=200)
        return {"ok": True, "items": items, "counts": store.counts()}
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "error": f"ошибка памяти: {e}"}


# --- страница ----------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<title>JARVIS — пульт</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 :root{--bg:#0b1220;--pan:#111a2e;--line:#1e2c4a;--tx:#cfe3ff;--dim:#7f95b8;
       --acc:#37c8ff;--star:#ffd24a}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--tx);
      font:14px/1.45 system-ui,'Segoe UI',sans-serif}
 header{padding:10px 16px;border-bottom:1px solid var(--line);
        display:flex;gap:12px;align-items:baseline}
 header h1{font-size:16px;margin:0;letter-spacing:.08em;color:var(--acc)}
 header .hint{color:var(--dim);font-size:12px}
 header .star{color:var(--star)}
 main{display:grid;grid-template-columns:370px 1fr;gap:14px;padding:14px;
      height:calc(100vh - 118px)}
 @media (max-width:760px){main{grid-template-columns:1fr;height:auto}}
 section{background:var(--pan);border:1px solid var(--line);
         border-radius:10px;padding:10px 12px;overflow:auto}
 h2{font-size:12px;text-transform:uppercase;letter-spacing:.12em;
    color:var(--dim);margin:2px 0 8px}
 .vrow{display:flex;align-items:center;gap:6px;padding:3px 6px;
       border-radius:7px;cursor:pointer;user-select:none}
 .vrow:hover{background:#16233d}
 .vrow.sel{background:#173055;outline:1px solid var(--acc)}
 .vrow .nm{flex:1}
 .star{color:var(--star)}
 .btn{background:#173055;border:1px solid var(--line);color:var(--tx);
      border-radius:7px;padding:5px 11px;cursor:pointer}
 .btn:hover{border-color:var(--acc)}
 .btn.acc{background:var(--acc);color:#04222f;font-weight:600;border:0}
 .btn.play{padding:2px 9px}
 .row{display:flex;align-items:center;gap:10px;margin:8px 0}
 .row>label{min-width:215px;color:var(--dim)}
 input[type=text],select,input[type=number]{background:#0d1730;
   border:1px solid var(--line);color:var(--tx);border-radius:7px;
   padding:5px 8px}
 input[type=checkbox]{accent-color:var(--acc)}
 input[type=range]{accent-color:var(--acc);flex:1}
 #status{padding:7px 16px;border-top:1px solid var(--line);
         color:var(--dim);font-size:12px;min-height:18px}
 .bar{display:flex;gap:8px;flex-wrap:wrap;padding:10px 12px;
      border-top:1px solid var(--line);align-items:center}
 .bar input[type=text]{min-width:250px}
 #alog,#diag{max-height:210px;overflow:auto;background:#0d1730;
   border:1px solid var(--line);border-radius:7px;padding:8px;
   font-size:11px;line-height:1.5;color:var(--dim);margin:4px 0 0;
   white-space:pre-wrap;word-break:break-all}
</style></head><body>
<header><h1>J.A.R.V.I.S. — пульт</h1>
 <span class="hint"><span class="star">★</span> — рекомендую ·
 локальный сервер, порт <span id="port">…</span></span></header>
<main>
 <section><h2>Голос</h2><div id="vlist">загружаю…</div></section>
 <section><h2>Параметры</h2>
  <div class="row"><label>Темп речи</label>
   <input type="range" id="rate" min="-30" max="30" step="5" value="0">
   <span id="ratev" style="min-width:44px">+0%</span></div>
  <div class="row"><label><input type="checkbox" id="lively"> Живой характер (случайный тон/темп)</label></div>
  <div class="row"><label><input type="checkbox" id="filler"> Наполнитель «секунду, сэр»</label></div>
  <div class="row"><label><input type="checkbox" id="tools"> Выполнять команды сам</label></div>
  <div class="row"><label><input type="checkbox" id="memory"> Долговременная память</label></div>
  <div class="row"><label><input type="checkbox" id="show_thinking"> Показывать thinking в логе</label></div>
  <div class="row"><label title="Можно несколько вариантов через запятую">Обращение</label>
   <input type="checkbox" id="no_wake"> без обращения
   <input type="text" id="wake" style="width:220px"
          placeholder="Например, Астра"></div>
  <div class="row"><label>Проверка имени</label>
   <select id="kws_strict" title="Насколько строго проверять кандидата от Vosk">
    <option value="soft">мягкая (похоже на имя)</option>
    <option value="strict">строгая (только whisper)</option>
    <option value="off">без проверки</option></select></div>
  <div class="row"><label>Провайдер ИИ</label>
   <select id="llm_provider">
    <option value="ollama">Ollama Cloud</option>
    <option value="groq">Groq API</option>
   </select></div>
  <div class="row"><label>Модель ИИ</label>
   <input type="text" id="llm_model" style="width:220px"
          placeholder="beam:cloud"></div>
  <div class="row"><label>Модель распознавания</label>
   <select id="stt_model"><option value="small">small (точнее)</option>
    <option value="medium">medium (максимум, медленнее)</option>
    <option value="base">base (быстрее)</option></select></div>
  <div class="row"><label title="Сначала пробовать small и не звать medium, если команда уверенная">Быстрый разбор команды</label>
   <label><input type="checkbox" id="stt_fast"> small перед основной</label></div>
  <div class="row"><label>Реплик помнить</label>
   <input type="number" id="history" min="0" max="50" value="10" style="width:70px"></div>
  <div class="row"><label>Медиа по умолчанию</label>
   <select id="media_default" title="Если в команде не сказано «музыка» или «видео»">
    <option value="music">музыку</option>
    <option value="video">видео</option>
    <option value="ask">спрашивать</option>
   </select></div>
  <h2 style="margin-top:14px">Ассистент</h2>
  <div class="row"><label id="astat" style="min-width:0;flex:1">проверяю…</label>
   <label style="min-width:0;white-space:nowrap;color:var(--tx)">
    <input type="checkbox" id="inbg"> в фоне</label>
   <button class="btn" id="b_astop">⏹ Остановить</button>
   <button class="btn" id="b_arestart">⟳ Перезапустить</button></div>
  <div class="row"><button class="btn" id="b_acopy">⧉ Копировать логи</button></div>
  <pre id="alog">лог появится после запуска</pre>
  <div class="row"><button class="btn" id="b_doctor">🩺 Проверка</button>
   <button class="btn" id="b_backup">🗄 Сделать бэкап</button></div>
  <pre id="diag">диагностика появится здесь</pre>
 </section>
</main>
<div class="bar">
 <button class="btn" id="b_play">▶ Прослушать выбранный</button>
 <input type="text" id="saytext" value="Сэр, все системы в норме.">
 <button class="btn" id="b_say">Сказать живьём</button>
 <button class="btn" id="b_stop">⏹ Стоп</button>
 <button class="btn acc" id="b_launch">Запустить ассистента</button>
 <button class="btn" id="b_save">💾 Сохранить</button>
 <button class="btn" id="b_dir">📂 Образцы</button>
 <button class="btn" id="b_quit">⏻ Сервер</button>
</div>
<div id="status">Готово.</div>
<script>
let VOICES = [], selKey = null;
const $ = id => document.getElementById(id);
const status = t => $('status').textContent = t;

async function api(url, body){
  try{
    const opt = body === undefined ? {} :
      {method:'POST', headers:{'Content-Type':'application/json'},
       body: JSON.stringify(body)};
    const r = await fetch(url, opt);
    const j = await r.json();
    if(j.msg) status(j.msg);
    if(j.error) status('⚠ ' + j.error);
    return j;
  }catch(e){ status('⚠ сервер недоступен: ' + e); return {}; }
}

function drawVoices(){
  $('vlist').innerHTML = '';
  for(const v of VOICES){
    const row = document.createElement('div');
    row.className = 'vrow' + (v.key === selKey ? ' sel' : '');
    const nm = document.createElement('span');
    nm.className = 'nm';
    if(v.star){ const s = document.createElement('span');
      s.className = 'star'; s.textContent = '★ '; nm.appendChild(s); }
    nm.appendChild(document.createTextNode(v.label));
    row.appendChild(nm);
    if(v.has_sample){
      const b = document.createElement('button');
      b.className = 'btn play'; b.textContent = '▶'; b.title = 'Образец';
      b.onclick = e => { e.stopPropagation(); api('/api/play', {sample:v.sample}); };
      row.appendChild(b);
    }
    row.onclick = () => { selKey = v.key; drawVoices();
      status('Выбран голос: ' + v.label); };
    $('vlist').appendChild(row);
  }
}

function collect(){
  return {voice: selKey, rate: +$('rate').value,
    lively: $('lively').checked, filler: $('filler').checked,
    tools: $('tools').checked, memory: $('memory').checked,
    show_thinking: $('show_thinking').checked,
    no_wake: $('no_wake').checked, wake: $('wake').value,
    kws_strict: $('kws_strict').value,
    stt_model: $('stt_model').value,
    stt_fast: $('stt_fast').checked,
    llm_provider: $('llm_provider').value,
    llm_model: $('llm_model').value,
    history: +$('history').value,
    media_default: $('media_default').value};
}

function fill(s){
  selKey = s.voice;
  $('rate').value = s.rate || 0; $('ratev').textContent =
    (s.rate > 0 ? '+' : '') + (s.rate || 0) + '%';
  $('lively').checked = !!s.lively; $('filler').checked = !!s.filler;
  $('tools').checked = !!s.tools;  $('memory').checked = !!s.memory;
  $('show_thinking').checked = !!s.show_thinking;
  $('no_wake').checked = !!s.no_wake; $('wake').value = s.wake || 'Астра';
  $('kws_strict').value = s.kws_strict || 'soft';
  $('stt_model').value = s.stt_model || 'small';
  $('stt_fast').checked = s.stt_fast !== false;
  const provider = s.llm_provider || 'ollama';
  const llmDefaults = {ollama: 'beam:cloud', groq: 'llama-3.3-70b-versatile'};
  $('llm_provider').value = llmDefaults[provider] ? provider : 'ollama';
  let llmModel = s.llm_model || llmDefaults[$('llm_provider').value];
  const otherProvider = $('llm_provider').value === 'groq' ? 'ollama' : 'groq';
  if(llmModel === llmDefaults[otherProvider])
    llmModel = llmDefaults[$('llm_provider').value];
  $('llm_model').value = llmModel;
  $('history').value = s.history ?? 10;
  $('media_default').value = s.media_default || 'music';
}

$('rate').oninput = () => { const v = +$('rate').value;
  $('ratev').textContent = (v > 0 ? '+' : '') + v + '%'; };
$('llm_provider').onchange = () => {
  const defaults = {ollama: 'beam:cloud', groq: 'llama-3.3-70b-versatile'};
  $('llm_model').value = defaults[$('llm_provider').value];
};
$('b_play').onclick = () => { const v = VOICES.find(x => x.key === selKey);
  if(v && v.has_sample) api('/api/play', {sample:v.sample});
  else status('⚠ у голоса нет образца'); };
$('b_say').onclick = () => api('/api/say',
  {text: $('saytext').value, voice: selKey, rate: +$('rate').value});
$('b_stop').onclick = () => api('/api/stop', {});
$('b_launch').onclick = async () => { await api('/api/settings', collect());
  api('/api/launch', {inbg: $('inbg').checked}); };
$('b_astop').onclick = () => api('/api/assistant-stop', {});
$('b_arestart').onclick = () => api('/api/assistant-restart',
  {inbg: $('inbg').checked});
async function copyLogs(){
  const text = ($('alog').textContent || '').trim();
  if(!text || text === 'лог появится после запуска'){
    status('Логи пока пусты.'); return;
  }
  try{
    if(navigator.clipboard && window.isSecureContext){
      await navigator.clipboard.writeText(text);
    }else{
      const ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      if(!document.execCommand('copy')) throw new Error('copy failed');
      ta.remove();
    }
    status('Логи скопированы в буфер обмена.');
  }catch(e){ status('⚠ не удалось скопировать: ' + e); }
}
$('b_acopy').onclick = copyLogs;
async function refreshAssistant(){
  const s = await api('/api/assistant-status');
  $('astat').textContent = s.pid ?
    ('работает с ' + (s.since || '?') + ' · pid ' + s.pid +
     (s.file ? ' · ' + s.file : '')) : 'не запущен';
  const l = await api('/api/assistant-log');
  if(l.lines){ const pre = $('alog');
    const atBtm = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 24;
    pre.textContent = l.lines.join('\n');
    if(atBtm) pre.scrollTop = pre.scrollHeight; }
}
$('b_save').onclick = () => api('/api/settings', collect());
$('b_dir').onclick = () => api('/api/open-samples', {});
$('b_doctor').onclick = async () => { const d = await api('/api/doctor');
  $('diag').textContent = d.text || d.error || 'нет данных'; };
$('b_backup').onclick = async () => { const d = await api('/api/backup', {});
  if(d.file) $('diag').textContent = 'Бэкап создан: ' + d.file; };
$('b_quit').onclick = async () => { await api('/api/quit', {});
  status('Сервер остановлен — окно можно закрыть.'); };

(async () => {
  const v = await api('/api/voices');
  VOICES = v.voices || [];
  const s = await api('/api/settings');
  fill(s); drawVoices();
  const st = await api('/api/status');
  $('port').textContent = st.port || '?';
  refreshAssistant(); setInterval(refreshAssistant, 3000);
})();
</script></body></html>
"""


# --- HTTP --------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):

    def _send(self, data: bytes, ctype: str, code: int = 200) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            # локальный пульт: правки видны сразу, без борьбы с кэшем браузера
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            # браузер закрыл вкладку/перезагрузил страницу посреди ответа —
            # это не повод ронять весь пульт.
            pass

    def _json(self, obj: dict, code: int = 200) -> None:
        self._send(json.dumps(obj, ensure_ascii=False).encode(),
                   "application/json; charset=utf-8", code)

    def log_message(self, fmt, *args) -> None:      # тише в консоли
        pass

    def _web_file(self, name: str, ctype: str) -> None:
        try:
            data = (WEB_DIR / name).read_bytes()
        except OSError:
            return self._json({"ok": False, "error": f"нет файла {name}"}, 404)
        self._send(data, ctype)

    def do_GET(self) -> None:
        p = self.path.split("?")[0]
        if p == "/" or p.startswith("/index"):
            return self._web_file("launcher.html", "text/html; charset=utf-8")
        if p == "/settings":
            return self._web_file("settings.html", "text/html; charset=utf-8")
        if p in ("/launcher.css", "/launcher.js", "/settings.css",
                 "/settings.js", "/favicon.svg"):
            ctype = ("text/css; charset=utf-8" if p.endswith(".css")
                     else "image/svg+xml" if p.endswith(".svg")
                     else "text/javascript; charset=utf-8")
            return self._web_file(p.lstrip("/"), ctype)
        if p == "/classic":                  # старый пульт — на всякий случай
            return self._send(PAGE.encode(), "text/html; charset=utf-8")
        if p == "/api/status":
            return self._json({"ok": True, "marker": MARKER,
                               "port": self.server.server_address[1],
                               "msg": "сервер работает"})
        if p == "/api/live":
            return self._json(assistant_live())
        if p == "/api/diagnostics":
            return self._json(api_diagnostics({}))
        if p == "/api/voices":
            return self._json(api_voices())
        if p == "/api/settings":
            prof = gui.load_profile()
            prof["ok"] = True
            return self._json(prof)
        if p == "/api/llm-key":
            query = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            provider = gui._llm_provider_key(
                (query.get("provider") or ["ollama"])[0])
            key = gui.api_key_for_provider(provider)
            return self._json({"ok": True, "provider": provider,
                               "local": provider in gui.LOCAL_LLM_PROVIDERS,
                               "has_key": bool(key), "key": key})
        if p == "/api/local-llms":
            query = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            force = str((query.get("refresh") or ["0"])[0]).lower() in (
                "1", "true", "yes")
            return self._json(jarvis_local_llm.probe(force=force))
        if p == "/api/memory":
            return self._json(api_memory({}))
        if p == "/api/doctor":
            checks = jarvis_doctor.check_all()
            return self._json({"ok": True, "checks": checks,
                               "text": jarvis_doctor.format_report(checks)})
        if p == "/api/assistant-status":
            return self._json(assistant_status())
        if p == "/api/assistant-log":
            return self._json(assistant_log())
        return self._json({"ok": False, "error": "нет такого пути"}, 404)

    def do_POST(self) -> None:
        p = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except (ValueError, json.JSONDecodeError):
            return self._json({"ok": False, "error": "кривой JSON"}, 400)
        try:
            if p == "/api/settings":
                return self._json(api_settings_post(body))
            if p == "/api/memory":
                return self._json(api_memory(body))
            if p == "/api/play":
                return self._json(api_play(body))
            if p == "/api/say":
                return self._json(api_say(body))
            if p == "/api/launch":
                return self._json(api_launch(body))
            if p == "/api/assistant-status":
                return self._json(assistant_status())
            if p == "/api/assistant-log":
                return self._json(assistant_log())
            if p == "/api/assistant-stop":
                return self._json(assistant_stop())
            if p == "/api/assistant-restart":
                return self._json(api_assistant_restart(body))
            if p == "/api/force-listen":
                return self._json(api_force_listen(body))
            if p == "/api/stop":
                stop_player()
                return self._json({"ok": True, "msg": "звук остановлен"})
            if p == "/api/open-samples":
                subprocess.Popen(["xdg-open", str(SAMPLES)],
                                 start_new_session=True)
                return self._json({"ok": True, "msg": f"открываю {SAMPLES}"})
            if p == "/api/backup":
                path = jarvis_doctor.backup_jarvis()
                size = path.stat().st_size / 1024
                return self._json({"ok": True,
                                   "msg": f"бэкап: {path.name} ({size:.0f} КБ)",
                                   "file": str(path)})
            if p == "/api/quit":
                threading.Timer(0.2, self.server.shutdown).start()
                return self._json({"ok": True, "msg": "сервер выключается"})
        except Exception as e:                  # noqa: BLE001
            return self._json({"ok": False, "error": str(e)}, 500)
        return self._json({"ok": False, "error": "нет такого пути"}, 404)


# --- запуск ------------------------------------------------------------------
def already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/status", timeout=0.7) as r:
            return json.loads(r.read()).get("marker") == MARKER
    except Exception:                           # noqa: BLE001
        return False


def find_by_argv(suffix: bytes) -> list[int]:
    """PID процессов, у которых argv[1] оканчивается на `suffix`
    (jarvis_web.py / jarvis_window.py). Проверка по аргументам, не по
    тексту маски pgrep — соврать не может."""
    out: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if len(argv) >= 2 and argv[1].endswith(suffix):
            out.append(int(entry.name))
    return out


def takeover_server(port: int) -> None:
    """Уже есть наш сервер на порту — вежливо его выключить (и его окна),
    чтобы этот запуск стал единственным и владельцем порта."""
    if not already_running(port):
        return
    try:                                     # штатное выключение: /api/quit
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/quit", data=b"{}",
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=2):
            pass
    except Exception:                        # noqa: BLE001
        pass
    for _ in range(20):                      # ждём освобождения порта (до 5 с)
        if not already_running(port):
            break
        time.sleep(0.25)
    if already_running(port):                # не отдал порт — снимаем сами
        for pid in find_by_argv(b"jarvis_web.py"):
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:                # noqa: BLE001
                pass
        time.sleep(1.0)
    # окна бывшего сервера тоже закрываем
    for pid in find_by_argv(b"jarvis_window.py"):
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:                    # noqa: BLE001
            pass


def open_window(url: str) -> str:
    """Окно пульта: сначала нативное (WebKit в собственном процессе,
    app_id jarvis-pult — на панели свой значок, а не значок браузера),
    затем chromium-браузеры в режиме --app, затем firefox вкладкой."""
    if NATIVE_PY.exists() and WINDOW_PY.exists():
        subprocess.Popen([str(NATIVE_PY), str(WINDOW_PY), url],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return "нативное окно WebKit (jarvis-pult)"
    for exe in ("vivaldi-stable", "vivaldi", "chromium", "google-chrome-stable",
                "google-chrome", "brave-browser", "microsoft-edge-stable"):
        if shutil.which(exe):
            subprocess.Popen(
                [exe, f"--app={url}", "--new-window", "--class=jarvis-pult",
                 "--window-size=1150,820"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
            return f"{exe} в режиме приложения (--class jarvis-pult)"
    if shutil.which("firefox"):                 # запас: обычное окно firefox
        subprocess.Popen(["firefox", "--new-window", url],
                         start_new_session=True)
        return "firefox (webkit-окно недоступно — будет вкладка)"
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="Веб-пульт J.A.R.V.I.S.")
    ap.add_argument("--port", type=int, default=PORT0)
    ap.add_argument("--no-open", action="store_true",
                    help="не открывать окно (сервер уже запущен и т.п.)")
    args = ap.parse_args()

    # Старый пульт мог занять не первый порт (8765 занят чужим сервером).
    # Ищем свои серверы во всём диапазоне, а не только на args.port.
    replaced = False
    for port in range(args.port, args.port + 16):
        if already_running(port):
            print(f"сервер на порту {port} уже работал — заменяю свежим "
                  f"(старый выключен, его окна закрыты)", flush=True)
            takeover_server(port)
            replaced = True
            break

    httpd = None
    for port in range(args.port, args.port + 16):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        print(f"не нашёл свободный порт от {args.port}", file=sys.stderr)
        return 1
    httpd.daemon_threads = True

    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:                              # окно запускается отдельно и узнаёт порт
        PULT_PORT_FILE.write_text(url + "\n", encoding="utf-8")
        PULT_PORT_FILE.chmod(0o600)
    except OSError:
        pass
    if not args.no_open:
        exe = open_window(url)
        if exe:
            print(f"окно открыл через {exe}", flush=True)
        else:
            print("браузеров нет — открой вручную:", url, flush=True)
    print(f"JARVIS web-пульт: {url}  (Ctrl+C — выключить)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_player()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
