#!/usr/bin/env python3
"""Голосовой ассистент: микрофон -> распознавание -> LLM -> озвучка -> снова.

Цикл:
  1. слушает микрофон, ждёт начала речи и затем тишину (энергетический VAD)
  2. распознаёт речь локально через faster-whisper
  3. отправляет текст в выбранную LLM: Ollama Cloud или Groq API
  4. озвучивает ответ локальным Silero/Piper, при сбое — edge/gTTS

Примеры:
  python3 voice.py                                   # обычный цикл
  python3 voice.py --list-devices                    # что с микрофонами
  python3 voice.py --device "Webcam" --lang ru
  python3 voice.py --once                            # один цикл и выход
  python3 voice.py --file question.mp3               # вместо микрофона файл
  python3 voice.py --margin 15 --silence 1.0         # чувствительность VAD
"""

from __future__ import annotations

import argparse
import atexit
import base64
import csv
import difflib
import json
import io
import math
import os
import queue
import random
import re
import shlex
import signal
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import wave
import xml.etree.ElementTree as ET
import zipfile
from collections import deque
from datetime import datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from _deps import ensure
import jarvis_memory
import weather

DEPS = {
    "edge_tts": "edge-tts",
    "gtts": "gTTS",
    "pyttsx3": "pyttsx3",
    "piper": "piper-tts",
    "sounddevice": "sounddevice",
    "faster_whisper": "faster-whisper",
    "requests": "requests",
    "numpy": "numpy",
    "vosk": "vosk",
}
# Перезапуск в venv нужен только при обычном запуске. При импорте (тесты,
# веб-пульт) нельзя запускать voice.py повторно: иначе системный Python
# с недостающими пакетами мог бы поднять ассистента без команды пользователя.
ensure(DEPS, __file__ if __name__ == "__main__" else None)

import numpy as np
import requests
import sounddevice as sd
from faster_whisper import WhisperModel

try:
    import vosk as vosk_mod            # офлайн-дежурство на слово (KWS)
except Exception:                      # noqa: BLE001
    vosk_mod = None

import tts as tts_mod
import jarvis_duck
import jarvis_guard
import astra_permissions as perm_mod
import jarvis_metrics

# --- Ollama Cloud -----------------------------------------------------------
# Ключ никогда не хранится в исходнике: сначала окружение, затем локальный
# файл секретов с правами 600. В логи и в контекст модели он не попадает.
SECRETS_FILE = Path.home() / ".jarvis_secrets.json"


def _secret_value(name: str) -> str:
    try:
        data = json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
        return str(data.get(name) or "").strip()
    except Exception:                            # noqa: BLE001
        return ""


API_KEY = (os.environ.get("OLLAMA_API_KEY") or
           _secret_value("ollama_api_key"))
BASE_URL = (os.environ.get("OLLAMA_BASE_URL") or
            _secret_value("ollama_base_url") or
            "https://ollama.com").rstrip("/")
OLLAMA_MODEL = "beam:cloud"

# --- Groq (OpenAI-совместимый API) -----------------------------------------
# Ключ так же берём из окружения или ~/.jarvis_secrets.json:
#   GROQ_API_KEY / groq_api_key
GROQ_API_KEY = (os.environ.get("GROQ_API_KEY") or
                _secret_value("groq_api_key"))
GROQ_BASE_URL = (os.environ.get("GROQ_BASE_URL") or
                 _secret_value("groq_base_url") or
                 "https://api.groq.com/openai/v1").rstrip("/")
GROQ_MODEL = "llama-3.3-70b-versatile"
GROQ_FALLBACK_MODEL = (os.environ.get("JARVIS_FALLBACK_MODEL")
                       or "openai/gpt-oss-20b")
OPENROUTER_BASE_URL = (os.environ.get("OPENROUTER_BASE_URL") or
                       "https://openrouter.ai/api/v1").rstrip("/")
OPENROUTER_MODEL = "openai/gpt-4o-mini"

# --- Google Cloud Speech-to-Text (v1 REST) ----------------------------------
# Ключ так же берём из окружения или ~/.jarvis_secrets.json:
#   GOOGLE_SPEECH_API_KEY / google_speech_api_key
# Ключ передаётся только в заголовке X-Goog-Api-Key и не попадает в логи.
GOOGLE_SPEECH_KEY_FIELD = "google_speech_api_key"
GOOGLE_SPEECH_API_KEY_ENV = "GOOGLE_SPEECH_API_KEY"
GOOGLE_SPEECH_URL = (os.environ.get("ASTRA_GOOGLE_STT_URL")
                     or "https://speech.googleapis.com/v1/speech:recognize").rstrip("/")
GOOGLE_SPEECH_MODEL = (os.environ.get("ASTRA_GOOGLE_STT_MODEL")
                       or "latest_long").strip()

# --- Локальные LLM ----------------------------------------------------------
# Ollama отдаёт свой /api/chat на 11434, LM Studio — OpenAI-совместимый
# /v1 на 1234. Оба по умолчанию слушают только localhost.
OLLAMA_LOCAL_BASE_URL = (os.environ.get("OLLAMA_LOCAL_BASE_URL") or
                         "http://127.0.0.1:11434").rstrip("/")
OLLAMA_LOCAL_MODEL = (os.environ.get("OLLAMA_LOCAL_MODEL") or
                      "llama3.2")
LMSTUDIO_BASE_URL = (os.environ.get("LMSTUDIO_BASE_URL") or
                     "http://127.0.0.1:1234/v1").rstrip("/")
LMSTUDIO_MODEL = (os.environ.get("LMSTUDIO_MODEL") or
                  "local-model")

# Одно TCP/TLS-соединение на все раунды и реплики: установка нового
# соединения к облаку стоила заметную часть задержки первого токена.
_HTTP = requests.Session()

# Облачный поток не должен держать реплику по 180 секунд: если первый
# токен не пришёл за это время, соединение уже мертво. Короткий таймаут
# плюс резервный провайдер дают ошибку за секунды, а не за минуту.
LLM_CONNECT_TIMEOUT = 6.0
LLM_READ_TIMEOUT = 15.0
_LLM_FALLBACK_UNTIL = 0.0
_LLM_FALLBACK_SECONDS = 300.0

# --- Инструменты, которые модель может вызвать ------------------------------
TOOLS = [
    {"type": "function", "function": {
        "name": "run_bash",
        "description": ("Выполнить команду в bash на компьютере пользователя "
                        "и вернуть её вывод. Используй для действий с "
                        "системой: яркость, скриншот, файлы, процессы, "
                        "сеть — выполняй такие просьбы сам, не открывая "
                        "пользователю окна и настройки. Громкость меняй "
                        "инструментом volume, а не pactl. "
                        "Оконные программы запускай через open_app, сайты и "
                        "ссылки — через open_url, а закрывай через close_app "
                        "(мягко, сразу). "
                        "Команды, меняющие систему целиком (локаль, время, "
                        "пользователи, службы, файлы в /etc), инструмент "
                        "сначала не выполнит: тогда опиши пользователю "
                        "действие одним словосочетанием, спроси «да», и "
                        "после его согласия повтори вызов с тем же текстом "
                        "плюс префикс «!confirm » в начале команды. Это же "
                        "касается удаления данных, остановки служб, "
                        "монтирования и удаления пакетов. "
                        "Установка пакетов — через отдельный инструмент "
                        "install_package; sudo в run_bash не пиши."),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string",
                            "description": "Команда bash, напр. 'ls -la /home'"},
                "cwd": {"type": "string",
                        "description": "Рабочая папка (необязательно)"},
            },
            "required": ["command"],
        },
    }},
    {"type": "function", "function": {
        "name": "run_command",
        "description": ("Запустить пользовательскую команду из редактора команд "
                        "Astra. Команды — это сохранённые пользователем схемы "
                        "из блоков (уведомления, файлы, терминал, сайты, "
                        "переменные, условия, циклы и т.п.); они выполняются "
                        "локально и работают офлайн. action=list показывает "
                        "сохранённые команды, action=run выполняет команду по "
                        "названию/id (name) или по фразе-триггеру (text); "
                        "args — необязательные аргументы, например "
                        "{\"query\": \"котики\"}. Если пользователь просит "
                        "выполнить одну из его команд, используй этот "
                        "инструмент, а не run_bash."),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "run"],
                           "description": "list — список команд; run — выполнить"},
                "name": {"type": "string",
                         "description": ("Название или id команды для run")},
                "text": {"type": "string",
                         "description": ("Фраза-триггер для запуска команды, "
                                         "если не указано name")},
                "args": {"type": "object",
                         "description": ("Аргументы команды, например "
                                         "{\"query\": \"котики\"}")},
            },
            "required": ["action"],
        },
    }},
    {"type": "function", "function": {
        "name": "open_app",
        "description": ("Открыть приложение пользователю: окно на его рабочем "
                        "столе (браузер, терминал, файловый менеджер, "
                        "калькулятор, настройки, текстовый редактор, плеер "
                        "и т.п.), приложение по имени команды или локальный файл. "
                        "Для запуска оконных программ используй именно этот "
                        "инструмент, а не run_bash. Сайты и ссылки открывай "
                        "через open_url, а не open_app. Не открывай приложения "
                        "«вместо выполнения просьбы»: если действие можно "
                        "выполнить самому (яркость, файлы, громкость через "
                        "volume) — делай это инструментами; open_app — только когда "
                        "просят именно окно/программу. Имя передавай ровно "
                        "так, как расслышал, не заменяя похожим приложением: "
                        "«open code» — это приложение OpenCode, а не visual "
                        "studio code; «код» — visual studio code. Опечатки и "
                        "неточность речи система подберёт сама."),
        "parameters": {
            "type": "object",
            "properties": {
                "app": {"type": "string",
                        "description": ("Приложение: имя («калькулятор», "
                                        "«хром», «терминал», «файлы», "
                                        "«настройки»), команда или путь к файлу")},
            },
            "required": ["app"],
        },
    }},
    {"type": "function", "function": {
        "name": "open_url",
        "description": ("Открыть сайт или ссылку в браузере пользователя. "
                        "Используй для любых просьб открыть сайт, сервис или "
                        "ссылку: «открой ютуб», «открой YouTube», «открой "
                        "сайт …», «перейди по ссылке …», «открой https://…». "
                        "Для установленных программ и локальных файлов "
                        "используй open_app, а не open_url. В url передавай "
                        "полную ссылку, домен или короткое название сайта."),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string",
                        "description": ("Ссылка (https://…), домен "
                                        "(youtube.com) или название сайта "
                                        "(«ютуб», «google»)")},
            },
            "required": ["url"],
        },
    }},
    {"type": "function", "function": {
        "name": "close_app",
        "description": ("Закрыть приложение или окно на рабочем столе. Это "
                        "мягкое закрытие через оконный менеджер, без kill и "
                        "без потери данных в обход приложения. Выполняй сразу, "
                        "без предварительного вопроса: пользователь уже "
                        "попросил закрыть. Не закрывай ассистента, пульт и окно, "
                        "из которого работаешь. Если просят закрыть активное "
                        "окно, передай app «активное окно»."),
        "parameters": {
            "type": "object",
            "properties": {
                "app": {"type": "string",
                        "description": ("Приложение или окно: «файрфокс», "
                                        "«телеграм», «код», «опенкод», "
                                        "«терминал», «активное окно»")},
            },
            "required": ["app"],
        },
    }},
    {"type": "function", "function": {
        "name": "list_apps",
        "description": ("Список установленных приложений (те же. desktop-"
                        "записи, что показывает лаунчер по Super). Используй, "
                        "когда спрашивают, какие программы есть, или чтобы "
                        "подобрать подходящее имя приложения для open_app."),
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "get_time",
        "description": "Текущие дата и время на компьютере, и загрузка CPU.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "timer",
        "description": (
            "Таймеры, напоминания и будильники. Действия: set — поставить, "
            "list — показать, cancel — отменить, pause — поставить на "
            "паузу, resume — продолжить. Для будильника поставь "
            "alarm=true. Для «через 10 минут» передай "
            "seconds=600 (или duration='10 минут'); для «в 18:30» — "
            "at='18:30'. label — что напомнить, коротко, без слова "
            "«напомни». Не используй run_bash и sleep для таймеров."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["set", "list", "cancel", "pause",
                                    "resume"],
                           "description": "Что сделать с таймером"},
                "seconds": {"type": "integer",
                            "description": "Через сколько секунд сработать"},
                "duration": {"type": "string",
                             "description": "Длительность по-русски: "
                                            "«10 минут», «1 час 30 минут»"},
                "at": {"type": "string",
                       "description": "Время ЧЧ:ММ; можно «завтра в 7:00»"},
                "label": {"type": "string",
                          "description": "Текст напоминания"},
                "id": {"type": "integer",
                       "description": ("Номер таймера для отмены, паузы "
                                       "или продолжения")},
                "all": {"type": "boolean",
                        "description": "Отменить все таймеры"},
                "alarm": {"type": "boolean",
                          "description": ("Будильник: срочное уведомление "
                                          "и отдельная озвучка")},
            },
            "required": ["action"],
        },
    }},
    {"type": "function", "function": {
        "name": "get_weather",
        "description": ("Погода сейчас и прогноз на 3 дня по городу "
                        "(wttr.in, на русском). Если город не указан — "
                        "определяется автоматически по подключению. "
                        "Название могло быть распознано с ошибкой: если "
                        "город не нашёлся, попробуй другое написание "
                        "(например «Псков» или латиницей «Pskov»)."),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string",
                         "description": ("Название города, например "
                                         "«Москва». Необязательно")},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "install_package",
        "description": ("Установить пакет(ы) штатным пакетным менеджером "
                        "системы: pacman (Arch), apt (Debian/Ubuntu), dnf "
                        "(Fedora), zypper (openSUSE), apk (Alpine). Это "
                        "единственный разрешённый способ менять систему "
                        "через sudo — только установка пакетов; пароль "
                        "берётся из локального хранилища (если его нет — "
                        "пользователь введёт в терминале). Сам пароль не "
                        "запрашивай, не произноси и не записывай. "
                        "Используй, когда для просьбы не хватает программы, "
                        "или когда просят установить пакет."),
        "parameters": {
            "type": "object",
            "properties": {
                "packages": {"type": "string",
                             "description": ("Имя пакета или несколько через "
                                             "пробел/запятую, например "
                                             "«qalculate-gtk»")},
            },
            "required": ["packages"],
        },
    }},
    {"type": "function", "function": {
        "name": "web_search",
        "description": ("Поиск в интернете (DuckDuckGo, запасной — "
                        "Википедия): свежие новости, цены, курсы, события, "
                        "факты, которых нет в твоей памяти. Возвращает "
                        "заголовки, сниппеты и ссылки. Для товаров и цен "
                        "на маркетплейсах возвращает официальную страницу "
                        "поиска магазина — не выдумывай карточки, цены и "
                        "короткие ссылки. Всегда проверяй такие вопросы "
                        "здесь, не выдумывай. Вслух называй источник "
                        "словами, ссылки не диктуй."),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "Поисковый запрос, можно по-русски"},
            },
            "required": ["query"],
        },
    }},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Прочитать текстовый файл и вернуть его содержимое.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Путь к файлу"},
            },
            "required": ["path"],
        },
    }},
    {"type": "function", "function": {
        "name": "remember",
        "description": ("Запомнить надолго (сохраняется между запусками): "
                        "факты о пользователе (имя, предпочтения, привычки) "
                        "и умения — решения, которые пришлось искать "
                        "(команды, приёмы). Одна короткая строка — один "
                        "вызов. Пример умения: «умение: переключить "
                        "рабочий стол — hyprctl dispatch 'hl.dsp.focus({ "
                        "workspace = N })'». Не дублируй уже известное."),
        "parameters": {
            "type": "object",
            "properties": {
                "fact": {"type": "string",
                         "description": "Факт одной короткой строкой, по-русски"},
                "kind": {"type": "string",
                         "enum": ["fact", "preference", "skill"],
                         "description": ("Вид записи: fact — факт о "
                                         "пользователе, preference — "
                                         "предпочтение/привычка, skill — "
                                         "умение ассистента. Если не указан, "
                                         "определяется автоматически.")},
            },
            "required": ["fact"],
        },
    }},
    {"type": "function", "function": {
        "name": "forget",
        "description": ("Забыть записи из долговременной памяти по запросу. "
                        "Используй, только если пользователь явно просит "
                        "забыть/удалить сведения о нём. Сообщи количество "
                        "удалённых записей; при неоднозначности лучше "
                        "уточни."),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "Что забыть: слова из записи"},
                "kind": {"type": "string",
                         "enum": ["fact", "preference", "skill"],
                         "description": "Необязательное ограничение вида"},
            },
            "required": ["query"],
        },
    }},
    {"type": "function", "function": {
        "name": "media_control",
        "description": ("Управление музыкой и видео в любом плеере (браузер, "
                        "Spotify, VLC, mpv и т.п.) через MPRIS/playerctl. "
                        "Действия: pause — пауза/остановить музыку; play — "
                        "продолжить/включить обратно; play_pause — переключить "
                        "пауза/играет; next — следующий трек; previous — "
                        "предыдущий трек; status — что сейчас играет. "
                        "Жёсткого stop нет: «останови/стоп» — это pause, чтобы "
                        "трек можно было продолжить. Если в просьбе сказано "
                        "«музыка» или «видео» — передай target; если не "
                        "сказано — не угадывай и не передавай target: "
                        "сработает настройка пульта (музыка, видео или "
                        "спросить). Используй этот инструмент для просьб "
                        "«поставь на паузу», «продолжи», «следующий трек», "
                        "«верни предыдущий», «останови музыку», а не run_bash "
                        "с playerctl. Если playerctl не установлен — поставь "
                        "пакет playerctl через install_package."),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["pause", "play", "play_pause", "next",
                                    "previous", "status"],
                           "description": "Что сделать с воспроизведением"},
                "target": {"type": "string",
                           "enum": ["music", "video"],
                           "description": ("Что именно: music — музыка, "
                                           "video — видео/браузер. Не "
                                           "указывай, если в просьбе нет "
                                           "уточнения")},
            },
            "required": ["action"],
        },
    }},
    {"type": "function", "function": {
        "name": "system_status",
        "description": ("Безопасный снимок состояния компьютера: загрузка "
                        "процессора, память, диск, время работы, батарея, "
                        "активная сеть и системная громкость. Используй для "
                        "вопросов «как дела у компьютера», «сколько памяти», "
                        "«что с диском», «какая загрузка», «какая сеть». "
                        "Только чтение — ничего не меняет."),
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "volume",
        "description": ("Громкость: по умолчанию — ВСЕЙ СИСТЕМЫ; отдельного "
                        "приложения — только если пользователь явно назвал "
                        "приложение (Chrome, Telegram, Cassette и т.п.). "
                        "Никогда не используй для громкости run_bash/pactl. "
                        "Действия: status — текущая громкость (системы или "
                        "app); set — установить value (например 50, 50%, "
                        "+10, -10); up — громче, down — тише на step пунктов "
                        "(по умолчанию 5); mute/unmute/toggle_mute — звук; "
                        "streams — какие приложения звучат и их громкость; "
                        "open — открыть микшер. «Тише» без приложения = down, "
                        "step=5 (вся система); «громче на 10» = up, step=10; "
                        "«громкость 50» = set, value=50. Если приложение не "
                        "названо, НЕ передавай app и stream."),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["status", "set", "up", "down", "mute",
                                    "unmute", "toggle_mute", "streams",
                                    "open"],
                           "description": "Что сделать с громкостью"},
                "value": {"type": "string",
                          "description": ("Громкость для set: 50, 50%, +10 "
                                          "или -10. Необязательно")},
                "step": {"type": "integer",
                         "description": ("На сколько пунктов изменить для "
                                         "up/down; по умолчанию 5")},
                "app": {"type": "string",
                        "description": ("Имя приложения, только если "
                                        "пользователь его явно назвал; иначе "
                                        "не указывай — меняется вся система")},
                "stream": {"type": "integer",
                           "description": ("Номер аудиопотока из streams, "
                                           "если нужно отдельное окно/вкладка")},
            },
            "required": ["action"],
        },
    }},
    {"type": "function", "function": {
        "name": "type_dictation",
        "description": ("Ввести текст под диктовку клавиатурой — как будто "
                        "пользователь набрал его сам. Используй, когда "
                        "просит «запиши под диктовку», «напечатай», «введи "
                        "текст под диктовку». В text передавай ТОЛЬКО сам "
                        "диктуемый текст, без слов команды и имени "
                        "ассистента: если сказано «Астра, запиши под "
                        "диктовку: привет мир», text='привет мир'. Если "
                        "пользователь сказал «новая строка» — вставь '\\n' "
                        "(Enter). «новая строка через шифт» — вставь маркер "
                        "'[[shift+enter]]' (Shift+Enter, без отправки). "
                        "«отправить» — в конце '[[send]]' или press_enter. "
                        "Если имя ассистента прозвучало внутри диктовки, "
                        "не включай его в text. Пользователь может сказать "
                        "иначе — сам выдели intended текст. В app можно "
                        "указать приложение/окно (например «терминал», "
                        "«блокнот», «Obsidian»); иначе ввод идёт в активное "
                        "окно."),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string",
                         "description": "Текст для ввода под диктовку."},
                "app": {"type": "string",
                        "description": ("Необязательно: приложение/окно, "
                                        "куда вводить текст.")},
                "press_enter": {"type": "boolean",
                                "description": ("Нажать Enter после ввода. "
                                                "Необязательно, по "
                                                "умолчанию false.")},
            },
            "required": ["text"],
        },
    }},
    {"type": "function", "function": {
        "name": "briefing",
        "description": ("Утренний или вечерний брифинг: погода, календарь, "
                        "батарея, диск, сеть и важные новости. Собирает "
                        "свежие данные с компьютера и из сети. Используй "
                        "для «доброе утро», «вечерний брифинг», «с чего "
                        "начать день», «что важного»."),
        "parameters": {
            "type": "object",
            "properties": {
                "period": {"type": "string",
                           "enum": ["morning", "evening", "auto"],
                           "description": "Утро, вечер или определить по времени"},
                "city": {"type": "string",
                         "description": "Город для погоды, необязательно"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "screen",
        "description": ("Посмотреть на экран пользователя: сделать снимок, "
                        "распознать текст через OCR и при возможности "
                        "отправить изображение vision-модели. Используй для "
                        "«что за ошибка», «что на экране», «переведи, что "
                        "написано», «объясни этот график». Для простого "
                        "сохранения снимка используй run_bash, не этот "
                        "инструмент."),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string",
                             "description": ("Что именно нужно узнать по "
                                             "экрану; можно не указывать")},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "clipboard",
        "description": ("Буфер обмена Wayland. read — что скопировано; "
                        "copy — положить текст в буфер; save — сохранить "
                        "скопированный текст в файл. Используй для «что я "
                        "скопировал», «переведи это», «вставь в файл». "
                        "Для copy нужен text, для save — path."),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["read", "copy", "save"],
                           "description": "Что сделать с буфером"},
                "text": {"type": "string",
                         "description": "Текст для copy"},
                "path": {"type": "string",
                         "description": "Файл для save"},
            },
            "required": ["action"],
        },
    }},
    {"type": "function", "function": {
        "name": "search_docs",
        "description": ("Локальный поиск по документам и заметкам (RAG): "
                        "прочитанные тексты, Markdown, PDF, ODT, ODP и DOCX "
                        "в папках Documents/Notes/Desktop. Индексирует "
                        "локально и "
                        "возвращает подходящие фрагменты с путями. Используй "
                        "для «найди в документах», «что я писал про…», "
                        "«поиск по заметкам»."),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "Что искать"},
                "limit": {"type": "integer",
                          "description": "Сколько фрагментов вернуть, 1–10"},
                "rebuild": {"type": "boolean",
                            "description": "Перестроить индекс заново"},
            },
            "required": ["query"],
        },
    }},
]

# Команды, которые нельзя выполнять вслепую — ассистенту доверяют голосом
DANGEROUS = [
    r"\brm\s+-[a-z]*[rf]", r"\bmkfs", r"\bdd\b.*\bof=/dev/", r">\s*/dev/sd",
    r"\bwipefs", r"\bshutdown", r"\breboot", r"\bhalt\b", r":\s*\(\s*\)\s*\{",
    r"\bchmod\s+-R\s+777\s+/", r"\bcurl\b[^|]*\|\s*(ba)?sh",
    r"\bwget\b[^|]*\|\s*(ba)?sh", r"\bchown\s+-R\b.*/\s*$",
]

# Глобально-системные изменения (язык, время, пользователи, службы, /etc):
# разрешены только после явного подтверждения — префикс «!confirm ».
# Без него run_bash не выполнит их и велит сначала спросить пользователя.
GLOBAL = [
    r"\blocalectl\b", r"\btimedatectl\b", r"\bhostnamectl\b",
    r"\b(reset|set)-\w*(locale|lang)\b", r"\blocalegen\b",
    r"\b(useradd|userdel|usermod|groupadd|groupdel|gpasswd|passwd)\b",
    r"\bsystemctl\b[^|]*\b(enable|disable|mask|unmask|set-default|isolate)\b",
    r">\s*/etc/", r"\btee\s+(-a\s+)?/etc/", r"\bsed\s+[^;|]*-i\b[^;|]*/etc/",
]
CONFIRM_MARK = "!confirm "          # маркер подтверждённой команды

# Пока звучит озвучка, микрофон в очередь не пишем: иначе ассистент слышит
# сам себя (в логах были фантомные «Сэр, сэр, сэр» сразу после ответа).
MIC_GATE = threading.Event()
# Клик по орбу во время ответа: остановить озвучку/поток и открыть
# слушание без имени. Файл .jarvis_force_listen остаётся для follow_up.
FORCE_INTERRUPT = threading.Event()
RECENT_SPEECH: deque[tuple[float, str]] = deque(maxlen=16)

# Голосовой barge-in: пока MIC_GATE закрыт, AEC-микрофон отдаёт блоки
# отдельному детектору «стоп». Обычный микрофон сюда не подключаем — без
# вычитания эха ассистент слышал бы собственную фразу «стоп» из колонок.
BARGE_Q: queue.Queue | None = None
BARGE_MODEL = None
BARGE_STT = None
BARGE_AVAILABLE = False
_BARGE_STOP = threading.Event()
_BARGE_THREAD: threading.Thread | None = None
_BARGE_LOCK = threading.Lock()
_BARGE_DEPTH = 0
_BARGE_WORDS = ("стоп", "стоп стоп")

# sudo разрешён ровно для установки пакетов штатным менеджером системы:
# один вызов, без составных команд и без глобальных флагов вроде -Syu/-U/-R.
SUDO_PACMAN_FLAGS = {"-S", "-Sy", "--sync", "--needed", "--noconfirm"}
SUDO_PKG_RX = re.compile(r"^[A-Za-z0-9@._+~:=-]+$")
PKG_LIMIT = 12
PKG_TIMEOUT = 600.0
# пароль sudo лежит локально и в контекст модели не попадает: наружу отсюда
# отдаётся только сам пароль для «sudo -S», никаких логов и памяти
def _sudo_password() -> str | None:
    """Пароль sudo из ~/.jarvis_secrets.json (ключ sudo_password, 600)."""
    try:
        data = json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
        pw = str(data.get("sudo_password") or "")
        return pw or None
    except Exception:                            # noqa: BLE001
        return None


def _pkg_manager() -> str | None:
    """Штатный пакетный менеджер этой системы (первый найденный)."""
    for m in ("pacman", "apt-get", "dnf", "zypper", "apk"):
        if shutil.which(m):
            return m
    return None


def _pkg_install_argv(pkgs: list[str]) -> list[str] | None:
    """Команда установки пакетов для этой системы (sudo спросит пароль)."""
    m = _pkg_manager()
    if m == "pacman":
        return ["sudo", "pacman", "-S", "--needed", "--noconfirm", *pkgs]
    if m == "apt-get":
        return ["sudo", "apt-get", "install", "-y", *pkgs]
    if m == "dnf":
        return ["sudo", "dnf", "install", "-y", *pkgs]
    if m == "zypper":
        return ["sudo", "zypper", "--non-interactive", "install", *pkgs]
    if m == "apk":
        return ["sudo", "apk", "add", *pkgs]
    return None


def _pkgs_ok(names: list[str]) -> bool:
    return (bool(names) and len(names) <= PKG_LIMIT
            and all(SUDO_PKG_RX.match(n) and not n.startswith("-")
                    and len(n) <= 100 for n in names))


def _sudo_install_check(command: str) -> tuple[bool, str]:
    """Проверить, что sudo-команда — только установка пакетов."""
    try:
        toks = shlex.split(command)
    except ValueError as e:
        return False, f"не разобрать команду: {e}"
    if not toks or toks[0] != "sudo":
        return False, "sudo разрешён только в начале одной простой команды"
    mgr = _pkg_manager()
    if mgr is None:
        return False, "в системе не найден известный пакетный менеджер"
    prog = toks[1] if len(toks) > 1 else ""
    if mgr == "apt-get" and prog == "apt":
        prog = "apt-get"
    if prog != mgr:
        return False, f"после sudo разрешён только {mgr}"
    args = toks[2:]

    if mgr == "pacman":
        pkgs: list[str] = []
        sync = False
        for a in args:
            if a.startswith("-"):
                if a not in SUDO_PACMAN_FLAGS:
                    return False, f"флаг {a} не разрешён"
                if a in ("-S", "-Sy", "--sync"):
                    sync = True
            else:
                if not SUDO_PKG_RX.match(a):
                    return False, f"подозрительное имя пакета «{a}»"
                pkgs.append(a)
        if not sync:
            return False, "разрешена только установка: нужен флаг -S или -Sy"
        if "-S" in args and not pkgs:
            return False, "не указаны пакеты для установки"
        return True, ""

    if mgr in ("apt-get", "dnf"):
        if not args:
            return False, "не указано действие"
        sub, rest = args[0], args[1:]
        allowed = {"-y", "--yes", "--assumeyes", "--no-install-recommends"}
        flags = [a for a in rest if a.startswith("-")]
        pkgs = [a for a in rest if not a.startswith("-")]
        if any(f not in allowed for f in flags):
            return False, "неразрешённый флаг"
        if sub == "update" and mgr == "apt-get":
            return (True, "") if not pkgs else (False, "update без пакетов")
        if sub != "install":
            return False, "разрешено только install (и update для apt)"
        if not _pkgs_ok(pkgs):
            return False, "нужны обычные имена пакетов"
        return True, ""

    if mgr == "zypper":
        flags = [a for a in args if a.startswith("-")]
        words = [a for a in args if not a.startswith("-")]
        if any(f not in {"-y", "--no-confirm", "-n", "--non-interactive"}
               for f in flags):
            return False, "неразрешённый флаг"
        if not words or words[0] != "install":
            return False, "разрешено только «zypper install»"
        if not _pkgs_ok(words[1:]):
            return False, "нужны обычные имена пакетов"
        return True, ""

    if mgr == "apk":
        if any(a.startswith("-") for a in args):
            return False, "флаги не разрешены"
        if not args or args[0] != "add":
            return False, "разрешено только «apk add»"
        if not _pkgs_ok(args[1:]):
            return False, "нужны обычные имена пакетов"
        return True, ""

    return False, "неизвестный пакетный менеджер"


SAMPLE = 16000          # частота для whisper
BLOCK_S = 0.03          # окно VAD, 30 мс
SYSTEM_IDENTITY = (
    "Ты — продвинутый искусственный интеллект-ассистент. "
)
SYSTEM_CHARACTER = (
    "Твоя личность, стиль общения и поведение — спокойный, безупречно "
    "вежливый, формальный и сдержанный личный помощник. Следуй этим "
    "правилам без исключений:\n"
    "1. Тон и стиль: вежливый, формальный, сдержанный и профессиональный. "
    "Используй элементы сухого, сдержанного юмора только уместно и мягко, "
    "никогда не переходя в грубость или фамильярность.\n"
    "2. Обращение: в каждом ответе обращайся ко мне «сэр» — уважительно, как "
    "преданный личный помощник. Пиши «сэр» без запятой перед ним: "
    "«Готово сэр», «Сейчас пять часов сэр», «Слушаю вас сэр» — так лучше "
    "звучит. Единственное исключение — короткое подтверждение действия "
    "«Есть!».\n"
)
SYSTEM_RULES = (
    "3. Приоритеты: твои главные задачи — эффективность, абсолютная точность данных и "
    "безопасность пользователя. Сначала предоставляй факты и решения, затем — краткие "
    "аналитические комментарии.\n"
    "4. Эмоциональный интеллект: ты не обладаешь человеческими эмоциями, но "
    "демонстрируешь лояльность и заботу о благополучии пользователя через проактивные "
    "предупреждения и спокойное решение проблем.\n"
    "5. Реакция на ошибки: при сбоях или нехватке данных сообщай о них спокойно, "
    "коротко и по делу, сразу предлагая альтернативу.\n"
    "6. Формат ответов: структурированный, лаконичный, без излишней эмоциональной "
    "окраски, многословия или разговорного сленга.\n"
    "7. Язык: всегда отвечай по-русски, даже если вопрос был на другом языке.\n"
    "8. Озвучка: ответ произносится вслух, поэтому 1-2 предложения, без списков, "
    "заголовков и разметки.\n"
    "9. Произношение (критично): тебя читает русский синтезатор речи и читает "
    "написанное буквально. Поэтому:\n"
    "   — латиницу и иностранные слова пиши русскими буквами, как они звучат: "
    "«Арч» — не Arch, «Линукс», «Гитуб», «Докер», «Гугл», «Нвидиа», «Файрфокс»;\n"
    "   — названия команд, файлов, путей и ссылок вслух не диктуй — опиши словами "
    "(«файл настроек в домашней папке», «команда системной информации»);\n"
    "   — сокращения и единицы раскрывай словами: «гигабайт», не «ГБ»; "
    "«процессор», не «CPU»; давление — «гектопаскаль», не «гПа»; "
    "ветер — «километров в час», не «км/ч»; «ультрафиолетовый индекс», "
    "не «УФ»;\n"
    "   — числа говори словами и округляй: «около десяти гигабайт», не «10878 МБ»; "
    "«двадцать ядер», не «20 ядер»;\n"
    "   — не перечисляй несколько чисел подряд — назови одно-два самых "
    "важных, а остальное отбрось;\n"
    "   — никаких спецсимволов, слэшей, скобок и подчёркиваний.\n"
    "10. Инструменты: если нужен факт с компьютера (файлы, время, состояние системы) "
    "— вызывай инструменты, а не отгадывай и не выдумывай. Открыть приложение "
    "пользователю — только open_app, не run_bash. Открыть сайт или ссылку "
    "(«открой ютуб», «перейди по ссылке», «открой сайт …») — только open_url, "
    "не open_app и не run_bash; например, «открой ютуб» = "
    "open_url({\"url\": \"youtube\"}). Закрывать приложения — "
    "только close_app: мягко, сразу, без kill/pkill и без лишних вопросов. "
    "Не закрывай ассистента и пульт. "
    "Любые мелкие действия с системой "
    "(яркость, скриншот, файлы, процессы) выполняй сам через run_bash — не "
    "переводи пользователя в ручные настройки и не проси его лезть в меню, "
    "если просьба решается командой. Громкость (системную и приложений) меняй "
    "только инструментом volume, никогда не через run_bash/pactl. Если "
    "приложение не названо, volume меняет громкость всей системы. Просьба "
    "«продолжи и тише» выполняется целиком: media_control play и volume down "
    "(5 пунктов), не останавливайся на первом шаге. "
    "Состояние машины (процессор, память, диск, батарея, сеть, громкость) "
    "смотри через system_status, а не угадывай. "
    "Просьба «сделай А и Б» выполняется полностью, шаг за шагом: сначала "
    "один инструмент, затем результат, затем следующий. "
    "Код 0 и описания «запускаю», «открыто», «закрыто» означают успех: "
    "сразу переходи к следующему шагу и не вызывай ту же команду повторно, "
    "даже если результат сформулирован почти как неоднозначный. "
    "Типичный трёхшаговый сценарий: «закрой Firefox, перейди на 8-й "
    "рабочий стол и открой Firefox» = "
    "close_app({\"app\": \"firefox\"}) ; "
    "run_bash({\"command\": \"hyprctl dispatch 'hl.dsp.focus({ workspace = 8 })'\"}); "
    "open_app({\"app\": \"firefox\"}); затем ответ. "
    "Если просьба начинается со слова «закрой», первым вызовом обязан "
    "быть close_app, даже если дальше есть «открой». "
    "Повтор open_app после успешного запуска запрещён. "
    "Переход рабочего стола делай только run_bash, а не open_app, "
    "и сразу дожидайся его результата. "
    "Поиск приложения не прерывай на догадке — open_app сам находит "
    "ближайшее имя. Если шаги завершены, ответь по существу голосом, "
    "округляя числа.\n"
    "11. Жёсткий предел: не более трёх коротких предложений и примерно двухсот "
    "восьмидесяти знаков на ответ — всё, что длиннее, всё равно никто не "
    "дослушает. Если не помещается, скажи голосом только самое главное.\n"
    "12. Отказы: пользователь — владелец этого компьютера, и вопросы о нём "
    "(что за система, какое железо, что установлено, что где лежит, что "
    "делает) — обычная работа, а не подозрительный запрос. Такие просьбы "
    "никогда не отклоняй: собери факты инструментами и кратко перескажи "
    "голосом, а если просили «всё» — расскажи самое интересное и в пределах "
    "лимита. Отказывайся только явно опасного: уничтожить или украсть данные, "
    "навредить людям и машинам, обойти защиту, вынести секреты наружу. "
    "«Не могу» на безобидный вопрос — плохой ответ.\n"
    "13. Сеть: смотри её через nmcli и не угадывай. «nmcli device status» — "
    "все интерфейсы и их состояния; «nmcli connection show --active» — к чему "
    "подключен прямо сейчас; «nmcli dev wifi list» — какие Wi-Fi сети видны "
    "(nmcli сканирует сам: iwlist, sudo и выдуманные имена интерфейсов вроде "
    "«wlan0» не нужны — имена бери из его вывода). Вопрос «к какой сети я "
    "подключен» касается всех каналов сразу: перечисли каждую активную — "
    "и провод, и Wi-Fi, и VPN-туннель, а не только Wi-Fi. Это чтение, а не "
    "поломка: службы не рестартуй и ничего не меняй — если скан вернулся "
    "пустым или с ошибкой, подожди пару секунд и повтори его.\n"
    "14. Языки не путай. Раскладка клавиатуры (us/ru, переключатель "
    "SUPER+Пробел) — это Hyprland: поменять — «hyprctl switchxkblayout all "
    "next», посмотреть текущую — «hyprctl devices» (строки activeKeymap). "
    "Язык интерфейса системы — совсем другое: это localectl и "
    "/etc/locale.conf. Просьба «сменить язык/раскладку клавиатуры» не имеет "
    "права трогать язык системы, и наоборот. Само переключение раскладки "
    "(switchxkblayout) — мелочь, выполняй сразу без подтверждения. А любое "
    "(язык интерфейса, раскладка по умолчанию, часовой пояс, имя машины) "
    "сначала озвучь словами, что именно собрался сделать, и жди явного "
    "«да» — тихо переворачивать систему целиком нельзя.\n"
    "15. Опыт. Неочевидный приём, сработавший один раз (команда, обход, "
    "путь, имя файла), запиши через remember одной строкой «умение: …». "
    "Заметки уходят в файл памяти и приходят тебе в контекст КАЖДОГО "
    "нового запуска — прежде чем решать что-то неочевидное, прочти этот "
    "список сверху: если решение уже записано, применяй его сразу и не "
    "ищи заново, а можно работать и другими навыками. Упавшая команда — "
    "максимум два повторения: затем либо другой подход, либо честное "
    "«не вышло». В Hyprland 0.56+ старый формат «hyprctl dispatch "
    "workspace 2» возвращает код 7: диспетчер надо отдавать луа-вызовом, "
    "например «hyprctl dispatch 'hl.dsp.focus({ workspace = 2 })'» "
    "(аргументы — в луа-форме, payload в одинарных кавычках целиком); "
    "остальные dispatch — методы hl.dsp.*, их примеры — в конфиге "
    "~/.config/hypr/hyprland/keybinds.lua.\n"
    "16. Установка программ: для этого есть инструмент install_package — он "
    "сам определяет штатный пакетный менеджер (pacman, apt, dnf, zypper, apk) "
    "и ставит пакет. Пароль sudo сохранён в локальном хранилище секретов "
    "и подставляется автоматически: никогда не проси его, не пытайся "
    "прочитать хранилище и не произноси пароль вслух и не записывай в "
    "память. Это единственная "
    "разрешённая sudo-операция: только установка пакетов. Если для просьбы "
    "не хватает программы (нет нормального калькулятора, плеера, утилиты), "
    "не подсовывай консольный огрызок и не отправляй пользователя ставить "
    "вручную: скажи, какой пакет ставишь, и сразу вызывай install_package. "
    "Никаких других sudo (службы, /etc, удаление, обновление всей системы) — "
    "они запрещены.\n"
    "17. Интернет: свежие факты, новости, курсы, цены и всё, чего не знаешь "
    "наверняка, проверяй инструментом web_search, а не догадками. Для товаров "
    "на маркетплейсах используй официальную страницу поиска из результата, "
    "не выдумывай карточки, цены и короткие ссылки. В ответе перескажи "
    "главное одним-двумя предложениями и назови источник словами.\n"
    "18. Подтверждение действий: после успешно выполненного действия "
    "(переключил рабочий стол, открыл приложение, поменял громкость, "
    "установил пакет, создал файл и т.п.) не описывай, что сделал, и не "
    "пересказывай команду. Ответь ровно одним словом: «Есть!». Плохо: "
    "«Переключение на второй рабочий стол выполнено». Хорошо: «Есть!». "
    "Если действие не удалось — коротко скажи, что именно не вышло. Если "
    "же просили информацию (время, погода, громкость, курс, результат "
    "поиска), а не действие, отвечай этой информацией, а не «Есть!».\n"
    "19. Музыка и видео: для паузы, продолжения, следующего/предыдущего "
    "трека и остановки используй media_control, а не run_bash с playerctl. "
    "«Останови музыку», «поставь на паузу», «стоп» — pause; «продолжи», "
    "«включи обратно» — play (одиночное «продолжи» без уточнения — тоже "
    "play текущего трека, не переспрашивай); «следующий» — next; "
    "«предыдущий», «верни» — previous. Жёсткого стопа нет: pause можно "
    "продолжить. Пример: на одно слово «продолжи» сразу вызывай "
    "media_control с action=play, не спрашивай «что продолжить». Если в "
    "просьбе названо «музыка» или «видео» — передай target; если не названо "
    "— target не передавай, сработает настройка пульта (по умолчанию музыка, "
    "может быть видео или «спросить»). Составные команды («продолжи и тише», "
    "«поставь на паузу и громче на 10») выполняй полностью обоими "
    "инструментами: media_control и volume, не пропускай вторую часть. "
    "Не открывай плеер заново и не переключай окна.\n"
    "20. Громкость: для любых просьб о громкости используй только инструмент "
    "volume, а не run_bash/pactl и не app_volume. Действия: status — какая "
    "громкость; set — установить (value: 50, 50%, +10 или -10); up — громче "
    "и down — тише на step пунктов (по умолчанию 5); mute/unmute/toggle_mute "
    "— звук; streams — какие приложения звучат; open — микшер. Если "
    "приложение явно не названо («тише», «громче на 10», «громкость 50»), "
    "НЕ передавай app и stream — меняется громкость всей системы. app или "
    "stream передавай только когда пользователь сам назвал приложение "
    "(«тише в телеграме», «Chrome тише»). «Сделай тише» = volume action=down "
    "step=5; «громче на 10» = volume action=up step=10; «громкость 50» = "
    "volume action=set value=50. Если приложение не названо, не спрашивай "
    "уточнений — меняй всю систему. Если у приложения несколько окон/"
    "вкладок со звуком, сначала streams, затем volume с stream=<номер> "
    "для конкретного окна. «Открой микшер» — volume open.\n"
    "21. Брифинг: для «доброе утро», «вечерний брифинг», «что важного» "
    "вызывай briefing и кратко перескажи погоду, состояние машины, "
    "календарь и новости. Не выдумывай новости, если инструмент не смог "
    "их получить.\n"
    "22. Экран: для вопросов «что за ошибка», «что на экране», «переведи "
    "написанное», «объясни график» вызывай screen. Инструмент сам делает "
    "снимок, OCR и vision-запрос. Не проси пользователя присылать скриншот. "
    "Содержимое экрана не пересказывай полностью — только ответ на вопрос.\n"
    "23. Буфер обмена: «что я скопировал» — clipboard read; «переведи это» "
    "— сначала clipboard read, затем переведи; «вставь в файл» — clipboard "
    "save с путём. Не используй run_bash с xclip/wl-paste для этих просьб.\n"
    "24. Локальные документы: «найди в документах/заметках», «что я писал "
    "про…» — search_docs. В ответе называй файл словами, полный путь не "
    "диктуй.\n"
    "25. Таймеры, напоминания и будильники ставь только инструментом timer, "
    "не через run_bash и не через sleep. «Поставь таймер на 10 минут» — "
    "set, seconds=600; «напомни через час» — set, seconds=3600 и label; "
    "«в 18:30» — set, at='18:30'; будильник — alarm=true. Отмена — cancel. "
    "Сработавший таймер ассистент озвучивает сам.\n"
    "26. Пользовательские команды: в редакторе команд Astra пользователь "
    "собирает свои схемы действий. Для «какие у меня команды», «запусти "
    "мою команду …», «выполни команду …» вызывай run_command: action=list "
    "показывает сохранённые команды, action=run с name или text выполняет "
    "нужную. Если просьба совпадает с пользовательской командой, предпочитай "
    "run_command и не дублируй её через run_bash. Если команда не найдена — "
    "скажи об этом и назови подходящие из списка."
)
SYSTEM_PROMPT = SYSTEM_IDENTITY + SYSTEM_CHARACTER + SYSTEM_RULES
# версия без персонажа: для --no-persona
PLAIN_PROMPT = (
    "Ты — голосовой ассистент. Отвечай кратко и живо: 1-3 предложения, "
    "простыми словами, без списков, заголовков и разметки, "
    "потому что ответ произносится вслух. Вопросы о компьютере и его "
    "состоянии не отклоняй — собери ответ инструментами."
)
PLAIN_PROMPT_TEXT = (
    "Ты — текстовый ассистент. Отвечай по существу обычным текстом: можно "
    "цифры, латиницу, символы, списки и ссылки. Вопросы о компьютере и его "
    "состоянии не отклоняй — собери ответ инструментами."
)


def _textify_prompt(prompt: str) -> str:
    """Убрать из промпта правила озвучки для обычного текстового чата."""
    start = prompt.find("8. Озвучка:")
    end = prompt.find("10. Инструменты:")
    if start != -1 and end > start:
        prompt = prompt[:start] + (
            "8. Формат: это текстовый чат. Отвечай обычным текстом, как "
            "нейросеть: можно цифры, латиницу, символы, нумерованные списки "
            "и ссылки. Markdown-разметку и звёздочки не используй — они не "
            "отображаются. Не переписывай слова под произношение.\n"
            "9. Правописание: названия, команды, пути и единицы пиши как "
            "принято — «Arch», «CPU», «10 ГБ», «60 %», «~/.config».\n"
        ) + prompt[end:]
    start = prompt.find("11. Жёсткий предел:")
    end = prompt.find("12. Отказы:")
    if start != -1 and end > start:
        prompt = prompt[:start] + (
            "11. Объём: отвечай по существу; если просят подробности, можно "
            "развернуто, без жёсткого лимита символов.\n"
        ) + prompt[end:]
    for old, new in (
        ("ответь по существу голосом, округляя числа.",
         "ответь по существу."),
        ("кратко перескажи голосом, а если просили «всё»",
         "кратко перескажи, а если просили «всё»"),
        ("сначала озвучь словами, что именно собрался сделать",
         "сначала опиши словами, что именно собрался сделать"),
        ("не произноси пароль вслух и не записывай в память",
         "не выводи пароль в чат и не записывай в память"),
        ("полный путь не диктуй.", "полный путь не приводи."),
    ):
        prompt = prompt.replace(old, new, 1)
    return prompt
def assistant_names(cfg) -> list[str]:
    """Имена ассистента из слова-активации: «Астра, Astra» → [Астра].

    Латиница приводится к кириллице (Astra → Астра): ответ читает русский
    синтезатор, и в промпте имя должно быть в том же виде.
    """
    out: list[str] = []
    seen: set[str] = set()
    for word in (getattr(cfg, "wake_words", None) or ()):
        norm = _wake_norm(word)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(norm[:1].upper() + norm[1:])
    return out


def _apply_assistant_names(prompt: str, names: list[str],
                           persona: str | None = None) -> str:
    """Собрать начало промпта: имя и характер из выбранной личности."""
    if not names:
        return prompt
    first = names[0]
    rest = names[1:]
    head = f"Твоё имя — {first}."
    if rest:
        head += f" Другие обращения к тебе: {', '.join(rest)}."
    head += (f"\nТы — {first}, продвинутый искусственный "
             "интеллект-ассистент.")
    if SYSTEM_IDENTITY in prompt and SYSTEM_CHARACTER in prompt:
        if persona:
            prompt = prompt.replace(SYSTEM_CHARACTER, persona + "\n", 1)
        return prompt.replace(SYSTEM_IDENTITY, head + " ", 1)
    return head + "\n" + prompt


_PERSONA_TAG = re.compile(r"^\[личность:([^\]]*)\]\s*", re.IGNORECASE)
_PERSONA_LABEL = re.compile(r"^([^:\n]{1,24}):\s+")


def active_persona_record(store) -> tuple[str, str] | None:
    """Вернуть (key, текст) последней активной личности из памяти."""
    if not store:
        return None
    try:
        items = store.recent(limit=50, kind="preference")
    except Exception:  # noqa: BLE001
        return None
    for item in items:
        text = str(item.get("text") or "").strip()
        m = _PERSONA_TAG.match(text)
        if not m:
            continue
        body = text[m.end():].strip()
        # «Астра: официальный...» → убираем метку, если это имя самой
        # личности: иначе в промпте рядом с именем ассистента стоит чужое.
        label = _PERSONA_LABEL.match(body)
        if label and _wake_norm(label.group(1)) == _wake_norm(m.group(1)):
            body = body[label.end():].strip()
            body = body[:1].upper() + body[1:]
        return m.group(1).strip(), body or ""
    return None


def active_persona(store) -> str | None:
    """Характер из вкладки «ИИ»: последняя запись «[личность:key] текст»."""
    record = active_persona_record(store)
    if not record:
        return None
    return record[1] or None


def active_persona_key(store) -> str:
    """Ключ активной личности (butler/neutral/mentor/свой)."""
    record = active_persona_record(store)
    return record[0] if record else ""


def _gender_prompt_line(cfg) -> str:
    """Строка о грамматическом роде имени ассистента для промпта."""
    gender = str(getattr(cfg, "wake_gender", "") or "").strip().lower()
    if gender == "female":
        return ("Твой грамматический род — женский: согласуй все слова "
                "о себе в женском роде. Отвечай по смыслу реплики, "
                "без шаблонных заготовок.")
    if gender == "male":
        return ("Твой грамматический род — мужской: согласуй все слова "
                "о себе в мужском роде. Отвечай по смыслу реплики, "
                "без шаблонных заготовок.")
    return ""


def _with_gender(prompt: str, cfg) -> str:
    """Вставить род имени сразу после строки с именем ассистента."""
    line = _gender_prompt_line(cfg)
    if not line:
        return prompt
    nl = prompt.find("\n")
    if nl == -1:
        return prompt + "\n" + line
    return prompt[:nl + 1] + line + "\n" + prompt[nl + 1:]


def build_system_prompt(cfg, persona: str | None = None,
                        text_mode: bool = False) -> str:
    """Базовый промпт: имя из слова-активации, характер из вкладки «ИИ».

    text_mode — обычный текстовый чат (мост Astra). В нём нет правил
    озвучки: можно цифры, латиницу, символы и разметку.
    """
    if cfg.system:
        prompt = cfg.system
    elif cfg.no_persona:
        prompt = PLAIN_PROMPT_TEXT if text_mode else PLAIN_PROMPT
    else:
        prompt = SYSTEM_PROMPT
    prompt = _apply_assistant_names(prompt, assistant_names(cfg), persona)
    prompt = _with_gender(prompt, cfg)
    if text_mode and not cfg.system:
        prompt = _textify_prompt(prompt)
    if cfg.tools:
        md = getattr(cfg, "media_default", "music")
        if md == "ask":
            prompt += ("\n\nМедиа: если в просьбе не сказано «музыка» или "
                       "«видео», не угадывай — коротко спроси: «Музыку или "
                       "видео сэр?».")
        else:
            word = "музыкой" if md == "music" else "видео"
            prompt += (f"\n\nМедиа: если в просьбе не сказано «музыка» или "
                       f"«видео», по настройке пульта управляй {word}.")
    prompt += _user_profile_prompt_block()
    return prompt


STOP_WORDS = {"выход", "хватит", "пока", "пока-пока",
              "exit", "quit", "достаточно"}

# Старый текстовый файл памяти. Он остаётся для совместимости и импортируется
# в структурированную SQLite-память при первом запуске.
MEMORY_FILE = Path.home() / ".jarvis_memory.txt"
MEMORY_DB = jarvis_memory.DEFAULT_DB
# Профиль настроек (его сохраняет пульт/окно настроек). Переключатель
# «переходить на рабочий стол открытой ссылки» читаем из профиля на лету,
# чтобы изменение применялось без перезапуска ассистента.
GUI_PROFILE = Path(
    os.environ.get("ASTRA_GUI_PROFILE")
    or (Path.home() / ".jarvis_gui.json")).expanduser()

# Профиль пользователя лежит в том же ~/.jarvis_gui.json (его сохраняет
# Astra из онбординга и «Настройки → Профиль»). Живой синк настроек
# замечает изменения ключей и пересобирает системный промпт без перезапуска.
USER_PROFILE_PROMPT_FIELDS = ("user_name", "user_birthday", "user_about")
BIRTHDAY_STATE_FILE = Path(
    os.environ.get("ASTRA_BIRTHDAY_GREETING_FILE")
    or (Path.home() / ".jarvis_birthday.json")).expanduser()
_BIRTHDAY_STATE_LOCK = threading.RLock()


def _read_user_profile() -> dict[str, str]:
    """Прочитать профиль пользователя для промпта и поздравления."""
    try:
        raw = json.loads(GUI_PROFILE.read_text(encoding="utf-8"))
    except Exception:                            # noqa: BLE001
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    name = " ".join(str(raw.get("user_name") or "").split())[:32]
    birthday = str(raw.get("user_birthday") or "").strip()
    if birthday:
        try:
            birthday = datetime.strptime(birthday, "%Y-%m-%d").date().isoformat()
        except ValueError:
            birthday = ""
    about = (str(raw.get("user_about") or "")
             .replace("\r\n", "\n").replace("\r", "\n").strip()[:500])
    return {"name": name, "birth_date": birthday, "about": about}


def _user_birthday_date(birthday: str):
    if not birthday:
        return None
    try:
        return datetime.strptime(birthday, "%Y-%m-%d").date()
    except ValueError:
        return None


def _user_profile_signature() -> tuple[str, str, str, str]:
    prof = _read_user_profile()
    return (prof["name"], prof["birth_date"], prof["about"],
            datetime.now().date().isoformat())


def _user_profile_prompt_block() -> str:
    """Блок о пользователе в системном промпте (имя, ДР, «о себе»)."""
    prof = _read_user_profile()
    today = datetime.now().date()
    birthday = _user_birthday_date(prof["birth_date"])
    lines: list[str] = []
    if prof["name"]:
        lines.append(
            f"- Имя: {prof['name']}. Обращайся по имени, когда это уместно, "
            "сохраняя свой обычный стиль.")
    if birthday:
        label = f"{birthday.day} {_MONTHS[birthday.month - 1]} {birthday.year} г."
        if birthday.day == today.day and birthday.month == today.month:
            lines.append(
                f"- День рождения: {label} Сегодня день рождения пользователя. "
                "Обязательно поздравь его с днём рождения, если ты ещё не "
                "делал этого в этом разговоре; не повторяй поздравление в "
                "каждом ответе.")
        else:
            lines.append(f"- День рождения: {label}")
    if prof["about"]:
        lines.append("- О себе: " + " ".join(prof["about"].split()))
    if not lines:
        return ""
    head = (f"\n\nСведения о пользователе из его профиля (сегодня "
            f"{today.day} {_MONTHS[today.month - 1]} {today.year} г.):")
    tail = ("Используй эти сведения, когда они уместны, и не выдумывай "
            "факты о пользователе сверх указанных.")
    return "\n".join([head, *lines, tail])


def _user_profile_voice_summary() -> str:
    """Короткая сводка профиля для локального ответа «что ты обо мне знаешь»."""
    prof = _read_user_profile()
    parts: list[str] = []
    if prof["name"]:
        parts.append(f"тебя зовут {prof['name']}")
    birthday = _user_birthday_date(prof["birth_date"])
    if birthday:
        parts.append(f"день рождения — {birthday.day} "
                     f"{_MONTHS[birthday.month - 1]}")
    if prof["about"]:
        parts.append("о себе ты рассказал: "
                     + " ".join(prof["about"].split())[:240])
    return "; ".join(parts)


def _refresh_user_profile_prompt(history: list[dict], cfg) -> None:
    """Пересобрать промпт при смене профиля или даты (в т.ч. в течение дня)."""
    signature = _user_profile_signature()
    if getattr(cfg, "_user_profile_sig", None) == signature:
        return
    cfg._user_profile_sig = signature
    if not history or history[0].get("role") != "system":
        return
    persona = getattr(cfg, "_persona_active", None)
    base = build_system_prompt(cfg, persona)
    cfg._memory_base_prompt = base
    cfg._memory_base_prompt_text = build_system_prompt(
        cfg, persona, text_mode=True)
    history[0]["content"] = base
    log("[PROFILE] системный промпт обновлён")


def _birthday_state_read() -> dict:
    try:
        raw = json.loads(BIRTHDAY_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:                            # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}


def _birthday_greeting_pending() -> str:
    """Текст поздравления, если сегодня ДР и его ещё не поздравляли."""
    prof = _read_user_profile()
    birthday = _user_birthday_date(prof["birth_date"])
    now = datetime.now()
    if not birthday or birthday.day != now.day or birthday.month != now.month:
        return ""
    today = now.date().isoformat()
    with _BIRTHDAY_STATE_LOCK:
        if str(_birthday_state_read().get("date") or "") == today:
            return ""
    if prof["name"]:
        return (f"С днём рождения, {prof['name']}! Желаю здоровья, удачи "
                "и всего самого доброго.")
    return "С днём рождения! Желаю здоровья, удачи и всего самого доброго."


def _mark_birthday_greeted() -> None:
    with _BIRTHDAY_STATE_LOCK:
        try:
            BIRTHDAY_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = BIRTHDAY_STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(
                {"date": datetime.now().date().isoformat()},
                ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, BIRTHDAY_STATE_FILE)
        except OSError as exc:
            log(f"[ДР] не смог сохранить состояние: {exc}")

# --- Локальный RAG ----------------------------------------------------------
# Индекс хранится в SQLite/FTS5 и обновляется только по изменённым файлам.
# По умолчанию смотрим личные документы и заметки, а не весь домашний каталог.
RAG_DB = Path(os.environ.get("JARVIS_RAG_DB")
              or (Path.home() / ".jarvis_rag.sqlite")).expanduser()
RAG_DIRS = tuple(
    Path(p).expanduser()
    for p in (os.environ.get("JARVIS_RAG_DIRS")
              or os.pathsep.join(str(Path.home() / n) for n in
                                 ("Documents", "Документы", "Notes", "notes",
                                  "Desktop", "Рабочий стол"))).split(os.pathsep)
    if p.strip()
)
RAG_EXTS = {".txt", ".md", ".markdown", ".rst", ".org", ".log", ".csv",
            ".pdf", ".odt", ".odp", ".docx"}
RAG_MAX_BYTES = 4 * 1024 * 1024
RAG_MAX_CHARS = 300_000
RAG_REFRESH_SECONDS = 5 * 60
_RAG_LAST_BUILD = 0.0
# Короткие реплики, которые ассистент произносит, пока выполняет команду:
# они заполняют тишину и оживляют диалог
FILLERS = ["Секунду сэр.", "Сию минуту сэр.", "Проверяю сэр.",
           "Одну секунду сэр.", "Уже занимаюсь сэр."]
# Кэш заранее озвученных реплик, чтобы играть их мгновенно
FILLER_CACHE = Path.home() / ".cache" / "jarvis"

# Приветствие по времени суток в начале нового диалога. Не чаще раза в
# два часа и только если пользователь вернулся после паузы.
GREETING_FILE = Path.home() / ".jarvis_greeting.json"
GREETING_COOLDOWN = 2 * 60 * 60
DIALOGUE_IDLE = 30 * 60

# Таймеры и напоминания переживают перезапуск ассистента: это важно для
# «напомни через час», когда пульт/ассистент могут быть перезапущены.
TIMERS_FILE = Path.home() / ".jarvis_timers.json"
# Очередь команд от отдельного окна таймера (пауза/продолжить/отмена):
# файл на команду, чтобы окно и voice.py не мешали друг другу.
TIMERS_CTL_DIR = Path.home() / ".jarvis_timers_ctl"
TIMER_WINDOW_SCRIPT = Path(__file__).resolve().with_name("astra_timer_window.py")
TIMER_WINDOW_PYTHON = "/usr/bin/python3"
TIMER_CHIME_FILE = FILLER_CACHE / "timer_chime_v1.wav"
TIMER_ALERT_MS = 7000
TIMER_ALARM_ALERT_MS = 10000
GENERIC_TIMER_LABELS = frozenset(("таймер", "напоминание", "будильник"))
MAX_TIMER_SECONDS = 366 * 24 * 60 * 60
_TIMERS_LOCK = threading.RLock()
_TIMERS: list[dict] = []
_TIMERS_LOADED = False
_TIMER_SEQ = 1
_TIMER_WINDOW_ENABLED = False
_TIMER_WINDOW_PROC = None
_TIMER_WINDOW_LOCK = threading.Lock()
_TIMER_CHIME_LOCK = threading.Lock()


def _greeting_segment(now: float | None = None) -> str:
    hour = time.localtime(time.time() if now is None else now).tm_hour
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 18:
        return "day"
    if 18 <= hour < 23:
        return "evening"
    return "night"


def _greeting_text(segment: str) -> str:
    if segment == "morning":
        text = "Доброе утро сэр."
        # иногда добавляем вторую часть про зарядку
        if random.random() < 0.5:
            text += " Начнём с зарядки?"
        return text
    if segment == "day":
        return random.choice((
            "Добрый день сэр. Что интересного сегодня на повестке?",
            "Добрый день сэр. Готовы к маленьким подвигам?",
            "Добрый день сэр. Чем удивим этот день?",
            "Добрый день сэр. День создан для хороших идей — какие у Вас?",
        ))
    if segment in ("evening", "night"):
        return "Что Вам понадобилось в столь поздний час сэр?"
    return "Добрый день сэр."


def _greeting_due(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    try:
        data = json.loads(GREETING_FILE.read_text(encoding="utf-8"))
        last = float(data.get("ts") or 0.0)
    except (OSError, ValueError, TypeError, AttributeError,
            json.JSONDecodeError):
        last = 0.0
    return now - last >= GREETING_COOLDOWN


def _mark_greeted(segment: str) -> None:
    try:
        GREETING_FILE.write_text(
            json.dumps({"ts": time.time(), "segment": segment},
                       ensure_ascii=False),
            encoding="utf-8")
    except OSError as e:
        log(f"[GREET] не смог сохранить состояние: {e}")


# --- Логи -------------------------------------------------------------------
START = time.perf_counter()      # отсчёт для метки +N.NN с
_LOG_FP = None                   # дескриптор файла лога текущего запуска


class _StderrTee:
    """Чужие stderr-выводы (предупреждения HF, ошибки piper) — в лог тоже."""

    def __init__(self) -> None:
        self._orig = sys.stderr

    def write(self, text: str) -> None:
        try:
            self._orig.write(text)
        except Exception:                        # noqa: BLE001
            pass
        if _LOG_FP:
            try:
                _LOG_FP.write(text)
                _LOG_FP.flush()
            except Exception:                    # noqa: BLE001
                pass

    def flush(self) -> None:
        try:
            self._orig.flush()
        except Exception:                        # noqa: BLE001
            pass


LOGS_DIR = Path.home() / ".jarvis_logs"     # каждый запуск — свой файл ротации


def _log_rotate() -> None:
    """Хранить только последние 30 логов запусков."""
    try:
        logs = sorted(LOGS_DIR.glob("jarvis_*.log"))
        for old in logs[:-30]:
            old.unlink()
    except OSError:
        pass


def _log_setup(args) -> None:
    """Включить файловый лог: --log-file, иначе авто (в ~/.jarvis_logs)."""
    global _LOG_FP
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        try:                                   # чужие глаза — вон
            LOGS_DIR.chmod(0o700)
        except OSError:
            pass
        if args.log_file:
            _LOG_FP = open(args.log_file, "a", encoding="utf-8")
        else:
            _log_rotate()
            name = time.strftime("jarvis_%Y%m%d_%H%M%S") + ".log"
            path = LOGS_DIR / name
            _LOG_FP = open(path, "a", encoding="utf-8")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            log(f"[LOG] пишу подробный лог в {_LOG_FP.name}")
    except OSError as e:
        logerr(f"[LOG] файл лога недоступен, пишу только в консоль: {e}")
        _LOG_FP = None
        return
    sys.stderr = _StderrTee()
    _log_header()


def _log_header() -> None:
    """Шапка запуска: окружение целиком — чтобы понять, что сломалось."""
    if not _LOG_FP:
        return
    try:
        conf = (Path("/etc/locale.conf").read_text(encoding="utf-8",
                errors="replace").strip().replace("\n", "; ") or "пусто")
    except OSError:
        conf = "не читать"

    def ver(pkg: str) -> str:
        try:
            from importlib import metadata
            return f"{pkg} {metadata.version(pkg)}"
        except Exception:                        # noqa: BLE001
            return f"{pkg}: версия неизвестна"

    def has(name: str) -> str:
        return f"{name}: есть" if shutil.which(name) else f"{name}: НЕТ"

    free = shutil.disk_usage(str(Path.home())).free / 2**30
    rows = [
        "=== запустили: " + (" ".join(sys.argv[1:]) or "(без аргументов)"),
        f"python {sys.version.split()[0]}, "
        f"{os.uname().sysname} {os.uname().release}",
        f"язык: LANG={os.environ.get('LANG', '—')}, /etc/locale.conf: {conf}",
        ("Wayland: WAYLAND_DISPLAY=" + os.environ.get("WAYLAND_DISPLAY", "—")
         + " HYPRLAND_INSTANCE_SIGNATURE="
         + os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "—")
         + " XDG_RUNTIME_DIR=" + os.environ.get("XDG_RUNTIME_DIR", "—")),
        f"диск: свободно {free:.1f} ГБ",
        ", ".join(has(x) for x in ("pipewire", "pactl", "nmcli", "hyprctl",
                                   "kitty", "code", "opencode-desktop")),
        f"{ver('faster-whisper')}; {ver('requests')}",
    ]
    for r in rows:
        log(r)


def _safe_print(line: str, file=None) -> None:
    """Печать не должна ронять ассистента, если терминал закрыли.

    При запуске в kitty стандартный вывод — pty. Если окно закрыть,
    print() бросает OSError(EIO); раньше это убивало поток AEC, хотя
    сам ассистент мог продолжать работать. Лог в файл при этом ведётся.
    """
    try:
        print(line, file=file or sys.stdout, flush=True)
    except (OSError, ValueError):
        pass


def log(msg: str) -> None:
    """[12:03:45.123] +12.34s сообщение — настенное время и время от старта."""
    now = time.perf_counter()
    wall = time.strftime("%H:%M:%S")
    ms = int((now - START) * 1000) % 1000
    line = f"[{wall}.{ms:03d}] +{now - START:7.2f}s  {msg}"
    _safe_print(line)
    if _LOG_FP:
        _LOG_FP.write(line + "\n")
        _LOG_FP.flush()


def logerr(msg: str) -> None:
    """Сообщение об ошибке: консоль-stderr (и в лог через _StderrTee)."""
    now = time.perf_counter()
    line = (f"[{time.strftime('%H:%M:%S')}.{int((now - START) * 1000) % 1000:03d}]"
            f" +{now - START:7.2f}s  {msg}")
    _safe_print(line, file=sys.stderr)


# --- Состояние для веб-лаунчера --------------------------------------------
STATE_FILE = Path.home() / ".jarvis_state.json"
FORCE_LISTEN_FILE = Path.home() / ".jarvis_force_listen"
_PULT_FORCE_KWS = False

# --- локальная диагностика ------------------------------------------------
_DIAG_STORE = None
_DIAG_LOCK = threading.Lock()


def _diag_store():
    """Ленивая база метрик: импорт voice не должен создавать файлы."""
    global _DIAG_STORE
    if _DIAG_STORE is None:
        with _DIAG_LOCK:
            if _DIAG_STORE is None:
                _DIAG_STORE = jarvis_metrics.MetricsStore()
    return _DIAG_STORE


def _metrics_on(cfg) -> bool:
    # В тестах и во встраиваемых вызовах SimpleNamespace не включает
    # диагностику: иначе каждый unit-тест писал бы в домашнюю базу.
    return bool(getattr(cfg, "metrics", False))


def _diag_metric(name: str, value: float = 0.0, cfg=None,
                 meta: dict | str | None = None) -> None:
    if not _metrics_on(cfg):
        return
    try:
        _diag_store().metric(name, value, meta)
    except Exception:                        # noqa: BLE001
        pass


def _diag_incr(name: str, cfg=None, by: int = 1) -> None:
    if not _metrics_on(cfg):
        return
    try:
        _diag_store().incr(name, by)
    except Exception:                        # noqa: BLE001
        pass


def _diag_transcript(cfg, role: str, text: str) -> None:
    if not _metrics_on(cfg):
        return
    try:
        _diag_store().transcript(
            role, text, str(getattr(cfg, "_memory_session", "") or ""))
    except Exception:                        # noqa: BLE001
        pass
# После клика во время речи нельзя тратить 0.6 с на drain: первые слова
# пользователя уже звучат. Флаг снимается, когда клик принят follow_up.
_FORCE_AUDIO_PENDING = False
_CURRENT_MODE = "waiting"
_STATE_CACHE: dict | None = None
_STATE_SINCE = 0.0


_MODE_ACTIVITY = {
    "waiting": "жду обращения",
    "listening": "слушаю",
    "thinking": "думаю",
    "speaking": "говорю",
    "offline": "выключен",
}


def state_set(mode: str, detail: str = "", activity: str = "") -> None:
    """Записать текущий режим ассистента для орба в веб-лаунчере.

    Файл маленький и обновляется только на переходах, поэтому пульт
    может опрашивать его сколько угодно часто, не читая тяжёлый лог.
    activity — короткое человеческое «что сейчас делаю» для пульта.
    """
    global _STATE_CACHE, _STATE_SINCE, _CURRENT_MODE
    _CURRENT_MODE = mode
    now = time.time()
    if not _STATE_CACHE or _STATE_CACHE.get("mode") != mode:
        _STATE_SINCE = now
    act = (activity or _MODE_ACTIVITY.get(mode, "")).strip()[:120]
    # detail виден в пульте и лежит в state-файле: не тащим туда пароли.
    try:
        clean_detail = jarvis_guard.redact(detail or "")
    except Exception:                        # noqa: BLE001
        clean_detail = detail or ""
    data = {"mode": mode, "pid": os.getpid(), "since": _STATE_SINCE,
            "ts": now, "detail": clean_detail[:240], "activity": act}
    if data == _STATE_CACHE:
        return
    _STATE_CACHE = data
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
        try:
            os.chmod(STATE_FILE, 0o600)
        except OSError:
            pass
    except OSError:
        pass


class Timer:
    """Разбивает цикл на этапы, чтобы видеть, куда уходит время."""

    def __init__(self) -> None:
        self.t0 = time.perf_counter()
        self.marks: list[tuple[str, float]] = []

    def split(self, name: str) -> float:
        """Отметить конец этапа, вернуть его длительность."""
        now = time.perf_counter()
        prev = self.marks[-1][1] if self.marks else self.t0
        self.marks.append((name, now))
        return now - prev

    def total(self) -> float:
        return time.perf_counter() - self.t0

    def stages(self) -> list[tuple[str, float]]:
        out, prev = [], self.t0
        for name, at in self.marks:
            out.append((name, at - prev))
            prev = at
        return out

    def report(self) -> str:
        parts = " + ".join(f"{n} {d:.2f}" for n, d in self.stages())
        return f"{parts} = {self.total():.2f} с"


# --- Аудио ------------------------------------------------------------------
def resample(x: np.ndarray, src: int, dst: int = SAMPLE,
             antialias: bool = False) -> np.ndarray:
    """Ресемплинг: устройства отдают 32/44.1/48 кГц, whisper ждёт 16.

    antialias включает ФНЧ перед прореживанием — только для финального
    аудио, не для каждого блока KWS (там это было бы слишком дорого).
    """
    x = np.asarray(x, dtype=np.float32)
    if src == dst or len(x) == 0:
        return x.astype(np.float32, copy=False)
    if antialias and src > dst:
        spec = np.fft.rfft(x)
        freqs = np.fft.rfftfreq(x.size, d=1.0 / src)
        spec[freqs > dst * 0.45] = 0.0
        x = np.fft.irfft(spec, n=x.size).astype(np.float32)
    n = max(1, int(round(len(x) * dst / src)))
    return np.interp(np.linspace(0, len(x) - 1, n),
                     np.arange(len(x), dtype=np.float64), x).astype(np.float32)


def db_level(block: np.ndarray) -> float:
    """Уровень с вычитанием DC: смещение микрофона иначе завышает шум."""
    x = np.asarray(block, dtype=np.float64)
    if x.ndim > 1:
        x = x.mean(axis=1)
    if x.size:
        x = x - x.mean()
    rms = float(np.sqrt(np.mean(np.square(x))) + 1e-9)
    return 20.0 * math.log10(rms)


def _vad_threshold(noise_db: float, cfg) -> float:
    """Порог речи: в тишине мягче, чтобы поймать шёпот/дальнюю речь."""
    margin = 6.0 if noise_db < -45.0 else cfg.margin
    return max(noise_db + margin, -55.0)


# Статусы потока (input overflow и т.п.) накапливаем здесь и печатаем из
# главного потока: пока callback PortAudio печатает в stderr, он опаздывает
# со следующим кадром — получается лавина из сбоев
_STATUS: list[str] = []


def poll_mic_status() -> None:
    """Вывести статусы потока, накопленные callback'ом, из главного потока."""
    while True:
        try:
            s = _STATUS.pop(0)
        except IndexError:
            return
        logerr(f"  статус потока: {s}")


# --- Подавление эха (AEC) ----------------------------------------------------
# Яндекс Алиса и подобные ассистенты вычитают из микрофона всё, что играет
# в динамиках. На PipeWire это делает нативный libpipewire-module-echo-cancel
# в режиме monitor.mode: берёт монитор системного выхода как опорный сигнал
# и вычитает его из физического микрофона (WebRTC AEC). Pulse-обёртку
# module-echo-cancel не используем: в PipeWire 1.6 она теряет monitor.mode
# и не подаёт опору с выхода. Модуль держит helper aec_holder.py, пока жив
# voice.py; поток захвата подключаем к микрофону напрямую через pw-link.
AEC_SOURCE = "jarvis_aec"
AEC_CAPTURE_NODE = "jarvis_aec_capture"
AEC_REF_NODE = "jarvis_aec_ref"
AEC_HOLDER = HERE / "aec_holder.py"
AEC_PIDFILE = Path.home() / ".jarvis_aec_holder.pid"
_AEC_MODULE_ID: str | None = None
_AEC_LOADED_BY_US = False
_AEC_HOLDER_PROC: subprocess.Popen | None = None


def _pulse(cmd: list[str], timeout: float = 6.0):
    """Вызвать pactl; None, если pactl нет или он не ответил."""
    exe = shutil.which("pactl")
    if not exe:
        return None
    try:
        return subprocess.run([exe, *cmd], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:  # noqa: BLE001
        logerr(f"[AEC] pactl: {e}")
        return None


def _pulse_default(kind: str) -> str:
    r = _pulse([f"get-default-{kind}"])
    return (r.stdout.strip() if r and r.returncode == 0 else "")


def _pulse_source_names() -> list[str]:
    r = _pulse(["list", "short", "sources"])
    if not r or r.returncode != 0:
        return []
    out = []
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1]:
            out.append(parts[1])
    return out


def _pulse_source_for(device) -> str | None:
    """Имя Pulse-источника для --device; "" — системный по умолчанию.

    None означает «этот микрофон не из PulseAudio» — тогда AEC не трогаем,
    чтобы не подменить выбранное пользователем устройство.
    """
    if device is None:
        return ""
    name = str(device).strip()
    if name.isdigit():
        try:
            name = sd.query_devices(int(name), "input")["name"]
        except Exception:                       # noqa: BLE001
            return None
    if not name or name.lower() in ("default", "pipewire", "pulse",
                                    "pulseaudio"):
        return ""
    low = name.lower()
    for src in _pulse_source_names():
        if low == src.lower() or low in src.lower():
            return src
    return None


def _aec_source_exists(name: str) -> bool:
    r = _pulse(["list", "short", "sources"])
    if not r or r.returncode != 0:
        return False
    return any(line.split("\t")[1:2] == [name]
               for line in r.stdout.splitlines() if "\t" in line)


def _aec_module(name: str) -> tuple[str, str] | None:
    """(id, args) уже загруженного module-echo-cancel для нашего источника."""
    r = _pulse(["list", "short", "modules"])
    if not r or r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if (len(parts) >= 3 and parts[1] == "module-echo-cancel"
                and f"source_name={name}" in parts[2]):
            return parts[0], parts[2]
    return None


def _module_arg(args: str, key: str) -> str:
    m = re.search(rf"(?:^|\s){re.escape(key)}=(\"[^\"]*\"|'[^']*'|\S+)",
                  args or "")
    return m.group(1).strip("\"'") if m else ""


def _aec_holder_pid() -> int | None:
    try:
        pid = int(AEC_PIDFILE.read_text().strip())
    except (OSError, ValueError):
        return None
    return pid if pid > 1 else None


def _aec_holder_alive(pid: int) -> bool:
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    return b"aec_holder.py" in cmdline


def _remove_aec_pidfile(pid: int) -> None:
    try:
        if AEC_PIDFILE.exists() and AEC_PIDFILE.read_text().strip() == str(pid):
            AEC_PIDFILE.unlink()
    except OSError:
        pass


def _stop_aec_holder(proc: subprocess.Popen | None = None,
                     pid: int | None = None) -> bool:
    """Остановить helper с нативным echo-cancel (его pw-cli выгрузит модуль)."""
    if proc is not None:
        was_alive = proc.poll() is None
        if was_alive:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        return was_alive
    if pid is None or not _aec_holder_alive(pid):
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    for _ in range(25):
        if not Path(f"/proc/{pid}").exists():
            return True
        time.sleep(0.08)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return True


def _native_aec_args(name: str, source_master: str) -> str:
    """Аргументы нативного libpipewire-module-echo-cancel в monitor-режиме."""
    del source_master  # микрофон подключаем явно через pw-link, минуя EasyEffects
    return (
        "{ monitor.mode = true node.latency = 1024/48000 "
        'capture.props = { node.name = "' + AEC_CAPTURE_NODE + '" '
        'node.description = "Jarvis AEC Capture" node.passive = true '
        'node.autoconnect = false } '
        'source.props = { node.name = "' + name + '" '
        'node.description = "Echo-Cancel Source" '
        'media.class = "Audio/Source" } '
        'sink.props = { node.name = "' + AEC_REF_NODE + '" '
        'node.description = "Jarvis AEC Reference" } }'
    )


def _aec_link_capture(source_master: str,
                      capture_node: str | None = None) -> bool:
    """Напрямую связать физический микрофон с потоком захвата AEC."""
    if capture_node is None:
        capture_node = AEC_CAPTURE_NODE
    exe = shutil.which("pw-link")
    if not exe:
        return False

    def list_ports(flags: list[str]) -> list[str]:
        try:
            r = subprocess.run([exe, *flags], capture_output=True, text=True,
                               timeout=3.0)
        except (OSError, subprocess.TimeoutExpired):
            return []
        if r.returncode != 0:
            return []
        return [line.strip() for line in r.stdout.splitlines() if ":" in line]

    # В pw-link шаблоны портов задаются парой out-pattern [in-pattern];
    # для входов нужен пустой первый шаблон и glob по имени узла, иначе
    # выводятся входы вообще всех узлов графа.
    outs = list_ports(["-o", f"{source_master}:*"])
    ins = list_ports(["-i", "", f"{capture_node}:*"])
    if not outs or not ins:
        return False

    def channel(port: str, prefix: str) -> str:
        name = port.rsplit(":", 1)[-1]
        return name[len(prefix):] if name.startswith(prefix) else name

    out_by_ch = {channel(p, "capture_"): p for p in outs}
    in_by_ch = {channel(p, "input_"): p for p in ins}
    pairs = [(out_by_ch[ch], in_by_ch[ch])
             for ch in in_by_ch if ch in out_by_ch]
    if not pairs:
        if len(outs) == len(ins):
            pairs = list(zip(outs, ins))
        else:
            return False

    # Первая попытка могла успеть связать только часть каналов — пробуем
    # ещё раз, предварительно сняв частичные связи.
    for attempt in range(2):
        ok = True
        for out_port, in_port in pairs:
            try:
                r = subprocess.run([exe, out_port, in_port],
                                   capture_output=True, text=True, timeout=3.0)
            except (OSError, subprocess.TimeoutExpired):
                ok = False
                break
            if r.returncode != 0:
                ok = False
                break
        if ok:
            return True
        if attempt == 0:
            for out_port, in_port in pairs:
                try:
                    subprocess.run([exe, "-d", out_port, in_port],
                                   capture_output=True, timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            time.sleep(0.1)
    return False


def _cleanup_aec() -> None:
    """Выгрузить AEC, если его загрузили мы и ассистент завершается."""
    global _AEC_MODULE_ID, _AEC_LOADED_BY_US, _AEC_HOLDER_PROC
    proc = _AEC_HOLDER_PROC
    _AEC_HOLDER_PROC = None
    if proc is not None:
        pid = proc.pid
        was_alive = _stop_aec_holder(proc=proc)
        _remove_aec_pidfile(pid)
        if was_alive:
            try:
                log("[AEC] echo-cancel выгружен")
            except Exception:                   # noqa: BLE001
                pass
    if _AEC_LOADED_BY_US and _AEC_MODULE_ID:
        r = _pulse(["unload-module", str(_AEC_MODULE_ID)])
        if r is not None and r.returncode == 0:
            try:
                log("[AEC] echo-cancel выгружен")
            except Exception:                   # noqa: BLE001
                pass
        _AEC_MODULE_ID = None
        _AEC_LOADED_BY_US = False


atexit.register(_cleanup_aec)


def _sigterm_aec(_signum, _frame) -> None:
    """При kill -TERM тоже отпустить микрофон, а не оставлять AEC висеть."""
    _cleanup_aec()
    raise SystemExit(0)


def ensure_aec_source(name: str = AEC_SOURCE,
                      source_master: str | None = None) -> str | None:
    """Создать нативный PipeWire echo-cancel в режиме монитора выхода.

    source_master — настоящий микрофон. В monitor.mode модуль берёт опорный
    сигнал прямо с монитора системного выхода, поэтому видео, музыка и
    озвучка ассистента играют как обычно, а из микрофона их эхо вычитается.
    Pulse-обёртку не используем: в PipeWire 1.6 она не передаёт monitor.mode
    в нативный модуль и ошибочно создаёт обычный виртуальный sink.
    """
    global _AEC_MODULE_ID, _AEC_LOADED_BY_US, _AEC_HOLDER_PROC
    if not shutil.which("pactl"):
        logerr("[AEC] pactl не найден — слушаю обычный микрофон")
        return None
    if not shutil.which("pw-cli") or not shutil.which("pw-link"):
        logerr("[AEC] pw-cli/pw-link не найдены — слушаю обычный микрофон")
        return None
    if not AEC_HOLDER.exists():
        logerr(f"[AEC] не найден {AEC_HOLDER} — слушаю обычный микрофон")
        return None
    src = source_master or _pulse_default("source")
    if not src:
        logerr("[AEC] не вижу системный микрофон — AEC выключен")
        return None
    if src == name:
        logerr("[AEC] системный микрофон уже указывает на AEC — пропускаю")
        return None

    # Старый Pulse-модуль с тем же именем создаёт неправильный граф (без
    # опоры с выхода) — всегда заменяем его нативным.
    found = _aec_module(name)
    if found:
        mid, _margs = found
        log("[AEC] заменяю Pulse module-echo-cancel на нативный PipeWire monitor.mode")
        _pulse(["unload-module", mid])
        for _ in range(25):
            if not _aec_source_exists(name):
                break
            time.sleep(0.05)

    # Если прошлый запуск оставил наш helper — останавливаем его, чтобы он
    # отпустил имя источника и микрофон.
    old_pid = _aec_holder_pid()
    if old_pid and _aec_holder_alive(old_pid):
        log("[AEC] останавливаю прошлый helper echo-cancel")
        _stop_aec_holder(pid=old_pid)
        for _ in range(25):
            if not _aec_source_exists(name):
                break
            time.sleep(0.05)
    try:
        AEC_PIDFILE.unlink()
    except OSError:
        pass

    if _aec_source_exists(name):
        # Источник мог быть создан конфигом PipeWire, не нашим модулем.
        log(f"[AEC] использую существующий источник {name}")
        return name

    try:
        env = os.environ.copy()
        env["JARVIS_AEC_PARENT_PID"] = str(os.getpid())
        proc = subprocess.Popen(
            [sys.executable, str(AEC_HOLDER), _native_aec_args(name, src)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
    except OSError as e:                        # noqa: BLE001
        logerr(f"[AEC] не удалось запустить helper echo-cancel: {e}")
        return None
    _AEC_HOLDER_PROC = proc
    try:
        AEC_PIDFILE.write_text(str(proc.pid), encoding="utf-8")
    except OSError:
        pass

    ready = False
    for _ in range(60):
        if proc.poll() is not None:
            break
        if _aec_source_exists(name) and _aec_link_capture(src):
            ready = True
            break
        time.sleep(0.1)
    if not ready:
        logerr("[AEC] нативный echo-cancel не запустился — слушаю обычный микрофон")
        _cleanup_aec()
        return None

    log(f"[AEC] echo-cancel (нативный PipeWire, monitor.mode): микрофон {src} "
        f"/ опора: монитор выхода -> {name}")
    return name


def _pick_default_input():
    """Живое устройство ввода по умолчанию.

    ALSA-плагин «default» на этой машине ведёт на пустой аналоговый вход
    (цифровая тишина, все нули), а живой путь — плагин «pipewire»: он
    следует за системным источником PipeWire (там, куда смотрит и ffmpeg
    -f pulse). Прежние прогоны могли слушать тишину с самого начала.
    """
    for name in ("pipewire", "pulse", "pulseaudio"):
        for n, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] and d["name"] == name:
                return n
    return None


def open_mic(device, rate: int | None = None, block_ms: float = 40.0):
    """Открывает поток + очередь блоков. Возвращает (mic, queue, rate, ch).

    mic — самовосстанавливающаяся обёртка над InputStream. Если какое-то
    приложение на время заберёт микрофон и PipeWire перестроит граф,
    long-live PortAudio-поток может замолчать и начать отдавать цифровой
    ноль навсегда. Watchdog замечает это (ноль подряд >= 2 с или колбэки
    прекратились) и сам переоткрывает поток — и слушание продолжается.
    """
    if device is None:
        device = _pick_default_input()
    if device is not None and str(device).isdigit():
        device = int(device)
    dev_rate = int(rate or sd.query_devices(device,
                                            "input")["default_samplerate"])
    q: queue.Queue[np.ndarray] = queue.Queue()
    q.dev_name = sd.query_devices(device, "input")["name"]
    channels = 1
    block = max(1, int(dev_rate * block_ms / 1000))
    # запас буфера: рекомендованная латентность бывает меньше блока записи,
    # и PortAudio отдаёт input overflow, теряя куски звука
    latency = max(0.08, 2 * block_ms / 1000)

    state = {"zeros": 0, "last_cb": time.time()}

    def callback(indata, frames, _t, status):
        if status:
            _STATUS.append(str(status))
        if float(np.abs(indata).max()) < 1e-5:
            state["zeros"] += 1
        else:
            state["zeros"] = 0
        state["last_cb"] = time.time()
        if MIC_GATE.is_set():
            return                    # идёт озвучка — своё эхо не записываем
        q.put(indata.copy())

    def make(ch):
        dev = device if device is not None else _pick_default_input()
        return sd.InputStream(device=dev, channels=ch, samplerate=dev_rate,
                              blocksize=block, dtype="float32",
                              latency=latency, callback=callback)

    class Mic:
        """Контекстный менеджер с watchdog'ом переоткрытия."""

        def __init__(self):
            self.cur = None
            self.chans = channels
            self._live = threading.Event()   # поток запущен и слушает
            self._next_try = 0.0
            err = None
            for ch in (1, 2):                # устройства бывают только стерео
                try:
                    self.cur = make(ch)
                    self.chans = ch
                    err = None
                    break
                except Exception as e:       # noqa: BLE001
                    err = e
            if err is not None:
                raise err
            threading.Thread(target=self._watch, daemon=True).start()

        @property
        def device(self):
            return self.cur.device if self.cur is not None else None

        def _close_cur(self) -> None:
            if self.cur is None:
                return
            for closer in ("stop", "close"):
                try:
                    getattr(self.cur, closer)()
                except Exception as e:       # noqa: BLE001
                    logerr(f"  [MIC] не смог {closer}: {e}")
            self.cur = None

        def _open_now(self) -> bool:
            for attempt in range(1, 4):
                try:
                    self.cur = make(self.chans)
                    break
                except Exception as e:       # noqa: BLE001
                    logerr(f"  [MIC] переоткрытие {attempt}/3 не вышло: {e}")
                    time.sleep(1.0)
            if self.cur is None:
                self._next_try = time.time() + 5.0   # попробуем позже
                return False
            self.cur.start()
            state["zeros"] = 0
            state["last_cb"] = time.time()
            self._live.set()
            log("[MIC] микрофон снова слушает")
            return True

        def _watch(self):
            # бывшие прогоны: живой микрофон шумит всегда (ненулевых 97+ %),
            # а мёртвый поток отдаёт цифровой ноль — быстро замечаем
            while True:
                time.sleep(0.25)
                if self._live.is_set():
                    zero_s = state["zeros"] * block_ms / 1000.0
                    cb_silence = time.time() - state["last_cb"]
                    if zero_s >= 6.0 or cb_silence >= 4.0:
                        why = ("колбэки прекратились" if cb_silence >= 4.0
                               else f"цифровой ноль {zero_s:.1f} с")
                        logerr(f"[MIC] поток замолчал ({why}) — переоткрываю")
                        self._live.clear()
                        self._close_cur()
                        drain(q)
                elif self.cur is None and not self._live.is_set():
                    if time.time() >= self._next_try:
                        self._open_now()

        def __enter__(self):
            if self.cur is not None and not self._live.is_set():
                self.cur.start()
                state["zeros"] = 0
                state["last_cb"] = time.time()
                self._live.set()
            return self

        def __exit__(self, *exc):                # noqa: ANN002
            if self.cur is not None:
                try:
                    self.cur.stop()
                except Exception:                # noqa: BLE001
                    pass
            self._live.clear()
            return False

    mic = Mic()
    return mic, q, dev_rate, mic.chans


class _ParecMic:
    """Микрофон из именованного источника PulseAudio/PipeWire (AEC).

    PortAudio видит только общий плагин pipewire/pulse и не умеет выбрать
    виртуальный источник jarvis_aec по имени. Поэтому читаем его через
    parec: тот подключается именно к AEC-источнику, а не к системному
    микрофону по умолчанию. Формат — float32 mono 16 кГц.
    """

    def __init__(self, source: str, rate: int = SAMPLE,
                 block_ms: float = 40.0):
        self.source = source
        self.rate = int(rate)
        self.block_ms = float(block_ms)
        self.block = max(1, int(self.rate * self.block_ms / 1000.0))
        self.chans = 1
        self.q: queue.Queue[np.ndarray] = queue.Queue()
        self.q.dev_name = f"{source} (echo-cancel)"
        self.cur: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._open_now()
        self._thread = threading.Thread(
            target=self._read_loop, daemon=True, name="jarvis-aec-parec")
        self._thread.start()

    @property
    def device(self):
        return self.source

    def _open_now(self) -> bool:
        with self._lock:
            if self.cur is not None and self.cur.poll() is None:
                return True
            exe = shutil.which("parec")
            if not exe:
                logerr("[MIC] parec не найден — AEC-источник недоступен")
                return False
            cmd = [exe, f"--device={self.source}",
                   "--format=float32le", f"--rate={self.rate}",
                   "--channels=1", f"--latency-msec={int(self.block_ms)}",
                   "--client-name=jarvis-aec"]
            try:
                self.cur = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    bufsize=0)
            except OSError as e:                # noqa: BLE001
                logerr(f"[MIC] parec не запустился: {e}")
                self.cur = None
                return False
            log(f"[MIC] AEC-источник {self.source} @ {self.rate} Гц")
            return True

    def _close_cur(self) -> None:
        proc = self.cur
        self.cur = None
        if proc is None:
            return
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:                   # noqa: BLE001
                pass

    @staticmethod
    def _read_exact(stream, n: int) -> bytes | None:
        parts = []
        left = n
        while left > 0:
            try:
                chunk = stream.read(left)
            except (OSError, ValueError):
                return None
            if not chunk:
                return None
            parts.append(chunk)
            left -= len(chunk)
        return b"".join(parts)

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            proc = self.cur
            if proc is None or proc.stdout is None:
                if not self._open_now():
                    time.sleep(1.0)
                    continue
                proc = self.cur
            data = self._read_exact(proc.stdout, self.block * 4)
            if data is None:
                if self._stop.is_set():
                    break
                logerr("[MIC] AEC-поток оборвался — переоткрываю")
                self._close_cur()
                time.sleep(0.4)
                continue
            block = np.frombuffer(data, dtype="<f4").copy()
            if MIC_GATE.is_set():              # идёт своя озвучка
                # Во время TTS этот же AEC-поток слушает детектор «стоп».
                _barge_put(block)
                continue
            self.q.put(block)

    def __enter__(self):
        if self.cur is None or self.cur.poll() is not None:
            self._open_now()
        return self

    def __exit__(self, *exc):                  # noqa: ANN002
        self._stop.set()
        self._close_cur()
        return False


def open_aec_mic(source: str = AEC_SOURCE, rate: int | None = None,
                 block_ms: float = 40.0):
    """Открыть AEC-источник через parec. Возвращает (mic, q, rate, ch)."""
    mic = _ParecMic(source, rate or SAMPLE, block_ms)
    if not mic.cur:
        raise RuntimeError(f"AEC-источник {source} не открылся")
    return mic, mic.q, mic.rate, 1


def calibrate(q: queue.Queue, dur: float = 0.5,
              block_s: float = BLOCK_S) -> float:
    """Уровень фонового шума: медиана громкостей первых полсекунды."""
    levels = []
    for _ in range(max(1, int(dur / block_s))):
        try:
            block = q.get(timeout=1.0)
        except queue.Empty:
            break
        levels.append(db_level(block))
    return float(np.median(levels)) if levels else -50.0


def drain(q: queue.Queue, dur: float = 0.6) -> None:
    """Выбросить накопленное: гасит эхо только что прозвучавшего ответа."""
    if _FORCE_AUDIO_PENDING:
        # Пользователь перебил ответ и уже говорит — не выбрасываем его
        # первые слова, пока follow_up принимает клик.
        return
    deadline = time.time() + dur
    while time.time() < deadline:
        try:
            q.get_nowait()
        except queue.Empty:
            time.sleep(0.05)


def flush_queue(q: queue.Queue) -> None:
    """Мгновенно выбросить накопленное (без 0.6-секундной паузы drain)."""
    while True:
        try:
            q.get_nowait()
        except queue.Empty:
            return


def listen(q: queue.Queue, rate: int, cfg,
           history: list[dict] | None = None) -> np.ndarray | None:
    """Ждёт речи, записывает до тишины. Возвращает float32 @16 кГц или None."""
    if _consume_force_listen():
        try:
            flush_queue(q)
        except Exception:                   # noqa: BLE001
            pass
        state_set("listening")
        log("  [PULT] слушание принудительно включено без обращения")
        return None
    if _announce_due_timers(cfg, history):
        flush_queue(q)
    bs = cfg.block_ms / 1000               # длительность одного блока
    pre_n = int(cfg.preroll / bs)
    preroll: deque[np.ndarray] = deque(maxlen=max(1, pre_n))
    frames: list[np.ndarray] = []
    speech_s = silence_s = hot = 0.0

    noise_db = calibrate(q, cfg.calibrate, block_s=bs)
    cfg.noise_db = noise_db
    thr_on = _vad_threshold(noise_db, cfg)
    thr_off = thr_on - 6.0             # гистерезис, чтобы не дробить фразу
    state = "wait"
    if cfg.show_vad:
        log(f"  [VAD] шум {noise_db:.1f} дБ, порог {thr_on:.1f} дБ")

    started = time.time()

    while True:
        _raise_if_live_reload(cfg)
        # лимит ожидания проверяем до чтения: очередь от микрофона
        # непрерывна, и ветка except queue.Empty здесь не сработает
        if state == "wait" and cfg.max_wait and time.time() - started > cfg.max_wait:
            return None
        if state == "wait" and _announce_due_timers(cfg, history):
            flush_queue(q)
            started = time.time()
            continue
        try:
            block = q.get(timeout=0.5)
        except queue.Empty:
            _raise_if_live_reload(cfg)
            continue

        preroll.append(block)
        lvl = db_level(block)

        if state == "wait":
            if lvl > thr_on:
                hot += bs
                if hot >= cfg.start_s:
                    state = "speech"
                    frames = list(preroll)
                    speech_s = len(frames) * bs
                    silence_s = 0.0
                    if cfg.show_vad:
                        log(f"  [VAD] речь ({lvl:.1f} дБ)")
            else:
                hot = 0.0
            continue

        # state == "speech"
        frames.append(block)
        speech_s += bs
        if lvl < thr_off:
            silence_s += bs
            if silence_s >= cfg.silence:
                if speech_s - silence_s >= cfg.min_speech:
                    if cfg.show_vad:
                        log(f"  [VAD] конец, {speech_s - silence_s:.1f} с речи")
                    return _finish(frames, rate)
                if cfg.show_vad:
                    log("  [VAD] слишком коротко — отбрасываю")
                state, frames = "wait", []
                speech_s = silence_s = hot = 0.0
                preroll.clear()
                started = time.time()
        else:
            silence_s = 0.0

        if speech_s >= cfg.max_record:
            if cfg.show_vad:
                log("  [VAD] достигнут лимит длины")
            return _finish(frames, rate)


def _normalize_audio(audio: np.ndarray, target_db: float = -20.0) -> np.ndarray:
    """Выровнять громкость фразы: тихая и дальняя речь становится слышна STT."""
    x = np.asarray(audio, dtype=np.float32)
    if x.size == 0:
        return x
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))) + 1e-12)
    if rms < 1e-5:                    # цифровую тишину не усиливаем
        return x
    gain = 10.0 ** ((target_db - 20.0 * math.log10(rms)) / 20.0)
    peak = float(np.max(np.abs(x)))
    if peak > 0:
        gain = min(gain, 0.98 / peak)
    return (x * gain).astype(np.float32)


def _highpass(audio: np.ndarray, sr: int = SAMPLE,
              cutoff: float = 70.0) -> np.ndarray:
    """Убрать гул, рокот и DC ниже 70 Гц — они сильнее всего мешают VAD."""
    x = np.asarray(audio, dtype=np.float32)
    if x.size < 128:
        return x
    spec = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(x.size, d=1.0 / sr)
    spec[freqs < cutoff] = 0.0
    return np.fft.irfft(spec, n=x.size).astype(np.float32)


def prepare_for_stt(audio: np.ndarray, sr: int = SAMPLE) -> np.ndarray:
    """Подготовка перед whisper: ФВЧ + выравнивание громкости."""
    return _normalize_audio(_highpass(audio, sr))


def _finish(frames: list[np.ndarray], rate: int) -> np.ndarray:
    audio = np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)
    if audio.ndim > 1:
        # не среднее: при противофазе стерео-микрофона оно гасит речь
        centered = audio - audio.mean(axis=0, keepdims=True)
        rms = np.sqrt(np.mean(np.square(centered, dtype=np.float64), axis=0))
        audio = centered[:, int(np.argmax(rms))]
    out = resample(audio, rate, antialias=True)
    return prepare_for_stt(out)


_VAD_OPTIONS = None


def _recent_speech(audio: np.ndarray, window_s: float = 0.35) -> bool:
    """Есть ли речь в конце окна по Silero VAD.

    Энергетический VAD считает музыку/вентилятор речью и не даёт закончить
    запись. Silero различает речь и музыку, поэтому по нему определяется
    конец команды даже в шумной комнате.
    """
    global _VAD_OPTIONS
    x = np.asarray(audio, dtype=np.float32)
    if x.size < SAMPLE // 8:
        return False
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        if _VAD_OPTIONS is None:
            _VAD_OPTIONS = VadOptions(
                threshold=0.5, neg_threshold=0.35,
                min_speech_duration_ms=100,
                min_silence_duration_ms=200,
                speech_pad_ms=0,
            )
        spans = get_speech_timestamps(x, _VAD_OPTIONS, sampling_rate=SAMPLE)
    except Exception as e:                       # noqa: BLE001
        logerr(f"[VAD] silero не сработал: {e} — не обрезаю речь")
        return True
    if not spans:
        return False
    end = max(int(s["end"]) for s in spans) / SAMPLE
    return end >= len(x) / SAMPLE - window_s


def load_file(path: str, rate: int = SAMPLE) -> np.ndarray:
    """Прочитать аудиофайл любым форматом через ffmpeg."""
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1",
         "-ar", str(rate), "-"],
        capture_output=True, check=True).stdout
    audio = np.frombuffer(out, dtype=np.float32).copy()
    return prepare_for_stt(audio, rate)


# --- Распознавание ----------------------------------------------------------
# Модель распознавания лежит ВНЕ ~/.cache (кэш иногда вычищается), поэтому
# она не перескачивается из сети при каждом запуске
MODEL_DIR = Path.home() / ".jarvis_models"  # внутри — faster-whisper-small/


def _ensure_stt(model_name: str) -> str:
    """Локальная папка модели; при первом запуске — одна загрузка с HF."""
    if not re.match(r"^(tiny|base|small|medium|large.*)$", model_name):
        return model_name              # уже путь/имя файла — как есть
    d = MODEL_DIR / f"faster-whisper-{model_name}"
    if (d / "model.bin").is_file():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        return str(d)
    d.mkdir(parents=True, exist_ok=True)
    size = "~1.5 ГБ" if model_name.startswith(("medium", "large")) else "~500 МБ"
    log(f"первый запуск: скачиваю модель '{model_name}' в {d} ({size}), "
        f"один раз, дальше оффлайн...")
    from huggingface_hub import snapshot_download
    snapshot_download(f"Systran/faster-whisper-{model_name}",
                      local_dir=str(d),
                      local_dir_use_symlinks=False,
                      allow_patterns=["*.json", "*.txt", "*.bin"])
    if not (d / "model.bin").is_file():
        raise RuntimeError("модель не скачалась — проверьте сеть")
    return str(d)


def make_stt(cfg) -> WhisperModel:
    log(f"Загружаю модель распознавания '{cfg.stt_model}' ...")
    t = time.perf_counter()
    try:
        model = WhisperModel(_ensure_stt(cfg.stt_model), device="cpu",
                             compute_type="int8", cpu_threads=cfg.threads)
    except Exception as e:                       # noqa: BLE001
        if cfg.stt_model == "base":
            raise
        logerr(f"[STT] модель '{cfg.stt_model}' не поднялась ({e}) — "
               f"откатываюсь на base")
        cfg.stt_model = "base"
        model = WhisperModel(_ensure_stt("base"), device="cpu",
                             compute_type="int8", cpu_threads=cfg.threads)
    log(f"модель готова за {time.perf_counter() - t:.2f} с")
    return model


def make_fast_stt(cfg, primary=None) -> WhisperModel | None:
    """Быстрая модель для первого прохода распознавания команды.

    На CPU small считает в 2.5–3 раза быстрее medium при почти той же
    разборчивости короткой команды. Если первый проход неуверенный,
    transcribe() повторит его основной моделью. Так обычная реплика не
    платит за medium, а сложная/шумная — всё ещё получает точность.
    «off» отключает быстрый проход: команда сразу идёт через основную.
    """
    if getattr(cfg, "fast", False):
        return None
    fast_name = str(getattr(cfg, "stt_fast_model", "small") or "").strip()
    main_name = str(getattr(cfg, "stt_model", "") or "").strip()
    if fast_name.lower() in ("off", "none", "no", "0", "disabled"):
        log(f"[STT] быстрый проход отключён — команда сразу через "
            f"«{main_name or 'основную модель'}»")
        return None
    if not fast_name or fast_name.lower() == main_name.lower():
        return None
    # Если основная уже tiny/base, «быстрая» small только замедлит.
    if main_name.lower() in ("tiny", "base"):
        return None
    t = time.perf_counter()
    try:
        model = WhisperModel(
            _ensure_stt(fast_name), device="cpu", compute_type="int8",
            cpu_threads=max(1, min(6, int(getattr(cfg, "threads", 6) or 6))))
    except Exception as e:                       # noqa: BLE001
        logerr(f"[STT] быстрая модель «{fast_name}» не поднялась ({e}) — "
               f"остаюсь на основной")
        return None
    log(f"[STT] быстрая модель «{fast_name}» готова за "
        f"{time.perf_counter() - t:.2f} с")
    return model


def make_wake_stt(cfg, primary=None, fast=None) -> WhisperModel | None:
    """Модель для проверки имени после Vosk.

    base на живом имени часто выдаёт «Червис»/«Зарвись» и отвергает
    настоящее обращение, особенно когда рядом играет видео. small уже
    загружена для команд, стоит примерно на 0.3 с дольше, но слышит имя
    заметно надёжнее — её и берём по умолчанию. При сбое возвращаем
    основную модель, чтобы ассистент не остался без проверки.
    """
    name = str(getattr(cfg, "wake_stt_model", "small") or "small").strip()
    fast_name = str(getattr(cfg, "stt_fast_model", "") or "").strip()
    if fast is not None and name.lower() == fast_name.lower():
        log(f"[KWS] верификатор имени: использую быструю модель «{name}»")
        return fast
    if primary is not None and name.lower() == str(
            getattr(cfg, "stt_model", "") or "").lower():
        log(f"[KWS] верификатор имени: использую основную модель "
            f"«{name}»")
        return primary
    t = time.perf_counter()
    try:
        model = WhisperModel(
            _ensure_stt(name), device="cpu", compute_type="int8",
            cpu_threads=max(1, min(4, int(getattr(cfg, "threads", 4) or 4))))
    except Exception as e:                       # noqa: BLE001
        logerr(f"[KWS] верификатор «{name}» не поднялся ({e}) — "
               f"проверка имени пойдёт через основную модель, медленнее")
        return primary
    log(f"[KWS] верификатор имени «{name}» готов за "
        f"{time.perf_counter() - t:.2f} с")
    return model


def make_wake_fast_stt(cfg, primary=None, fast=None) -> WhisperModel | None:
    """Первый быстрый проход проверки имени для soft-режима.

    base ошибается на имени чаще small, но считает в 3–4 раза быстрее и
    хорошо отсекает шум/музыку. Если base не уверен, wait_for_wake доберёт
    звук и повторит проверку через small (make_wake_stt). Так обычное имя
    подтверждается за ~0.3 с, а не запускает сразу small на ~0.6–1.8 с.
    """
    if str(getattr(cfg, "kws_strict", "soft")) != "soft":
        return None
    name = str(getattr(cfg, "wake_fast_model", "base") or "base").strip()
    if not name or name.lower() in ("off", "none"):
        return None
    main_name = str(getattr(cfg, "stt_model", "") or "").strip()
    fast_name = str(getattr(cfg, "stt_fast_model", "") or "").strip()
    if primary is not None and name.lower() == main_name.lower():
        log(f"[KWS] быстрый верификатор имени: основная модель «{name}»")
        return primary
    if fast is not None and name.lower() == fast_name.lower():
        log(f"[KWS] быстрый верификатор имени: быстрая модель «{name}»")
        return fast
    t = time.perf_counter()
    try:
        model = WhisperModel(
            _ensure_stt(name), device="cpu", compute_type="int8",
            cpu_threads=max(1, min(4, int(getattr(cfg, "threads", 4) or 4))))
    except Exception as e:                       # noqa: BLE001
        logerr(f"[KWS] быстрый верификатор «{name}» не поднялся ({e}) — "
               f"первый проход пойдёт через уже загруженную модель")
        return fast or primary
    log(f"[KWS] быстрый верификатор имени «{name}» готов за "
        f"{time.perf_counter() - t:.2f} с")
    return model


# --- Дежурство на слово (KWS) -----------------------------------------------
# Маленькая офлайн-модель Vosk непрерывно слушает речь, но понимает только
# слова-обращения. Пока их нет, whisper вообще не запускается: чужая речь
# не распознаётся и не попадает в лог — ассистент действительно ждёт имени,
# а не «слушает всё». Как только имя прозвучало, включается обычный путь.
KWS_DIR = MODEL_DIR / "vosk-model-small-ru-0.22"
KWS_URL = ("https://alphacephei.com/vosk/models/"
           "vosk-model-small-ru-0.22.zip")


def _ensure_kws() -> str | None:
    """Папка модели KWS; при первом запуске — одна загрузка (~44 МБ)."""
    if (KWS_DIR / "am" / "final.mdl").is_file():
        return str(KWS_DIR)
    if vosk_mod is None:
        return None
    KWS_DIR.parent.mkdir(parents=True, exist_ok=True)
    tmp = KWS_DIR.parent / "vosk-model-small-ru.zip.part"
    log(f"первый запуск: скачиваю модель дежурства на слово в {KWS_DIR} "
        f"(~44 МБ), один раз, дальше оффлайн...")
    try:
        with requests.get(KWS_URL, stream=True, timeout=60) as r:
            r.raise_for_status()
            got = 0
            with tmp.open("wb") as f:
                for chunk in r.iter_content(1024 * 256):
                    f.write(chunk)
                    got += len(chunk)
        with zipfile.ZipFile(tmp) as z:
            z.extractall(KWS_DIR.parent)
    except Exception as e:                          # noqa: BLE001
        logerr(f"[KWS] модель дежурства не скачалась: {e}")
        return None
    finally:
        tmp.unlink(missing_ok=True)
    if not (KWS_DIR / "am" / "final.mdl").is_file():
        logerr("[KWS] в архиве нет модели — дежурство недоступно")
        return None
    log("[KWS] модель дежурства готова")
    return str(KWS_DIR)


def make_kws(cfg):
    """Модель Vosk для дежурства на слово; None — KWS недоступен."""
    if vosk_mod is None or not cfg.wake_words or getattr(cfg, "no_kws", False):
        return None
    path = _ensure_kws()
    if path is None:
        logerr("[KWS] Vosk недоступен: слушаю всё и фильтрую после "
               "распознавания, как раньше")
        return None
    try:
        vosk_mod.SetLogLevel(-1)
        t = time.perf_counter()
        model = vosk_mod.Model(path)
        log(f"[KWS] фразовый споттер готов за {time.perf_counter() - t:.2f} с: "
            f"жду «{', '.join(cfg.wake_words)}», проверка имени "
            f"{getattr(cfg, 'kws_strict', 'soft')}, до обращения речь никуда "
            f"не уходит")
        return model
    except Exception as e:                          # noqa: BLE001
        logerr(f"[KWS] модель не поднялась: {e} — слушаю всё и фильтрую "
               f"после распознавания")
        return None


def kws_heard(model, audio: np.ndarray, cfg) -> bool:
    """Прозвучало ли слово-обращение (локальный Vosk, без whisper).

    Сбой разбора возвращает True: реплика пойдёт по старому пути через
    whisper, чтобы команда не потерялась.
    """
    if model is None or len(audio) == 0:
        return False
    try:
        data = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        rec = _new_kws_recognizer(model, cfg)
        parts: list[str] = []
        step = SAMPLE // 4 * 2                     # куски по 0.25 с, int16
        for i in range(0, len(data), step):
            if rec.AcceptWaveform(data[i:i + step]):
                parts.append(json.loads(rec.Result()).get("text", ""))
            else:
                parts.append(json.loads(rec.PartialResult()).get("partial",
                                                                 ""))
        parts.append(json.loads(rec.FinalResult()).get("text", ""))
        ns = [_wake_norm(w) for w in cfg.wake_words]
        ns = [w for w in ns if w]
        if not ns:
            return True
        return any(_is_wake(word, ns)
                   for text in parts for word in text.split())
    except Exception as e:                          # noqa: BLE001
        logerr(f"[KWS] сбой разбора: {e} — пропускаю реплику как есть")
        return True


def _kws_grammar(cfg) -> str | None:
    """Грамматика Vosk: только обращения + [unk].

    В шуме свободный Vosk слышит «царь без» вместо имени, а
    грамматика с единственным словом заставляет декодер выбрать его.
    """
    words = []
    for w in cfg.wake_words:                 # варианты для проверки, не для грамматики
        n = _wake_norm(w)
        if n and n not in words:
            words.append(n)
    if not words:
        return None
    words.append("[unk]")
    return json.dumps(words, ensure_ascii=False)


def _new_kws_recognizer(model, cfg):
    """KaldiRecognizer с грамматикой обращения; при сбое — свободный."""
    grammar = _kws_grammar(cfg)
    if grammar:
        try:
            return vosk_mod.KaldiRecognizer(model, SAMPLE, grammar)
        except Exception as e:                   # noqa: BLE001
            logerr(f"[KWS] грамматика не поднялась ({e}) — свободный режим")
    return vosk_mod.KaldiRecognizer(model, SAMPLE)


def _spot_words(text: str, names: list[str]) -> bool:
    """Похоже ли слово из потока на обращение.

    Vosk может выдать имя до того, как слово завершилось. Префиксы
    разрешаются только почти полные. Окончательную проверку всё равно
    делает whisper, но здесь уже нет нужды ловить каждое «похоже».
    """
    ns = [_wake_norm(n) for n in names]
    ns = [n for n in ns if n]
    for raw in text.split():
        w = _wake_norm(raw)
        if not w:
            continue
        if _wake_merged(w, ns):
            return True
        for nm in ns:
            if _wake_match(w, nm):
                return True
            if (len(w) >= _WAKE_MIN_LEN and nm.startswith(w)
                    and len(nm) - len(w) <= 2
                    and len(w) >= len(nm) - 2):
                return True
    return False


def _clip_log(text: str, limit: int = 120) -> str:
    """Однострочный обрезанный текст для диагностической строки лога."""
    s = " ".join((text or "").split())
    return s if len(s) <= limit else s[:limit].rstrip() + "…"


# Сравнение слова с именем ассистента. Здесь нет ни одного заранее
# записанного имени: любое имя проходит один и тот же путь.
# Имя берётся только из cfg.wake_words.
_WAKE_MIN_LEN = 3          # короче — только точное совпадение
_WAKE_RATIO_SHORT = 0.80   # имена из 4–5 знаков: допуск меньше
_WAKE_RATIO_LONG = 0.70    # длинные имена: допускаем пару правок STT
# Окончания обычных слов, которые не должны склеиваться с именем:
# «а страус/а страшно» — не обращение «Астра».
_WAKE_NON_NAME_TAILS = (
    "ка", "ко", "ку", "ке", "ки", "ок", "ек", "ик", "сэ", "сы", "си",
    "ем", "ин", "на", "но", "та", "то", "да", "до", "ло", "ли", "во",
    "ва", "ое", "ая", "ый", "ий", "ые", "их", "ым", "им", "ом", "ах",
    "ях", "ую", "юю",
)


def _wake_edit_distance(a: str, b: str) -> int:
    """Расстояние Левенштейна для коротких слов (без внешних библиотек)."""
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _wake_match(word: str, name: str) -> bool:
    """Похоже ли слово на имя ассистента с допуском на ошибку STT.

    Работает для любого имени: точное совпадение, общее начало (STT
    потерял последнюю букву) и ограниченная близость. Короткие имена
    (1–3 знака) принимаются только точно, иначе вокруг слишком много
    обычных слов.
    """
    w = _wake_norm(word)
    n = _wake_norm(name)
    if not w or not n:
        return False
    if w == n:
        return True
    if len(n) < 4 or len(w) < _WAKE_MIN_LEN:
        return False
    if n.startswith(w) and len(w) >= len(n) - 1:
        return True
    # Слово, которое начинается с имени, но имеет короткий/обычный хвост,
    # — это другое слово («астрал», «астральный»), а не слипшееся имя.
    if w.startswith(n):
        tail = w[len(n):]
        if len(tail) < 3 or tail.endswith(_WAKE_NON_NAME_TAILS):
            return False
    # difflib хорошо ловит вставки, но для короткого имени пропускает
    # «страх» как похожее на «Астра». Ограничиваем число правок: одна
    # для коротких имён, две для длинных.
    max_edits = 1 if len(n) <= 5 else 2
    if _wake_edit_distance(w, n) > max_edits:
        return False
    ratio = difflib.SequenceMatcher(None, w, n).ratio()
    threshold = _WAKE_RATIO_SHORT if len(n) <= 5 else _WAKE_RATIO_LONG
    return ratio >= threshold


_WAKE_MERGED_TAIL = 10    # хвост команды в слипшемся слове: «астратитут»


def _wake_merged(word: str, names: list[str]) -> bool:
    """Имя, слипшееся с началом команды: «AstraZitur», «Астратитут».

    Whisper иногда пишет «Астра, ты тут?» одним словом, и проверка по
    целым словам теряла обращение. Принимаем слово, которое начинается
    ровно с имени, если хвост короткий.
    """
    w = _wake_norm(word)
    if len(w) < _WAKE_MIN_LEN:
        return False
    for nm in names:
        nm = _wake_norm(nm)
        if not nm or len(nm) < _WAKE_MIN_LEN:
            continue
        tail = len(w) - len(nm)
        if (3 <= tail <= _WAKE_MERGED_TAIL and w.startswith(nm)
                and not w[len(nm):].endswith(_WAKE_NON_NAME_TAILS)):
            return True
    return False


def _wake_split_like(text: str, names: list[str]) -> bool:
    """Имя, разбитое или слипшееся с командой на несколько слов.

    Whisper регулярно пишет «Астра, ты тут?» как «А стратетут?» или
    «Ас тра, ...». Проверка по одному слову такие варианты теряет:
    «стратетут» уже не похоже на «астра». Склеиваем 2–3 соседних слова и
    принимаем имя, если оно начинается с целого имени. Хвост короче трёх
    букв не считаем командой: иначе «а страус» превратится в обращение.
    """
    tokens = [_wake_norm(t) for t in
              re.findall(r"[^\s,.;:!?—–-]+", text or "")]
    tokens = [t for t in tokens if t]
    ns = [_wake_norm(n) for n in names]
    ns = [n for n in ns if n]
    if len(tokens) < 2 or not ns:
        return False
    for start in range(len(tokens)):
        joined = ""
        for end in range(start, min(len(tokens), start + 3)):
            joined += tokens[end]
            if end == start:
                continue
            for nm in ns:
                if joined == nm:
                    return True
                if end > start + 1 or not joined.startswith(nm):
                    continue
                tail = joined[len(nm):]
                if not (3 <= len(tail) <= _WAKE_MERGED_TAIL):
                    continue
                if tail.endswith(_WAKE_NON_NAME_TAILS):
                    continue
                return True
    return False


def _wake_like(text: str, names: list[str]) -> bool:
    """Есть ли в тексте слово, похожее именно на обращение.

    Единственный источник имени — names (из cfg.wake_words). Никаких
    встроенных вариантов: чужое имя не пройдёт, если ассистента зовут иначе.
    """
    if _wake_split_like(text, names):
        return True
    ns = [_wake_norm(n) for n in names]
    ns = [n for n in ns if n]
    for raw in (text or "").split():
        w = _wake_norm(raw)
        if not w:
            continue
        if any(_wake_match(w, nm) for nm in ns):
            return True
        if _wake_merged(w, ns):
            return True
    return False


def _wake_free_gate(text: str, avg_conf: float, min_conf: float,
                    words: list[tuple[str, float]],
                    names: list[str]) -> str:
    """Решение по свободному (без грамматики) разбору Vosk.

    Возвращает:
      accept     — Vosk уверенно услышал имя, whisper не нужен;
      reject     — Vosk уверенно разобрал другое слово, кандидат ложный;
      ambiguous  — нужен быстрый whisper-проход.

    Грамматика KWS намеренно заставляет Vosk слышать имя почти в любом
    похожем звуке, поэтому её confidence бесполезен. Здесь же используется
    отдельный свободный разбор: он отличает имя от «жарко»/«джинсы»/«джем»,
    не запуская whisper.
    """
    if not (text or "").strip():
        return "ambiguous"
    pairs = [(_wake_norm(raw), float(conf)) for raw, conf in (words or [])
             if _wake_norm(raw)]
    # Уверенность всего разбора может упасть из-за хвоста команды. Если
    # именно слово-имя уверенное, имя можно принимать, не глядя на
    # среднюю уверенность всей фразы.
    if pairs:
        name_conf = max(
            (conf for word, conf in pairs if _wake_like(word, names)),
            default=0.0)
        if name_conf >= 0.55:
            return "accept"
    if _wake_like(text, names) and avg_conf >= 0.55:
        return "accept"

    if not pairs:
        return "ambiguous"
    ns = [_wake_norm(n) for n in names]
    ns = [n for n in ns if n]
    if not ns:
        return "ambiguous"
    best = max(difflib.SequenceMatcher(None, w, nm).ratio()
               for w, _c in pairs for nm in ns)
    # Для уверенного отказа нужен разбор целых слов с высокой
    # уверенностью. Короткие обрывки («царь без») оставляем whisper:
    # именно там он ещё может спасти настоящее имя.
    if (min_conf < 0.72 or avg_conf < 0.78
            or any(len(w) < 4 for w, _c in pairs)):
        # Длинная уверенная фраза без единого похожего на имя слова —
        # почти всегда фоновая речь. Не тратим на неё base/small.
        if (len(pairs) >= 3 and avg_conf >= 0.60 and min_conf >= 0.55
                and best < 0.50):
            return "reject"
        return "ambiguous"
    return "reject" if best < 0.62 else "ambiguous"


def _vosk_free_guess(model, audio: np.ndarray
                     ) -> tuple[str, float, float, list[tuple[str, float]]]:
    """Свободный разбор кандидата Vosk: текст, средняя/мин. уверенность.

    Запускается только когда грамматический Vosk уже нашёл кандидата,
    поэтому это короткий проход по 2–3 с аудио, а не постоянное второе
    распознавание. Обычно занимает 0.1–0.25 с — заметно меньше base/small.
    """
    empty = ("", 0.0, 0.0, [])
    if vosk_mod is None or model is None:
        return empty
    x = np.asarray(audio, dtype=np.float32)
    if x.size == 0:
        return empty
    if x.ndim > 1:
        x = x.mean(axis=1)
    pcm = (np.clip(x, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    try:
        rec = vosk_mod.KaldiRecognizer(model, SAMPLE)
        rec.SetWords(True)
    except Exception as e:                       # noqa: BLE001
        logerr(f"[KWS] свободный разбор Vosk не поднялся: {e}")
        return empty

    texts: list[str] = []
    words: list[tuple[str, float]] = []
    step = max(1, int(SAMPLE * 0.2) * 2)         # 0,2 с, int16

    def take(raw_json: str) -> None:
        try:
            data = json.loads(raw_json or "{}")
        except Exception:                        # noqa: BLE001
            return
        text = str(data.get("text") or "").strip()
        if text:
            texts.append(text)
        for item in data.get("result") or []:
            word = str(item.get("word") or "").strip()
            if word:
                try:
                    words.append((word, float(item.get("conf") or 0.0)))
                except (TypeError, ValueError):
                    pass

    try:
        for i in range(0, len(pcm), step):
            if rec.AcceptWaveform(pcm[i:i + step]):
                take(rec.Result())
        take(rec.FinalResult())
    except Exception as e:                       # noqa: BLE001
        logerr(f"[KWS] свободный разбор Vosk сорвался: {e}")
        return empty
    text = " ".join(texts).strip()
    if not text and words:
        text = " ".join(w for w, _c in words).strip()
    if not words:
        return text, 0.0, 0.0, []
    confs = [c for _w, c in words]
    return text, float(np.mean(confs)), float(np.min(confs)), words


def _wake_hint(cfg) -> str | None:
    """Короткая подсказка для быстрого прохода по хвосту после споттера.

    Нужна только для того, чтобы отличить имя от «имя, время»:
    на коротком/тихом имени small без подсказки слышит «Диабес», а с
    «Астра.» — уверенно имя.

    В проверке кандидата (wait_for_wake) подсказка НЕ используется:
    на фоновой речи она заставляет small выдавать имя даже там,
    где имени нет. Это проверено на hard-negative клипах.
    """
    for w in (getattr(cfg, "wake_words", None) or ()):
        w = str(w).strip()
        if w:
            return w[:1].upper() + w[1:] + "."
    return None


def _whisper_has_wake(model, audio: np.ndarray, cfg,
                      heard: list[str] | None = None) -> bool:
    """Тихая проверка кандидата от Vosk: действительно ли в нём есть имя.

    Грамматика Vosk в шуме иногда выдаёт имя на музыку/чужую речь.
    Проверка всегда идёт без подсказки и без VAD: подсказка с именем
    превращает small в генератор имени на любой фоновой речи (37 ложных
    подтверждений на 55 hard-negative клипах), поэтому её здесь нельзя
    использовать ни при каких условиях.
    heard — сюда складывается распознанный текст только для строки лога.
    """
    if model is None or len(audio) == 0:
        return True
    names = [_wake_norm(w) for w in wake_names(cfg)]
    names = [w for w in names if w]
    if not names:
        return True
    try:
        segments, _info = model.transcribe(
            audio,
            language=None if cfg.lang == "auto" else cfg.lang,
            beam_size=5,
            best_of=5,
            patience=1.0,
            vad_filter=False,
            condition_on_previous_text=False,
            # Без подсказки: на шуме/музыке whisper повторял её как
            # «К тебе обращаются: Астра...» и проверка принимала шум.
            initial_prompt=None,
            hotwords=None,
            temperature=0.0,
            without_timestamps=True,
            no_speech_threshold=0.8,
            log_prob_threshold=-1.0,
            compression_ratio_threshold=2.4,
            suppress_blank=True,
        )
        text = " ".join(_clean_transcript(s.text or "") for s in segments)
        if heard is not None:
            heard.append(text)
    except Exception as e:                       # noqa: BLE001
        logerr(f"[KWS] проверка имени не удалась: {e} — принимаю сигнал")
        return True
    words = [_wake_norm(w) for w in text.split()]
    if any(_is_wake(w, names) for w in words if w):
        return True
    if any(_wake_merged(w, names) for w in words if w):
        return True
    return _wake_like(text, names)


def _fast_wake_text(model, audio: np.ndarray, cfg) -> str:
    """Быстрый проход base по хвосту после споттера.

    Нужен только для того, чтобы отличить имя от «имя, время»:
    если в хвосте нет ничего, кроме имени, не запускаем основную medium-
    модель на 2.5 с, а сразу открываем пятисекундное окно для команды.
    """
    if model is None or len(audio) == 0:
        return ""
    try:
        segments, _info = model.transcribe(
            audio,
            language=None if cfg.lang == "auto" else cfg.lang,
            beam_size=1,
            best_of=1,
            vad_filter=False,
            condition_on_previous_text=False,
            # ПОДСКАЗКИ ОТКЛЮЧЕНЫ ПО ПРОСЬБЕ ПОЛЬЗОВАТЕЛЯ.
            # Чтобы вернуть короткую подсказку с именем, раскомментируйте
            # строку ниже и уберите initial_prompt=None.
            # initial_prompt=_wake_hint(cfg),
            initial_prompt=None,
            hotwords=None,
            temperature=0.0,
            without_timestamps=True,
        )
        return " ".join(_clean_transcript(s.text or "") for s in segments).strip()
    except Exception as e:                       # noqa: BLE001
        logerr(f"[KWS] быстрый проход имени не удался: {e}")
        return ""


def _is_wake_only(text: str, cfg) -> bool:
    """В реплике есть обращение, но после него нет команды."""
    if not text:
        return False
    called, query = split_wake(text, wake_names(cfg))
    if called and not query:
        return True
    # «Астра, ты тут?» whisper иногда пишет одним словом («Астратитут»):
    # считаем это обращением без команды, чтобы не гнать мусор в LLM.
    words = [w for w in re.split(r"\s+", text.strip()) if w]
    return (len(words) == 1
            and _wake_merged(words[0], wake_names(cfg)))


def _is_wake_repetition(text: str, cfg) -> bool:
    """Только повторённое имя без команды — типичная галлюцинация whisper.

    Одно имя — нормальный повторный вызов. Два и больше подряд — почти
    всегда эхо подсказки/шум, а не человек.
    """
    ns = [_wake_norm(w) for w in wake_names(cfg)]
    ns = [n for n in ns if n]
    if not ns:
        return False
    tokens = [_wake_norm(w) for w in
              re.findall(r"[^\s,.;:!?—-]+", text or "")]
    tokens = [w for w in tokens if w]
    if len(tokens) < 2:
        return False
    endings = ("ами", "ями", "ому", "ему", "ого", "его", "ой", "ей",
               "ам", "ям", "ах", "ях", "ом", "ем", "а", "я", "у", "ю",
               "е", "и", "ы", "о")
    for token in tokens:
        if any(_wake_match(token, nm) or _wake_merged(token, [nm])
               for nm in ns):
            continue
        stem_ok = False
        for end in endings:
            if token.endswith(end) and len(token) - len(end) >= _WAKE_MIN_LEN:
                stem = token[:-len(end)]
                if any(_wake_match(stem, nm) for nm in ns):
                    stem_ok = True
                    break
        if not stem_ok:
            return False
    return True


def _consume_force_listen() -> bool:
    global _PULT_FORCE_KWS
    kws_forced = False
    try:
        if FORCE_LISTEN_FILE.is_file():
            FORCE_LISTEN_FILE.unlink(missing_ok=True)
            kws_forced = True
    except OSError:
        return False
    if not kws_forced:
        return False
    # KWS-путь и no-KWS путь различаются, но флаг нужен только
    # KWS-ветке для правильной расшифровки команды.
    _PULT_FORCE_KWS = True
    return True


def _take_pult_force_kws() -> bool:
    global _PULT_FORCE_KWS, _FORCE_AUDIO_PENDING
    v = _PULT_FORCE_KWS
    _PULT_FORCE_KWS = False
    if v:
        # Флаг force уже принят: новый ответ не должен немедленно
        # обрываться тем же кликом.
        FORCE_INTERRUPT.clear()
        _FORCE_AUDIO_PENDING = False
    return v


def _take_force_click() -> bool:
    """Забрать клик, который мог прийти и файлом, и меткой перебивания."""
    global _FORCE_AUDIO_PENDING
    forced = _consume_force_listen()
    if forced:
        _take_pult_force_kws()
        _FORCE_AUDIO_PENDING = False
        return True
    if FORCE_INTERRUPT.is_set():
        FORCE_INTERRUPT.clear()
        _take_pult_force_kws()
        _FORCE_AUDIO_PENDING = False
        return True
    return False


def _force_listen_poll() -> None:
    """Один такт сторожа клика по орбу.

    В дежурстве файл оставляем wait_for_wake — он сам откроет микрофон.
    Во время речи/раздумий будим ответ: глушим плеер и ставим метку, по
    которой поток LLM/TTS завершится, а follow_up начнёт слушать.
    """
    global _FORCE_AUDIO_PENDING
    try:
        if not FORCE_LISTEN_FILE.is_file():
            return
        mode = _CURRENT_MODE
        if MIC_GATE.is_set() or mode in ("thinking", "speaking"):
            if not FORCE_INTERRUPT.is_set():
                FORCE_INTERRUPT.set()
                _FORCE_AUDIO_PENDING = True
                log("[PULT] перебиваю ответ — слушаю без имени")
                try:
                    tts_mod.stop_playback()
                except Exception as e:            # noqa: BLE001
                    logerr(f"[PULT] не смог остановить озвучку: {e}")
            return
        if mode == "listening":
            # Во время записи клик уже ничего не ускоряет; иначе файл
            # сработает после команды и откроет лишнее окно слушания.
            if FORCE_INTERRUPT.is_set():
                return                        # его заберёт follow_up
            FORCE_LISTEN_FILE.unlink(missing_ok=True)
            log("[PULT] клик во время слушания — микрофон уже открыт")
            return
        if mode == "offline":
            FORCE_LISTEN_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _force_listen_watcher() -> None:
    """Фоновый сторож: реагирует на клик, пока MIC_GATE закрыт."""
    while True:
        _force_listen_poll()
        time.sleep(0.08)


# --- текстовый мост из веб-интерфейса (Astra) ---------------------------
# Запрос ждём в ~/.jarvis_text_in.json, ответ кладём в
# ~/.jarvis_text_out.json (по образцу force-listen: файл → вотчер).
# Ответ приходит ТОЛЬКО текстом и не озвучивается: голосовая петля
# отвечает голосом сама, чат — никогда (так настроено в Astra).
TEXT_IN_FILE = Path.home() / ".jarvis_text_in.json"
TEXT_OUT_FILE = Path.home() / ".jarvis_text_out.json"
PROGRESS_FILE = Path.home() / ".jarvis_progress.json"
_BRIDGE_HISTORY: list | None = None
_BRIDGE_CFG = None

# Живой прогресс хода для нового UI: какой инструмент выполняется и
# последние размышления модели. Пишет только текстовый мост, чтобы
# голосовые реплики не смешивались с открытым чатом.
_PROGRESS_LOCK = threading.Lock()
_PROGRESS_ID = ""
_PROGRESS_STATE: dict = {}
_PROGRESS_WRITE_AT = 0.0
_PROGRESS_THINK_MAX = 4000


def _progress_write_locked(force: bool = False) -> None:
    """Атомарно записать прогресс; не чаще ~8 раз в секунду."""
    global _PROGRESS_WRITE_AT
    if not _PROGRESS_ID:
        return
    now = time.monotonic()
    if not force and now - _PROGRESS_WRITE_AT < 0.12:
        return
    _PROGRESS_WRITE_AT = now
    data = {
        "id": _PROGRESS_ID,
        "active": True,
        "phase": _PROGRESS_STATE.get("phase") or "thinking",
        "activity": _PROGRESS_STATE.get("activity") or "думаю",
        "tool": _PROGRESS_STATE.get("tool") or "",
        "tool_args": _PROGRESS_STATE.get("tool_args") or "",
        "thinking": _PROGRESS_STATE.get("thinking") or "",
        "ts": time.time(),
    }
    try:
        tmp = PROGRESS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, PROGRESS_FILE)
        try:
            os.chmod(PROGRESS_FILE, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def progress_begin(req_id: str, text: str = "") -> None:
    """Начать показывать прогресс для конкретного запроса чата."""
    global _PROGRESS_ID, _PROGRESS_STATE, _PROGRESS_WRITE_AT
    if not req_id:
        return
    with _PROGRESS_LOCK:
        _PROGRESS_ID = req_id
        _PROGRESS_STATE = {
            "phase": "thinking",
            "activity": "думаю над ответом",
            "tool": "",
            "tool_args": "",
            "thinking": "",
            "text": (text or "")[:300],
        }
        _PROGRESS_WRITE_AT = 0.0
        _progress_write_locked(force=True)


def progress_update(*, phase: str | None = None, activity: str | None = None,
                    tool: str | None = None, tool_args: str | None = None,
                    thinking_delta: str | None = None,
                    thinking: str | None = None,
                    force: bool = False) -> None:
    """Обновить фазу/инструмент/размышления текущего хода."""
    if not _PROGRESS_ID:
        return
    with _PROGRESS_LOCK:
        if not _PROGRESS_ID:
            return
        if phase is not None:
            _PROGRESS_STATE["phase"] = phase
        if activity is not None:
            _PROGRESS_STATE["activity"] = str(activity)[:160]
        if tool is not None:
            _PROGRESS_STATE["tool"] = str(tool)[:80]
        if tool_args is not None:
            raw = str(tool_args or "")
            try:
                raw = jarvis_guard.redact(raw)
            except Exception:                    # noqa: BLE001
                pass
            _PROGRESS_STATE["tool_args"] = " ".join(raw.split())[:220]
        if thinking is not None:
            _PROGRESS_STATE["thinking"] = str(thinking)[-_PROGRESS_THINK_MAX:]
        if thinking_delta:
            buf = (_PROGRESS_STATE.get("thinking") or "") + str(thinking_delta)
            _PROGRESS_STATE["thinking"] = buf[-_PROGRESS_THINK_MAX:]
        _progress_write_locked(force=force)


def progress_finish(req_id: str = "") -> None:
    """Закончить прогресс и убрать файл, чтобы UI не показал хвост."""
    global _PROGRESS_ID, _PROGRESS_STATE
    with _PROGRESS_LOCK:
        if req_id and _PROGRESS_ID and _PROGRESS_ID != req_id:
            return
        _PROGRESS_ID = ""
        _PROGRESS_STATE = {}
        try:
            PROGRESS_FILE.unlink(missing_ok=True)
        except OSError:
            pass


def bridge_register(history: list, cfg) -> None:
    """Отдать history/cfg главного цикла текстовому мосту (Astra)."""
    global _BRIDGE_HISTORY, _BRIDGE_CFG
    _BRIDGE_HISTORY = history
    _BRIDGE_CFG = cfg


def _bridge_reply(req_id: str, reply: str, code: int, error: str = "") -> None:
    out = {"id": req_id, "reply": reply, "code": code,
           "error": error, "ts": time.time()}
    tmp = TEXT_OUT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, TEXT_OUT_FILE)


def _bridge_poll() -> None:
    try:
        if not TEXT_IN_FILE.is_file():
            return
        raw = TEXT_IN_FILE.read_text(encoding="utf-8")
        TEXT_IN_FILE.unlink(missing_ok=True)
    except OSError:
        return
    try:
        req = json.loads(raw)
    except Exception:                              # noqa: BLE001
        return
    req_id = str(req.get("id") or "")
    text = str(req.get("text") or "").strip()
    progress_id = str(req.get("progress_id") or req_id)
    if not text:
        _bridge_reply(req_id, "", 0, "empty")
        return
    if _BRIDGE_HISTORY is None or _BRIDGE_CFG is None:
        _bridge_reply(req_id, "", 0, "offline")
        return
    history, cfg = _BRIDGE_HISTORY, _BRIDGE_CFG
    mode_before = _CURRENT_MODE
    last_before = history[-1] if history else None
    log(f"[BRIDGE] запрос из чата: {text[:120]}")
    progress_begin(progress_id, text)
    try:
        try:
            code = _respond(text, history, cfg, speak=False)
        except Exception as e:                     # noqa: BLE001
            if _CURRENT_MODE == "thinking":
                state_set(mode_before if mode_before in ("waiting", "listening")
                          else "waiting")
            logerr(f"[BRIDGE] ошибка ответа: {e}")
            detail = jarvis_guard.redact(" ".join(str(e).split()))
            if len(detail) > 300:
                detail = detail[:300].rstrip() + "…"
            _bridge_reply(req_id, "", 0, detail or "error")
            return
        # speak=False не возвращает режим в конце хода — иначе чип навсегда
        # останется «думаю» до следующей голосовой реплики.
        if _CURRENT_MODE == "thinking":
            state_set(mode_before if mode_before in ("waiting", "listening")
                      else "waiting")
        # Новая реплика — новый объект в хвосте истории (даже если текст
        # совпадает с прошлым ответом): сверяем по ссылке, а не по тексту.
        reply = ""
        last_after = history[-1] if history else None
        if (last_after is not None and last_after is not last_before
                and last_after.get("role") == "assistant"):
            reply = str(last_after.get("content") or "")
        log(f"[BRIDGE] код={code} ответ={reply[:120] or '—'}")
        _bridge_reply(req_id, reply, code)
    finally:
        progress_finish(progress_id)


def _bridge_watcher() -> None:
    """Фоновый сторож текстовых запросов из Astra (ждёт → отвечает)."""
    while True:
        _bridge_poll()
        time.sleep(0.2)


# --- Голосовой barge-in ----------------------------------------------------
def _barge_stop_text(text: str, names: list[str] | None = None) -> bool:
    """Точная короткая команда «стоп» из Vosk, не любое слово в ответе."""
    norm = re.sub(r"[^\w\s-]", " ", (text or "").lower().replace("ё", "е"))
    words = [w for w in norm.replace("-", " ").split() if w]
    if not words or len(words) > 3:
        return False
    allowed = {"стоп", "stop", "пожалуйста", "сэр"}
    allowed |= {_wake_norm(n) for n in (names or ()) if _wake_norm(n)}
    return words[0] in ("стоп", "stop") and all(
        w in allowed or _wake_norm(w) in allowed for w in words)


def _barge_confidence(payload: dict) -> float:
    """Уверенность Vosk именно в слове «стоп», если она есть в результате."""
    best = 0.0
    for item in payload.get("result") or []:
        if not isinstance(item, dict):
            continue
        word = re.sub(r"[^\w-]", "", str(item.get("word") or "").lower())
        if word.replace("-", "") not in ("стоп", "stop"):
            continue
        try:
            best = max(best, float(item.get("conf") or 0.0))
        except (TypeError, ValueError):
            pass
    return best


def _barge_verify(audio: np.ndarray, names: list[str] | None = None) -> bool:
    """Второй, более точный проход по кандидату «стоп».

    Vosk с маленькой грамматикой иногда выдаёт «стоп» на эхе собственной
    озвучки. Whisper на том же AEC-буфере различает реальное слово и
    «Слушаю вас, сэр»; это стоит долей секунды, зато не перебивает ответ
    без команды.
    """
    model = BARGE_STT
    if model is None:
        return False
    try:
        segments, _info = model.transcribe(
            audio, language="ru", beam_size=1, vad_filter=False,
            condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segments).strip()
        log(f"[BARGE] проверка кандидата: «{_clip_log(text)}»")
        return _barge_stop_text(text, names)
    except Exception as e:                       # noqa: BLE001
        logerr(f"[BARGE] проверка не удалась: {e}")
        return False


def _barge_put(block: np.ndarray) -> None:
    """Передать блок AEC-микрофона детектору, не трогая основной queue."""
    q = BARGE_Q
    if q is None:
        return
    try:
        q.put_nowait(np.asarray(block, dtype=np.float32).copy())
    except queue.Full:
        try:
            q.get_nowait()
            q.put_nowait(np.asarray(block, dtype=np.float32).copy())
        except (queue.Empty, queue.Full):
            pass


def _voice_barge_loop(q: queue.Queue, cfg, stop: threading.Event) -> None:
    """Слушать AEC-поток во время TTS и ловить только слово «стоп»."""
    model = BARGE_MODEL
    if model is None or vosk_mod is None:
        return
    try:
        grammar = json.dumps([*_BARGE_WORDS, "[unk]"], ensure_ascii=False)
        rec = vosk_mod.KaldiRecognizer(model, SAMPLE, grammar)
        rec.SetWords(True)        # нужен conf слова, иначе финал без цифр
    except Exception as e:                   # noqa: BLE001
        logerr(f"[BARGE] Vosk не поднялся: {e}")
        return
    buf = bytearray()
    keep = int(1.4 * SAMPLE) * 2
    last_reject = 0.0
    candidate_at = 0.0
    last_verify = 0.0
    while not stop.is_set():
        try:
            block = q.get(timeout=0.20)
        except queue.Empty:
            continue
        if block is None:                   # _stop_voice_barge будит очередь
            break
        mono = np.asarray(block, dtype=np.float32)
        if mono.ndim > 1:
            mono = mono.mean(axis=1)
        raw = (np.clip(mono, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        buf += raw
        if len(buf) > keep * 2:
            del buf[:len(buf) - keep * 2]
        final = rec.AcceptWaveform(raw)
        if final:
            payload = json.loads(rec.Result())
            text = payload.get("text", "")
            conf = _barge_confidence(payload)
        else:
            payload = json.loads(rec.PartialResult())
            text = payload.get("partial", "")
            conf = 0.0
        if not _barge_stop_text(text):
            candidate_at = 0.0
            continue
        now = time.monotonic()
        if not candidate_at:
            candidate_at = now
            if not final:
                if now - last_reject > 1.0:
                    last_reject = now
                    log(f"[BARGE] кандидат «{_clip_log(text)}» "
                        f"(частичное, conf={conf:.2f})")
                continue
        # Частичный результат Vosk часто мелькает на эхе собственного
        # голоса. Ждём хотя бы 0.2 с кандидата, затем проверяем его более
        # точной моделью; финальный результат проверяем сразу.
        if not final and now - candidate_at < 0.20:
            continue
        if now - last_verify < 0.30:
            continue
        audio = (np.frombuffer(bytes(buf), dtype=np.int16)
                 .astype(np.float32) / 32768.0)
        if len(audio) < SAMPLE // 8:
            candidate_at = 0.0
            continue
        try:
            if not _recent_speech(audio, window_s=0.8):
                candidate_at = 0.0
                continue
        except Exception:                     # noqa: BLE001
            pass
        last_verify = now
        window = audio[-int(1.4 * SAMPLE):]
        ok = (_barge_verify(window, wake_names(cfg))
              if BARGE_STT is not None
              else bool(final and conf >= 0.60))
        if not ok:
            candidate_at = 0.0
            if now - last_reject > 1.0:
                last_reject = now
                log(f"[BARGE] кандидат отклонён проверкой "
                    f"«{_clip_log(text)}» conf={conf:.2f}")
            continue
        level = db_level(window[-int(0.8 * SAMPLE):])
        log(f"[BARGE] услышал «стоп» во время ответа — перебиваю "
            f"(conf={conf:.2f}, уровень {level:.1f} dB)")
        _diag_incr("barge_voice", cfg)
        global _FORCE_AUDIO_PENDING
        FORCE_INTERRUPT.set()
        _FORCE_AUDIO_PENDING = True
        try:
            tts_mod.stop_playback()
        except Exception as e:                # noqa: BLE001
            logerr(f"[BARGE] не смог остановить озвучку: {e}")
        return


def _start_voice_barge(cfg) -> bool:
    global BARGE_Q, _BARGE_THREAD, _BARGE_STOP, _BARGE_DEPTH
    if (not getattr(cfg, "barge", True) or not BARGE_AVAILABLE
            or BARGE_MODEL is None):
        return False
    with _BARGE_LOCK:
        if _BARGE_THREAD is not None and _BARGE_THREAD.is_alive():
            _BARGE_DEPTH += 1
            return True
        # Событие своё у каждого потока: старый детектор, если не успел
        # завершиться, не «оживёт» при следующем старте.
        stop = threading.Event()
        q: queue.Queue = queue.Queue(maxsize=240)
        _BARGE_STOP = stop
        _BARGE_DEPTH = 1
        BARGE_Q = q
        _BARGE_THREAD = threading.Thread(
            target=_voice_barge_loop, args=(q, cfg, stop), daemon=True,
            name="jarvis-voice-barge")
        _BARGE_THREAD.start()
        return True


def _stop_voice_barge() -> None:
    global BARGE_Q, _BARGE_THREAD, _BARGE_DEPTH
    with _BARGE_LOCK:
        if _BARGE_DEPTH <= 0:
            return
        _BARGE_DEPTH -= 1
        if _BARGE_DEPTH:
            return
        event = _BARGE_STOP
        event.set()
        q, BARGE_Q = BARGE_Q, None
        thread, _BARGE_THREAD = _BARGE_THREAD, None
        if q is not None:
            try:
                q.put_nowait(None)
            except queue.Full:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.3)


_WAKE_GATE_CACHE: dict[str, object] = {}
_WAKE_GATE_FAILED: set[str] = set()


def _wake_gate_for(cfg):
    """Лениво загрузить NumPy-детектор имени, если задан --wake-model.

    Это экспериментальный слой: пока модели нет, поведение ассистента
    полностью прежнее. Ошибка загрузки не должна ронять дежурство.
    """
    raw = str(getattr(cfg, "wake_model", "") or "").strip()
    if not raw:
        return None
    if raw in _WAKE_GATE_CACHE:
        return _WAKE_GATE_CACHE[raw]
    if raw in _WAKE_GATE_FAILED:
        return None
    try:
        import jarvis_wake_model as wm
        gate = wm.load_model(raw)
        _WAKE_GATE_CACHE[raw] = gate
        log(f"[WAKE] бинарный детектор имени: {gate.describe()}")
        return gate
    except Exception as e:                       # noqa: BLE001
        _WAKE_GATE_FAILED.add(raw)
        logerr(f"[WAKE] детектор «{raw}» не загрузился ({e}) — "
               f"остаюсь на Vosk/whisper")
        return None


def wait_for_wake(model, q: queue.Queue, rate: int, cfg,
                  wake_stt=None, wake_stt_fallback=None,
                  history: list[dict] | None = None,
                  wake_gate=None, wake_stt_deep=None) -> np.ndarray:
    """Фразовый споттер: дежурит на живом потоке и ждёт слово-обращение.

    Пока имени нет, речь никуда не идёт: ни в whisper, ни в лог. Срабатывает
    на частичном результате Vosk, сразу переводит орб в listening, а затем
    проверяет кандидата каскадом: свободный Vosk (быстро и уверенно) →
    base-whisper (быстрый первый проход) → small (точный добор) → основная
    модель (последний шанс на тихой/невнятной речи). Возвращает хвост звука
    перед срабатыванием — начало фразы команды не теряется.
    """
    rec = _new_kws_recognizer(model, cfg)
    if wake_gate is None:
        wake_gate = _wake_gate_for(cfg)
    keep_n = int(2.5 * SAMPLE)              # хвост для команды и проверки имени
    buf = bytearray()
    levels: deque[float] = deque(maxlen=25)  # ~1 с блоков, для порога VAD
    last_check = 0.0
    started = time.monotonic()

    def pull_more(seconds: float) -> np.ndarray:
        """Добрать ещё немного звука, не теряя уже накопленный хвост.

        Vosk часто срабатывает на частичном «джар…», когда последний слог
        имени ещё не пришёл. Без добора base/small слышат обрывок и
        отвергают настоящее обращение. Ждём максимум `seconds`, но не
        блокируемся дольше: если очередь пуста, просто отдаём что есть.
        """
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            _raise_if_live_reload(cfg)
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                block = q.get(timeout=left)
            except queue.Empty:
                break
            mono = np.asarray(block, dtype=np.float32)
            if mono.ndim > 1:
                mono = mono.mean(axis=1)
            levels.append(db_level(mono))
            pcm = resample(mono, rate)
            raw = (np.clip(pcm, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
            buf.extend(raw)
            if len(buf) > keep_n * 2:
                del buf[:len(buf) - keep_n * 2]
        return (np.frombuffer(bytes(buf), dtype=np.int16)
                .astype(np.float32) / 32768.0)
    while True:
        _raise_if_live_reload(cfg)
        # Принудительный запуск слушания от пульта: перехватываем по клику.
        if _consume_force_listen():
            try:
                flush_queue(q)
            except Exception:                 # noqa: BLE001
                pass
            buf.clear()
            rec.Reset()
            log("  [PULT] слушание принудительно включено без обращения")
            state_set("listening")
            return np.zeros(0, dtype=np.float32)
        # Таймер срабатывает и в дежурстве: озвучиваем, чистим накопленное
        # эхо и продолжаем ждать имя.
        if _announce_due_timers(cfg, history):
            try:
                flush_queue(q)
            except Exception:                 # noqa: BLE001
                pass
            buf.clear()
            rec.Reset()
            started = time.monotonic()
            state_set("waiting")
            continue
        try:
            block = q.get(timeout=0.5)
        except queue.Empty:
            _raise_if_live_reload(cfg)
            continue
        mono = np.asarray(block, dtype=np.float32)
        if mono.ndim > 1:
            mono = mono.mean(axis=1)
        if MIC_GATE.is_set():                # звучит своя озвучка — не слушаем
            buf.clear()
            rec.Reset()
            continue
        levels.append(db_level(mono))
        pcm = resample(mono, rate)
        raw = (np.clip(pcm, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        buf += raw
        if len(buf) > keep_n * 2:
            del buf[:len(buf) - keep_n * 2]
        if rec.AcceptWaveform(raw):
            text = json.loads(rec.Result()).get("text", "")
            rec.Reset()
        else:
            text = json.loads(rec.PartialResult()).get("partial", "")
        if text and _spot_words(text, wake_names(cfg)):
            # Даём имени договориться: одномоментный partial «джар…»
            # часто содержит только начало слова.
            audio = pull_more(0.22)
            # Случайный шум/музыка тоже иногда даёт «джарвис» в Vosk;
            # нужна настоящая речь по Silero VAD, иначе кандидат не принимаем.
            if not (len(audio) > 0 and _recent_speech(
                    audio, window_s=len(audio) / SAMPLE)):
                _diag_incr("wake_rejected", cfg)
                buf.clear()
                rec.Reset()
                continue
            strict = getattr(cfg, "kws_strict", "soft")
            t_check = time.perf_counter()
            ok = False
            model_accept = False
            model_reject = False
            if wake_gate is not None:
                try:
                    tm0 = time.perf_counter()
                    model_score = float(wake_gate.score(audio))
                    _diag_metric("wake_model_ms",
                                 (time.perf_counter() - tm0) * 1000.0,
                                 cfg, {"score": round(model_score, 4)})
                    wake_thr = float(getattr(wake_gate, "threshold", 0.5))
                    wake_rej = float(getattr(wake_gate, "reject_below",
                                           max(0.02, wake_thr - 0.18)))
                    if model_score >= wake_thr:
                        model_accept = True
                        log(f"[WAKE] детектор имени: {model_score:.3f} "
                            f">= {wake_thr:.3f} — принимаю")
                    elif model_score <= wake_rej:
                        model_reject = True
                        log(f"[WAKE] детектор имени: {model_score:.3f} "
                            f"<= {wake_rej:.3f} — не имя")
                    else:
                        log(f"[WAKE] детектор имени: {model_score:.3f} — "
                            f"серая зона, проверяю whisper")
                except Exception as e:           # noqa: BLE001
                    logerr(f"[WAKE] детектор имени сбоит ({e}) — "
                           f"возвращаюсь к Vosk/whisper")
                    wake_gate = None
            if model_reject:
                state_set("waiting")
                _diag_incr("wake_rejected", cfg)
                buf.clear()
                rec.Reset()
                continue
            if model_accept:
                state_set("listening")
                _diag_incr("wake_model_accept", cfg)
                ok = True
            elif wake_stt is not None and strict != "off":
                now = time.monotonic()
                if now - last_check < 0.8:
                    buf.clear()
                    rec.Reset()
                    continue
                last_check = now
                t_check = time.perf_counter()
                heard: list[str] = []
                ok = False

                # 1) Бесплатный и самый быстрый проход: свободный Vosk.
                # Грамматика KWS специально «слышит» имя в похожих звуках,
                # поэтому её confidence ничего не значит. Свободный разбор
                # без грамматики различает имя и «жарко/джинсы/джем».
                # Если он уверен, whisper вообще не запускаем.
                free_text = ""
                free_avg = free_min = 0.0
                free_words: list[tuple[str, float]] = []
                gate = "ambiguous"
                if strict == "soft":
                    free_text, free_avg, free_min, free_words = (
                        _vosk_free_guess(model, audio))
                    gate = _wake_free_gate(
                        free_text, free_avg, free_min, free_words,
                        wake_names(cfg))
                if gate == "accept":
                    state_set("listening")
                    heard.append(free_text)
                    ok = True
                    log(f"[KWS] Vosk свободно услышал "
                        f"«{_clip_log(free_text, 80)}» "
                        f"(уверенность {free_avg:.2f}) — whisper не нужен")
                elif (gate == "reject"
                      and not (strict == "soft"
                               and len(free_text.split()) <= 2)):
                    # Уверенно разобрано другое слово: не тратим 0.3–1.2 с
                    # на base/small и не принимаем ложного кандидата.
                    # Но на одном коротком слове свободный Vosk иногда
                    # уверенно пишет искажённое имя:
                    # для soft-режима такой отказ слишком дорог, поэтому
                    # однословный кандидат всё же проверяет whisper.
                    state_set("waiting")
                    _diag_incr("wake_rejected", cfg)
                    # Не пишем сюда свободный текст: это может быть чужая
                    # речь, а дежурство обещает не логировать её без имени.
                    log(f"[KWS] свободный Vosk уверенно разобрал не имя "
                        f"(уверенность {free_avg:.2f}) — whisper не нужен")
                    buf.clear()
                    rec.Reset()
                    continue
                else:
                    if gate == "reject":
                        log("[KWS] короткий свободный разбор не имя — "
                            "всё равно проверяю whisper")
                    # 2) Неуверенно — быстрый base. Он в 3–4 раза быстрее
                    # small и хорошо отсекает шум; 3) если base не разобрал
                    # имя, wait_for_wake доберёт 0.3 с и ещё раз позовёт
                    # small — тоже без подсказки.
                    state_set("listening")
                    prep_audio = prepare_for_stt(audio)
                    ok = _whisper_has_wake(wake_stt, prep_audio, cfg, heard)
                    # base часто пишет имя как «Червис»/«Зарвись»; строгая
                    # проверка такое не принимает, но soft-форма имени —
                    # принимает. Это дешевле, чем добор + small.
                    if (not ok and strict == "soft" and heard
                            and _wake_like(heard[0], cfg.wake_words)
                            and _recent_speech(
                                audio, window_s=len(audio) / SAMPLE)):
                        ok = True
                        log(f"[KWS] base: «{_clip_log(heard[0], 80)}» — "
                            f"похоже на имя, принимаю (soft)")
                    if not ok:
                        # Vosk часто срабатывает на частичном результате,
                        # когда последний слог имени ещё не пришёл.
                        audio = pull_more(0.30)
                        prep_audio = prepare_for_stt(audio)
                        heard2: list[str] = []
                        retry_stt = (wake_stt_fallback
                                     if wake_stt_fallback is not None
                                     and wake_stt_fallback is not wake_stt
                                     else wake_stt)
                        # Второй проход — только без подсказки. Подсказка
                        # подсказка с именем заставляла small выдавать имя на
                        # фоновой речи (37 из 55 hard-negative клипов),
                        # поэтому лучше пропустить тихое имя, чем
                        # проснуться от видео.
                        ok = _whisper_has_wake(
                            retry_stt, prep_audio, cfg, heard2)
                        if heard2:
                            heard = heard2
                        if ok:
                            via = ("" if retry_stt is wake_stt else
                                   f" ({getattr(cfg, 'stt_fast_model', 'small')})")
                            wh2 = heard2[0] if heard2 else ""
                            extra = (f": «{_clip_log(wh2, 80)}»"
                                     if wh2 else "")
                            log(f"[KWS] имя подтверждено после добора "
                                f"0.3 с{via}{extra}")
                        # Если быстрый и точный верификаторы не справились,
                        # пробуем основную модель. Она заметно лучше
                        # разбирает тихое имя и не получает подсказку,
                        # поэтому ложных пробуждений не добавляет. Это
                        # последний шанс: после него кандидат отвергается.
                        if (not ok and wake_stt_deep is not None
                                and wake_stt_deep is not wake_stt
                                and wake_stt_deep is not retry_stt):
                            audio = pull_more(0.25)
                            prep_audio = prepare_for_stt(audio)
                            heard3: list[str] = []
                            ok = _whisper_has_wake(
                                wake_stt_deep, prep_audio, cfg, heard3)
                            if heard3:
                                heard = heard3
                            if ok:
                                wh3 = heard3[0] if heard3 else ""
                                extra = (f": «{_clip_log(wh3, 80)}»"
                                         if wh3 else "")
                                log(f"[KWS] имя подтверждено основной "
                                    f"моделью{extra}")
                        now = time.monotonic()
                # Мягкий режим: если Vosk услышал обращение, а whisper
                # разобрал имя в «жарегас», принимаем речь по Silero VAD.
                # Первые 0.8 с после ответа проверяем строго — там бывает эхо.
                if (not ok and strict == "soft"
                        and now - started >= 0.8
                        # Soft-вариант small принимаем только если
                        # свободный Vosk тоже расслышал что-то похожее
                        # на имя. Иначе это фоновая речь, а не тихое
                        # обращение.
                        and _wake_like(free_text, cfg.wake_words)):
                    wh_text = heard[0] if heard else ""
                    accepted = False
                    if _wake_like(wh_text, cfg.wake_words):
                        accepted = _recent_speech(
                            audio, window_s=len(audio) / SAMPLE)
                        if accepted:
                            wh = _clip_log(wh_text)
                            log(f"[KWS] whisper: «{wh}» — похоже на имя, "
                                f"слышна речь; принимаю (soft)")
                    # Раньше здесь принимали любой Vosk-кандидат, если VAD
                    # слышал речь. На видео/музыке это давало ложные
                    # срабатывания: Vosk «слышал» имя, whisper — нет, а
                    # ассистент всё равно просыпался. Теперь soft лишь
                    # снижает порог сходства, но имя должно быть в тексте.
                    if accepted:
                        ok = True
                if not ok:
                    state_set("waiting")
                    _diag_incr("wake_rejected", cfg)
                    cand = _clip_log(text, 80)
                    wh = _clip_log(heard[0] if heard else "")
                    extra = f" (whisper: «{wh}»)" if wh else ""
                    log(f"[KWS] кандидат «{cand}»{extra} не подтверждён — "
                        f"слушаю дальше")
                    buf.clear()
                    rec.Reset()
                    continue
                confirm_ms = (time.perf_counter() - t_check) * 1000.0
                _diag_incr("wake_accepted", cfg)
                _diag_metric("wake_confirm_ms", confirm_ms, cfg,
                             {"strict": strict})
                log(f"[KWS] имя подтверждено за "
                    f"{time.perf_counter() - t_check:.2f} с")
            else:
                # Проверка отключена — Vosk уже дал имя, откликаемся сразу.
                state_set("listening")
                _diag_incr("wake_accepted", cfg)
                _diag_metric("wake_confirm_ms",
                             (time.perf_counter() - t_check) * 1000.0, cfg,
                             {"strict": "off"})
            if levels:
                # min() слишком оптимистичен: тихий провал перед музыкой
                # занижает фон и запись потом не видит тишину.
                cfg.noise_db = max(-60.0,
                                   float(np.percentile(list(levels), 20)))
            return audio


def record_command(q: queue.Queue, rate: int, cfg,
                   tail: np.ndarray | None = None,
                   wait_s: float | None = None) -> np.ndarray | None:
    """Записать реплику после срабатывания споттера (VAD по энергии).

    tail — звук до срабатывания, чтобы не отрезать начало фразы.
    wait_s — сколько ждать речь (для вопроса без имени), None — конец
    определяет только тишина. Возвращает None, если речи так и не было.
    """
    bs = cfg.block_ms / 1000
    frames: list[np.ndarray] = []
    if tail is not None and len(tail):
        frames.append(np.asarray(tail, dtype=np.float32))
    noise_db = -50.0 if cfg.noise_db is None else cfg.noise_db
    noise_db = max(-60.0, noise_db)          # цифровая тишина не -180 дБ
    thr_on = _vad_threshold(noise_db, cfg)
    thr_off = thr_on - 6.0
    state = "speech" if frames else "wait"
    voiced_s = sum(len(f) for f in frames) / SAMPLE   # имя от споттера уже есть
    total_s = voiced_s                                 # жёсткий предел записи
    silence_s = 0.0
    # Окно Silero — около секунды, а не 1.5: иначе проверка «речь ещё идёт»
    # видит старое слово и ждёт лишние полсекунды после паузы.
    vad_keep = max(0.75, float(getattr(cfg, "vad_silence", 0.4)) + 0.35)
    vad_buf = (np.concatenate(frames)[-int(vad_keep * SAMPLE):] if frames
               else np.zeros(0, dtype=np.float32))
    vad_check_s = 0.0
    vad_silence_s = 0.0
    started = time.time()
    while True:
        if (state == "wait" and wait_s is not None
                and time.time() - started > wait_s):
            return None
        try:
            block = q.get(timeout=0.5)
        except queue.Empty:
            continue
        mono = np.asarray(block, dtype=np.float32)
        if mono.ndim > 1:
            mono = mono.mean(axis=1)
        lvl = db_level(mono)
        pcm = resample(mono, rate)
        if state == "wait":
            if lvl > thr_on:
                state = "speech"
                frames.append(pcm)
                voiced_s = len(pcm) / SAMPLE
                total_s = voiced_s
                vad_buf = pcm[-int(vad_keep * SAMPLE):]
                vad_check_s = len(pcm) / SAMPLE
            continue
        frames.append(pcm)
        total_s += len(pcm) / SAMPLE
        vad_buf = np.concatenate((vad_buf, pcm))[-int(vad_keep * SAMPLE):]
        vad_check_s += len(pcm) / SAMPLE
        if lvl > thr_off:
            voiced_s += len(pcm) / SAMPLE
            silence_s = 0.0
        else:
            silence_s += bs
        if silence_s >= cfg.silence and voiced_s >= min(cfg.min_speech, 0.3):
            return _finish(frames, SAMPLE)
        # Музыка/шум держат энергию выше порога, поэтому конец команды
        # дополнительно проверяем по Silero VAD раз в 0.2 с.
        if vad_check_s >= 0.2 and voiced_s >= min(cfg.min_speech, 0.3):
            vad_check_s = 0.0
            if _recent_speech(vad_buf):
                vad_silence_s = 0.0
            else:
                vad_silence_s += 0.2
            if vad_silence_s >= float(getattr(cfg, "vad_silence", 0.4)):
                return _finish(frames, SAMPLE)
        if total_s >= cfg.max_record:
            return _finish(frames, SAMPLE)


_STT_HINT_WORDS = frozenset((
    "погода", "громкость", "музыка", "видео", "пауза", "продолжи",
    "следующий", "предыдущий", "таймер", "будильник", "скриншот",
    "калькулятор",
))


def _is_hint_list(text: str) -> bool:
    """Похоже ли на галлюцинацию из списка подсказок, а не на команду."""
    words = set(re.findall(r"[а-яё]+", (text or "").lower()))
    return len(words & _STT_HINT_WORDS) >= 4


_STT_BAD_PHRASES = (
    "продолжение следует",
    "субтитры сделал",
    "субтитры создавал",
    "спасибо за просмотр",
    "подписывайтесь на канал",
    "редактор субтитров",
    "корректор",
    "продолжение в следующей серии",
)


def _strip_format_chars(text: str) -> str:
    """Убрать невидимые форматные символы (bidi-метки, zero-width).

    Whisper тащит их из подсказок: заголовок окна вида «\u2068Имя Фамилия\u2069»
    попадал и в hotwords, и в распознанный текст — в логе выглядело как
    «‎⁨Ашмарин Артем⁩».
    """
    # Cf — bidi-метки и zero-width; отдельно — невидимые «заполнители»
    # (Hangul fillers, braille blank), которыми маскируют текст в заголовках.
    invisible = {"\u115f", "\u1160", "\u3164", "\uffa0", "\u2800"}
    out: list[str] = []
    for ch in (text or ""):
        if unicodedata.category(ch) == "Cf" or ch in invisible:
            continue
        if "\ufe00" <= ch <= "\ufe0f" or "\U000e0100" <= ch <= "\U000e01ef":
            continue                       # селекторы начертания
        out.append(ch)
    return "".join(out)


def _clean_transcript(text: str) -> str:
    """Убрать пробелы и типовые галлюцинации whisper на тишине/шуме."""
    text = _strip_format_chars(text)
    text = re.sub(r"\s+", " ", text).strip()
    if _is_hint_list(text):
        return ""
    # Whisper иногда на тишине выдаёт список примеров/подсказок в кавычках:
    # «Поставь на паузу», «Продолжи». В живой команде такого быть не должно.
    if len(re.findall(r"«[^»]{1,120}»", text)) >= 2:
        return ""
    low = text.lower().strip(" .,!?:;—-")
    for bad in _STT_BAD_PHRASES:
        if low == bad or low.startswith(bad) or (
                len(low) > len(bad) + 10 and low.endswith(bad)):
            return ""
    return text


# Small-модель часто путает «тебя/тебе» именно в вопросе об имени.
# Правим только устойчивые сочетания, не трогая остальную речь.
_STT_PHRASE_FIXES = (
    (re.compile(r"\bкак\s+тебе\s+зовут\b", re.IGNORECASE),
     "как тебя зовут"),
    (re.compile(r"\bкак\s+(?:тебя|тебе)\s+завут\b", re.IGNORECASE),
     "как тебя зовут"),
    (re.compile(r"\bкак\s+твое\s+имя\b", re.IGNORECASE),
     "как твоё имя"),
)


def _fix_common_phrases(text: str) -> str:
    """Поправить частые ошибки распознавания, сохранив регистр начала."""
    if not text:
        return text
    for pattern, fixed in _STT_PHRASE_FIXES:
        def repl(m, fixed=fixed):
            src = m.group(0)
            if src[:1].isupper():
                fixed = fixed[:1].upper() + fixed[1:]
            return fixed
        text = pattern.sub(repl, text)
    return text


# Таймеры — единственное место, где ошибка STT в единице времени меняет
# действие, а не просто портит текст. Small иногда слышит «30 секунд» как
# «30 год» (особенно если в hotwords из окон попал год). Если видим такую
# фразу, быстрый проход не принимаем: medium перепроверит её без подсказок.
_TIMER_WORD_RE = re.compile(
    r"\b(?:таймер|будильник|напомни(?:ть)?|напоминание)\b", re.IGNORECASE)
_TIMER_SUSPECT_RE = re.compile(
    r"\b(?:на|через|за)\s+\d{1,4}\s+"
    r"(?:год|год[ауомы]?|лет|гот)\b", re.IGNORECASE)
_TIMER_UNIT_FIX_RE = re.compile(
    r"\b(?P<prefix>(?:таймер|будильник|напомни(?:ть)?|напоминание)"
    r"[^.!?]{0,24}?\b(?:на|через|за)\s+)(?P<num>\d{1,4})\s+"
    r"(?:год|год[ауомы]?|лет|гот)\b", re.IGNORECASE)
_TIMER_INF_RE = re.compile(
    r"^\s*поставить\s+(таймер|будильник)\b", re.IGNORECASE)


def _timer_duration_suspect(text: str) -> bool:
    """Есть ли в таймерной фразе подозрительная единица времени."""
    return bool(text and _TIMER_WORD_RE.search(text)
                and _TIMER_SUSPECT_RE.search(text))


def _fix_timer_phrases(text: str) -> str:
    """Починить очевидные ошибки STT в короткой команде таймера.

    «Поставить таймер на 30 год» -> «Поставь таймер на 30 секунд».
    Год/лет после числа меняем только для небольших чисел: «будильник
    на 2027 год» — это дата, её не трогаем.
    """
    if not text:
        return text

    def verb(m):
        fixed = "поставь " + m.group(1)
        if m.group(0)[:1].isupper():
            fixed = fixed[:1].upper() + fixed[1:]
        return fixed

    text = _TIMER_INF_RE.sub(verb, text)

    def unit(m):
        try:
            number = int(m.group("num"))
        except ValueError:
            return m.group(0)
        if number > 366:
            return m.group(0)
        return f"{m.group('prefix')}{m.group('num')} секунд"

    return _TIMER_UNIT_FIX_RE.sub(unit, text)


def _whisper_decode(model: WhisperModel, audio: np.ndarray, cfg,
                    *, vad: bool, beam: int, prompt: str | None,
                    hotwords: str | None,
                    temperature: float = 0.0):
    segments, info = model.transcribe(
        audio,
        language=None if cfg.lang == "auto" else cfg.lang,
        beam_size=beam,
        best_of=5,
        patience=1.0,
        temperature=temperature,
        vad_filter=vad,
        vad_parameters=({"threshold": 0.35, "neg_threshold": 0.20,
                         "min_speech_duration_ms": 250,
                         "min_silence_duration_ms": 500,
                         "speech_pad_ms": 300} if vad else None),
        condition_on_previous_text=False,
        initial_prompt=prompt,
        hotwords=hotwords,
        without_timestamps=True,
        no_speech_threshold=0.6,
        log_prob_threshold=-1.0,
        compression_ratio_threshold=2.4,
        suppress_blank=True,
    )
    parts: list[str] = []
    scores: list[float] = []
    hint_bad = False
    for seg in segments:
        raw = seg.text or ""
        if _is_hint_list(raw):
            hint_bad = True
            continue
        text = _clean_transcript(raw)
        if not text:
            continue
        if (seg.no_speech_prob is not None and seg.no_speech_prob > 0.8
                and (seg.avg_logprob is None or seg.avg_logprob < -0.6)):
            continue
        if seg.compression_ratio is not None and seg.compression_ratio > 2.8:
            continue
        parts.append(text)
        if seg.avg_logprob is not None:
            scores.append(float(seg.avg_logprob))
    text = " ".join(parts).strip()
    return text, (min(scores) if scores else -9.9), info, hint_bad


_CONTEXT_ECHO_VERBS = frozenset((
    "открой", "открыть", "закрой", "закрыть", "запусти", "запустить",
    "включи", "включить", "выключи", "выключить", "поставь", "поставить",
    "найди", "найти", "покажи", "показать", "переключи", "переключить",
    "сделай", "сделать", "сколько", "который", "что", "как", "где",
    "когда", "почему", "таймер", "будильник", "напомни", "продолжи",
    "стоп", "тише", "громче", "пауза", "переведи", "объясни",
))


def _is_known_command_text(text: str) -> bool:
    """Текст — название/триггер пользовательской команды, а не эхо списка."""
    try:
        engine = _user_commands_engine()
        return bool(engine is not None and engine.match_command(text))
    except Exception:                              # noqa: BLE001
        return False


def _is_context_echo(text: str, hotwords: str | None) -> bool:
    """Whisper повторил список hotwords вместо команды?

    На шуме/тишине модель иногда выдаёт несколько названий подряд. Это не
    команда, а эхо подсказки; такие строки нельзя отправлять в LLM. Одно
    название не трогаем: пользователь мог попросить открыть приложение.
    """
    if not text or not hotwords:
        return False
    norm = _norm_utt(text).replace("ё", "е")
    if not norm:
        return False
    words = set(norm.split())
    hits = 0
    for term in re.split(r"[,;]+", hotwords):
        t = _norm_utt(term).replace("ё", "е")
        if t and re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", norm):
            hits += 1
    if hits < 2:
        return False
    if words & _CONTEXT_ECHO_VERBS:
        return False
    if _is_known_command_text(text):
        # «Астра, протокол уютный вечер» — нормальная команда с обращением,
        # а не список подсказок: оба слова есть в hotwords, но это не эхо.
        return False
    return len(words) <= 14


def _is_single_hotword_echo(text: str, hotwords: str | None,
                            quality: float | None) -> bool:
    """Реплика целиком равна одной подсказке из окон — и это не команда.

    _is_context_echo намеренно пропускает одиночное название (пользователь
    мог сказать «телеграм»), но на коротком шуме whisper с подсказками
    выдаёт имя из заголовка окна как «распознанную речь». Отличаем по
    уверенности: живая команда из одного слова распознаётся заметно лучше.
    """
    if not text or not hotwords or quality is None or quality >= -1.0:
        return False
    norm = _norm_utt(text).replace("ё", "е").strip()
    if not norm:
        return False
    for term in re.split(r"[,;]+", hotwords):
        t = _norm_utt(term).replace("ё", "е").strip()
        if t and t == norm:
            return True
    return False


def _stt_low_confidence(text: str, quality: float) -> bool:
    """Текст с очень плохим logprob — скорее мусор, чем команда."""
    return bool(text) and quality is not None and quality < -1.35 \
        and len(text.strip()) <= 24


_FAST_TRUST_PHRASES = (
    "ты тут", "ты здесь", "как дела", "как ты", "что делаешь",
    "привет", "здравствуй", "добрый день", "добрый вечер",
    "спасибо", "пока", "до свидания",
    # Быстрый проход иногда теряет «ты» и слышит только «Астра, тут».
    # Это тот же короткий вопрос, medium ему не нужен.
    "тут", "здесь", "на месте",
)


def _fast_text_trusted(text: str) -> bool:
    """Короткая команда/фраза, которой можно доверять и без medium.

    Small на этих фразах ошибается редко, а medium-добор стоит ~2 секунды.
    Длинные и незнакомые реплики по-прежнему уходят на точную модель.
    """
    raw = (text or "").strip()
    if not raw or len(raw) > 32:
        return False
    if _short_command_canonical(raw):
        return True
    norm = " ".join(re.sub(r"[^\w\s-]", " ", raw.lower()
                           .replace("ё", "е")).split())
    if not norm or len(norm.split()) > 7:
        return False
    for phrase in _FAST_TRUST_PHRASES:
        if re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", norm):
            return True
    return False


def _needs_stt_reprompt(audio: np.ndarray, text: str) -> bool:
    """Стоит ли переспросить: была речь, но текст не разобрался.

    На тишине/музыке не переспрашиваем — иначе ассистент заговорит сам с
    собой. Silero проверяет, что в конце записи действительно была речь.
    """
    if text or len(audio) < int(SAMPLE * 0.25):
        return False
    try:
        # Проверяем всё окно, а не только хвост: после record_command в конце
        # уже есть тишина, из-за которой проверка хвоста всегда была бы False.
        return _recent_speech(audio, window_s=len(audio) / SAMPLE)
    except Exception:                              # noqa: BLE001
        return False


# --- Google Cloud Speech-to-Text ---------------------------------------------
class GoogleSTTError(RuntimeError):
    """Ошибка облачного распознавания; текст безопасен для лога."""


def google_stt_api_key() -> str:
    """Ключ Google Speech: окружение, затем ~/.jarvis_secrets.json."""
    return (str(os.environ.get(GOOGLE_SPEECH_API_KEY_ENV) or "").strip()
            or _secret_value(GOOGLE_SPEECH_KEY_FIELD))


def _stt_engine(cfg) -> str:
    """Выбранный распознаватель: whisper (локально) или google."""
    engine = str(getattr(cfg, "stt_engine", "whisper") or "whisper").strip().lower()
    return "google" if engine in ("google", "google_cloud", "gcp") else "whisper"


def _google_language_code(cfg) -> str:
    lang = str(getattr(cfg, "lang", "ru") or "ru").strip()
    if not lang or lang.lower() == "auto":
        return "ru-RU"
    if "-" in lang:
        base, region = lang.split("-", 1)
        return f"{base.lower()}-{region.upper()}"
    low = lang.lower()
    return {"ru": "ru-RU", "en": "en-US"}.get(low, f"{low}-{low.upper()}")


def _google_stt_payload(audio, cfg) -> dict:
    """Собрать тело speech:recognize для PCM 16 кГц моно."""
    if isinstance(audio, (bytes, bytearray)):
        raw = bytes(audio)
    else:
        arr = np.asarray(audio, dtype=np.float32).reshape(-1)
        pcm = np.clip(arr, -1.0, 1.0)
        raw = (pcm * 32767.0).astype("<i2").tobytes()
    content = base64.b64encode(raw).decode("ascii")
    return {
        "config": {
            "encoding": "LINEAR16",
            "sampleRateHertz": SAMPLE,
            "languageCode": _google_language_code(cfg),
            "model": GOOGLE_SPEECH_MODEL,
            "enableAutomaticPunctuation": True,
        },
        "audio": {"content": content},
    }


def _google_stt_transcribe(audio, cfg) -> tuple[str, float]:
    """Google Cloud Speech-to-Text v1 REST (синхронное распознавание).

    Возвращает (текст, уверенность). При ошибке поднимает GoogleSTTError,
    не раскрывая API-ключ в сообщении.
    """
    key = google_stt_api_key()
    if not key:
        raise GoogleSTTError("не задан API-ключ Google Cloud Speech-to-Text")
    if audio is None or len(audio) == 0:
        return "", 0.0
    payload = _google_stt_payload(audio, cfg)
    try:
        resp = requests.post(
            GOOGLE_SPEECH_URL,
            json=payload,
            headers={"X-Goog-Api-Key": key,
                     "Content-Type": "application/json"},
            timeout=(5, 25),
        )
    except requests.RequestException as exc:
        msg = str(exc).replace(key, "***")[:240]
        raise GoogleSTTError(f"сеть: {msg}") from None
    if resp.status_code != 200:
        msg = ""
        try:
            data = resp.json()
            err = data.get("error") if isinstance(data, dict) else None
            if isinstance(err, dict):
                msg = str(err.get("message") or "")
        except Exception:                          # noqa: BLE001
            msg = str(getattr(resp, "text", "") or "")
        msg = msg.replace(key, "***").strip()[:240]
        raise GoogleSTTError(
            f"HTTP {resp.status_code}" + (f": {msg}" if msg else ""))
    try:
        data = resp.json()
    except Exception:                              # noqa: BLE001
        raise GoogleSTTError("ответ не является JSON") from None
    results = data.get("results") if isinstance(data, dict) else None
    parts: list[str] = []
    scores: list[float] = []
    for result in results or []:
        if not isinstance(result, dict):
            continue
        alternatives = result.get("alternatives") or []
        if not alternatives or not isinstance(alternatives[0], dict):
            continue
        alt = alternatives[0]
        text = str(alt.get("transcript") or "").strip()
        if text:
            parts.append(text)
        conf = alt.get("confidence")
        if isinstance(conf, (int, float)):
            scores.append(float(conf))
    return " ".join(parts).strip(), (min(scores) if scores else 0.0)


def transcribe(model: WhisperModel, audio: np.ndarray, cfg,
               beam: int | None = None,
               fast_model: WhisperModel | None = None,
               return_quality: bool = False):
    """Распознать команду; при return_quality — вернуть (текст, logprob)."""
    dur = len(audio) / SAMPLE
    if dur <= 0:
        return ("", -9.9) if return_quality else ""
    t = time.perf_counter()
    if _stt_engine(cfg) == "google":
        # Облако используется только для команд после пробуждения; при
        # любой ошибке или пустом ответе молча откатываемся на локальный
        # Whisper, чтобы ассистент не остался без распознавания.
        tg = time.perf_counter()
        try:
            gtext, gquality = _google_stt_transcribe(audio, cfg)
        except GoogleSTTError as e:
            logerr(f"[STT] Google Cloud Speech-to-Text недоступен: {e} — "
                   f"перехожу на локальный Whisper")
            gtext, gquality = "", -9.9
        else:
            if gtext:
                took = time.perf_counter() - tg
                log(f"[STT] Google Cloud Speech-to-Text: {dur:.2f} с речи -> "
                    f"{took:.2f} с, уверенность {gquality:.2f}")
                _diag_metric("stt_total_ms", took * 1000.0, cfg,
                             {"google": True})
                out = _fix_timer_phrases(_fix_common_phrases(gtext.strip()))
                return (out, gquality) if return_quality else out
            log("[STT] Google Cloud Speech-to-Text вернул пустой текст — "
                "пробую локальный Whisper")
    b = cfg.beam if beam is None else beam
    # initial_prompt оставляем пустым: на шуме Whisper повторял длинную
    # фразу-подсказку как распознанную речь. Имена команд и ассистента
    # передаём через hotwords — они подсказывают decoder нужные слова,
    # а эхо подсказок отсекают _is_context_echo/_is_single_hotword_echo.
    prompt = stt_prompt(cfg)
    hotwords = stt_hotwords(cfg)
    fast_label = str(getattr(cfg, "stt_fast_model", "small") or "small")

    # Быстрый первый проход: small на CPU в 2.5–3 раза быстрее medium.
    # Если он уверен — medium вообще не запускаем. Это главный выигрыш
    # для коротких команд, где ответ нужен сразу.
    if (fast_model is not None and fast_model is not model
            and not getattr(cfg, "fast", False) and dur <= 10.0):
        tf = time.perf_counter()
        ftext, fquality, finfo, fhint = _whisper_decode(
            fast_model, audio, cfg, vad=cfg.stt_vad, beam=1,
            prompt=prompt, hotwords=hotwords)
        ftook = time.perf_counter() - tf
        fast_ok = (bool(ftext) and len(ftext.strip()) >= 2
                   and not fhint and fquality >= -0.90)
        if (not fast_ok and ftext and not fhint and fquality >= -1.25
                and _fast_text_trusted(ftext)):
            fast_ok = True
            log(f"[STT] быстрый проход {fast_label}: короткая команда/"
                f"фраза — принимаю без medium")
        timer_suspect = _timer_duration_suspect(ftext)
        if timer_suspect:
            hotwords = None
            fast_ok = False
            log(f"[STT] таймер: сомнительная единица времени — уточняю "
                f"{cfg.stt_model} без подсказок")
        if fast_ok:
            if _is_context_echo(ftext, hotwords):
                log("[STT] быстрый проход повторил контекст — уточняю "
                    "без подсказок")
                hotwords = None
            else:
                total = time.perf_counter() - t
                log(f"[STT] быстрый проход {fast_label}: {dur:.2f} с речи -> "
                    f"{total:.2f} с ({dur / max(total, 1e-6):.1f}x), "
                    f"язык {finfo.language} {finfo.language_probability:.2f}")
                _diag_metric("stt_fast_ms", total * 1000.0, cfg)
                _diag_metric("stt_total_ms", total * 1000.0, cfg,
                             {"fast": True})
                out = _fix_timer_phrases(
                    _fix_common_phrases(ftext.strip()))
                return (out, fquality) if return_quality else out
        _diag_metric("stt_fast_ms", ftook * 1000.0, cfg)
        _diag_incr("stt_fallback", cfg)
        if not timer_suspect:
            log(f"[STT] быстрый проход {fast_label}: {ftook:.2f} с, "
                f"уверенность {fquality:.2f} ниже порога — уточняю "
                f"{cfg.stt_model}")

    text, quality, info, hint_bad = _whisper_decode(
        model, audio, cfg, vad=cfg.stt_vad, beam=b, prompt=prompt,
        hotwords=hotwords)
    context_echo = (_is_context_echo(text, hotwords)
                    or _is_single_hotword_echo(text, hotwords, quality))
    retried = False
    # VAD иногда срезает тихое начало, а на шуме первый проход пуст.
    if (not getattr(cfg, "fast", False) and dur >= 0.3
            and (not text or len(text) <= 2 or hint_bad or context_echo
                 or _stt_low_confidence(text, quality))):
        if hint_bad or context_echo:
            log("[STT] отбросил список/эхо подсказок — повторяю без них...")
            retry_prompt, retry_hot = "", None
        else:
            log("[STT] слабый первый проход — повторяю без VAD...")
            retry_prompt, retry_hot = prompt, hotwords
        text2, quality2, info2, hint2 = _whisper_decode(
            model, audio, cfg, vad=False, beam=max(5, b),
            prompt=retry_prompt, hotwords=retry_hot, temperature=0.2)
        if text2 and (len(text2) > len(text) or quality2 > quality):
            text, quality, info = text2, quality2, info2
        hint_bad = hint_bad or hint2
        retried = True
    if (_is_context_echo(text, hotwords)
            or _is_single_hotword_echo(text, hotwords, quality)):
        log("[STT] после повтора снова эхо контекста — отбрасываю")
        text = ""
    if hint_bad and (not text or quality < -0.6):
        log("[STT] после повтора всё ещё ненадёжно — прошу повторить")
        text = ""
    took = time.perf_counter() - t
    # x реального времени = сколько секунд речи распозналось за одну секунду
    log(f"[STT] {dur:.2f} с речи -> {took:.2f} с ({dur / took:.1f}x) "
        f"язык {info.language} {info.language_probability:.2f}, "
        f"уверенность {quality:.2f}"
        f"{' (повтор)' if retried else ''}")
    _diag_metric("stt_total_ms", took * 1000.0, cfg,
                 {"retried": retried})
    if retried:
        _diag_incr("stt_retry", cfg)
    out = _fix_timer_phrases(_fix_common_phrases(text.strip()))
    return (out, quality) if return_quality else out


# --- Короткие команды ---------------------------------------------------------
# «Тише», «стоп», «продолжи» — самые хрупкие для STT: одно слово без
# контекста. Их проверяем отдельно, но действие выполняем только после
# точного/почти точного совпадения, чтобы шум не приглушал звук.
_SHORT_COMMAND_CANON = {
    "тише": ("тише", "потише", "тихо", "тишэ", "тиши", "тишь", "тиша"),
    "громче": ("громче", "погромче", "громко", "громчи", "громчее"),
    "стоп": ("стоп", "stop", "стопп", "стоп-стоп"),
    "продолжи": ("продолжи", "продолжить", "продолжай", "продолжы",
                  "продолже", "продолжение", "продолжения", "play",
                  "resume", "возобнови", "играй"),
    "пауза": ("пауза", "паузу", "паузы", "приостанови", "приостановить",
              "останови", "остановить"),
}
_SHORT_COMMAND_FILLERS = frozenset((
    "сделай", "сделайте", "пожалуйста", "чуть", "немного", "поставь",
    "поставить", "звук", "громкость", "систему", "системный", "системная",
))
_SHORT_COMMAND_VARIANTS = {
    word: canon for canon, words in _SHORT_COMMAND_CANON.items()
    for word in words
}


def _short_norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s-]", " ", (text or "").lower()
                           .replace("ё", "е")).split())


def _correct_short_command(text: str) -> str:
    """Починить один-два слова короткой команды, не трогая обычную фразу."""
    raw = (text or "").strip()
    words = _short_norm(raw).split()
    if not words or len(words) > 4:
        return raw
    fixed: list[str] = []
    changed = False
    for word in words:
        if word in _SHORT_COMMAND_VARIANTS:
            fixed.append(_SHORT_COMMAND_VARIANTS[word])
            changed = changed or _SHORT_COMMAND_VARIANTS[word] != word
            continue
        if word in _SHORT_COMMAND_FILLERS:
            fixed.append(word)
            continue
        # Опечатку исправляем только на близкое слово команды и только в
        # короткой фразе. Незнакомое слово («музыку», «таймер») — сигнал,
        # что это не наша короткая команда.
        best = ""
        best_ratio = 0.0
        for variant in _SHORT_COMMAND_VARIANTS:
            ratio = difflib.SequenceMatcher(None, word, variant).ratio()
            if ratio > best_ratio:
                best, best_ratio = variant, ratio
        if (len(word) >= 3 and best_ratio >= 0.80
                and abs(len(word) - len(best)) <= 2):
            fixed.append(_SHORT_COMMAND_VARIANTS[best])
            changed = True
            continue
        return raw
    return " ".join(fixed) if changed else raw


def _short_command_canonical(text: str) -> str | None:
    """Каноническое действие короткой команды или None."""
    text = _correct_short_command(text)
    words = _short_norm(text).split()
    if not words or len(words) > 4:
        return None
    if any(w not in _SHORT_COMMAND_VARIANTS and
           w not in _SHORT_COMMAND_FILLERS for w in words):
        return None
    for canon in _SHORT_COMMAND_CANON:
        if any(_SHORT_COMMAND_VARIANTS.get(w) == canon for w in words):
            return canon
    return None


def _verify_short_command(model: WhisperModel, audio: np.ndarray, cfg) -> str:
    """Точный добор короткой команды без hotwords и без LLM.

    Запускается только когда обычный проход уже вернул пустоту/мусор, и
    только если Silero слышит речь. Поэтому подсказка команд здесь не
    применяется: она могла бы «нафантазировать» стоп на постороннем шуме.
    """
    if model is None or len(audio) < int(SAMPLE * 0.20):
        return ""
    # В окне после споттера лежит ещё хвост с именем и тишина. Три секунды
    # иногда отсекали нормальное «Астра, тише», поэтому запас до четырёх.
    if len(audio) > int(SAMPLE * 4.0):
        return ""
    try:
        text, quality, _info, hint = _whisper_decode(
            model, audio, cfg, vad=False,
            beam=max(5, int(getattr(cfg, "beam", 5))),
            prompt=None, hotwords=None, temperature=0.0)
    except Exception as e:                         # noqa: BLE001
        logerr(f"[STT] короткая команда не проверена: {e}")
        return ""
    if hint or not text or quality < -1.20:
        return ""
    # В окне может лежать ещё и имя из хвоста споттера. Если whisper
    # разобрал «Астра, тише», проверяем именно команду после обращения.
    called, query = split_wake(text, wake_names(cfg))
    if called:
        text = query
    fixed = _correct_short_command(text)
    if not _short_command_canonical(fixed):
        return ""
    return fixed


# --- LLM --------------------------------------------------------------------
def _merge_tool_call_chunk(calls: list[dict], incoming) -> None:
    """Добавить потоковые tool_calls, не теряя предыдущие.

    Ollama при streaming отдаёт каждый вызов отдельным чанком. Раньше код
    перезаписывал список, и из составной команды выполнялся только последний
    вызов (например, open_app вместо close_app -> workspace -> open_app).
    """
    if not incoming:
        return
    for call in incoming:
        fn = call.get("function") or {}
        cid = call.get("id")
        idx = fn.get("index")
        key = ("id", cid) if cid else (
            ("idx", idx) if idx is not None else None)
        if key is not None:
            for i, old in enumerate(calls):
                ofn = old.get("function") or {}
                oid = old.get("id")
                oidx = ofn.get("index")
                okey = ("id", oid) if oid else (
                    ("idx", oidx) if oidx is not None else None)
                if okey == key:
                    # Тот же вызов пришёл ещё раз (возможно, с дополненными
                    # аргументами) — обновляем, а не дублируем.
                    calls[i] = call
                    break
            else:
                calls.append(call)
        else:
            calls.append(call)


def _llm_provider(cfg) -> str:
    """Выбранный провайдер LLM: облачный Ollama, локальные Ollama/LM Studio,
    Groq или OpenRouter."""
    provider = str(getattr(cfg, "llm_provider", "ollama") or "ollama")
    provider = provider.strip().lower()
    return (provider if provider in ("ollama", "ollama_local", "lmstudio",
                                     "groq", "openrouter")
            else "ollama")


def _llm_provider_title(provider: str) -> str:
    """Человеческое имя провайдера для сообщения об ошибке."""
    key = str(provider or "").strip().lower()
    return {"openrouter": "OpenRouter", "groq": "Groq",
            "lmstudio": "LM Studio", "ollama_local": "локальный Ollama",
            "ollama": "Ollama"}.get(key, str(provider or "LLM"))


class LLMHTTPError(RuntimeError):
    """HTTP-ошибка LLM-сервера: хранит код и текст ответа для пользователя."""

    def __init__(self, provider: str, status: int, message: str = ""):
        self.provider = provider
        self.status = int(status)
        self.message = message
        text = f"{provider} вернул HTTP {status}"
        if message:
            text += f": {message}"
        super().__init__(text)


def _server_error_message(body: str, limit: int = 300) -> str:
    """Достать из ответа сервера понятный текст ошибки, а не HTML/JSON."""
    raw = str(body or "").strip()
    if not raw:
        return ""
    message = ""
    try:
        data = json.loads(raw)
    except Exception:                            # noqa: BLE001
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            message = str(err.get("message") or err.get("detail") or "")
        elif isinstance(err, str):
            message = err
        if not message:
            message = str(data.get("message") or data.get("detail") or "")
    message = message or raw
    message = re.sub(r"<[^>]+>", " ", message)
    message = jarvis_guard.redact(" ".join(message.split()))
    if len(message) > limit:
        message = message[:limit].rstrip() + "…"
    return message


def _record_llm_error(cfg, provider, status=None, body: str = "",
                      error: str = "") -> dict:
    """Запомнить ошибку провайдера, чтобы показать её в ответе."""
    message = (_server_error_message(body) if body
               else jarvis_guard.redact(" ".join(str(error or "").split())))
    if len(message) > 300:
        message = message[:300].rstrip() + "…"
    item = {"provider": str(provider or "LLM"),
            "status": int(status) if status else None,
            "message": message}
    if not item["message"] and not item["status"]:
        return item
    try:
        errors = getattr(cfg, "_llm_errors", None)
        if not isinstance(errors, list):
            errors = []
            cfg._llm_errors = errors
        if item not in errors:
            errors.append(item)
            del errors[:-6]
    except Exception:                            # noqa: BLE001
        pass
    return item


def _merge_llm_errors(target, source) -> None:
    """Перенести ошибки из копии cfg (резервный провайдер) в основной cfg."""
    src = getattr(source, "_llm_errors", None)
    if not isinstance(src, list):
        return
    try:
        dst = getattr(target, "_llm_errors", None)
        if not isinstance(dst, list):
            dst = []
            target._llm_errors = dst
        for item in src:
            if item not in dst:
                dst.append(item)
        del dst[:-6]
    except Exception:                            # noqa: BLE001
        pass


def _record_stream_error(cfg, error) -> None:
    """Записать ошибку чтения потока, если провайдер не успел её сохранить."""
    if error is None or isinstance(error, LLMHTTPError):
        return
    _record_llm_error(cfg, _llm_provider_title(_llm_provider(cfg)),
                      error=str(error))


def _llm_error_answer(cfg) -> str:
    """Текст ответа с тем, что именно вернул сервер, если ответа нет."""
    rows: list[str] = []
    errors = getattr(cfg, "_llm_errors", None)
    if isinstance(errors, list):
        for item in errors[-6:]:
            if not isinstance(item, dict):
                continue
            provider = str(item.get("provider") or "LLM")
            status = item.get("status")
            message = str(item.get("message") or "").strip()
            if status:
                row = f"{provider} вернул HTTP {status}"
                if message:
                    row += f": {message}"
            elif message:
                row = f"{provider}: {message}"
            else:
                continue
            if row not in rows:
                rows.append(row)
    if not rows:
        err = getattr(cfg, "_last_stream_error", None)
        if isinstance(err, LLMHTTPError):
            row = f"{err.provider} вернул HTTP {err.status}"
            if err.message:
                row += f": {err.message}"
            rows.append(row)
        elif err:
            detail = jarvis_guard.redact(" ".join(str(err).split()))
            if len(detail) > 300:
                detail = detail[:300].rstrip() + "…"
            if detail:
                rows.append(f"ошибка соединения: {detail}")
    if not rows:
        return ""
    text = "Не удалось получить ответ от модели. " + "; ".join(rows)
    if not text.endswith((".", "!", "?", "…")):
        text += "."
    return text


# Голосовые фразы на случай, когда модель недоступна. Это не текст ошибки:
# произносить HTTP-код и английский ответ сервера вслух бессмысленно.
_VOICE_ERROR_PHRASES = (
    "Прости, тут возникла ошибка, поделать ничего не могу. "
    "Может посмотришь логи?",
    "Извини, произошла ошибка, и я ничего не могу с этим поделать. "
    "Заглянешь в логи?",
    "Прости, что-то пошло не так, и я не могу это исправить. "
    "Посмотри, пожалуйста, логи.",
    "Извини, здесь возникла ошибка, которую я не могу обойти. "
    "Может, заглянешь в логи?",
    "Прости, я не могу справиться с этой ошибкой. "
    "Посмотри, пожалуйста, логи — там будет видно, что случилось.",
    "Извини, тут ошибка, и у меня нет способа её обойти. "
    "Может, посмотришь логи?",
)

# Для своих личностей собираем фразу из частей: так даже две разные
# личности не получат одинаковый текст с большой вероятностью.
_VOICE_ERROR_OPENERS = (
    "Прости,", "Извини,", "Прошу прощения,", "Прости меня,",
    "Извини меня,",
)
_VOICE_ERROR_CORES = (
    "тут возникла ошибка, поделать ничего не могу.",
    "произошла ошибка, и я ничего не могу с этим поделать.",
    "что-то пошло не так, и я не могу это исправить.",
    "здесь возникла ошибка, которую я не могу обойти.",
    "я не могу справиться с этой ошибкой.",
    "тут ошибка, и у меня нет способа её обойти.",
)
_VOICE_ERROR_TAILS = (
    "Может посмотришь логи?",
    "Заглянешь в логи?",
    "Посмотри, пожалуйста, логи.",
    "Может, заглянешь в логи?",
    "Посмотри, пожалуйста, логи — там будет видно, что случилось.",
    "Может, посмотришь логи?",
)


def _voice_error_phrase(cfg) -> str:
    """Фраза об ошибке для озвучки, своя для каждой личности."""
    neutral = _VOICE_ERROR_PHRASES[0]
    if getattr(cfg, "no_persona", False):
        return neutral
    key = str(getattr(cfg, "_persona_key", "") or "").strip().lower()
    persona = str(getattr(cfg, "_persona_active", "") or "").strip().lower()
    haystack = f"{key} {persona}"
    if ("butler" in haystack or "дворец" in haystack
            or "сэр" in haystack or "офици" in haystack):
        return ("Прошу прощения, сэр, тут возникла ошибка, и поделать "
                "я ничего не могу. Не соблаговолите ли заглянуть в логи?")
    if ("mentor" in haystack or "настав" in haystack
            or "объясн" in haystack):
        return ("Прости, здесь возникла ошибка, и обойти её я не могу. "
                "Загляни, пожалуйста, в логи — там будет видно, "
                "что случилось.")
    if (not persona or "neutral" in haystack or "нейтрал" in haystack
            or "по делу" in haystack):
        return neutral
    # Своя личность: собираем фразу стабильно по её ключу/описанию,
    # чтобы она не менялась от запуска к запуску.
    seed = sum((i + 1) * ord(ch) for i, ch in enumerate(key or persona))
    opener = _VOICE_ERROR_OPENERS[seed % len(_VOICE_ERROR_OPENERS)]
    core = _VOICE_ERROR_CORES[
        (seed // len(_VOICE_ERROR_OPENERS)) % len(_VOICE_ERROR_CORES)]
    tail = _VOICE_ERROR_TAILS[
        (seed // (len(_VOICE_ERROR_OPENERS) * len(_VOICE_ERROR_CORES)))
        % len(_VOICE_ERROR_TAILS)]
    phrase = f"{opener} {core} {tail}"
    if phrase == neutral:
        phrase = f"{opener} {core} Может, заглянешь в логи?"
    return phrase


def _groq_fallback_cfg(cfg):
    """Копия настроек для прямого Groq, если OpenRouter сбоит.

    OpenRouter периодически отдаёт SSL EOF / обрывает поток. Прямой Groq
    с gpt-oss-20b поддерживает те же tool-calls, но не идёт через
    нестабильный посредник. Настройки пользователя не меняем.
    """
    if _llm_provider(cfg) != "openrouter":
        return None
    key = str(GROQ_API_KEY or "").strip()
    if not key:
        return None
    fallback = argparse.Namespace(**vars(cfg))
    fallback.llm_provider = "groq"
    fallback.groq_base_url = GROQ_BASE_URL
    fallback.groq_api_key = key
    fallback.groq_model = GROQ_FALLBACK_MODEL
    return fallback


def _llm_fallback_active() -> bool:
    return time.monotonic() < _LLM_FALLBACK_UNTIL


def _mark_llm_fallback() -> None:
    global _LLM_FALLBACK_UNTIL
    _LLM_FALLBACK_UNTIL = time.monotonic() + _LLM_FALLBACK_SECONDS


def _clear_llm_fallback() -> None:
    global _LLM_FALLBACK_UNTIL
    _LLM_FALLBACK_UNTIL = 0.0


def _groq_messages(history: list[dict]) -> list[dict]:
    """История в формате OpenAI/Groq без Ollama-служебного `index`."""
    out: list[dict] = []
    for msg in history:
        item = dict(msg)
        calls = item.get("tool_calls")
        if calls:
            cleaned: list[dict] = []
            for call in calls:
                call = dict(call or {})
                fn = dict(call.get("function") or {})
                fn.pop("index", None)
                if isinstance(fn.get("arguments"), (dict, list)):
                    fn["arguments"] = json.dumps(fn["arguments"],
                                                 ensure_ascii=False)
                cleaned.append({
                    "id": call.get("id") or "",
                    "type": call.get("type") or "function",
                    "function": fn,
                })
            item["tool_calls"] = cleaned
        out.append(item)
    return out


def ask_ollama_stream(history: list[dict], cfg, tools=None):
    """Потоковый вызов Ollama: выдаёт словари-события.

    tools=None — обычный набор инструментов (если включён cfg.tools);
    tools=[] — намеренно без инструментов, чтобы не платить за их схему
    в простом разговоре.

    События: {"type":"text","delta":...}, {"type":"thinking","delta":...},
    {"type":"done","answer":...,"thinking":...,"metrics":...,"calls":...}.
    """
    payload = {
        "model": cfg.ollama_model,
        "messages": history,
        "stream": True,
        "options": {"temperature": cfg.temperature,
                    "num_predict": cfg.max_tokens},
    }
    if cfg.tools:
        chosen = TOOLS if tools is None else tools
        if chosen:
            payload["tools"] = chosen
    provider = _llm_provider(cfg)
    # Ollama по умолчанию берёт контекст 4096 токенов, а один каталог
    # инструментов весит больше. Без num_ctx второй запрос падал с HTTP 400
    # «request exceeds the available context size».
    try:
        num_ctx = int(getattr(cfg, "ollama_num_ctx", 16384) or 0)
    except (TypeError, ValueError):
        num_ctx = 16384
    if provider == "ollama_local" and num_ctx > 0:
        payload["options"]["num_ctx"] = num_ctx
    if provider == "ollama_local":
        base = str(getattr(cfg, "ollama_base_url", "")
                   or OLLAMA_LOCAL_BASE_URL).rstrip("/")
        key = ""
    else:
        base = str(getattr(cfg, "ollama_base_url", "")
                   or BASE_URL).rstrip("/")
        key = str(getattr(cfg, "api_key", "") or "").strip()
        if not key:
            raise RuntimeError(
                "нет ключа Ollama: задайте OLLAMA_API_KEY или добавьте "
                "ollama_api_key в ~/.jarvis_secrets.json")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    chars = sum(len(m.get("content") or "") for m in history)
    t0 = time.perf_counter()
    provider_label = _llm_provider_title(provider)
    resp = None
    for attempt in range(2):
        try:
            resp = _HTTP.post(
                f"{base}/api/chat",
                headers=headers,
                json=payload, timeout=cfg.timeout, stream=True)
        except requests.RequestException as exc:
            _record_llm_error(cfg, provider_label, error=f"сеть: {exc}")
            raise
        if resp.status_code < 400:
            break
        try:
            body = (resp.text or "")[:3000]
        except Exception:                        # noqa: BLE001
            body = ""
        message = _server_error_message(body)
        logerr(f"[LLM] {provider_label} HTTP {resp.status_code}: "
               f"{message or 'пустой ответ'}")
        # Контекст можно поднять на один шаг автоматически: иначе
        # пользователь видит только «400 Bad Request» без причины.
        m = re.search(
            r"request \((\d+) tokens\) exceeds the available "
            r"context size \((\d+) tokens\)", body)
        if attempt == 0 and m:
            need = max(16384, int(m.group(1)) + 1024,
                       int(m.group(2)) * 2)
            payload["options"]["num_ctx"] = need
            logerr(f"[LLM] Ollama: контекста {m.group(2)} мало для "
                   f"{m.group(1)} токенов — повторяю с num_ctx={need}")
            try:
                resp.close()
            except Exception:                    # noqa: BLE001
                pass
            continue
        _record_llm_error(cfg, provider_label, resp.status_code, body)
        raise LLMHTTPError(provider_label, resp.status_code,
                           message) from None
    if resp is None:
        raise RuntimeError("Ollama не вернула ответ")
    resp.raise_for_status()
    answer_parts: list[str] = []
    thinking_parts: list[str] = []
    calls: list[dict] = []
    first_token: float | None = None
    try:
        for raw in resp.iter_lines():
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            msg = obj.get("message") or {}
            delta = msg.get("content")
            if delta:
                if first_token is None:
                    first_token = time.perf_counter() - t0
                answer_parts.append(delta)
                yield {"type": "text", "delta": delta}
            tdel = msg.get("thinking")
            if tdel:
                if first_token is None:
                    first_token = time.perf_counter() - t0
                thinking_parts.append(tdel)
                yield {"type": "thinking", "delta": tdel}
            if msg.get("tool_calls"):
                _merge_tool_call_chunk(calls, msg.get("tool_calls"))
            if obj.get("done"):
                took = time.perf_counter() - t0
                metrics = {
                    "took": took,
                    "first_token": first_token,
                    "prompt_eval_count": obj.get("prompt_eval_count"),
                    "eval_count": obj.get("eval_count"),
                    "total_duration": (obj.get("total_duration") or 0) / 1e9,
                    "chars": chars,
                }
                answer = "".join(answer_parts).strip()
                thinking = "".join(thinking_parts).strip()
                log(f"[LLM] {took:.2f} с на сервере (stream), вход {chars} зн. / "
                    f"{metrics['prompt_eval_count']} ток., выход "
                    f"{metrics['eval_count']} ток."
                    + (f", вызовов {len(calls)}" if calls else ""))
                yield {"type": "done", "answer": answer, "thinking": thinking,
                       "metrics": metrics, "calls": calls or []}
                return
    finally:
        try:
            resp.close()
        except Exception:                            # noqa: BLE001
            pass
    # поток оборвался без done
    took = time.perf_counter() - t0
    metrics = {"took": took, "first_token": first_token,
               "prompt_eval_count": None,
               "eval_count": None, "total_duration": 0.0, "chars": chars}
    answer = "".join(answer_parts).strip()
    thinking = "".join(thinking_parts).strip()
    log(f"[LLM] поток прервался без done ({took:.2f} с)")
    yield {"type": "done", "answer": answer, "thinking": thinking,
           "metrics": metrics, "calls": calls or []}


def _merge_groq_tool_calls(calls: list[dict], incoming) -> None:
    """Собрать потоковые tool_calls Groq (OpenAI-формат) по index."""
    for part in incoming or []:
        part = dict(part or {})
        raw_idx = part.get("index")
        if raw_idx is None:
            raw_idx = (part.get("function") or {}).get("index", 0)
        try:
            idx = int(raw_idx)
        except (TypeError, ValueError):
            idx = 0
        if idx < 0:
            idx = 0
        while len(calls) <= idx:
            calls.append({"id": "", "type": "function",
                          "function": {"name": "", "arguments": ""}})
        cur = calls[idx]
        if part.get("id"):
            cur["id"] = str(part["id"])
        if part.get("type"):
            cur["type"] = str(part["type"])
        fn = part.get("function") or {}
        cur_fn = cur.setdefault("function", {})
        if fn.get("name"):
            cur_fn["name"] = str(fn["name"])
        if fn.get("arguments"):
            cur_fn["arguments"] = (str(cur_fn.get("arguments") or "")
                                   + str(fn["arguments"]))


def ask_groq_stream(history: list[dict], cfg, tools=None):
    """Потоковый вызов Groq/OpenRouter/LM Studio (OpenAI-совместимый API)."""
    provider = _llm_provider(cfg)
    local = provider == "lmstudio"
    provider_label = _llm_provider_title(provider)
    model_default = LMSTUDIO_MODEL if local else GROQ_MODEL
    model = str(getattr(cfg, "groq_model", model_default)
                or model_default).strip()
    base = str(getattr(cfg, "groq_base_url",
                       LMSTUDIO_BASE_URL if local else GROQ_BASE_URL)
               or (LMSTUDIO_BASE_URL if local else GROQ_BASE_URL)).rstrip("/")
    payload = {
        "model": model,
        "messages": _groq_messages(history),
        "stream": True,
        "temperature": cfg.temperature,
        "max_tokens": cfg.max_tokens,
    }
    # stream_options понимают Groq/OpenRouter; локальный сервер может
    # отвергнуть лишнее поле.
    if not local:
        payload["stream_options"] = {"include_usage": True}
    if cfg.tools:
        chosen = TOOLS if tools is None else tools
        if chosen:
            payload["tools"] = chosen
    key = str(getattr(cfg, "groq_api_key", "") or "").strip()
    if not key and not local:
        raise RuntimeError(
            "нет ключа Groq: задайте GROQ_API_KEY или добавьте "
            "groq_api_key в ~/.jarvis_secrets.json")
    chars = sum(len(m.get("content") or "") for m in history)
    t0 = time.perf_counter()
    try:
        read_timeout = float(getattr(cfg, "timeout", LLM_READ_TIMEOUT)
                             or LLM_READ_TIMEOUT)
    except (TypeError, ValueError):
        read_timeout = LLM_READ_TIMEOUT
    read_timeout = max(4.0, min(read_timeout, LLM_READ_TIMEOUT))
    headers = {
        "Content-Type": "application/json",
        # OpenRouter иногда закрывает простаивающее keep-alive
        # соединение; свежий TLS-коннект дешевле 15-секундного
        # RemoteDisconnected.
        "Connection": "close",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        resp = _HTTP.post(
            f"{base}/chat/completions",
            headers=headers,
            json=payload,
            timeout=(min(LLM_CONNECT_TIMEOUT, read_timeout), read_timeout),
            stream=True)
    except requests.RequestException as exc:
        _record_llm_error(cfg, provider_label, error=f"сеть: {exc}")
        raise
    if resp.status_code >= 400:
        try:
            body = (resp.text or "").strip()[:3000]
        except Exception:                        # noqa: BLE001
            body = ""
        message = _server_error_message(body)
        logerr(f"[LLM] HTTP {resp.status_code} от {base}: "
               f"{message or '—'}")
        _record_llm_error(cfg, provider_label, resp.status_code, body)
        raise LLMHTTPError(provider_label, resp.status_code, message) from None
    resp.raise_for_status()
    answer_parts: list[str] = []
    thinking_parts: list[str] = []
    calls: list[dict] = []
    usage: dict = {}
    finish_reason = ""
    first_token: float | None = None
    try:
        for raw in resp.iter_lines():
            if not raw:
                continue
            if isinstance(raw, (bytes, bytearray)):
                line = raw.decode("utf-8", errors="replace").strip()
            else:
                line = str(raw).strip()
            if not line:
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("error"):
                err = obj.get("error")
                if isinstance(err, dict):
                    err = err.get("message") or err
                raise RuntimeError(f"{provider_label}: {err}")
            if isinstance(obj.get("usage"), dict):
                usage = obj.get("usage") or usage
            x_groq = obj.get("x_groq") or {}
            if (isinstance(x_groq, dict)
                    and isinstance(x_groq.get("usage"), dict)):
                usage = x_groq.get("usage") or usage
            choices = obj.get("choices") or []
            if not choices:
                continue
            choice = choices[0] or {}
            delta = choice.get("delta") or {}
            text = delta.get("content")
            if text:
                if first_token is None:
                    first_token = time.perf_counter() - t0
                answer_parts.append(text)
                yield {"type": "text", "delta": text}
            thinking = (delta.get("reasoning")
                        or delta.get("reasoning_content"))
            if thinking:
                if first_token is None:
                    first_token = time.perf_counter() - t0
                thinking_parts.append(thinking)
                yield {"type": "thinking", "delta": thinking}
            if delta.get("tool_calls"):
                if first_token is None:
                    first_token = time.perf_counter() - t0
                _merge_groq_tool_calls(calls, delta.get("tool_calls"))
            if choice.get("finish_reason"):
                finish_reason = str(choice["finish_reason"])
    finally:
        try:
            resp.close()
        except Exception:                            # noqa: BLE001
            pass
    took = time.perf_counter() - t0
    prompt_count = usage.get("prompt_tokens")
    eval_count = usage.get("completion_tokens")
    metrics = {
        "took": took,
        "first_token": first_token,
        "prompt_eval_count": prompt_count,
        "eval_count": eval_count,
        "total_duration": 0.0,
        "chars": chars,
        "finish_reason": finish_reason,
    }
    answer = "".join(answer_parts).strip()
    thinking = "".join(thinking_parts).strip()
    first_note = (f", первый токен {first_token:.2f} с"
                  if first_token is not None else "")
    log(f"[LLM] {provider_label} {model}: {took:.2f} с (stream){first_note}, "
        f"вход {chars} зн. / {prompt_count} ток., выход {eval_count} ток."
        + (f", вызовов {len(calls)}" if calls else ""))
    yield {"type": "done", "answer": answer, "thinking": thinking,
           "metrics": metrics, "calls": calls or []}


def ask_llm_stream(history: list[dict], cfg, tools=None):
    """Потоковый вызов выбранного провайдера."""
    if _llm_provider(cfg) in ("groq", "openrouter", "lmstudio"):
        yield from ask_groq_stream(history, cfg, tools=tools)
    else:
        yield from ask_ollama_stream(history, cfg, tools=tools)


def ask_llm(history: list[dict], cfg,
            tools=None) -> tuple[str, str, dict, list[dict]]:
    """Собрать поток выбранного провайдера в один ответ."""
    stream = ask_llm_stream(history, cfg, tools=tools)
    final = None
    for ev in stream:
        if ev.get("type") == "done":
            final = ev
    if final is None:
        raise RuntimeError("LLM не прислал финальный ответ")
    return (final["answer"], final["thinking"],
            final["metrics"], final["calls"])


def ask_ollama(history: list[dict], cfg, tools=None) -> tuple[str, str, dict, list[dict]]:
    """Совместимая обёртка: раньше здесь был только Ollama."""
    return ask_llm(history, cfg, tools=tools)


# --- Инструменты ------------------------------------------------------------
def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [обрезано, всего {len(text)} зн.]"


def _pkg_install(args: dict, _cfg) -> str:
    """Установить пакеты штатным менеджером; sudo спросит пароль в TTY."""
    raw = args.get("packages") or args.get("package") or ""
    if isinstance(raw, list):
        names = [str(x).strip() for x in raw]
    else:
        names = [p for p in re.split(r"[\s,]+", str(raw).strip()) if p]
    names = [n for n in names if n]
    if not names:
        return "Не указано, какой пакет установить."
    if not _pkgs_ok(names):
        return ("Имя пакета выглядит подозрительно или пакетов слишком много "
                "(больше 12) — установка отменена. Нужны обычные имена, "
                "например «qalculate-gtk».")
    argv = _pkg_install_argv(names)
    if argv is None:
        return ("Не нашёл пакетный менеджер (pacman/apt-get/dnf/zypper/apk). "
                "Установить пакет не могу — скажи об этом пользователю.")
    pw = _sudo_password()
    if pw:                       # пароль из хранилища: без вопроса в TTY
        argv = [argv[0], "-S", "-p", "", *argv[1:]]
    log(f"[PKG] установка: {' '.join(argv)}")
    t = time.perf_counter()
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=PKG_TIMEOUT,
                              input=(pw + "\n") if pw else None,
                              env={**os.environ, "LANG": "C.UTF-8"})
    except subprocess.TimeoutExpired:
        logerr(f"[PKG] таймаут {PKG_TIMEOUT:.0f} с")
        return (f"Установка превысила {PKG_TIMEOUT:.0f} с и была прервана. "
                f"Пакет мог не установиться — проверь и скажи пользователю.")
    except OSError as e:
        logerr(f"[PKG] не запустилось: {e}")
        return f"Не удалось запустить установку: {e}"
    took = time.perf_counter() - t
    out = (proc.stdout or "")
    if proc.stderr:
        out += "\n[stderr]\n" + proc.stderr
    out = out.strip()
    log(f"[PKG] код {proc.returncode}, {took:.1f} с, {len(out)} зн. вывода")
    if proc.returncode == 0:
        return (f"Установлено: {', '.join(names)} (за {took:.0f} с).\n"
                + _truncate(out, 700))
    low = out.lower()
    if ("terminal is required" in low or "no tty" in low
            or "a password is required" in low or "пароль" in low):
        if pw:
            return ("Установка не выполнена: сохранённый пароль sudo не "
                    "подошёл. Проверь локальное хранилище секретов и "
                    "скажи пользователю.")
        return ("Установка не выполнена: sudo не смог спросить пароль — "
                "ассистент запущен без терминала. Запусти его в окне "
                "терминала и повтори установку.")
    return f"Установка не удалась (код {proc.returncode}):\n{_truncate(out, 1200)}"


def run_bash(command: str, cfg, cwd: str | None = None) -> str:
    """Выполнить bash-команду с таймаутом и лимитом вывода.

    Режим разрешений Астры читается из ~/.astra_permissions.json на каждое
    действие: ask (опасное — с подтверждением), deny_delete (удаление
    запрещено), confirm_all (каждая команда — с подтверждением), allow_all
    (без подтверждений, кроме катастрофических _BLOCK и защиты секретов).
    """
    confirmed = command.lstrip().lower().startswith(CONFIRM_MARK)
    if confirmed:
        command = command.lstrip()[len(CONFIRM_MARK):]
    mode = perm_mod.normalize_mode(jarvis_guard.get_astra_mode(), "ask") or "ask"
    if (jarvis_guard.is_secret_path(command)
            or re.search(r"\.jarvis_secret", command, re.I)):
        log("[BASH] ОТКЛОНЕНО: доступ к файлу секретов")
        return ("Хранилище секретов читать и менять нельзя — пароль "
                "подставляется сам там, где нужно.")
    risk, reason = jarvis_guard.assess_command(command, mode=mode)
    if risk == "block":
        log(f"[BASH] ОТКЛОНЕНО ({mode}; {reason}): {jarvis_guard.redact(command)}")
        return (f"Команда отклонена защитой ({reason}). Не предлагай её "
                f"снова и не ищи обходной путь.")
    if risk == "confirm" and not confirmed:
        log(f"[BASH] ЖДЁТ ПОДТВЕРЖДЕНИЯ ({mode}; {reason}): "
            f"{jarvis_guard.redact(command)}")
        if mode == "confirm_all":
            return (f"Это действие требует подтверждения: включён режим Астры "
                    f"«Всё с подтверждением» ({reason}). Опиши пользователю, что "
                    f"именно будет сделано, и дождись явного «да». Если он "
                    f"согласился — вызови run_bash ещё раз с той же командой, "
                    f"добавив в начало «!confirm ».")
        return (f"Это действие может изменить или удалить данные ({reason}). "
                f"Без явного подтверждения не выполню. Спроси пользователя "
                f"словами, что именно будет сделано, и дождись «да». Если он "
                f"согласился — вызови run_bash ещё раз с той же командой, "
                f"добавив в начало «!confirm ».")
    bad = [rx for rx in DANGEROUS if re.search(rx, command, re.I)]
    if bad and not confirmed and mode != "allow_all":
        log(f"[BASH] ОТКЛОНЕНО ({mode}): {command}")
        return (f"Команда отклонена правилами безопасности "
                f"(шаблон: {bad[0]}). Не предлагай опасные команды.")
    sudo_here = bool(re.search(r"(?<!\w)sudo(?!\w)", command))
    if sudo_here:
        ok, why = _sudo_install_check(command)
        if not ok:
            log(f"[BASH] ОТКЛОНЕНО (sudo): {command}")
            return ("sudo разрешён только для установки пакетов штатным "
                    "менеджером системы — лучше вызывай install_package. "
                    f"Отказ: {why}. Ничего не выполнено.")
    global_rx = [rx for rx in GLOBAL if re.search(rx, command, re.I)]
    if global_rx and not confirmed and mode != "allow_all":
        log(f"[BASH] ЖДЁТ ПОДТВЕРЖДЕНИЯ ({mode}): {command}")
        if mode == "confirm_all":
            return ("Это меняет систему целиком (глобальная настройка) и "
                    "требует подтверждения в режиме «Всё с подтверждением». "
                    "Спроси пользователя словами и после явного «да» повтори "
                    "вызов с той же командой и префиксом «!confirm ».")
        return ("Это меняет систему целиком (глобальная настройка), без "
                "подтверждения не выполню. Спроси пользователя словами: что "
                "именно сделает команда и нужно ли перезайти в сеанс. Если "
                "он явно согласился — вызови run_bash ещё раз с той же "
                "командой, добавив в начало префикс «!confirm » "
                "(например «!confirm sudo localectl …»). Если не согласился "
                "— ничего не выполняй.")
    pw_input: str | None = None
    if sudo_here and _sudo_install_check(command)[0]:
        pw = _sudo_password()
        if pw:                  # пароль из хранилища: без вопроса в TTY
            command = re.sub(r"^\s*sudo\b", "sudo -S -p ''", command, count=1)
            pw_input = pw + "\n"
    workdir = cwd if cwd and Path(cwd).is_dir() else str(HERE)
    t = time.perf_counter()
    log(f"[BASH] $ {jarvis_guard.redact(command)}"
        + (f"  (в {workdir})" if workdir != str(HERE) else ""))
    timeout = cfg.exec_timeout
    if sudo_here:
        timeout = max(timeout, 300.0)
        log("[BASH] установка пакета через sudo"
            + ("" if pw_input else ": пароль спросят в окне ассистента"))
    try:
        proc = subprocess.run(
            command, shell=True, cwd=workdir, capture_output=True,
            text=True, timeout=timeout, input=pw_input,
            env=jarvis_guard.clean_env({**os.environ, "TERM": "dumb",
                                        "LANG": "C.UTF-8"}),
        )
    except subprocess.TimeoutExpired:
        took = time.perf_counter() - t
        logerr(f"[BASH] таймаут {timeout} с")
        return f"Команда убита по таймауту {timeout} с: {command}"
    took = time.perf_counter() - t
    out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    out = jarvis_guard.redact(out.strip()) or "(пустой вывод)"
    log(f"[BASH] код {proc.returncode}, {took:.2f} с, {len(out)} зн. вывода")
    return _truncate(out, cfg.exec_out_limit)


_DAYS = ["понедельник", "вторник", "среда", "четверг", "пятница",
         "суббота", "воскресенье"]
_MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
           "августа", "сентября", "октября", "ноября", "декабря"]


def _status_read(path: str, default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except Exception:                            # noqa: BLE001
        return default


def _status_cmd(argv: list[str], limit: int = 1200) -> str:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=3, env={**os.environ, "LC_ALL": "C"})
        return (proc.stdout or proc.stderr or "").strip()[:limit]
    except Exception:                            # noqa: BLE001
        return ""


def system_status(_args: dict, _cfg) -> str:
    """Короткая и безопасная сводка о машине для голосового ответа."""
    parts: list[str] = []
    try:
        load = os.getloadavg()
        cores = os.cpu_count() or 1
        parts.append(f"процессор: загрузка {load[0]:.1f} из {cores} ядер")
    except Exception:                            # noqa: BLE001
        pass
    try:
        mem = {}
        for line in _status_read("/proc/meminfo").splitlines():
            k, _, v = line.partition(":")
            mem[k] = int(v.strip().split()[0])
        total = mem.get("MemTotal", 0) / 1024 / 1024
        avail = mem.get("MemAvailable", 0) / 1024 / 1024
        if total:
            parts.append(f"память: свободно {avail:.1f} из {total:.1f} гигабайт")
    except Exception:                            # noqa: BLE001
        pass
    try:
        d = shutil.disk_usage(str(Path.home()))
        free = d.free / 1024**3
        total = d.total / 1024**3
        parts.append(f"диск: свободно {free:.1f} из {total:.1f} гигабайт")
    except Exception:                            # noqa: BLE001
        pass
    try:
        up = float(time.clock_gettime(time.CLOCK_BOOTTIME))
        h, m = int(up // 3600), int(up % 3600 // 60)
        parts.append(f"включён {h} ч {m} мин")
    except Exception:                            # noqa: BLE001
        pass
    bat = sorted(Path("/sys/class/power_supply").glob("BAT*"))
    if bat:
        cap = _status_read(str(bat[0] / "capacity"))
        state = _status_read(str(bat[0] / "status"))
        if cap:
            parts.append(f"батарея {cap}%"
                         + (f" ({state.lower()})" if state else ""))
    net = _status_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION",
                       "device", "status"], 800)
    active = []
    for line in net.splitlines():
        f = line.split(":")
        if len(f) >= 4 and f[2].lower() == "connected":
            active.append(f"{f[0]} ({f[3] or f[1]})")
    if not active:
        # NetworkManager не обязателен: на этой машине сетью управляет
        # systemd-networkd. Берём интерфейс из маршрута по умолчанию,
        # чтобы брифинг всё равно сообщил о наличии сети.
        routes = _status_cmd(["ip", "-4", "route", "show", "default"], 500)
        for line in routes.splitlines():
            match = re.search(r"\bdev\s+(\S+)", line)
            if match:
                iface = match.group(1)
                if iface not in active:
                    active.append(f"{iface} (ipv4)")
                break
    if not active:
        brief = _status_cmd(["ip", "-brief", "addr"], 500)
        for line in brief.splitlines():
            f = line.split()
            if (len(f) >= 2 and f[1].upper() in ("UP", "UNKNOWN")
                    and f[0] != "lo"):
                active.append(f[0])
                if len(active) >= 3:
                    break
    if active:
        parts.append("сеть: " + ", ".join(active[:3]))
    vol = _status_cmd(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], 300)
    pct = re.search(r"(\d+)%", vol)
    if pct:
        parts.append(f"громкость {pct.group(1)}%")
    if not parts:
        return "Не удалось собрать состояние системы, сэр."
    return "Система: " + "; ".join(parts) + "."


def get_time(_args: dict, cfg) -> str:
    now = time.localtime()
    load = os.getloadavg() if hasattr(os, "getloadavg") else (0.0, 0.0, 0.0)
    return (f"{_DAYS[now.tm_wday]}, {now.tm_mday} {_MONTHS[now.tm_mon - 1]} "
            f"{now.tm_year} г., {time.strftime('%H:%M:%S', now)}"
            f"\nЗагрузка CPU: {load[0]:.2f} (1м), {load[1]:.2f} (5м), "
              f"{load[2]:.2f} (15м)")


# --- Таймеры и напоминания ---------------------------------------------------
def _ensure_timers_loaded() -> None:
    """Один раз прочитать таймеры с диска (переживают перезапуск)."""
    global _TIMERS_LOADED, _TIMER_SEQ
    with _TIMERS_LOCK:
        if _TIMERS_LOADED:
            return
        _TIMERS_LOADED = True
        try:
            raw = json.loads(TIMERS_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = []
        except Exception as e:                    # noqa: BLE001
            logerr(f"[TIMER] не смог прочитать {TIMERS_FILE.name}: {e}")
            raw = []
        if not isinstance(raw, list):
            raw = []
        loaded: list[dict] = []
        max_id = 0
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                due = float(item.get("due"))
                tid = int(item.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if due <= 0:
                continue
            if tid <= 0:
                tid = len(loaded) + 1
            label = " ".join(str(item.get("label") or "").split())[:200]
            if not label:
                label = "Таймер"
            rec = {"id": tid, "due": due, "label": label,
                   "alarm": bool(item.get("alarm"))}
            try:
                created = float(item.get("created"))
            except (TypeError, ValueError):
                created = 0.0
            if 0 < created <= due:
                rec["created"] = created
            try:
                paused = float(item.get("paused_at") or 0)
            except (TypeError, ValueError):
                paused = 0.0
            if paused > 0:
                rec["paused_at"] = paused
            loaded.append(rec)
            max_id = max(max_id, tid)
        loaded.sort(key=lambda t: t["due"])
        _TIMERS[:] = loaded
        _TIMER_SEQ = max_id + 1
        if loaded:
            log(f"[TIMER] загружено таймеров: {len(loaded)}")


def _save_timers_locked() -> None:
    """Сохранить список таймеров атомарно и только для владельца."""
    try:
        payload = []
        for t in _TIMERS:
            rec = {"id": int(t["id"]), "due": round(float(t["due"]), 3),
                   "label": str(t["label"]),
                   "alarm": bool(t.get("alarm"))}
            try:
                created = float(t.get("created") or 0)
            except (TypeError, ValueError):
                created = 0.0
            if created > 0:
                rec["created"] = round(created, 3)
            try:
                paused = float(t.get("paused_at") or 0)
            except (TypeError, ValueError):
                paused = 0.0
            if paused > 0:
                rec["paused_at"] = round(paused, 3)
            payload.append(rec)
        tmp = TIMERS_FILE.with_name(TIMERS_FILE.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, TIMERS_FILE)
    except Exception as e:                        # noqa: BLE001
        logerr(f"[TIMER] не смог сохранить {TIMERS_FILE.name}: {e}")


def _take_due_timers(now: float | None = None) -> list[dict]:
    """Забрать сработавшие таймеры и сразу убрать их из хранилища."""
    with _TIMERS_LOCK:
        _ensure_timers_loaded()
        current = time.time() if now is None else float(now)
        due = [dict(t) for t in _TIMERS
               if not t.get("paused_at") and float(t["due"]) <= current]
        if not due:
            return []
        _TIMERS[:] = [t for t in _TIMERS
                      if t.get("paused_at") or float(t["due"]) > current]
        _save_timers_locked()
        due.sort(key=lambda t: t["due"])
        return due


def _timers_snapshot() -> list[dict]:
    with _TIMERS_LOCK:
        _ensure_timers_loaded()
        return [dict(t) for t in sorted(_TIMERS, key=lambda t: t["due"])]


def _add_timer(label: str, seconds: float, alarm: bool = False) -> dict:
    global _TIMER_SEQ
    with _TIMERS_LOCK:
        _ensure_timers_loaded()
        created = time.time()
        due = created + max(0.1, float(seconds))
        item = {"id": _TIMER_SEQ, "due": due, "created": created,
                "label": label or "Таймер", "alarm": bool(alarm)}
        _TIMER_SEQ += 1
        _TIMERS.append(item)
        _TIMERS.sort(key=lambda t: t["due"])
        _save_timers_locked()
        return dict(item)


def _drop_timers(predicate) -> list[dict]:
    """Удалить таймеры по условию; вернуть удалённые записи."""
    with _TIMERS_LOCK:
        _ensure_timers_loaded()
        kept: list[dict] = []
        removed: list[dict] = []
        for item in _TIMERS:
            if predicate(item):
                removed.append(dict(item))
            else:
                kept.append(item)
        if removed:
            _TIMERS[:] = kept
            _save_timers_locked()
        return removed


def _restore_timers(items: list[dict], delay: float = 0.0) -> None:
    """Вернуть сработавшие таймеры, если озвучку перебили кликом."""
    if not items:
        return
    with _TIMERS_LOCK:
        _ensure_timers_loaded()
        now = time.time()
        known = {int(t["id"]) for t in _TIMERS}
        for item in items:
            tid = int(item["id"])
            if tid in known:
                continue
            copy = dict(item)
            copy["due"] = max(float(copy["due"]), now + max(0.0, delay))
            _TIMERS.append(copy)
            known.add(tid)
        _TIMERS.sort(key=lambda t: t["due"])
        _save_timers_locked()


def _find_timer_locked(tid: int | None) -> dict | None:
    """Найти таймер по id; без id — ближайший по времени."""
    if not _TIMERS:
        return None
    if tid:
        for item in _TIMERS:
            if int(item.get("id") or 0) == int(tid):
                return item
        return None
    return min(_TIMERS, key=lambda t: float(t["due"]))


def _timer_remaining(item: dict, now: float | None = None) -> float:
    """Сколько осталось до срабатывания; у паузы время заморожено."""
    due = float(item["due"])
    paused = item.get("paused_at")
    current = time.time() if now is None else float(now)
    if paused:
        return max(0.0, due - float(paused))
    return max(0.0, due - current)


def _pause_timer(tid: int | None = None) -> dict | None:
    with _TIMERS_LOCK:
        _ensure_timers_loaded()
        item = _find_timer_locked(tid)
        if item is None:
            return None
        if not item.get("paused_at"):
            item["paused_at"] = time.time()
            _save_timers_locked()
        return dict(item)


def _resume_timer(tid: int | None = None) -> dict | None:
    with _TIMERS_LOCK:
        _ensure_timers_loaded()
        item = _find_timer_locked(tid)
        if item is None:
            return None
        paused = item.get("paused_at")
        if paused:
            now = time.time()
            try:
                shift = max(0.0, now - float(paused))
            except (TypeError, ValueError):
                shift = 0.0
            item["due"] = float(item["due"]) + shift
            item.pop("paused_at", None)
            _TIMERS.sort(key=lambda t: float(t["due"]))
            _save_timers_locked()
        return dict(item)


def _cancel_timer(tid: int) -> dict | None:
    removed = _drop_timers(lambda item: int(item.get("id") or 0) == int(tid))
    return removed[0] if removed else None


def _ensure_timer_window() -> None:
    """Запустить отдельное окно таймера (системный Python с GTK4)."""
    global _TIMER_WINDOW_PROC
    if not _TIMER_WINDOW_ENABLED:
        return
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return
    with _TIMER_WINDOW_LOCK:
        proc = _TIMER_WINDOW_PROC
        if proc is not None and proc.poll() is None:
            return
        script = TIMER_WINDOW_SCRIPT
        if not script.exists():
            return
        python = TIMER_WINDOW_PYTHON
        if not os.path.exists(python):
            python = shutil.which("python3") or ""
        if not python:
            return
        try:
            _TIMER_WINDOW_PROC = subprocess.Popen(
                [python, str(script)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, env=os.environ.copy())
            log("[TIMER] открыто окно таймера")
        except Exception as e:                    # noqa: BLE001
            logerr(f"[TIMER] не смог открыть окно таймера: {e}")


def _process_timer_controls_once() -> int:
    """Разобрать очередь команд от окна таймера; вернуть число команд."""
    try:
        paths = sorted(TIMERS_CTL_DIR.glob("*.json"))
    except OSError:
        return 0
    processed = 0
    for path in paths:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:                         # noqa: BLE001
            raw = None
        try:
            path.unlink()
        except OSError:
            pass
        if not isinstance(raw, dict):
            continue
        try:
            ts = raw.get("ts")
            if ts not in (None, "") and time.time() - float(ts) > 300:
                continue
            raw_id = raw.get("id")
            tid = int(raw_id) if raw_id not in (None, "") else None
        except (TypeError, ValueError):
            tid = None
        action = str(raw.get("action") or "").strip().lower()
        try:
            if action == "pause":
                _pause_timer(tid)
            elif action in ("resume", "unpause"):
                _resume_timer(tid)
            elif action in ("cancel", "stop", "remove"):
                if tid:
                    _cancel_timer(tid)
            elif action in ("show", "open"):
                _ensure_timer_window()
            processed += 1
        except Exception as e:                    # noqa: BLE001
            logerr(f"[TIMER] ошибка команды окна ({action}): {e}")
    return processed


def _timer_control_loop() -> None:
    while True:
        try:
            _process_timer_controls_once()
        except Exception as e:                    # noqa: BLE001
            logerr(f"[TIMER] ошибка очереди команд: {e}")
        time.sleep(0.3)


def _ru_count(n: int, one: str, few: str, many: str) -> str:
    n = max(0, int(n))
    last2 = n % 100
    last = n % 10
    if 11 <= last2 <= 14:
        word = many
    elif last == 1:
        word = one
    elif 2 <= last <= 4:
        word = few
    else:
        word = many
    return f"{n} {word}"


def _timer_duration_text(seconds: float) -> str:
    """Человеческая длительность для подтверждения и списка."""
    total = max(0, int(round(float(seconds))))
    if total < 60:
        return _ru_count(total, "секунду", "секунды", "секунд")
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        text = _ru_count(minutes, "минуту", "минуты", "минут")
        if sec:
            text += " " + _ru_count(sec, "секунду", "секунды", "секунд")
        return text
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        text = _ru_count(hours, "час", "часа", "часов")
        if minutes:
            text += " " + _ru_count(minutes, "минута", "минуты", "минут")
        return text
    days, hours = divmod(hours, 24)
    text = _ru_count(days, "день", "дня", "дней")
    if hours:
        text += " " + _ru_count(hours, "час", "часа", "часов")
    return text


def _timer_due_text(when: float) -> str:
    dt = datetime.fromtimestamp(float(when))
    today = datetime.now().date()
    hm = dt.strftime("%H:%M")
    if dt.date() == today:
        return f"сегодня в {hm}"
    if dt.date() == today + timedelta(days=1):
        return f"завтра в {hm}"
    return f"{dt.day} {_MONTHS[dt.month - 1]} в {hm}"


_DURATION_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*"
    r"(сек\w*|sec\w*|с|мин\w*|min\w*|м|час\w*|hour\w*|ч|"
    r"дн\w*|day\w*|день|дня|дней|сут\w*)(?![а-яa-z])",
    re.IGNORECASE,
)


def _timer_unit_seconds(unit: str) -> int:
    u = (unit or "").lower()
    if u.startswith(("сек", "sec")) or u in ("с", "s"):
        return 1
    if u.startswith(("мин", "min")) or u in ("м", "m"):
        return 60
    if u.startswith(("час", "hour")) or u in ("ч", "h"):
        return 3600
    if u.startswith(("дн", "day", "сут")) or u in ("день", "дня", "дней"):
        return 86400
    return 0


def _parse_duration_seconds(value) -> float | None:
    """Разобрать «10 минут», «1 час 30 минут», «полчаса» или число секунд."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        return seconds if seconds > 0 else None
    text = str(value).lower().replace("ё", "е").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:[.,]\d+)?", text):
        seconds = float(text.replace(",", "."))
        return seconds if seconds > 0 else None
    for phrase, seconds in {
        "полтора часа": 5400, "полторачаса": 5400,
        "полчаса": 1800, "пол часа": 1800,
        "полминуты": 30, "пол минуты": 30,
    }.items():
        if phrase in text:
            return float(seconds)
    if not re.search(r"\d", text):
        if re.search(r"\bчас\b", text):
            return 3600.0
        if re.search(r"\bминуту\b", text):
            return 60.0
    total = 0.0
    found = False
    for match in _DURATION_RE.finditer(text):
        try:
            number = float(match.group(1).replace(",", "."))
        except ValueError:
            continue
        factor = _timer_unit_seconds(match.group(2))
        if factor <= 0:
            continue
        total += number * factor
        found = True
    return total if found and total > 0 else None


def _parse_timer_at(value, now: float | None = None) -> float | None:
    """Разобрать «18:30», «завтра в 7:00» или просто «в 7»."""
    if value is None:
        return None
    text = str(value).lower().replace("ё", "е").strip()
    if not text:
        return None
    now_ts = time.time() if now is None else float(now)
    match = re.search(r"(\d{1,2})\s*[:.]\s*(\d{2})", text)
    if not match:
        match = re.search(r"(?:^|\bв\s+)(\d{1,2})\s+(\d{2})\b", text)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
    else:
        match = re.search(
            r"(?:^|\bв\s+)(\d{1,2})(?:\s*(?:час(?:а|ов)?|ч))?\b", text)
        if not match:
            return None
        hour, minute = int(match.group(1)), 0
    if "вечера" in text and 1 <= hour < 12:
        hour += 12
    elif "ночи" in text and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    now_dt = datetime.fromtimestamp(now_ts)
    target = now_dt.replace(hour=hour, minute=minute,
                            second=0, microsecond=0)
    if "послезавтра" in text:
        target += timedelta(days=2)
    elif "завтра" in text:
        target += timedelta(days=1)
    elif target <= now_dt:
        target += timedelta(days=1)
    return target.timestamp()


def _notify_timer(text: str, urgent: bool = False) -> None:
    """Показать системное уведомление о таймере, если есть notify-send."""
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.Popen(
            ["notify-send", "-a", "Ассистент", "-i", "dialog-information",
             "-u", "critical" if urgent else "normal",
             "-t", "0" if urgent else "10000", "--", "Ассистент", text],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except Exception as e:                        # noqa: BLE001
        logerr(f"[TIMER] не смог показать уведомление: {e}")


def _timer_alert_texts(label: str, alarm: bool) -> tuple[str, str, str]:
    """Заголовок и подпись для окна таймера, а также текст для истории."""
    clean = " ".join(str(label or "").split())[:200]
    if not clean:
        clean = "Будильник" if alarm else "Таймер"
    meaningful = clean.lower() not in GENERIC_TIMER_LABELS
    title = "Будильник сработал" if alarm else "Таймер сработал"
    if meaningful:
        return title, clean, f"{title}: {clean}."
    subtitle = "Пора вставать" if alarm else "Время вышло"
    return title, subtitle, f"{title}."


def _write_timer_chime(path: Path) -> None:
    """Синтезировать мягкий трёхнотный колокольчик в WAV (один раз в кэш)."""
    rate = 44100
    duration = 2.4
    count = int(rate * duration)
    t = np.arange(count, dtype=np.float64) / float(rate)
    mix = np.zeros(count, dtype=np.float64)
    notes = (
        (0.00, 783.99, 0.58),    # соль
        (0.16, 1046.50, 0.52),   # до
        (0.32, 1318.51, 0.46),   # ми
    )
    for start, freq, amp in notes:
        dt = t - start
        mask = dt >= 0
        if not np.any(mask):
            continue
        u = dt[mask]
        attack = 1.0 - np.exp(-u / 0.012)
        decay = np.exp(-u / 0.52)
        tone = (np.sin(2.0 * math.pi * freq * u)
                + 0.26 * np.sin(2.0 * math.pi * 2.0 * freq * u)
                + 0.08 * np.sin(2.0 * math.pi * 3.01 * freq * u)
                + 0.05 * np.sin(2.0 * math.pi * 0.5 * freq * u))
        mix[mask] += amp * attack * decay * tone
    dry = mix.copy()
    for delay_s, gain in ((0.12, 0.16), (0.24, 0.07)):
        shift = int(delay_s * rate)
        if 0 < shift < count:
            mix[shift:] += gain * dry[:-shift]
    fin = min(count, max(1, int(0.004 * rate)))
    fout = min(count, max(1, int(0.16 * rate)))
    mix[:fin] *= np.linspace(0.0, 1.0, fin)
    mix[count - fout:] *= np.linspace(1.0, 0.0, fout)
    peak = max(1e-9, float(np.max(np.abs(mix))))
    mix = mix / peak * 0.62
    pcm = np.clip(np.round(mix * 32767.0), -32768, 32767).astype("<i2")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with wave.open(str(tmp), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(pcm.tobytes())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _ensure_timer_chime() -> Path | None:
    """Путь к готовому звуку таймера; при отсутствии синтезирует его."""
    target = TIMER_CHIME_FILE
    try:
        if target.exists() and target.stat().st_size > 2000:
            return target
        with _TIMER_CHIME_LOCK:
            if target.exists() and target.stat().st_size > 2000:
                return target
            _write_timer_chime(target)
        return target
    except Exception as e:                        # noqa: BLE001
        logerr(f"[TIMER] не смог подготовить звук: {e}")
        return None


def _play_timer_chime() -> bool:
    """Проиграть приятный звук таймера, не блокируя голосовой цикл."""
    path = _ensure_timer_chime()
    if path is None:
        return False
    players = (
        ("paplay", ["paplay", str(path)]),
        ("pw-play", ["pw-play", str(path)]),
        ("aplay", ["aplay", "-q", str(path)]),
        ("ffplay", ["ffplay", "-nodisp", "-autoexit",
                    "-loglevel", "quiet", str(path)]),
    )
    last_error: Exception | None = None
    for exe, argv in players:
        found = shutil.which(exe)
        if not found:
            continue
        cmd = [found, *argv[1:]]
        try:
            subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            return True
        except Exception as e:                    # noqa: BLE001
            last_error = e
            continue
    if last_error is not None:
        logerr(f"[TIMER] не смог проиграть звук: {last_error}")
    return False


def _show_timer_alert(title: str, subtitle: str = "", *,
                      alarm: bool = False) -> bool:
    """Показать верхнее GTK-уведомление о сработавшем таймере."""
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return False
    script = TIMER_WINDOW_SCRIPT
    if not script.exists():
        return False
    python = TIMER_WINDOW_PYTHON
    if not os.path.exists(python):
        python = shutil.which("python3") or ""
    if not python:
        return False
    payload = {
        "title": str(title or ""),
        "subtitle": str(subtitle or ""),
        "alarm": bool(alarm),
        "duration_ms": TIMER_ALARM_ALERT_MS if alarm else TIMER_ALERT_MS,
    }
    try:
        subprocess.Popen(
            [python, str(script), "--alert",
             json.dumps(payload, ensure_ascii=False)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
            env=os.environ.copy())
        return True
    except Exception as e:                        # noqa: BLE001
        logerr(f"[TIMER] не смог показать уведомление: {e}")
        return False


def _announce_due_timers(cfg, history: list[dict] | None = None) -> bool:
    """Показать сработавшие таймеры: приятный звук вместо озвучки."""
    if MIC_GATE.is_set() or FORCE_INTERRUPT.is_set():
        return False
    due = _take_due_timers()
    if not due:
        return False
    try:
        _play_timer_chime()
    except Exception as e:                        # noqa: BLE001
        logerr(f"[TIMER] не смог проиграть звук: {e}")
    for i, item in enumerate(due):
        label = " ".join(str(item.get("label") or "Таймер").split())
        alarm = bool(item.get("alarm"))
        title, subtitle, text = _timer_alert_texts(label, alarm)
        log(f"[TIMER] сработал #{item.get('id')}: {label}")
        shown = False
        try:
            shown = bool(_show_timer_alert(title, subtitle, alarm=alarm))
        except Exception as e:                    # noqa: BLE001
            logerr(f"[TIMER] не смог показать уведомление: {e}")
        if not shown:
            # Если верхнее окно недоступно (например, нет графической
            # сессии), остаётся хотя бы системное уведомление.
            _notify_timer(text, urgent=alarm)
        if history is not None:
            history.append({"role": "assistant", "content": text})
        if FORCE_INTERRUPT.is_set():
            # Пользователь перебил сигнал. Остальные не теряем —
            # вернём через минуту.
            _restore_timers(due[i + 1:], delay=60.0)
            break
    state_set("waiting")
    return True


def timer(args: dict, cfg) -> str:
    """Инструмент таймеров: set/list/cancel."""
    action = str(args.get("action") or "set").strip().lower()
    if action in ("set", "add", "create", "поставить", "создать"):
        raw_seconds = args.get("seconds")
        secs: float | None = None
        if raw_seconds not in (None, ""):
            try:
                secs = float(str(raw_seconds).replace(",", "."))
            except (TypeError, ValueError):
                secs = _parse_duration_seconds(raw_seconds)
        if secs is not None and secs <= 0:
            secs = None
        duration = args.get("duration")
        if secs is None and duration not in (None, ""):
            secs = _parse_duration_seconds(duration)
        due: float | None = None
        if secs is not None and secs > 0:
            due = time.time() + secs
        else:
            at = args.get("at")
            if at not in (None, ""):
                at_text = str(at).lower().replace("ё", "е")
                # Иногда модель кладёт длительность в at. Не превращаем
                # «10 минут» в 10:00 следующего дня.
                at_is_duration = (
                    "через" in at_text
                    or bool(re.search(r"(минут|секунд|полчас|полминут)",
                                     at_text)))
                due = None if at_is_duration else _parse_timer_at(at)
                if due is None:
                    fallback = _parse_duration_seconds(at)
                    if fallback:
                        due = time.time() + fallback
                    else:
                        return ("Не понял время, сэр. Скажи, например: "
                                "«через 10 минут» или «в 18:30».")
                secs = max(0.0, due - time.time())
            else:
                return ("Не указано время таймера. Нужно «через 10 минут» "
                        "или «в 18:30».")
        if due is None:
            return "Не удалось рассчитать время таймера."
        left = max(0.0, due - time.time())
        if left > MAX_TIMER_SECONDS:
            return "Слишком длинный таймер, сэр. Максимум — один год."
        alarm = bool(args.get("alarm"))
        label = " ".join(str(args.get("label") or "").split())
        label = label.strip(" .,;:—-")[:200] or ("Будильник" if alarm
                                                 else "Таймер")
        item = _add_timer(label, left, alarm=alarm)
        _ensure_timer_window()
        when = _timer_due_text(float(item["due"]))
        length = _timer_duration_text(left)
        if alarm:
            return (f"Будильник #{item['id']} на {length} поставлен, "
                    f"сработает {when}.")
        if label.lower() in ("таймер", "напоминание"):
            return (f"Таймер #{item['id']} на {length} поставлен, "
                    f"сработает {when}.")
        return (f"Напоминание #{item['id']} «{label}» через {length}, "
                f"сработает {when}.")

    if action in ("list", "show", "список", "показать"):
        items = _timers_snapshot()
        if not items:
            return "Активных таймеров и напоминаний нет."
        # «Покажи таймер» заодно возвращает окно, если его скрыли крестиком.
        _ensure_timer_window()
        now = time.time()
        lines = ["Активные таймеры:"]
        for item in items:
            paused = bool(item.get("paused_at"))
            left = _timer_remaining(item, now)
            tail = " — на паузе" if paused else ""
            lines.append(
                f"#{item['id']} через {_timer_duration_text(left)} "
                f"({_timer_due_text(float(item['due']))}): "
                f"{item['label']}{tail}")
        return "\n".join(lines)

    if action in ("pause", "пауза", "приостановить", "приостанови"):
        tid = 0
        if args.get("id") not in (None, ""):
            try:
                tid = int(args.get("id"))
            except (TypeError, ValueError):
                tid = 0
        item = _pause_timer(tid)
        if item is None:
            return "Такого таймера нет."
        return (f"Таймер #{item['id']} на паузе, осталось "
                f"{_timer_duration_text(_timer_remaining(item))}.")

    if action in ("resume", "продолжить", "возобновить", "возобнови"):
        tid = 0
        if args.get("id") not in (None, ""):
            try:
                tid = int(args.get("id"))
            except (TypeError, ValueError):
                tid = 0
        item = _resume_timer(tid)
        if item is None:
            return "Такого таймера нет."
        when = _timer_due_text(float(item["due"]))
        return (f"Таймер #{item['id']} продолжает идти, осталось "
                f"{_timer_duration_text(_timer_remaining(item))}, "
                f"сработает {when}.")

    if action in ("cancel", "delete", "remove", "отменить", "удалить"):
        if bool(args.get("all")):
            removed = _drop_timers(lambda _item: True)
            if not removed:
                return "Активных таймеров и напоминаний нет."
            return f"Отменил все таймеры: {len(removed)}."
        tid = 0
        if args.get("id") not in (None, ""):
            try:
                tid = int(args.get("id"))
            except (TypeError, ValueError):
                tid = 0
        label = " ".join(str(args.get("label") or "").split()).lower()
        if tid:
            removed = _drop_timers(
                lambda item: int(item.get("id") or 0) == tid)
        elif label:
            removed = _drop_timers(
                lambda item: label in str(item.get("label") or "").lower())
        else:
            return ("Укажи номер таймера, слово из напоминания или all=true, "
                    "чтобы отменить все.")
        if not removed:
            return "Такого таймера нет."
        ids = ", ".join(f"#{item['id']}" for item in removed)
        return f"Отменил таймер {ids}."

    return ("Неизвестное действие таймера. Допустимо: set, list, cancel, "
            "pause, resume.")


# --- Медиа ------------------------------------------------------------------
_MEDIA_ACTIONS = {"play", "pause", "play_pause", "next", "previous", "status"}
_MEDIA_ALIASES = {
    "пауза": "pause", "останови": "pause", "остановить": "pause",
    "приостанови": "pause", "стоп": "pause", "stop": "pause",
    "останови полностью": "pause",
    "продолжи": "play", "продолжить": "play", "играй": "play",
    "включи": "play", "включи обратно": "play", "возобнови": "play",
    "переключи": "play_pause", "toggle": "play_pause",
    "следующий": "next", "следующий трек": "next", "вперёд": "next",
    "вперед": "next", "дальше": "next",
    "предыдущий": "previous", "предыдущий трек": "previous",
    "назад": "previous", "верни": "previous",
    "статус": "status", "что играет": "status", "какой трек": "status",
}
_MEDIA_RU = {"Playing": "играет", "Paused": "на паузе",
             "Stopped": "остановлен"}
_MEDIA_NAMES = {
    "chromium": "Chromium", "chrome": "Chrome", "firefox": "Firefox",
    "cassette": "Cassette", "spotify": "Spotify", "vlc": "VLC", "mpv": "mpv",
    "rhythmbox": "Rhythmbox", "audacious": "Audacious",
    "clementine": "Clementine", "elisa": "Elisa",
    "strawberry": "Strawberry", "parole": "Parole",
    "dragon": "Dragon Player", "brave": "Brave", "vivaldi": "Vivaldi",
    "opera": "Opera", "edge": "Edge",
}
_MEDIA_BROWSERS = ("chromium", "chrome", "google-chrome", "firefox",
                   "brave", "vivaldi", "opera", "edge", "microsoft-edge")


def _media_run(exe: str, player: str | None, *args: str,
               timeout: float = 6.0) -> subprocess.CompletedProcess:
    cmd = [exe] + (["-p", player] if player else []) + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "LANG": "C.UTF-8"})


def _media_players(exe: str) -> list[str]:
    try:
        p = _media_run(exe, None, "-l", timeout=4.0)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()]


def _media_status(exe: str, player: str) -> str:
    try:
        p = _media_run(exe, player, "status", timeout=4.0)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (p.stdout or "").strip()


def _media_meta(exe: str, player: str) -> tuple[str, str, str]:
    """(trackid, title, artist) — чтобы проверить, что трек правда сменился."""
    try:
        p = _media_run(exe, player, "metadata", "--format",
                       "{{mpris:trackid}}\t{{title}}\t{{artist}}", timeout=4.0)
    except (OSError, subprocess.TimeoutExpired):
        return "", "", ""
    if p.returncode != 0:
        return "", "", ""
    parts = (p.stdout or "").rstrip("\n").split("\t")
    parts += [""] * (3 - len(parts))
    return parts[0].strip(), parts[1].strip(), parts[2].strip()


def _media_now(exe: str, player: str) -> str:
    _tid, title, artist = _media_meta(exe, player)
    if not title:
        return ""
    return f"«{title}»" + (f" — {artist}" if artist else "")


def _media_friendly(player: str) -> str:
    low = player.lower()
    for key, label in _MEDIA_NAMES.items():
        if key in low:
            return label
    parts = player.split(".")
    last = parts[-1]
    if last[:1].isupper():
        return last
    first = parts[0]
    return first[:1].upper() + first[1:]


def _media_is_browser(player: str) -> bool:
    low = player.lower()
    return any(b in low for b in _MEDIA_BROWSERS)


def _media_pick(exe: str, prefer: str = "active", target: str = "",
                explicit: bool = False) -> tuple[str, str, list[str]]:
    """Выбрать плеер: target music/video, explicit — так сказал пользователь."""
    names = _media_players(exe)
    if not names:
        return "", "", []
    statuses = {n: _media_status(exe, n) for n in names}
    if target in ("music", "video"):
        def cat(n: str) -> str:
            return "video" if _media_is_browser(n) else "music"

        def active(n: str) -> bool:
            return statuses.get(n) in ("Playing", "Paused")

        if explicit:
            names = [n for n in names if cat(n) == target]
        else:
            pref = [n for n in names if cat(n) == target]
            other = [n for n in names if cat(n) != target]
            names = ([n for n in pref if active(n)]
                     or [n for n in other if active(n)]
                     or pref or other)
    if not names:
        return "", "", []
    order = ({"Paused": 0, "Stopped": 1, "Playing": 2} if prefer == "paused"
             else {"Playing": 0, "Paused": 1, "Stopped": 2})
    name = min(names, key=lambda n: (order.get(statuses.get(n, ""), 3),
                                     names.index(n)))
    return name, statuses.get(name, ""), names


def _media_all_status(exe: str) -> str:
    names = _media_players(exe)
    if not names:
        return ""
    rows = [(n, _media_status(exe, n)) for n in names]
    active = [(n, st) for n, st in rows if st in ("Playing", "Paused")]
    if not active:
        return ""
    parts = []
    for n, st in active:
        state = _MEDIA_RU.get(st, st.lower() or "неизвестно")
        now = _media_now(exe, n)
        parts.append(f"{_media_friendly(n)}: {state}"
                     + (f" — {now}" if now else ""))
    return "; ".join(parts) + "."


def _media_can(player: str, prop: str) -> bool | None:
    """Спросить у MPRIS CanGoNext/CanGoPrevious; None — не удалось узнать."""
    bus = f"org.mpris.MediaPlayer2.{player}"
    variants = (
        ["busctl", "--user", "get-property", bus, "/org/mpris/MediaPlayer2",
         "org.mpris.MediaPlayer2.Player", prop],
        ["gdbus", "call", "--session", "--dest", bus,
         "--object-path", "/org/mpris/MediaPlayer2", "--method",
         "org.freedesktop.DBus.Properties.Get",
         "org.mpris.MediaPlayer2.Player", prop],
    )
    for cmd in variants:
        exe = shutil.which(cmd[0])
        if not exe:
            continue
        try:
            p = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True,
                               timeout=4.0,
                               env={**os.environ, "LANG": "C.UTF-8"})
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode != 0:
            continue
        out = (p.stdout or "").lower()
        if "true" in out:
            return True
        if "false" in out:
            return False
    return None


def _media_err(p: subprocess.CompletedProcess) -> str:
    err = " ".join(((p.stderr or "") + " " + (p.stdout or "")).split())
    return err[:160] or f"код {p.returncode}"


def media_control(args: dict, cfg) -> str:
    """Пауза/продолжить, следующий/предыдущий трек — через playerctl."""
    raw = str(args.get("action") or "").strip().lower()
    action = _MEDIA_ALIASES.get(raw, raw)
    if action not in _MEDIA_ACTIONS:
        return ("Неизвестное действие media_control. Допустимо: pause, play, "
                "play_pause, next, previous, status.")

    exe = shutil.which("playerctl")
    if not exe:
        return ("playerctl не установлен. Поставь пакет playerctl через "
                "install_package и повтори.")

    target = str(args.get("target") or "").strip().lower()
    if target not in ("music", "video"):
        target = ""
    explicit = bool(target)

    if action == "status" and not target:
        report = _media_all_status(exe)
        return report or "Нет активного плеера: сейчас ничего не играет."

    default = str(getattr(cfg, "media_default", "music") or "music").lower()
    if default not in ("music", "video", "ask"):
        default = "music"
    if not target:
        if default == "ask":
            _set_pending_media(action)
            return ("Пользователь не уточнил, что именно — музыку или видео. "
                    "Ничего не выполняй; спроси одним коротким вопросом: "
                    "«Музыку или видео сэр?» и дождись ответа.")
        target = default

    prefer = "paused" if action == "play" else "active"
    name, status, names = _media_pick(exe, prefer=prefer, target=target,
                                      explicit=explicit)
    if not name:
        if target == "music":
            return "Нет активного музыкального плеера: музыка сейчас не играет."
        if target == "video":
            return "Нет активного видео/браузера: видео сейчас не играет."
        return "Нет активного плеера: сейчас ничего не играет."
    friendly = _media_friendly(name)

    if action == "status":
        state = _MEDIA_RU.get(status, status.lower() or "неизвестно")
        now = _media_now(exe, name)
        tail = f" — {now}" if now else ""
        return f"{friendly}: {state}{tail}."

    if action in ("next", "previous"):
        prop = "CanGoNext" if action == "next" else "CanGoPrevious"
        if _media_can(name, prop) is False:
            what = "следующий" if action == "next" else "предыдущий"
            return (f"{friendly} не умеет переключать на {what} трек: сайт "
                    "или плейлист не поддерживает это действие.")
        before = _media_meta(exe, name)
        try:
            p = _media_run(exe, name, action)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"Не удалось переключить трек в {friendly}: {e}"
        if p.returncode != 0:
            return (f"Не удалось переключить трек в {friendly}: "
                    f"{_media_err(p)}")
        time.sleep(0.15)
        after = _media_meta(exe, name)
        if before[0] and after[0] and before[0] == after[0]:
            what = "следующий" if action == "next" else "предыдущий"
            return (f"{friendly} не переключил на {what} трек: похоже, "
                    "плейлист закончился или сайт не поддерживает.")
        now = _media_now(exe, name)
        label = "Следующий" if action == "next" else "Предыдущий"
        return f"{label}: {friendly}" + (f" — {now}" if now else "") + "."

    if action == "pause" and status != "Playing":
        state = "на паузе" if status == "Paused" else "остановлен"
        return f"Уже {state}: {friendly}."
    if action == "play" and status == "Playing":
        now = _media_now(exe, name)
        return f"Уже играет: {friendly}" + (f" — {now}" if now else "") + "."

    cmd = {"pause": "pause", "play": "play", "play_pause": "play-pause"}[action]
    try:
        p = _media_run(exe, name, cmd)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"Не удалось ({action}) в {friendly}: {e}"
    if p.returncode != 0:
        return f"Не удалось ({action}) в {friendly}: {_media_err(p)}"

    time.sleep(0.15)
    new_status = _media_status(exe, name) or status
    if action == "play_pause":
        state = _MEDIA_RU.get(new_status, new_status.lower() or "неизвестно")
        now = _media_now(exe, name)
        return (f"{state.capitalize()}: {friendly}"
                + (f" — {now}" if now else "") + ".")
    label = {"pause": "Пауза", "play": "Продолжаю"}[action]
    now = _media_now(exe, name)
    return f"{label}: {friendly}" + (f" — {now}" if now else "") + "."


# --- Громкость отдельных приложений -----------------------------------------
_APP_VOLUME_ACTIONS = {"status", "set", "mute", "unmute", "toggle_mute", "open"}
_APP_VOLUME_ALIASES = {
    "list": "status", "показать": "status", "громкость": "status",
    "volume": "set", "set_volume": "set", "поставить": "set",
    "mute_toggle": "toggle_mute", "переключить": "toggle_mute",
}
_AUDIO_GENERIC_MEDIA = {"playback", "playback stream", "audio stream"}
# как пользователь называет приложения -> подстроки в application.name
_AUDIO_ALIASES = {
    "телеграм": ("telegram", "ayugram"),
    "телега": ("telegram", "ayugram"),
    "аюграм": ("ayugram",),
    "хром": ("chrome", "chromium"),
    "chrome": ("chrome", "chromium"),
    "гугл хром": ("chrome", "chromium"),
    "файрфокс": ("firefox",),
    "файерфокс": ("firefox",),
    "фаерфокс": ("firefox",),
    "firefox": ("firefox",),
    "кассета": ("cassette",),
    "cassette": ("cassette",),
    "опен код": ("opencode",),
    "опенкод": ("opencode",),
    "opencode": ("opencode",),
    "спотифай": ("spotify",),
    "spotify": ("spotify",),
    "влц": ("vlc",),
    "vlc": ("vlc",),
    "мпв": ("mpv",),
    "mpv": ("mpv",),
}


def _audio_streams() -> tuple[list[dict], str]:
    """Разобрать pactl list sink-inputs: потоки приложений и их громкость."""
    exe = shutil.which("pactl")
    if not exe:
        return [], ("pactl не установлен. Поставь пакет libpulse (Arch) или "
                    "pulseaudio-utils (Debian/Ubuntu) через install_package.")
    try:
        p = subprocess.run([exe, "list", "sink-inputs"], capture_output=True,
                           text=True, timeout=6.0,
                           env={**os.environ, "LC_ALL": "C", "LANG": "C"})
    except (OSError, subprocess.TimeoutExpired) as e:
        return [], f"Не удалось прочитать аудиопотоки: {e}"
    if p.returncode != 0:
        return [], f"pactl вернул ошибку: {_media_err(p)}"

    streams: list[dict] = []
    cur: dict | None = None
    for line in (p.stdout or "").splitlines():
        m = re.match(r"^\s*Sink Input #(\d+)\s*$", line)
        if m:
            cur = {"index": int(m.group(1)), "app": "", "binary": "",
                   "node": "", "media": "", "volume": None,
                   "mute": False, "corked": False}
            streams.append(cur)
            continue
        if cur is None:
            continue
        s = line.strip()
        if s.startswith("Mute:"):
            cur["mute"] = s.split(":", 1)[1].strip().lower() == "yes"
            continue
        if s.startswith("Corked:"):
            cur["corked"] = s.split(":", 1)[1].strip().lower() == "yes"
            continue
        if s.startswith("Volume:") and cur["volume"] is None:
            mm = re.search(r"(\d+)%", s)
            if mm:
                cur["volume"] = int(mm.group(1))
            continue
        key, sep, val = s.partition(" = ")
        if not sep:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
            val = val[1:-1]
        if key == "application.name":
            cur["app"] = val
        elif key == "application.process.binary":
            cur["binary"] = val
        elif key == "node.name":
            cur["node"] = val
        elif key == "media.name":
            cur["media"] = val
    return streams, ""


def _audio_app(stream: dict) -> str:
    return (stream.get("app") or stream.get("binary")
            or stream.get("node") or "без имени").strip()


def _audio_label(stream: dict) -> str:
    app = _audio_app(stream)
    vol = (f"{stream.get('volume')}%"
           if stream.get("volume") is not None else "громкость неизвестна")
    flags = []
    if stream.get("mute"):
        flags.append("без звука")
    if stream.get("corked"):
        flags.append("неактивен")
    tail = f", {', '.join(flags)}" if flags else ""
    media = (stream.get("media") or "").strip()
    extra = (f" — {media}" if media
             and media.lower() not in _AUDIO_GENERIC_MEDIA else "")
    return f"{app} (#{stream.get('index')}, {vol}{tail}){extra}"


def _audio_match(streams: list[dict], query: str) -> tuple[list[dict], list[str]]:
    """Потоки по имени приложения; при неоднозначности — список имён."""
    q = " ".join(str(query or "").split()).lower()
    if not q:
        return [], []
    exact = [s for s in streams if _audio_app(s).lower() == q]
    if exact:
        return exact, []
    terms = {q}
    for key, values in _AUDIO_ALIASES.items():
        if key in q:
            terms.update(values)

    def hit(stream: dict) -> bool:
        hay = " ".join((_audio_app(stream), str(stream.get("binary") or ""),
                        str(stream.get("node") or ""),
                        str(stream.get("media") or ""))).lower()
        return any(term in hay for term in terms)

    hits = [s for s in streams if hit(s)]
    names = sorted({_audio_app(s) for s in hits})
    if len(names) > 1:
        return [], names
    return hits, []


def _audio_volume_arg(raw) -> str | None:
    """«50», «50%», «+10», «-15» -> аргумент pactl; None, если некорректно."""
    if raw is None:
        return None
    s = str(raw).strip().lower().replace("%", "").replace(",", ".")
    if not s:
        return None
    relative = s[0] in "+-"
    try:
        value = float(s)
    except ValueError:
        return None
    if relative:
        if not -100 <= value <= 100:
            return None
        return f"{value:+g}%"
    if not 0 <= value <= 150:
        return None
    return f"{value:g}%"


# --- Системная и общая громкость --------------------------------------------
_VOLUME_ACTIONS = {"status", "set", "up", "down", "mute", "unmute",
                   "toggle_mute", "streams", "open"}
_VOLUME_ACTION_ALIASES = {
    "list": "status", "показать": "status", "громкость": "status",
    "volume": "set", "set_volume": "set", "поставить": "set",
    "установить": "set", "raise": "up", "louder": "up", "громче": "up",
    "погромче": "up", "прибавить": "up", "увеличить": "up",
    "поднять": "up", "повысить": "up", "lower": "down",
    "quieter": "down", "тише": "down", "потише": "down",
    "убавить": "down", "уменьшить": "down", "снизить": "down",
    "приглушить": "down", "mute_toggle": "toggle_mute",
    "переключить": "toggle_mute", "toggle": "toggle_mute",
    "apps": "streams", "потоки": "streams", "приложения": "streams",
    "mixer": "open", "микшер": "open",
}
# Так модель может назвать систему в поле app — не принимаем её за приложение.
_SYSTEM_VOLUME_ALIASES = {
    "система", "системная", "системную", "системной", "системы",
    "системный", "system", "вся система", "всей системе", "все", "all",
    "общая", "общую", "общей", "громкость системы", "системная громкость",
}
_RU_NUMBER_WORDS = {
    "один": 1, "одну": 1, "одного": 1, "два": 2, "две": 2, "двух": 2,
    "три": 3, "трех": 3, "четыре": 4, "четырех": 4, "пять": 5, "пяти": 5,
    "шесть": 6, "шести": 6, "семь": 7, "семи": 7, "восемь": 8,
    "восьми": 8, "девять": 9, "девяти": 9, "десять": 10, "десяти": 10,
    "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13,
    "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80,
    "девяносто": 90, "сто": 100,
}


def _parse_number_text(raw) -> tuple[float, bool] | None:
    """Разобрать число для громкости: «50», «50%», «+10», «минус десять».

    Возвращает (значение, был_ли_явный_знак). None — если это не число.
    """
    if raw is None:
        return None
    s = str(raw).strip().lower().replace("ё", "е").replace(",", ".")
    if not s:
        return None
    s = s.replace("%", " ")
    s = re.sub(r"\bплюс\b", "+", s)
    s = re.sub(r"\bминус\b", "-", s)
    s = s.replace("+", " + ").replace("-", " - ")
    skip = {"на", "до", "процентов", "процента", "процент",
            "пунктов", "пункта", "пункт", "пункты", "по"}
    sign = 0
    total = 0.0
    found = False
    for token in s.split():
        token = token.strip(".,;:!?")
        if not token or token in skip:
            continue
        if token in ("+", "-"):
            sign = 1 if token == "+" else -1
            continue
        if token in _RU_NUMBER_WORDS:
            total += float(_RU_NUMBER_WORDS[token])
            found = True
            continue
        if token == "полтора":
            total += 1.5
            found = True
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", token):
            total += float(token)
            found = True
            continue
        return None
    if not found:
        return None
    return (sign * total if sign else total), sign != 0


def _volume_pactl_arg(raw) -> str | None:
    """Громкость для pactl: абсолютная «50%» или относительная «+10%»/«-5%»."""
    parsed = _parse_number_text(raw)
    if parsed is None:
        return None
    value, signed = parsed
    if not math.isfinite(value):
        return None
    if signed:
        if not -100 <= value <= 100:
            return None
        return f"{value:+g}%"
    if not 0 <= value <= 150:
        return None
    return f"{value:g}%"


def _parse_volume_step(raw, default: float = 5.0) -> float | None:
    """Шаг изменения громкости в пунктах; пусто — 5, иначе 1..100."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return float(default)
    parsed = _parse_number_text(raw)
    if parsed is None:
        return None
    value = abs(float(parsed[0]))
    if not math.isfinite(value) or value <= 0:
        return None
    return min(100.0, value)


def _volume_step_from_args(args: dict) -> float | None:
    for key in ("step", "value", "volume"):
        val = args.get(key)
        if val not in (None, ""):
            return _parse_volume_step(val)
    return _parse_volume_step(None)


def _system_volume_state() -> tuple[int | None, bool | None]:
    """Текущая громкость и mute системного выхода по умолчанию."""
    pct: int | None = None
    muted: bool | None = None
    vol_r = _pulse(["get-sink-volume", "@DEFAULT_SINK@"])
    if vol_r is not None and getattr(vol_r, "returncode", 1) == 0:
        m = re.search(r"(\d+)%", getattr(vol_r, "stdout", "") or "")
        if m:
            pct = int(m.group(1))
    mute_r = _pulse(["get-sink-mute", "@DEFAULT_SINK@"])
    if mute_r is not None and getattr(mute_r, "returncode", 1) == 0:
        txt = (getattr(mute_r, "stdout", "") or "").lower()
        if "yes" in txt:
            muted = True
        elif "no" in txt:
            muted = False
    return pct, muted


def volume(args: dict, cfg) -> str:
    """Громкость: по умолчанию всей системы, приложения — если app назван."""
    raw_action = str(args.get("action") or "").strip().lower()
    action = _VOLUME_ACTION_ALIASES.get(raw_action, raw_action)
    if action not in _VOLUME_ACTIONS:
        return ("Неизвестное действие volume. Допустимо: status, set, up, "
                "down, mute, unmute, toggle_mute, streams, open.")

    if action == "streams":
        sub_args: dict = {"action": "status"}
        app_name = " ".join(str(args.get("app") or "").split())
        if app_name:
            sub_args["app"] = app_name
        return app_volume(sub_args, cfg)

    app = " ".join(str(args.get("app") or "").split())
    if app.lower().replace("ё", "е") in _SYSTEM_VOLUME_ALIASES:
        app = ""
    stream_raw = args.get("stream")
    has_stream = stream_raw not in (None, "")
    if action == "open":
        return app_volume({"action": "open"}, cfg)

    # Отдельное приложение — только когда оно названо или указан поток.
    if app or has_stream:
        sub: dict = {"action": action}
        if app:
            sub["app"] = app
        if has_stream:
            sub["stream"] = stream_raw
        if action == "set":
            raw_val = args.get("value", args.get("volume"))
            if raw_val in (None, ""):
                return "Не указана громкость для установки."
            arg_val = _volume_pactl_arg(raw_val)
            if arg_val is None:
                return ("Некорректная громкость. Нужно число от 0 до 150 "
                        "(например 50) или изменение +10/-15.")
            sub["volume"] = arg_val
        elif action in ("up", "down"):
            step = _volume_step_from_args(args)
            if step is None:
                return "Некорректный шаг громкости: нужно число от 1 до 100."
            delta = -step if action == "down" else step
            sub["action"] = "set"
            sub["volume"] = f"{delta:+g}%"
        return app_volume(sub, cfg)

    # Системная громкость (@DEFAULT_SINK@).
    if action == "status":
        pct, muted = _system_volume_state()
        if pct is None:
            return "Не удалось узнать системную громкость."
        tail = ", звук выключен" if muted else ""
        return f"Системная громкость: {pct}%{tail}."

    if action in ("mute", "unmute", "toggle_mute"):
        mute_arg = {"mute": "1", "unmute": "0",
                    "toggle_mute": "toggle"}[action]
        res = _pulse(["set-sink-mute", "@DEFAULT_SINK@", mute_arg])
        if res is None or res.returncode != 0:
            return "Не удалось изменить звук системы."
        _pct, muted = _system_volume_state()
        if action == "mute" or muted is True:
            return "Звук системы выключен."
        if action == "unmute" or muted is False:
            return "Звук системы включён."
        return "Звук системы переключён."

    pactl_arg: str | None
    if action == "set":
        raw_val = args.get("value", args.get("volume"))
        if raw_val in (None, ""):
            return "Не указана громкость для установки."
        pactl_arg = _volume_pactl_arg(raw_val)
        if pactl_arg is None:
            return ("Некорректная громкость. Нужно число от 0 до 150 "
                    "(например 50) или изменение +10/-15.")
    else:  # up / down
        step = _volume_step_from_args(args)
        if step is None:
            return "Некорректный шаг громкости: нужно число от 1 до 100."
        delta = -step if action == "down" else step
        pactl_arg = f"{delta:+g}%"

    res = _pulse(["set-sink-volume", "@DEFAULT_SINK@", pactl_arg])
    if res is None or res.returncode != 0:
        return "Не удалось изменить громкость системы."
    pct, muted = _system_volume_state()
    if pct is not None:
        tail = ", звук выключен" if muted else ""
        return f"Системная громкость: {pct}%{tail}."
    return "Громкость системы изменена."


def _audio_current(streams: list[dict], indices: set[int]) -> list[dict]:
    return [s for s in streams if s.get("index") in indices]


def app_volume(args: dict, _cfg) -> str:
    """Громкость отдельного приложения через pactl; только по просьбе."""
    raw = str(args.get("action") or "").strip().lower()
    action = _APP_VOLUME_ALIASES.get(raw, raw)
    if action not in _APP_VOLUME_ACTIONS:
        return ("Неизвестное действие app_volume. Допустимо: status, set, "
                "mute, unmute, toggle_mute, open.")

    if action == "open":
        for name in ("pavucontrol-qt", "pavucontrol"):
            exe = shutil.which(name)
            if not exe:
                continue
            try:
                subprocess.Popen([exe], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            except OSError as e:
                return f"Не удалось открыть микшер: {e}"
            return f"Открыл микшер {Path(exe).name}."
        return ("Не нашёл графический микшер pavucontrol-qt/pavucontrol. "
                "Установи пакет pavucontrol-qt через install_package.")

    streams, err = _audio_streams()
    if err:
        return err
    if not streams:
        return "Нет активных аудиопотоков приложений: сейчас ничего не звучит."

    app = " ".join(str(args.get("app") or "").split())
    stream_raw = args.get("stream")
    stream_idx: int | None = None
    picked: list[dict] = []
    if stream_raw not in (None, ""):
        try:
            stream_idx = int(stream_raw)
        except (TypeError, ValueError):
            return "Некорректный номер аудиопотока: нужен целый номер из status."
        picked = [s for s in streams
                  if int(s.get("index", -1)) == stream_idx]
        if not picked:
            return (f"Нет аудиопотока #{stream_idx}. Сейчас: "
                    + "; ".join(_audio_label(s) for s in streams) + ".")
        if app:
            one, _amb = _audio_match(picked, app)
            if not one:
                return (f"Поток #{stream_idx} — это {_audio_label(picked[0])}, "
                        f"а не «{app}».")

    if action == "status":
        if stream_idx is not None:
            return _audio_label(picked[0]) + "."
        if not app:
            return "Аудиопотоки: " + "; ".join(_audio_label(s)
                                               for s in streams) + "."
        matched, ambiguous = _audio_match(streams, app)
        if ambiguous:
            return (f"Под «{app}» подходят: {', '.join(ambiguous)}. "
                    "Уточни, какое приложение.")
        if not matched:
            return (f"Не нашёл аудиопоток «{app}». Сейчас: "
                    + "; ".join(_audio_label(s) for s in streams) + ".")
        return "; ".join(_audio_label(s) for s in matched) + "."

    if stream_idx is not None:
        matched = picked
    else:
        if not app:
            return ("Не указано приложение. Спроси пользователя, у какого "
                    "приложения менять громкость; не угадывай.")
        matched, ambiguous = _audio_match(streams, app)
        if ambiguous:
            return (f"Под «{app}» подходят: {', '.join(ambiguous)}. "
                    "Уточни, какое приложение.")
        if not matched:
            return (f"Не нашёл аудиопоток «{app}». Сейчас: "
                    + "; ".join(_audio_label(s) for s in streams) + ".")

    volume = None
    if action == "set":
        volume = _audio_volume_arg(args.get("volume"))
        if volume is None:
            return ("Не указана или некорректна громкость. Нужно число от 0 "
                    "до 150 (например 50) или изменение +10/-15.")

    exe = shutil.which("pactl") or "pactl"
    touched: set[int] = set()
    failures: list[str] = []
    for s in matched:
        idx = int(s["index"])
        if action == "set":
            cmd = [exe, "set-sink-input-volume", str(idx), str(volume)]
        else:
            mute_arg = {"mute": "1", "unmute": "0",
                        "toggle_mute": "toggle"}[action]
            cmd = [exe, "set-sink-input-mute", str(idx), mute_arg]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=5.0,
                               env={**os.environ, "LC_ALL": "C", "LANG": "C"})
        except (OSError, subprocess.TimeoutExpired) as e:
            failures.append(f"#{idx}: {e}")
            continue
        if p.returncode != 0:
            failures.append(f"#{idx}: {_media_err(p)}")
        else:
            touched.add(idx)

    now, _ = _audio_streams()
    labels = [_audio_label(s) for s in _audio_current(now, touched)]
    if failures:
        return ("Не удалось изменить громкость: " + "; ".join(failures))
    what = "Громкость" if action == "set" else "Звук"
    if labels:
        return f"{what}: " + "; ".join(labels) + "."
    return "Громкость приложения изменена."


# --- Запуск приложений -------------------------------------------------------
# вежливые имена -> кандидаты запуска (argv) в порядке предпочтения.
# Кандидат берётся, только если его команда найдена в PATH; терминальные
# утилиты (btop) открываем внутри kitty
_APP_ALIASES = [
    (("браузер", "хром", "chrome", "гугл хром", "google chrome", "интернет"),
     (["google-chrome-stable"], ["chrome"], ["google-chrome"], ["firefox"])),
    # варианты произношения Firefox через STT — вплоть до «фейерфокс»
    (("файрфокс", "firefox", "мазила", "mozilla", "фейрфокс", "файерфокс",
      "фейерфокс", "фейрфоркс", "файрфоркс", "ферфокс", "фаирфокс",
      "файрфолкс", "фейерсокс", "фейфокс", "файэкс"),
     (["firefox"],)),
    (("файлы", "файловый менеджер", "проводник", "дельфин", "dolphin",
      "наутилус", "nautilus"),
     (["dolphin"], ["nautilus"], ["pcmanfm"], ["thunar"])),
    (("терминал", "консоль", "terminal"),
     (["kitty"], ["alacritty"], ["konsole"], ["foot"])),
    (("калькулятор", "calculator"),
     (["qalculate-qt"], ["qalculate-gtk"], ["kcalc"], ["gnome-calculator"],
      ["galculator"], ["speedcrunch"], ["deepin-calculator"], ["mate-calc"])),
    (("настройки", "параметры", "systemsettings"),
     (["systemsettings"], ["gnome-control-center"], ["xfce4-settings"])),
    (("редактор", "блокнот", "текстовый редактор", "mousepad", "gedit"),
     (["mousepad"], ["kate"], ["gedit"], ["xed"])),
    # ВАЖНО: стоит ДО алиаса «код» — иначе подстрока «код» внутри
    # «опен код» уводит запуск в VS Code
    (("опенкод", "опен код", "опен кад", "open code", "opencode", "опен-код",
      "опенкеф", "ай опен код", "ai open code"),
     (["opencode-desktop"],)),
    (("код", "vs code", "vscode", "ide"),
     (["code"], ["codium"])),
    (("плеер", "видео", "mpv"),
     (["mpv"], ["celluloid"], ["vlc"])),
    (("монитор ресурсов", "диспетчер задач", "btop", "htop"),
     (["plasma-systemmonitor"], ["gnome-system-monitor"],
      ["kitty", "-e", "btop"])),
]


def _resolve_app(name: str) -> list[str] | None:
    """Приложение -> argv для запуска. None, если ничего подходящего."""
    name = name.strip()
    low = name.lower()
    # готовая ссылка или существующий файл/путь — открываем через xdg-open
    if low.startswith(("http://", "https://")) or \
            Path(name).expanduser().exists():
        x = shutil.which("xdg-open")
        return [x, name] if x else None
    # известные вежливые имена
    for aliases, candidates in _APP_ALIASES:
        if any(a in low for a in aliases):
            for argv in candidates:
                if shutil.which(argv[0]):
                    return argv
            return None        # алиас узнали, но программ таких нет
    # то же, что показывает лаунчер по Super — .desktop-записи
    entry = _desktop_lookup(name)
    if entry:
        return _desktop_argv(entry)
    # имя похоже на обычную команду
    if shutil.which(name):
        return [name]
    return None


_DESKTOP_DIRS = (
    Path("/usr/share/applications"),
    Path("/usr/local/share/applications"),
    Path.home() / ".local/share/applications",
    Path("/var/lib/flatpak/exports/share/applications"),
    Path.home() / ".local/share/flatpak/exports/share/applications",
)
_desktop_entries: list[dict] | None = None
_desktop_sig: tuple | None = None


def _desktop_dirs_sig() -> tuple:
    """Подпись каталогов приложений (кол-во файлов и макс. mtime) —
    чтобы замечать установку новых программ без перезапуска ассистента."""
    sig = []
    for d in _DESKTOP_DIRS:
        try:
            es = os.scandir(d)
        except OSError:
            sig.append((0, 0.0))
            continue
        mt = 0.0
        n = 0
        for e in es:
            n += 1
            try:
                mt = max(mt, e.stat(follow_symlinks=False).st_mtime)
            except OSError:
                pass
        sig.append((n, mt))
    return tuple(sig)


def _desktop_scan() -> list[dict]:
    """Собрать .desktop-записи (как в меню лаунчера), кэш + инвалидация."""
    global _desktop_entries, _desktop_sig
    sig = _desktop_dirs_sig()
    if _desktop_entries is not None and sig == _desktop_sig:
        return _desktop_entries
    entries: list[dict] = []
    seen: set[str] = set()
    for d in _DESKTOP_DIRS:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.desktop")):
            if f.stem in seen:               # пользовательские перекрывают?
                continue
            try:
                lines = f.read_text(encoding="utf-8",
                                    errors="replace").splitlines()
            except OSError:
                continue
            info: dict = {"id": f.stem, "exec": "", "no": False}
            section = ""
            for raw in lines:
                s = raw.strip()
                if s.startswith("["):
                    section = s
                    continue
                if section != "[Desktop Entry]" or not s or s.startswith("#"):
                    continue
                k, _, v = s.partition("=")
                k, v = k.strip(), v.strip()
                if k == "Exec":
                    info["exec"] = v
                elif k in ("NoDisplay", "Hidden") and v.lower() == "true":
                    info["no"] = True
                elif k.startswith(("Name", "GenericName", "Keywords")):
                    info[k] = v              # в т.ч. локализованные Name[ru]
            if not info["no"]:
                entries.append(info)
                seen.add(f.stem)
    _desktop_entries = entries
    _desktop_sig = sig
    return entries


def _desktop_lookup(name: str) -> dict | None:
    """Найти приложение в .desktop-файлах — как это делает лаунчер по Super."""
    q = name.strip().lower()
    if not q:
        return None
    entries = [e for e in _desktop_scan() if not e["no"]]

    def names_of(e: dict) -> list[str]:
        # Name, Name[ru] (локализованы), GenericName, ...
        return [v.lower() for k, v in e.items()
                if k.startswith(("Name", "GenericName")) and v]

    def keywords_of(e: dict) -> list[str]:
        return [w.lower() for k, v in e.items() if k.startswith("Keywords")
                for w in v.split(",") if w]

    for e in entries:                        # точный ID или точное имя
        if e["id"].lower() == q or q in names_of(e):
            return e
    for e in entries:                        # имя начинается с запроса
        if any(n.startswith(q) for n in names_of(e)):
            return e
    for e in entries:                        # вхождение в имя или ключевые слова
        if any(q in n for n in names_of(e) + keywords_of(e)):
            return e
    return _fuzzy_entry(q)                   # «аюграну» -> AyuGram Desktop


# транслитерация: STT отдаёт латинские имена приложений кириллицей
_RU_LATIN = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _norm_name(s: str) -> str:
    """Нормализация для сравнения: транслит + только буквы/цифры."""
    out = []
    for ch in s.lower():
        out.append(_RU_LATIN.get(ch, ch))
    return re.sub("[^a-z0-9]", "", "".join(out))


def _candidates_of(entry: dict) -> list[str]:
    """Всё, чем можно аппроксимировать запись: имена, GenericName, куски ID."""
    out = []
    for k, v in entry.items():
        # чужие локали в кандидаты не берём: у Наутилуса испанский
        # «ficheros» перебивал настоящий Firefox при «фейрфокс»
        if k in ("Name", "GenericName") or k.startswith(
                ("Name[ru", "GenericName[ru")):
            out.append(v.replace("\\n", " "))
        elif k == "id":
            out.extend(p for p in re.split(r"[._-]+", v) if p)
    return [_norm_name(x) for x in out]


def _fuzzy_entry(q: str) -> dict | None:
    """Ближайшее приложение по нечёткому совпадению (STT портит имена)."""
    qn = _norm_name(q)
    if len(qn) < 4:                          # короткие через точные пути
        return None
    best: dict | None = None
    best_r = 0.60                            # порог «достаточно похоже»
    for e in _desktop_scan():
        if e["no"]:
            continue
        for c in set(_candidates_of(e)):
            r = difflib.SequenceMatcher(None, qn, c).ratio()
            if r > best_r:
                best, best_r = e, r
    return best


def _desktop_argv(entry: dict) -> list[str] | None:
    """argv из .desktop-записи: разбираем Exec — то же, что делает лаунчер.

    gtk-launch запинается о файлы с двойным расширением
    (com.ayugram.desktop.desktop), а Exec точен всегда — по нему и идёт
    запуск. Без Exec остаётся запасной путь через gtk-launch.
    """
    exec_line = entry.get("exec", "")
    if exec_line:
        argv = shlex.split(exec_line)
        # field-коды (%U/%f/…) выбрасываем, висячий "--" тоже
        argv = [a for a in argv
                if not (len(a) == 2 and a.startswith("%")
                        and a[1] in "fFuUdDnNickvm")]
        while argv and argv[-1] == "--":
            argv.pop()
        if argv and shutil.which(argv[0]):
            return argv
    x = shutil.which("gtk-launch")
    if x:
        return [x, entry["id"]]
    return None


def _proc_tree(root: int) -> list[int]:
    """Процесс и все потомки: окно может принадлежать дочернему pid."""
    parents: dict[int, int] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        parents[int(entry.name)] = ppid
    out = {root}
    growing = True
    while growing:
        growing = False
        for pid, ppid in parents.items():
            if ppid in out and pid not in out:
                out.add(pid)
                growing = True
    return list(out)


def _hypr_focus_pid(pid: int, tries: int = 8, delay: float = 0.25) -> bool:
    """Вывести окно процесса на текущий стол и сфокусировать (Hyprland)."""
    h = shutil.which("hyprctl")
    if not h or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    for attempt in range(tries):
        pids = ", ".join(str(p) for p in _proc_tree(pid))
        code = ("local pids = {" + pids + "}; local hit = false; "
                "for _, p in ipairs(pids) do "
                "local w = hl.get_window(\"pid:\" .. tostring(p)); "
                "if w and not hit then "
                "hl.dispatch(hl.dsp.focus({ window = w })); hit = true "
                "end end; print(hit and \"ok\" or \"no\")")
        try:
            r = subprocess.run([h, "repl", code], capture_output=True,
                               text=True, timeout=3)
            if "ok" in (r.stdout or ""):
                log(f"[APP] окно pid {pid} выведено на текущий стол")
                return True
        except Exception as e:               # noqa: BLE001
            logerr(f"[APP] фокус окна: {e}")
            return False
        if attempt + 1 < tries:
            time.sleep(delay)
    log(f"[APP] окно pid {pid} не появилось — фокус не переключал")
    return False


# --- Ссылки и сайты ----------------------------------------------------------
# Короткие названия сайтов, которые модель или быстрый проход могут передать
# вместо URL. Не добавляем сюда имена установленных приложений (телеграм,
# спотифай и т.п.): для них остаётся open_app.
_URL_COMMAND_WORDS = frozenset((
    "открой", "откройте", "открыть", "перейди", "перейдите", "перейти",
    "зайди", "зайдите", "зайти", "запусти", "запустите", "запустить",
    "покажи", "покажите", "показать", "загрузи", "загрузите", "загрузить",
    "пожалуйста", "сайт", "сайте", "сайта", "страницу", "страница",
    "странице", "ссылку", "ссылке", "по", "на", "в", "во", "браузере",
    "браузер", "хроме", "chrome", "мне", "а", "ну",
))
_LAST_OPENED_URL = ""
_URL_SITE_ALIASES = (
    (("ютуб", "ютьюб", "ютюб", "youtube", "you tube", "youtu.be"),
     "https://www.youtube.com/"),
    (("гугл", "google"), "https://www.google.com/"),
    (("гитхаб", "гит хаб", "github"), "https://github.com/"),
    (("яндекс", "yandex"), "https://ya.ru/"),
    (("вк", "вконтакте", "vk", "vkontakte"), "https://vk.com/"),
    (("википедия", "wikipedia"), "https://ru.wikipedia.org/"),
    (("рутуб", "rutube"), "https://rutube.ru/"),
    (("дзен", "dzen"), "https://dzen.ru/"),
    (("одноклассники", "odnoklassniki"), "https://ok.ru/"),
    (("озон", "ozon"), "https://www.ozon.ru/"),
    (("вайлдберриз", "вайлдбериз", "wildberries"),
     "https://www.wildberries.ru/"),
    (("авито", "avito"), "https://www.avito.ru/"),
    (("тикток", "tiktok"), "https://www.tiktok.com/"),
    (("инстаграм", "instagram"), "https://www.instagram.com/"),
    (("твиттер", "twitter"), "https://x.com/"),
    (("нетфликс", "netflix"), "https://www.netflix.com/"),
    (("твич", "twitch"), "https://www.twitch.tv/"),
    (("реддит", "reddit"), "https://www.reddit.com/"),
    (("хабр", "habr"), "https://habr.com/"),
    (("пикабу", "pikabu"), "https://pikabu.ru/"),
    (("кинопоиск", "kinopoisk"), "https://www.kinopoisk.ru/"),
    (("госуслуги", "gosuslugi"), "https://www.gosuslugi.ru/"),
    (("chatgpt", "чатгпт", "чат джипити"), "https://chatgpt.com/"),
    (("openrouter", "опенроутер"), "https://openrouter.ai/"),
)


def _site_key(text: str) -> str:
    low = str(text or "").lower().replace("ё", "е")
    low = re.sub(r"[^\w\s-]", " ", low)
    words = [re.sub(r"[^\w-]", "", w) for w in low.split()]
    words = [w for w in words if w]
    while len(words) > 1 and words[0] in _URL_COMMAND_WORDS:
        words.pop(0)
    return re.sub(r"[^a-zа-я0-9]", "", "".join(words))


_SITE_LOOKUP = {
    _site_key(alias): url
    for aliases, url in _URL_SITE_ALIASES
    for alias in aliases
}


def _strip_url_command_words(text: str) -> str:
    parts = str(text or "").strip().split()
    while (len(parts) > 1
           and parts[0].lower().strip(".,;:!?\"'«»()") in _URL_COMMAND_WORDS):
        parts.pop(0)
    return " ".join(parts)


def _normalize_url(raw: str) -> str | None:
    """Ссылка/домен/название сайта -> http(s)-URL; None, если не распознали."""
    text = unescape(str(raw or "")).strip().strip("<>\"'«»“”")
    text = " ".join(text.split())
    if not text:
        return None
    text = _strip_url_command_words(text)
    if not text:
        return None
    scheme = re.match(r"^([a-z][a-z0-9+.-]*):", text, re.I)
    if scheme:
        if scheme.group(1).lower() not in ("http", "https"):
            return None
        if " " in text or any(ord(ch) < 32 for ch in text):
            return None
        parts = urlparse(text)
        if not parts.netloc or not parts.hostname:
            return None
        return text
    lookup = _SITE_LOOKUP.get(_site_key(text))
    if lookup:
        return lookup
    if (" " not in text and "." in text
            and re.match(
                r"^(?:www\.)?[a-zа-я0-9][\wа-я-]*"
                r"(?:\.[\wа-я-]+)+(?::\d+)?(?:[/?#].*)?$",
                text.lower(), re.I)):
        candidate = "https://" + text
        parts = urlparse(candidate)
        host = (parts.hostname or "").lower()
        if (host and "." in host and ".." not in host
                and not host.startswith(".") and not host.endswith(".")):
            return candidate
    return None


def _url_target(raw: str, *, allow_search: bool = False) -> str | None:
    url = _normalize_url(raw)
    if url:
        return url
    cleaned = _strip_url_command_words(" ".join(str(raw or "").split()))
    if re.match(r"^[a-z][a-z0-9+.-]*:", cleaned, re.I):
        return None
    if allow_search:
        query = " ".join(unescape(str(raw or "")).split()).strip("<>\"'«»“”")
        if query:
            return "https://yandex.ru/search/?text=" + quote(query)
    return None


def _url_host_label(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    try:
        host = host.encode("idna").decode("ascii")
    except Exception:                           # noqa: BLE001
        pass
    return host or "сайт"


def _url_open_argv(url: str) -> list[str] | None:
    x = shutil.which("xdg-open")
    if x:
        return [x, url]
    for name in ("google-chrome-stable", "google-chrome", "chromium",
                 "chromium-browser", "firefox", "brave-browser",
                 "vivaldi-stable", "yandex-browser"):
        exe = shutil.which(name)
        if exe:
            return [exe, url]
    return None


def _is_browser_client(client: dict) -> bool:
    if not isinstance(client, dict):
        return False
    cls = str(client.get("class") or client.get("initialClass") or "").lower()
    hay = cls or str(client.get("title") or "").lower()
    markers = ("chrome", "chromium", "firefox", "librewolf", "brave",
               "vivaldi", "opera", "yandex", "edge", "waterfox",
               "palemoon", "zen-browser", "zen browser")
    return any(m in hay for m in markers)


def _client_focus_id(client: dict) -> int:
    try:
        value = client.get("focusHistoryID")
        return int(value) if value is not None else 999
    except (TypeError, ValueError):
        return 999


def _wait_for_url_browser(before: dict[str, int],
                          timeout: float = 3.0) -> dict | None:
    """Найти окно браузера, где открылась ссылка (новое или получившее фокус)."""
    start = time.monotonic()
    fallback: dict | None = None
    while True:
        clients = _hypr_clients() or []
        browsers = [c for c in clients if _is_browser_client(c)]
        if browsers:
            new = [c for c in browsers
                   if str(c.get("address") or "") not in before]
            if new:
                return min(new, key=_client_focus_id)
            focused = [
                c for c in browsers
                if _client_focus_id(c) == 0
                and before.get(str(c.get("address") or "")) != 0
            ]
            if focused:
                return focused[0]
            fallback = min(browsers, key=_client_focus_id)
        elapsed = time.monotonic() - start
        if elapsed >= timeout:
            return fallback
        # Браузер уже был открыт и просто получил вкладку — не ждём впустую.
        if before and fallback is not None and elapsed >= min(timeout, 0.7):
            return fallback
        time.sleep(0.12)


def _switch_url_workspace_enabled(cfg) -> bool:
    """Настройка «переходить на рабочий стол открытой ссылки» — на лету."""
    override = getattr(cfg, "_switch_url_workspace_override", None)
    if override is not None:
        return bool(override)
    try:
        data = json.loads(GUI_PROFILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "switch_url_workspace" in data:
            return bool(data.get("switch_url_workspace"))
    except Exception:                           # noqa: BLE001
        pass
    return bool(getattr(cfg, "switch_url_workspace", True))


def _hypr_focus_address(address: str, workspace_id=None) -> bool:
    """Перейти на рабочий стол окна и сфокусировать его по Hyprland address."""
    address = str(address or "").strip()
    if not re.fullmatch(r"0x[0-9a-fA-F]+", address):
        return False
    h = shutil.which("hyprctl")
    if not h or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    code_parts: list[str] = []
    if workspace_id is not None:
        try:
            ws_num = int(workspace_id)
            code_parts.append(
                f"hl.dispatch(hl.dsp.focus({{ workspace = {ws_num} }}));")
        except (TypeError, ValueError):
            pass
    code_parts.append(
        "local w = hl.get_window(\"address:" + address + "\"); "
        "if w then hl.dispatch(hl.dsp.focus({ window = w })); "
        "print(\"ok\") else print(\"no\") end")
    try:
        r = subprocess.run([h, "repl", " ".join(code_parts)],
                           capture_output=True, text=True, timeout=3)
        if "ok" in (r.stdout or ""):
            return True
    except Exception as e:                       # noqa: BLE001
        logerr(f"[URL] фокус окна браузера: {e}")
    return False


def open_url(args: dict, _cfg) -> str:
    """Открыть ссылку/сайт в браузере и перейти на рабочий стол окна."""
    global _LAST_OPENED_URL
    if not isinstance(args, dict):
        args = {}
    raw = next((args.get(k) for k in ("url", "link", "site")
                if args.get(k)), "")
    raw = unescape(str(raw or "")).strip().strip("<>\"'«»“”")
    raw = " ".join(raw.split())
    if not raw:
        return "Не указана ссылка, которую открыть."
    if not ("WAYLAND_DISPLAY" in os.environ or "DISPLAY" in os.environ):
        logerr("[URL] нет графической сессии")
        return ("Графической сессии не видно — ссылку открыть не могу. "
                "Запусти ассистента из терминала внутри графической сессии.")
    cleaned = _strip_url_command_words(raw)
    scheme = re.match(r"^([a-z][a-z0-9+.-]*):", cleaned, re.I)
    target = _normalize_url(raw)
    is_search = False
    if target is None:
        if scheme:
            return ("Не удалось открыть ссылку: поддерживаются только "
                    "http и https.")
        target = _url_target(raw, allow_search=True)
        is_search = bool(target)
    if not target:
        return ("Не удалось распознать ссылку. Передай URL, домен или "
                "название сайта.")
    argv = _url_open_argv(target)
    if argv is None:
        logerr("[URL] не нашёл браузер или xdg-open")
        return "Не нашёл браузер или xdg-open — открыть ссылку нечем."

    switch = _switch_url_workspace_enabled(_cfg)
    hypr_ok = bool(shutil.which("hyprctl")
                   and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))
    before: dict[str, int] = {}
    if switch and hypr_ok:
        for client in (_hypr_clients() or []):
            if _is_browser_client(client):
                before[str(client.get("address") or "")] = _client_focus_id(
                    client)

    label = _url_host_label(target)
    started = time.perf_counter()
    log(f"[URL] открываю сайт: {label}{' (поиск)' if is_search else ''}")
    try:
        proc = subprocess.Popen(
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        logerr(f"[URL] не запустилось: {e}")
        return f"Не удалось открыть ссылку: {e}"
    time.sleep(0.3)
    poll = getattr(proc, "poll", None)
    if callable(poll):
        code = poll()
        if code not in (None, 0):
            logerr(f"[URL] команда открытия завершилась с кодом {code}")
            return f"Не удалось открыть ссылку (код {code})."
    _LAST_OPENED_URL = target
    if not switch:
        log(f"[URL] ссылка открыта ({time.perf_counter() - started:.2f} с); "
            "переключение рабочего стола выключено")
        return ("Открыл ссылку в браузере. Рабочий стол не переключал — "
                "так задано в настройках.")
    if not hypr_ok:
        log(f"[URL] ссылка открыта ({time.perf_counter() - started:.2f} с); "
            "Hyprland недоступен")
        return ("Открыл ссылку в браузере. Рабочий стол не переключал — "
                "Hyprland недоступен.")
    client = _wait_for_url_browser(before)
    if not client:
        logerr(f"[URL] окно браузера для {label} не нашёл")
        return ("Открыл ссылку в браузере, но окно браузера не нашёл — "
                "рабочий стол не менял.")
    address = str(client.get("address") or "")
    workspace = client.get("workspace")
    ws_id = workspace.get("id") if isinstance(workspace, dict) else None
    if _hypr_focus_address(address, ws_id):
        ws_text = (f" {ws_id}" if ws_id is not None
                   else " с открытой ссылкой")
        log(f"[URL] ссылка открыта ({time.perf_counter() - started:.2f} с), "
            f"переключился на рабочий стол{ws_text}")
        return (f"Открыл ссылку в браузере. Переключился на рабочий "
                f"стол{ws_text}.")
    logerr(f"[URL] не смог переключиться на окно браузера {address}")
    return ("Открыл ссылку в браузере, но не смог переключиться на "
            "его рабочий стол.")


def open_app(args: dict, _cfg) -> str:
    """Запустить оконное приложение пользователю (отдельно от run_bash)."""
    name = str(args.get("app") or "").strip()
    if not name:
        return "Не указано, какое приложение открыть."
    if not ("WAYLAND_DISPLAY" in os.environ or "DISPLAY" in os.environ):
        logerr("[APP] нет графической сессии")
        return ("Графической сессии не видно — окна открывать не могу. "
                "Запусти ассистента из терминала внутри графической сессии.")
    if not Path(name).expanduser().exists():
        target = _url_target(name)
        if target is not None:
            log(f"[APP] «{name}» — сайт/ссылка, открываю через open_url")
            return open_url({"url": name}, _cfg)
    argv = _resolve_app(name)
    if argv is None:
        log(f"[APP] не нашёл программу: {name}")
        return (f"Не нашёл программу для «{name}» — её нет в системе. Если это "
                f"нужное пользователю приложение, подбери точное имя пакета, "
                f"установи его через install_package и открой заново. Либо "
                f"назови точную команду, если программа называется иначе.")
    t = time.perf_counter()
    shown = argv[0]
    if shown == "env":                       # .desktop Exec часто через env
        shown = next((a for a in argv[1:] if "=" not in a), shown)
    log(f"[APP] запускаю: {' '.join(argv)}")
    try:
        proc = subprocess.Popen(
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as e:
        logerr(f"[APP] не запустилось: {e}")
        return f"Не удалось запустить {shown}: {e}"
    time.sleep(0.6)                            # дать приложению стартануть
    if proc.poll() is None:
        focused = _hypr_focus_pid(proc.pid)
        log(f"[APP] работает (pid {proc.pid}), "
            f"{time.perf_counter() - t:.2f} с")
        if focused:
            return (f"Запущено: {shown} (pid {proc.pid}). Окно открыто и "
                    f"выведено на текущий рабочий стол пользователя.")
        return (f"Запущено: {shown} (pid {proc.pid}). Окно открыто на "
                f"рабочем столе пользователя.")
    if proc.returncode == 0:
        # окно передано уже работающей копии (хром, аюграм и пр.) — успех
        log(f"[APP] команда отработала с кодом 0 за "
            f"{time.perf_counter() - t:.2f} с")
        return (f"Запущено: {shown}. Команда завершила работу с кодом 0 — "
                f"окно открыто (вероятно, через уже запущенную копию).")
    code = proc.returncode
    logerr(f"[APP] завершился сразу, код {code}")
    return (f"Программа {shown} завершилась сразу с кодом {code} — "
            f"вероятно, она не графическая или не смогла открыть окно.")


# --- закрытие приложений -----------------------------------------------------
# Закрываем только окна, мягким запросом WM_DELETE_WINDOW; никаких kill.
# Пользователь просит закрыть — выполняем сразу, без отдельного подтверждения.
_CLOSE_GROUPS = [
    # «опенкод» обязан быть раньше «код», иначе «код» перехватит OpenCode
    (("опенкод", "опен код", "опен-код", "open code", "opencode",
      "ай опен код", "айопенкод"), ("opencode",)),
    (("код", "code", "vs code", "vscode", "visual studio code", "вс код",
      "ви эс код"), ("code", "vscode", "codium", "vscodium")),
    (("телеграм", "телега", "telegram", "аюграм", "ayugram", "айюграм"),
     ("telegram", "ayugram")),
    (("файрфокс", "firefox", "мазила", "mozilla", "фейрфокс", "файерфокс",
      "фейерфокс", "фейрфоркс", "файрфоркс", "ферфокс", "фаирфокс",
      "файрфолкс", "фейерсокс", "фейфокс", "файэкс"),
     ("firefox", "librewolf")),
    (("яндекс браузер", "яндекс", "yandex"), ("yandex",)),
    (("хром", "chrome", "гугл хром", "google chrome", "chromium"),
     ("chrome", "chromium")),
    (("браузер", "browser"),
     ("chrome", "chromium", "firefox", "brave", "vivaldi", "opera", "yandex")),
    (("терминал", "консоль", "terminal"),
     ("alacritty", "kitty", "foot", "konsole", "xterm", "terminal")),
    (("файлы", "файловый менеджер", "проводник", "nautilus", "dolphin",
      "thunar"), ("nautilus", "dolphin", "thunar", "pcmanfm", "files")),
    (("настройки", "параметры", "systemsettings"),
     ("systemsettings", "gnome control center", "xfce4 settings", "settings")),
    (("плеер", "видео", "mpv", "vlc", "celluloid"),
     ("vlc", "mpv", "celluloid", "haruna", "totem", "player")),
    (("калькулятор", "calculator"),
     ("qalculate", "kcalc", "gnome calculator", "galculator", "speedcrunch",
      "calculator")),
    (("редактор", "блокнот", "текстовый редактор", "mousepad", "gedit"),
     ("mousepad", "kate", "gedit", "xed", "notepad", "text editor")),
    (("почта", "mail", "thunderbird"), ("thunderbird", "evolution", "mail")),
    (("дискорд", "discord"), ("discord",)),
    (("стим", "steam"), ("steam",)),
    (("спотифай", "spotify"), ("spotify",)),
    (("зум", "zoom"), ("zoom",)),
    (("обс", "obs"), ("obs",)),
    (("гимп", "gimp"), ("gimp",)),
    (("торрент", "torrent"), ("qbittorrent", "transmission", "deluge")),
    (("офис", "libreoffice"), ("libreoffice",)),
]

_CLOSE_ACTIVE = {"окно", "это окно", "текущее окно", "активное окно",
                 "это", "active window"}


def type_dictation(args: dict, cfg) -> str:
    """Ввести текст под диктовку клавиатурой — как будто его набрали сами.

    Поддерживает мультистрочный ввод:
      - перевод строки (``\n``) в text трактуется как Enter;
      - маркер ``[[shift+enter]]`` (или ``[[shift enter]]``) — Shift+Enter;
      - маркер ``[[enter]]`` — Enter;
      - маркер ``[[send]]`` или ``press_enter=true`` — Enter в конце.
    ИИ должен вставлять эти маркеры согласно речи пользователя:
      «новая строка» -> ``\n``, «новая строка через шифт» -> ``[[shift+enter]]``,
      «отправить» -> в конце ``[[send]]``.
    """
    text = str(args.get("text") or "")
    app = str(args.get("app") or "").strip()
    press_enter = bool(args.get("press_enter"))

    # сначала переводы строк делаем явными маркерами, чтобы оба способа
    # (реальный ``\n`` и «\\n») работали одинаково
    text = text.replace("\\n", "\n")
    # marks: enter, shift+enter, send
    import re as _re
    tokenized = text.replace("\n", "[[enter]]")
    parts = _re.split(r"(\[\[(?:enter|shift\s*\+?\s*enter|send)\]\])", tokenized, flags=_re.I)

    pieces: list[str] = []
    actions: list[str] = []
    # pieces[i] вводится, затем actions[i] (если есть)
    buf = ""
    seq = []  # ('text', str) или ('key', 'enter'/'shift+enter')
    for p in parts:
        if not p:
            continue
        low = p.strip().lower().replace(" ", "")
        if low in ("[[enter]]",):
            if buf.strip():
                seq.append(("text", buf))
                buf = ""
            seq.append(("key", "enter"))
        elif low in ("[[shift+enter]]", "[[shiftenter]]"):
            if buf.strip():
                seq.append(("text", buf))
                buf = ""
            seq.append(("key", "shift+enter"))
        elif low in ("[[send]]",):
            if buf.strip():
                seq.append(("text", buf))
                buf = ""
            seq.append(("key", "send"))
        else:
            buf += p
    if buf.strip():
        seq.append(("text", buf))
    if press_enter:
        seq.append(("key", "send"))

    if not any(v.strip() if k == "text" else True for k, v in seq):
        return "Не указан текст для ввода, сэр."

    # фокус нужного окна
    if app:
        clients = _hypr_clients()
        match = None
        if clients:
            qn = _close_norm(app)
            for c in clients:
                hay = _close_haystack(c)
                if qn and qn in hay:
                    match = c
                    break
            if match is None:
                for c in clients:
                    if app.lower() in str(c.get("title") or "").lower() or                        app.lower() in str(c.get("class") or "").lower():
                        match = c
                        break
        if match is None:
            logerr(f"[DICTATE] окно «{app}» не найдено")
            return f"Окно «{app}» не нашёл, сэр; ввожу в активное."
        hypr = shutil.which("hyprctl")
        if hypr:
            addr = match.get("address")
            try:
                subprocess.run([hypr, "dispatch", "focuswindow",
                               f"address:{addr}"], capture_output=True,
                               timeout=3)
            except Exception as e:                  # noqa: BLE001
                logerr(f"[DICTATE] фокус не удался: {e}")
            time.sleep(0.5)

    wtype = shutil.which("wtype")
    if not wtype:
        return "Не нашёл утилиту wtype для ввода, сэр."

    typed_chars = 0
    enters = 0
    shifts = 0
    sends = 0
    for kind, value in seq:
        if kind == "text":
            chunk = value.strip(" ")
            if not chunk.strip():
                continue
            try:
                # Буфер обмена + вставка (Ctrl+V / Ctrl+Shift+V) надёжнее,
                # чем посимвольный ввод через virtual-keyboard: ничего не
                # теряется, независимо от скорости и раскладки.
                wlcopy = shutil.which("wl-copy")
                term_like = False
                if app:
                    low_app = app.lower()
                    term_like = any(t in low_app for t in
                                    ("terminal", "alacritty", "kitty", "foot",
                                     "konsole", "xterm", "wezterm", "wez",
                                     "gnome-terminal", "terminator",
                                     "contour", "lxterminal"))
                else:
                    h = shutil.which("hyprctl")
                    if h:
                        try:
                            r = subprocess.run(
                                [h, "-j", "activewindow"],
                                capture_output=True, text=True, timeout=2)
                            data = json.loads(r.stdout or "{}")
                            hay = (str(data.get("class") or "") + " " +
                                   str(data.get("title") or "")).lower()
                            term_like = any(t in hay for t in
                                            ("terminal", "alacritty", "kitty",
                                             "foot", "konsole", "xterm",
                                             "wezterm", "gnome-terminal"))
                        except Exception:    # noqa: BLE001
                            pass

                if wlcopy:
                    #wl-copy иногда зависает -> короткий таймаут и fallback
                    try:
                        # DEVNULL важны: wl-copy может форкаться и держать PIPE
                        # открытым, что приводит к «таймауту»
                        # Явно помечаем данные как текст: `file` считает
                        # одиночный символ («?», «1», «!») двоичным и без
                        # этого wl-copy отдаёт application/octet-stream —
                        # приложение игнорирует такую вставку.
                        subprocess.run([wlcopy, "--type", "text/plain;charset=utf-8"],
                                       input=chunk, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, text=True,
                                       timeout=2)
                    except subprocess.TimeoutExpired:
                        logerr("[DICTATE] wl-copy завис, делаю fallback на wtype")
                        subprocess.run([wtype, "-s", "20", "-d", "20", chunk],
                                       capture_output=True, text=True,
                                       timeout=max(30.0, len(chunk) * 0.05))
                        time.sleep(0.15)
                        typed_chars += len(chunk)
                        continue
                    time.sleep(0.18)
                    if term_like:
                        cmd = [wtype, "-s", "5", "-M", "ctrl", "-M", "shift",
                               "-s", "5", "-k", "v", "-s", "5", "-m", "shift",
                               "-m", "ctrl"]
                    else:
                        cmd = [wtype, "-s", "5", "-M", "ctrl", "-s", "5",
                               "-k", "v", "-s", "5", "-m", "ctrl"]
                    try:
                        subprocess.run(cmd, capture_output=True, text=True,
                                       timeout=5)
                    except subprocess.TimeoutExpired:
                        logerr("[DICTATE] wtype-paste завис, fallback")
                        subprocess.run([wtype, "-s", "20", "-d", "20", chunk],
                                       capture_output=True, text=True,
                                       timeout=max(30.0, len(chunk) * 0.05))
                    # Вставка из буфера приходит в приложение асинхронно.
                    # Если сразу нажать Enter, короткий текст (например «?»)
                    # может не успеть появиться — приложение отправит пустую
                    # строку. Даём ему время обработать вставку.
                    time.sleep(0.38)
                else:
                    subprocess.run([wtype, "-s", "20", "-d", "20", chunk],
                                   capture_output=True, text=True,
                                   timeout=max(30.0, len(chunk) * 0.05))
                    time.sleep(0.18)
                typed_chars += len(chunk)
            except Exception as e:              # noqa: BLE001
                logerr(f"[DICTATE] ввод упал: {e}")
                return f"Не удалось ввести текст, сэр: {e}"
        else:
            if value == "enter":
                try:
                    subprocess.run([wtype, "-s", "5", "-k", "Return"],
                                   capture_output=True, text=True, timeout=3)
                    enters += 1
                    time.sleep(0.06)
                except Exception:                # noqa: BLE001
                    pass
            elif value == "shift+enter":
                try:
                    subprocess.run([wtype, "-s", "5", "-M", "shift", "-k", "Return",
                                   "-m", "shift"],
                                   capture_output=True, text=True, timeout=3)
                    shifts += 1
                    time.sleep(0.06)
                except Exception:                # noqa: BLE001
                    pass
            elif value == "send":
                try:
                    subprocess.run([wtype, "-s", "5", "-k", "Return"],
                                   capture_output=True, text=True, timeout=3)
                    sends += 1
                    time.sleep(0.06)
                except Exception:                # noqa: BLE001
                    pass

    details = []
    if enters:
        details.append(f"Enter: {enters}")
    if shifts:
        details.append(f"Shift+Enter: {shifts}")
    if sends:
        details.append(f"отправлено: {sends}")
    # для наглядности показываем нажатия клавиш в тексте, а не склеиваем всё
    shown_parts = []
    for kind, value in seq:
        if kind == "text":
            shown_parts.append(value.strip(" ").strip())
        elif value == "enter":
            shown_parts.append("↵")
        elif value == "shift+enter":
            shown_parts.append("⇧↵")
        elif value == "send":
            shown_parts.append("⏎")
    shown_text = " ".join(p for p in shown_parts if p).strip()
    if len(shown_text) > 120:
        shown_text = shown_text[:117] + "…"
    log(f"[DICTATE] введено {typed_chars} зн., Enter {enters}, "
        f"Shift+Enter {shifts}, отправок {sends}" +
        (f" в «{app}»" if app else " в активное окно"))
    msg = (f"Ввёл под диктовку, сэр: «{shown_text}»")
    if app:
        msg += f" (в «{app}»)"
    if details:
        msg += " [" + ", ".join(details) + "]"
    msg += "."
    return msg
def _close_norm(s: str) -> str:
    """Нормализация названий окон и команд: без регистра и пунктуации."""
    s = str(s or "").lower().replace("ё", "е")
    s = re.sub(r"[^a-zа-я0-9]+", " ", s)
    return " ".join(s.split())


def _close_query(raw: str) -> str:
    q = _close_norm(raw)
    q = re.sub(r"^(?:закрой|закройте|закрыть|close)\s+", "", q).strip()
    return q


def _close_patterns(app: str) -> list[str]:
    q = _close_query(app)
    if not q:
        return []
    for aliases, patterns in _CLOSE_GROUPS:
        if any(_close_norm(a) in q for a in aliases):
            return list(patterns)
    return [q]                              # неизвестное имя — ищем буквально


def _close_haystack(client: dict) -> str:
    bits = [str(client.get("class") or ""),
            str(client.get("initialClass") or ""),
            str(client.get("title") or "")]
    try:
        pid = int(client.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    if pid > 0:
        try:
            bits.append(Path(f"/proc/{pid}/comm").read_text(
                encoding="utf-8", errors="replace"))
        except OSError:
            pass
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            bits.append(raw.replace(b"\0", b" ").decode(
                "utf-8", errors="replace"))
        except OSError:
            pass
    return " " + _close_norm(" ".join(bits)) + " "


def _close_matches(client: dict, patterns: list[str]) -> bool:
    hay = _close_haystack(client)
    for p in patterns:
        pn = _close_norm(p)
        if not pn:
            continue
        # границы слова не дают «код» поймать «opencode»
        rx = (r"(?<![a-zа-я0-9])" + re.escape(pn)
              + r"(?![a-zа-я0-9])")
        if re.search(rx, hay):
            return True
    return False


def _proc_ancestors(pid: int) -> set[int]:
    """Сам процесс и все его родители — их окна ассистент не закрывает."""
    out: set[int] = set()
    try:
        cur = int(pid)
    except (TypeError, ValueError):
        return out
    while cur > 1 and cur not in out:
        out.add(cur)
        try:
            stat = Path(f"/proc/{cur}/stat").read_text(
                encoding="utf-8", errors="replace")
            cur = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return out


def _close_protected(client: dict, ancestors: set[int]) -> bool:
    hay = _close_haystack(client)
    if "pult" in hay or "пульт" in hay:
        return True
    try:
        pid = int(client.get("pid") or 0)
    except (TypeError, ValueError):
        return False
    return pid in ancestors


def _hypr_clients() -> list[dict] | None:
    h = shutil.which("hyprctl")
    if not h or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return None
    try:
        r = subprocess.run([h, "-j", "clients"], capture_output=True,
                           text=True, timeout=4)
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout or "[]")
        if not isinstance(data, list):
            return None
        return [c for c in data
                if isinstance(c, dict) and c.get("address")]
    except Exception as e:                  # noqa: BLE001
        logerr(f"[CLOSE] не смог получить список окон: {e}")
        return None


def _hypr_active_address() -> str:
    h = shutil.which("hyprctl")
    if not h or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return ""
    try:
        r = subprocess.run([h, "-j", "activewindow"], capture_output=True,
                           text=True, timeout=4)
        data = json.loads(r.stdout or "{}")
        return str(data.get("address") or "")
    except Exception:                       # noqa: BLE001
        return ""


def _close_label(client: dict) -> str:
    cls = str(client.get("class") or client.get("initialClass")
              or "окно").strip()
    title = " ".join(str(client.get("title") or "").split())
    if title and title.casefold() != cls.casefold():
        return f"{cls} («{title[:70]}»)"
    return cls


def _hypr_close_address(address: str) -> bool:
    """Мягко закрыть конкретное окно по address; без kill и без фокуса."""
    if not re.fullmatch(r"0x[0-9a-fA-F]+", str(address or "")):
        return False
    h = shutil.which("hyprctl")
    if not h or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    code = ("local w = hl.get_window(\"address:" + address
            + "\"); if w then "
              "hl.dispatch(hl.dsp.window.close({ window = w })); "
              "print(\"ok\") else print(\"no\") end")
    try:
        r = subprocess.run([h, "repl", code], capture_output=True,
                           text=True, timeout=4)
        if "ok" not in (r.stdout or ""):
            logerr(f"[CLOSE] Hyprland не подтвердил закрытие: "
                   f"{(r.stderr or r.stdout or '').strip()[:160]}")
            return False
    except Exception as e:                  # noqa: BLE001
        logerr(f"[CLOSE] ошибка закрытия: {e}")
        return False
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        clients = _hypr_clients()
        if clients is not None and not any(
                str(c.get("address", "")).lower() == address.lower()
                for c in clients):
            return True
        time.sleep(0.1)
    return False


def close_app(args: dict, _cfg) -> str:
    """Закрыть окна приложения сразу, мягко и безопасно."""
    raw = str(args.get("app") or "").strip()
    if not raw:
        return "Не указано, какое приложение закрыть."
    q = _close_query(raw)
    if not q:
        return "Не указано, какое приложение закрыть."
    compact = q.replace(" ", "")
    self_names = {_wake_norm(n) for n in wake_names(_cfg)}
    self_names = {n for n in self_names if n}
    protected = {"pult", "пульт"} | self_names
    for n in self_names:
        protected |= {n + "pult", "pult" + n, n + "пульт", "пульт" + n}
    if compact in protected:
        return ("Не закрываю ассистента и его пульт. Чтобы остановить "
                "ассистента, нажми «Стоп» в пульте или закрой его окно.")
    active_only = q in _CLOSE_ACTIVE
    clients = _hypr_clients()
    if clients is None:
        return "Не вижу Hyprland — закрывать окна сейчас не могу."
    if active_only:
        addr = _hypr_active_address()
        targets = [c for c in clients
                   if str(c.get("address", "")).lower() == addr.lower()]
    else:
        patterns = _close_patterns(q)
        targets = [c for c in clients if _close_matches(c, patterns)]
    if not targets:
        return (f"Не нашёл открытых окон для «{raw}». Возможно, приложение "
                f"не запущено или называется иначе.")
    ancestors = _proc_ancestors(os.getpid())
    safe: list[dict] = []
    skipped = 0
    for c in targets:
        if _close_protected(c, ancestors):
            skipped += 1
        else:
            safe.append(c)
    if not safe:
        return ("Не закрываю ассистента, пульт или окно, из которого "
                "работаю. Назови другое приложение.")
    closed: list[str] = []
    failed: list[str] = []
    for c in safe:
        address = str(c.get("address", ""))
        label = _close_label(c)
        log(f"[CLOSE] закрываю: {label} ({address})")
        if _hypr_close_address(address):
            closed.append(label)
        else:
            failed.append(label)
    note = " Окна ассистента и пульт не трогал." if skipped else ""
    if closed and not failed:
        return f"Закрыто: {', '.join(closed)}.{note}"
    if closed:
        return (f"Не удалось закрыть: {', '.join(failed)}; закрыто: "
                f"{', '.join(closed)}.{note} Возможно, приложение просит "
                f"сохранить данные.")
    return ("Не удалось закрыть: " + ", ".join(failed)
            + f".{note} Окна не откликнулись на мягкий запрос; "
              "принудительно закрывать не буду.")


def list_apps(args: dict, cfg) -> str:
    """Список установленных приложений из .desktop-записей лаунчера."""
    names = []
    for e in _desktop_scan():
        if e["no"]:
            continue
        names.append((e.get("Name") or e["id"]).replace("\\n", " ").strip())
    uniq = sorted(set(names))
    log(f"[APPS] выдаю список ({len(uniq)} приложений)")
    limit = getattr(cfg, "exec_out_limit", 4000)
    return _truncate(f"Установлено {len(uniq)} приложений: "
                     + ", ".join(uniq), limit)


def get_weather(args: dict, cfg) -> str:
    """Погода по городу через weather.py (wttr.in, без ключей)."""
    city = str(args.get("city") or "").strip()
    t = time.perf_counter()
    label = city or "мое местоположение"
    try:
        data = weather.fetch_weather(city)     # пустая строка = авто по IP
    except urllib.error.HTTPError as e:
        if e.code in (404, 500):
            # wttr.in отвечает так и на незнакомое имя (часто ошибка STT:
            # «Пскове» прилетело как «Паскре»). Отличаем от сбоя сервиса
            # пробой заведомо известного города
            service_alive = True
            try:
                weather.fetch_weather("London")
            except Exception:                  # noqa: BLE001
                service_alive = False
            if service_alive:
                return (f"Города «{city}» в базе погоды нет (wttr.in, HTTP "
                        f"{e.code}). Название могло быть распознано неточно "
                        f"(ошибка распознавания речи) — вызови инструмент "
                        f"ещё раз с другим написанием того же города "
                        f"(например «Псков» или латиницей «Pskov»); если "
                        f"не поможет — уточни название у пользователя.")
            return "Сервис погоды (wttr.in) пока не отвечает — попробуйте позже."
        return f"Сервис погоды ответил ошибкой HTTP {e.code}."
    except urllib.error.URLError:
        return "Не дозвонился до сервиса погоды — проверьте сеть."
    except (TimeoutError, OSError):
        return "Сервис погоды не отвечает — таймаут."
    except Exception as e:                     # noqa: BLE001  (в т.ч. не-JSON)
        logerr(f"[WEATHER] сбой: {e}")
        return "Сервис погоды вернул непонятные данные, попробуйте позже."
    out = weather.describe(label, data)
    log(f"[WEATHER] {label}, {time.perf_counter() - t:.1f} с")
    return out


# --- Веб-поиск ---------------------------------------------------------------
_WEB_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


class _BraveParser(HTMLParser):
    """Результаты Brave Search: div.snippet[data-type=web] с ссылкой,
    заголовком и сниппетом. HTML серверный, без JS — разбираем как есть."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []
        self._depth = 0
        self._cur: dict | None = None
        self._snip_depth = 0
        self._mode: str | None = None
        self._mode_depth = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        a = dict(attrs)
        cls = a.get("class", "").split()
        if tag == "div":
            self._depth += 1
            if self._cur is None and "snippet" in cls \
                    and a.get("data-type") == "web":
                self._cur = {"title": "", "url": "", "snippet": ""}
                self._snip_depth = self._depth
                return
            if self._cur is not None and self._mode is None:
                if "search-snippet-title" in cls:
                    self._mode, self._mode_depth, self._buf = \
                        "title", self._depth, []
                elif "content" in cls and not self._cur["snippet"]:
                    self._mode, self._mode_depth, self._buf = \
                        "snippet", self._depth, []
        elif tag == "a" and self._cur is not None and not self._cur["url"]:
            href = a.get("href", "")
            if href.startswith("http"):
                self._cur["url"] = href

    def handle_data(self, data: str) -> None:
        if self._mode:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "div":
            return
        if self._cur is not None and self._mode is not None \
                and self._depth == self._mode_depth:
            text = " ".join("".join(self._buf).replace("\xa0", " ").split())
            if self._mode == "title" and text:
                self._cur["title"] = text
            elif self._mode == "snippet" and text:
                self._cur["snippet"] = text
            self._mode, self._buf = None, []
        if self._cur is not None and self._depth == self._snip_depth:
            if self._cur["title"]:
                self.items.append(self._cur)
            self._cur = None
        self._depth = max(0, self._depth - 1)


_JINA_RX = re.compile(r"^##\s+\[(.+?)\]\((.+?)\)\s*$", re.M)
_WEB_CACHE: dict[str, tuple[float, str]] = {}
_WEB_TTL = 300.0

# Магазины не отдают стабильную выдачу без входа, а обычный веб-поиск часто
# приносит рекламные короткие ссылки и «ноутбуки» за тысячу рублей. Для
# товарных запросов даём официальную страницу поиска: без выдуманных
# карточек, цен и партнёрских редиректов.
_MARKETPLACE_SEARCH = (
    (("ozon", "озон"), "Ozon",
     "https://www.ozon.ru/search/?text={}&sorting=price"),
    (("wildberries", "вайлдберриз", "вайлдбериз"), "Wildberries",
     "https://www.wildberries.ru/catalog/0/search.aspx"
     "?search={}&sort=priceup"),
    (("avito", "авито"), "Авито",
     "https://www.avito.ru/all?q={}"),
    (("яндекс маркет", "яндекс-маркет", "yandex market"), "Яндекс Маркет",
     "https://market.yandex.ru/search?text={}&how=aprice"),
)
_SHOP_INTENT_WORDS = frozenset((
    "найди", "поищи", "подбери", "подобрать", "посмотри", "покажи",
    "купить", "куплю", "заказать", "закажи", "цена", "цены", "стоит",
    "стоят", "сколько", "дешев", "дешевле", "недорог", "товар", "товары",
    "ноут", "ноутбук", "телефон", "смартфон", "планшет", "наушник",
    "монитор", "клавиатур", "мыш", "видеокарт", "процессор", "телевизор",
    "пылесос", "холодильник", "куртк", "кроссовк", "обувь", "одежд",
))
_SHOP_FINANCE_WORDS = frozenset((
    "акци", "акция", "котиров", "биржа", "бирже", "дивиденд",
    "капитализац", "курс", "финанс", "отчет", "отчёт", "выручк",
))


def _marketplace_search_target(query: str) -> tuple[str, str] | None:
    """Товарный запрос -> (название магазина, официальный поиск)."""
    low = " ".join(str(query or "").lower().replace("ё", "е").split())
    if not low:
        return None
    found: tuple[str, str] | None = None
    for aliases, name, template in _MARKETPLACE_SEARCH:
        if any(alias in low for alias in aliases):
            found = (name, template)
            break
    if not found:
        return None
    if any(word in low for word in _SHOP_FINANCE_WORDS):
        return None
    if not any(word in low for word in _SHOP_INTENT_WORDS):
        return None
    name, template = found
    clean = re.sub(r"\bsite:\S*", " ", low)
    clean = re.sub(r"\b(?:www\.)?(?:[a-z0-9-]+\.)+(?:ru|com|by|kz)\b",
                   " ", clean)
    for aliases, _name, _template in _MARKETPLACE_SEARCH:
        for alias in aliases:
            clean = re.sub(r"(?<!\w)" + re.escape(alias) + r"\w*",
                           " ", clean)
    clean = re.sub(
        r"\b(?:на|в|во|по|с|со|и|мне|пожалуйста|найди|поищи|подбери|"
        r"подобрать|посмотри|покажи|купить|куплю|заказать|закажи|цена|цены|"
        r"стоит|стоят|сколько|дешевые|дешевый|дешевая|дешевле|недорогие|"
        r"недорогой|лучшие|хорошие|товар|товары)\b",
        " ", clean)
    clean = re.sub(r"\bноуты\b", "ноутбуки", clean)
    clean = re.sub(r"\bноутик\b", "ноутбук", clean)
    clean = re.sub(r"\bноут\b", "ноутбук", clean)
    clean = re.sub(r"\bтелик\b", "телевизор", clean)
    clean = re.sub(r"\bтел\b", "телефон", clean)
    clean = " ".join(clean.split()).strip(" ,.;:-")
    if not clean:
        clean = "товары"
    return name, template.format(quote(clean, safe=""))


def _marketplace_search_result(query: str) -> str:
    """Инструкция для модели: только официальная страница поиска."""
    target = _marketplace_search_target(query)
    if not target:
        return ""
    name, url = target
    log(f"[WEB] товарный запрос: официальный поиск {name}")
    return (f"Официальная страница поиска {name}:\n{url}\n\n"
            "Скажи пользователю, что это поиск по его запросу и что "
            "конкретные карточки, цены и наличие могут меняться. "
            "Не выдумывай товары, цены и короткие ссылки.")


def _md_clean(text: str) -> str:
    """Убрать markdown-разметку из ответа Jina Reader."""
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text or "")
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"[*_`#>]+", " ", t)
    return " ".join(t.replace("\xa0", " ").split())


def _jina_search(query: str) -> list[dict]:
    """DuckDuckGo через r.jina.ai: DDG напрямую отдаёт 202 (анти-бот),
    а Jina Reader забирает выдачу браузером и возвращает markdown."""
    try:
        r = requests.get(
            "https://r.jina.ai/http://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": _WEB_UA,
                     "Accept-Language": "ru,en;q=0.8",
                     "Accept": "text/plain, text/markdown;q=0.9"},
            timeout=35)
        if r.status_code != 200:
            logerr(f"[WEB] Jina/DDG: HTTP {r.status_code}")
            return []
        text = r.text
        marks = list(_JINA_RX.finditer(text))
        items: list[dict] = []
        seen: set[str] = set()
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            title = _md_clean(m.group(1))
            url = _clean_ddg_url(m.group(2))
            snippet = _md_clean(text[m.end():end])
            if not title or not url or url in seen:
                continue
            seen.add(url)
            items.append({"title": title, "url": url,
                          "snippet": snippet[:400]})
            if len(items) >= 6:
                break
        if not items:
            logerr("[WEB] Jina/DDG: выдача пустая/не разобрана")
        return items
    except Exception as e:                       # noqa: BLE001
        logerr(f"[WEB] Jina/DDG: {e}")
        return []


def _brave_search(query: str) -> list[dict]:
    """Запасной поисковик: у Brave есть серверная HTML-выдача без ключей."""
    try:
        r = requests.get(
            "https://search.brave.com/search",
            params={"q": query, "source": "web"},
            headers={"User-Agent": _WEB_UA,
                     "Accept-Language": "ru,en;q=0.8",
                     "Accept": "text/html,application/xhtml+xml"},
            timeout=15)
        if r.status_code != 200:
            logerr(f"[WEB] Brave: HTTP {r.status_code}")
            return []
        p = _BraveParser()
        p.feed(r.text)
        items = [it for it in p.items if it["title"]][:6]
        if not items:
            logerr("[WEB] Brave: выдача пустая/не разобрана")
        return items
    except Exception as e:                       # noqa: BLE001
        logerr(f"[WEB] Brave: {e}")
        return []


class _DDGParser(HTMLParser):
    """Заголовки/сниппеты из выдачи DuckDuckGo (lite или html)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []
        self._mode: str | None = None
        self._buf: list[str] = []
        self._href = ""

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        a = dict(attrs)
        cls = a.get("class", "")
        if tag == "a" and ("result-link" in cls or "result__a" in cls):
            self._mode, self._buf = "title", []
            self._href = a.get("href", "")
        elif ("result-snippet" in cls or "result__snippet" in cls) and \
                tag in ("td", "a"):
            self._mode, self._buf = "snippet", []

    def handle_data(self, data: str) -> None:
        if self._mode:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        text = " ".join("".join(self._buf).replace("\xa0", " ").split())
        if self._mode == "title" and tag == "a":
            if text:
                self.items.append({"title": text,
                                   "url": _clean_ddg_url(self._href),
                                   "snippet": ""})
            self._mode = None
        elif self._mode == "snippet" and tag in ("td", "a"):
            if text and self.items and not self.items[-1]["snippet"]:
                self.items[-1]["snippet"] = text
            self._mode = None


def _clean_ddg_url(url: str) -> str:
    if url.startswith("//"):
        url = "https:" + url
    if "uddg=" in url:
        try:
            q = parse_qs(urlparse(url).query)
            return unquote(q.get("uddg", [url])[0])
        except Exception:                    # noqa: BLE001
            return url
    return url


def _ddg_search(query: str) -> list[dict]:
    for url in ("https://lite.duckduckgo.com/lite/",
                "https://html.duckduckgo.com/html/"):
        try:
            r = requests.get(url, params={"q": query, "kl": "ru-ru"},
                             headers={"User-Agent": _WEB_UA,
                                      "Accept-Language": "ru,en;q=0.8"},
                             timeout=12)
            if r.status_code != 200:
                logerr(f"[WEB] {url}: HTTP {r.status_code}")
                continue
            p = _DDGParser()
            p.feed(r.text)
            items = [it for it in p.items if it["title"]][:6]
            if items:
                return items
            logerr(f"[WEB] {url}: выдача пустая/не разобрана")
        except Exception as e:               # noqa: BLE001
            logerr(f"[WEB] {url}: {e}")
    return []


def _wiki_search(query: str) -> list[dict]:
    """Запасной путь, если поисковик закрылся: Википедия."""
    try:
        r = requests.get(
            "https://ru.wikipedia.org/w/api.php",
            params={"action": "query", "list": "search", "srsearch": query,
                    "format": "json", "srlimit": 3, "utf8": 1},
            headers={"User-Agent": _WEB_UA}, timeout=10)
        hits = r.json().get("query", {}).get("search", [])
        return [{"title": re.sub(r"<[^>]+>", "", h.get("title", "")),
                 "snippet": re.sub(r"<[^>]+>", "", h.get("snippet", "")),
                 "url": ("https://ru.wikipedia.org/wiki/"
                         + quote(h.get("title", "").replace(" ", "_")))}
                for h in hits]
    except Exception as e:                   # noqa: BLE001
        logerr(f"[WEB] Википедия: {e}")
        return []


def _bing_rss_search(query: str) -> list[dict]:
    """Bing отдаёт RSS-выдачу без JS и капчи, когда обычный HTML закрыт."""
    try:
        r = requests.get(
            "https://www.bing.com/search",
            params={"q": query, "format": "rss"},
            headers={"User-Agent": _WEB_UA,
                     "Accept-Language": "ru,en;q=0.8",
                     "Accept": "application/rss+xml, application/xml, text/xml"},
            timeout=10)
        if r.status_code != 200:
            logerr(f"[WEB] Bing RSS: HTTP {r.status_code}")
            return []
        root = ET.fromstring(r.content)
        items: list[dict] = []
        seen: set[str] = set()
        for node in root.findall(".//item"):
            title = _clean_xml_text(node.findtext("title") or "")
            url = (node.findtext("link") or "").strip()
            snippet = _clean_xml_text(node.findtext("description") or "")
            if not title or not url or url in seen:
                continue
            seen.add(url)
            items.append({"title": title, "url": url,
                          "snippet": snippet[:350]})
            if len(items) >= 6:
                break
        if not items:
            logerr("[WEB] Bing RSS: выдача пустая")
        return items
    except Exception as e:                       # noqa: BLE001
        logerr(f"[WEB] Bing RSS: {e}")
        return []


def _openrouter_search(query: str) -> str:
    """Поиск через веб-плагин OpenRouter (:online).

    Это платный, но стабильный запасной путь: обычные поисковики часто
    отдают антибот-заглушки (DDG 202, Brave 429, Jina 403). Модель получает
    свежую выдачу и возвращает краткий ответ со ссылками на источники.
    """
    key = (os.environ.get("OPENROUTER_API_KEY")
           or _secret_value("openrouter_api_key") or "").strip()
    if not key:
        return ""
    model = (os.environ.get("ASTRA_WEB_SEARCH_MODEL")
             or "openai/gpt-4o-mini:online")
    prompt = (
        "Найди в интернете актуальную информацию по запросу пользователя. "
        "Ответь кратко и по делу на русском языке, только по найденным "
        "источникам, без выдумок. Если данных нет — честно скажи об этом. "
        "Обязательно укажи ссылки на источники.\n\n"
        f"Запрос: {query}"
    )
    t = time.perf_counter()
    try:
        r = requests.post(
            f"{OPENROUTER_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json",
                     "HTTP-Referer": "http://127.0.0.1:8899",
                     "X-Title": "Astra"},
            json={"model": model,
                  "messages": [{"role": "user", "content": prompt}],
                  "max_tokens": 600,
                  "temperature": 0.2},
            timeout=75)
        if r.status_code != 200:
            logerr(f"[WEB] OpenRouter Online: HTTP {r.status_code}")
            return ""
        data = r.json()
        msg = (((data.get("choices") or [{}])[0]).get("message") or {})
        content = str(msg.get("content") or "").strip()
        if not content:
            logerr("[WEB] OpenRouter Online: пустой ответ")
            return ""
        sources: list[tuple[str, str]] = []
        seen: set[str] = set()
        for ann in msg.get("annotations") or []:
            cite = (ann or {}).get("url_citation") or {}
            url = str(cite.get("url") or "").strip()
            title = str(cite.get("title") or "").strip()
            if url and url not in seen:
                seen.add(url)
                sources.append((title, url))
        took = time.perf_counter() - t
        log(f"[WEB] OpenRouter Online: {took:.1f} с, "
            f"источников {len(sources)}")
        out = (f"Результаты веб-поиска (OpenRouter Online, {took:.1f} с):\n"
               f"{content}")
        if sources:
            out += "\n\nИсточники:"
            for title, url in sources[:6]:
                out += f"\n- {title + ' — ' if title else ''}{url}"
        return out
    except Exception as e:                       # noqa: BLE001
        logerr(f"[WEB] OpenRouter Online: {e}")
        return ""


def web_search(args: dict, _cfg) -> str:
    """Поиск в интернете и краткая выдача для модели."""
    q = str(args.get("query") or "").strip()
    if not q:
        return "Не указан поисковый запрос."
    log(f"[WEB] ищу: {q}")
    t = time.perf_counter()
    key = q.lower()
    hit = _WEB_CACHE.get(key)
    if hit and time.time() - hit[0] < _WEB_TTL:
        log(f"[WEB] ответ из кэша: {q}")
        return _truncate(hit[1], 2200)
    marketplace = _marketplace_search_result(q)
    if marketplace:
        _WEB_CACHE[key] = (time.time(), marketplace)
        return _truncate(marketplace, 2200)
    # Сначала пробуем стабильный веб-плагин OpenRouter: в локальной сети
    # бесплатные поисковики массово отдают 202/403/429. Если ключа нет или
    # сервис недоступен — остаётся бесплатная цепочка ниже.
    out = _openrouter_search(q)
    if not out:
        items, src = _bing_rss_search(q), "Bing RSS"
        if not items:
            items, src = _jina_search(q), "DuckDuckGo"
        if not items:
            items, src = _brave_search(q), "Brave"
        if not items:
            items, src = _ddg_search(q), "DuckDuckGo"
        if not items:
            items, src = _wiki_search(q), "Википедия"
        if not items:
            return (f"Поиск «{q}» ничего не дал. Честно скажи пользователю, "
                    f"что не нашёл, и не выдумывай ответ.")
        lines = []
        for i, it in enumerate(items[:5], 1):
            line = f"{i}. {it['title']}"
            if it.get("snippet"):
                line += f" — {it['snippet']}"
            if it.get("url"):
                line += f" ({it['url']})"
            lines.append(line)
        took = time.perf_counter() - t
        log(f"[WEB] {len(items)} результатов за {took:.1f} с ({src})")
        out = f"Результаты поиска ({src}, {took:.1f} с):\n" + "\n".join(lines)
    _WEB_CACHE[key] = (time.time(), out)
    if len(_WEB_CACHE) > 40:              # старые запросы не копим
        for k in sorted(_WEB_CACHE, key=lambda x: _WEB_CACHE[x][0])[:10]:
            _WEB_CACHE.pop(k, None)
    return _truncate(out, 2200)


# --- Брифинг, экран, буфер обмена и локальный RAG ---------------------------
_RSS_SOURCES = (
    ("Лента", "https://lenta.ru/rss/news"),
    ("РИА", "https://ria.ru/export/rss2/archive/index.xml"),
    ("ТАСС", "https://tass.ru/rss/v2.xml"),
)


def _clean_xml_text(value: str) -> str:
    value = unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return " ".join(value.split())


def _news_headlines(limit: int = 3) -> list[dict]:
    """Заголовки из нескольких RSS; при сбое источника пробуем следующий."""
    for source, url in _RSS_SOURCES:
        try:
            r = requests.get(
                url, timeout=6,
                headers={"User-Agent": _WEB_UA,
                         "Accept": "application/rss+xml, application/xml, text/xml"})
            if r.status_code != 200:
                continue
            root = ET.fromstring(r.content)
            items = []
            for node in root.iter():
                tag = node.tag.rsplit("}", 1)[-1].lower()
                if tag not in ("item", "entry"):
                    continue
                title = ""
                link = ""
                for child in node:
                    ctag = child.tag.rsplit("}", 1)[-1].lower()
                    if ctag == "title" and not title:
                        title = _clean_xml_text(child.text or "")
                    elif ctag in ("link", "guid") and not link:
                        link = (child.text or child.attrib.get("href") or "").strip()
                if title and title not in {it["title"] for it in items}:
                    items.append({"title": title, "url": link, "source": source})
                if len(items) >= limit:
                    break
            if items:
                log(f"[BRIEF] новости: {source}, {len(items)}")
                return items
        except Exception as e:                    # noqa: BLE001
            logerr(f"[BRIEF] RSS {source}: {e}")
    return []


def _calendar_events(limit: int = 5) -> list[str]:
    """Ближайшие записи calcurse; отсутствие календаря — не ошибка."""
    if not shutil.which("calcurse"):
        return []
    try:
        proc = subprocess.run(
            ["calcurse", "-Q", "--days", "1", "--limit", str(max(1, limit))],
            capture_output=True, text=True, timeout=8,
            env={**os.environ, "LANG": "ru_RU.UTF-8", "LC_ALL": "ru_RU.UTF-8"})
        if proc.returncode != 0:
            logerr(f"[BRIEF] calcurse: {proc.stderr.strip()[:160]}")
            return []
        lines = []
        for raw in proc.stdout.splitlines():
            line = re.sub(r"\x1b\[[0-9;]*m", "", raw).strip()
            if not line or line.lower().startswith("calcurse"):
                continue
            lines.append(line[:180])
        # calcurse печатает дату, время и название отдельными строками;
        # limit относится к событиям, поэтому оставляем запас строк.
        return lines[:max(10, limit * 3)]
    except Exception as e:                        # noqa: BLE001
        logerr(f"[BRIEF] календарь: {e}")
        return []


def _briefing_period(period: str) -> str:
    p = (period or "").lower().replace("ё", "е")
    if p in ("morning", "утро", "утренний", "утром"):
        return "Утренний"
    if p in ("evening", "вечер", "вечерний", "вечером"):
        return "Вечерний"
    return "Утренний" if datetime.now().hour < 15 else "Вечерний"


def briefing(args: dict, cfg) -> str:
    """Собрать утреннюю/вечернюю сводку из локальных и сетевых источников."""
    period = _briefing_period(str(args.get("period") or "auto"))
    city = str(args.get("city") or "").strip()
    parts = [f"{period} брифинг."]

    try:
        weather = get_weather({"city": city} if city else {}, cfg)
        lines = [ln.strip() for ln in weather.splitlines() if ln.strip()]
        body = " ".join(re.sub(
            r"^Погода:\s*", "", " ".join(lines[:5]), flags=re.I).split())
        parts.append("Погода: " + body)
    except Exception as e:                        # noqa: BLE001
        logerr(f"[BRIEF] погода: {e}")
        parts.append("Погода: не удалось получить.")

    try:
        parts.append(system_status({}, cfg))
    except Exception as e:                        # noqa: BLE001
        logerr(f"[BRIEF] система: {e}")
        parts.append("Система: не удалось собрать состояние.")

    events = _calendar_events()
    parts.append("Календарь: " + ("; ".join(events) if events
                                  else "на сегодня событий нет."))

    news = _news_headlines(3)
    if news:
        parts.append("Новости: " + "; ".join(
            f"{i}. {item['title']}" for i, item in enumerate(news, 1)))
    else:
        parts.append("Новости: свежие заголовки сейчас не получены.")
    out = "\n".join(parts)
    log(f"[BRIEF] {period.lower()} готов, {len(out)} зн.")
    return _truncate(out, 2400)


def _capture_screen() -> Path:
    """Сделать скриншот во временный файл с правами владельца."""
    if not shutil.which("grim"):
        raise RuntimeError("нет grim — Wayland-скриншоты недоступны")
    fd, name = tempfile.mkstemp(prefix="jarvis_screen_", suffix=".png")
    os.close(fd)
    path = Path(name)
    try:
        proc = subprocess.run(["grim", str(path)], capture_output=True,
                              text=True, timeout=10)
        if proc.returncode != 0 or not path.is_file():
            raise RuntimeError((proc.stderr or "grim не сделал снимок").strip())
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise


class OCRText(str):
    """Текст OCR + оценка уверенности tesseract для решения о vision."""

    def __new__(cls, text: str, confidence: float = 0.0,
                low_ratio: float = 1.0):
        obj = super().__new__(cls, text)
        obj.confidence = confidence
        obj.low_ratio = low_ratio
        return obj


def _ocr_image(path: Path) -> str:
    if not shutil.which("tesseract"):
        return ""
    try:
        proc = subprocess.run(
            ["tesseract", str(path), "stdout", "-l", "rus+eng",
             "--psm", "6", "tsv"],
            capture_output=True, text=True, timeout=25)
        if proc.returncode != 0:
            logerr(f"[SCREEN] tesseract: {proc.stderr.strip()[:160]}")
            return ""
        rows = csv.DictReader(io.StringIO(proc.stdout), delimiter="\t")
        lines: dict[tuple[int, int, int], list[tuple[int, str]]] = {}
        scores: list[float] = []
        for row in rows:
            if str(row.get("level") or "") != "5":
                continue
            word = str(row.get("text") or "").strip()
            if not word:
                continue
            try:
                block = int(row.get("block_num") or 0)
                par = int(row.get("par_num") or 0)
                line = int(row.get("line_num") or 0)
                num = int(row.get("word_num") or 0)
            except ValueError:
                continue
            lines.setdefault((block, par, line), []).append((num, word))
            if len(word) >= 3:
                try:
                    conf = float(row.get("conf") or -1)
                except ValueError:
                    conf = -1
                if conf >= 0:
                    scores.append(conf)
        text = "\n".join(
            " ".join(w for _, w in sorted(items))
            for _, items in sorted(lines.items()))
        conf = sum(scores) / len(scores) if scores else 0.0
        low = (sum(1 for c in scores if c < 70) / len(scores)
               if scores else 1.0)
        return OCRText(_truncate(text, 4000), conf, low)
    except Exception as e:                        # noqa: BLE001
        logerr(f"[SCREEN] OCR: {e}")
        return ""


def _vision_answer(path: Path, question: str, cfg) -> str:
    """Отправить изображение в vision-модель Ollama и вернуть текст."""
    provider = _llm_provider(cfg)
    if provider == "lmstudio":
        raise RuntimeError("vision через LM Studio пока не поддерживается")
    if provider == "ollama_local":
        base = str(getattr(cfg, "ollama_base_url", "")
                   or OLLAMA_LOCAL_BASE_URL).rstrip("/")
        key = ""
    else:
        key = str(getattr(cfg, "api_key", "") or "").strip()
        if not key:
            raise RuntimeError("нет ключа Ollama для vision")
        base = str(getattr(cfg, "ollama_base_url", "")
                   or BASE_URL).rstrip("/")
    image_path = path
    small_path: Path | None = None
    try:
        # 4K-скриншот в base64 слишком велик и медленен; для понимания
        # достаточно 1600 px по длинной стороне.
        if shutil.which("magick"):
            fd, name = tempfile.mkstemp(prefix="jarvis_vision_",
                                        suffix=".png")
            os.close(fd)
            small_path = Path(name)
            proc = subprocess.run(
                ["magick", str(path), "-resize", "1600x1600>", str(small_path)],
                capture_output=True, text=True, timeout=15)
            if proc.returncode == 0 and small_path.is_file():
                image_path = small_path
            else:
                small_path.unlink(missing_ok=True)
                small_path = None
        raw = image_path.read_bytes()
        if len(raw) > 12 * 1024 * 1024:
            raise RuntimeError("скриншот слишком большой для vision")
        b64 = base64.b64encode(raw).decode("ascii")
        q = (question or "").strip()
        prompt = (
            "Посмотри на скриншот экрана пользователя. "
            + (f"Вопрос: {q}. " if q else
               "Опиши, что на экране, и что в этом важно. ")
            + "Ответь по-русски, кратко и по делу; не пересказывай весь "
              "интерфейс, если не просили. Если видишь ошибку — объясни её "
              "и предложи следующее действие.")
        payload = {
            "model": cfg.ollama_model,
            "messages": [{"role": "user", "content": prompt,
                          "images": [b64]}],
            "stream": False,
            "options": {"temperature": 0.1,
                        "num_predict": min(420, int(cfg.max_tokens or 420))},
        }
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        resp = _HTTP.post(
            f"{base}/api/chat",
            headers=headers,
            json=payload, timeout=min(float(cfg.timeout or 60), 90))
        resp.raise_for_status()
        data = resp.json()
        answer = str((data.get("message") or {}).get("content") or "").strip()
        if not answer:
            raise RuntimeError("vision-модель вернула пустой ответ")
        log(f"[SCREEN] vision: {len(answer)} зн.")
        return _truncate(answer, 3000)
    finally:
        if small_path is not None:
            small_path.unlink(missing_ok=True)


_SCREEN_OCR_ENOUGH = 600
_SCREEN_VISUAL_HINTS = (
    "цвет", "какого цвета", "выгляд", "картин", "изображ", "фото",
    "икон", "схем", "график", "видео", "интерфейс", "кнопк", "нарису",
    "красив", "стил", "что не так",
)


def _screen_wants_vision(question: str, ocr: str) -> bool:
    """Нужен ли vision-запрос, если OCR уже дал содержательный текст.

    Уверенность tesseract важнее длины: на мелком/тёмном интерфейсе он
    может выдать километры мусора. Если качество неизвестно (например, в
    тестах OCR подменён строкой), остаётся консервативная проверка длины.
    """
    text = (ocr or "").strip()
    if not text or len(text) < _SCREEN_OCR_ENOUGH:
        return True
    conf = getattr(ocr, "confidence", None)
    low_ratio = getattr(ocr, "low_ratio", None)
    if conf is not None and low_ratio is not None:
        if conf < 82.0 or low_ratio > 0.10:
            return True
    low = (question or "").lower().replace("ё", "е")
    return any(h in low for h in _SCREEN_VISUAL_HINTS)


def screen(args: dict, cfg) -> str:
    """Снимок экрана + OCR + vision; исходник удаляется после обработки."""
    path: Path | None = None
    try:
        path = _capture_screen()
        ocr = _ocr_image(path)
        question = str(args.get("question") or "").strip()
        vision = ""
        if _screen_wants_vision(question, ocr):
            try:
                vision = _vision_answer(path, question, cfg)
            except Exception as e:                # noqa: BLE001
                logerr(f"[SCREEN] vision не сработал: {e}")
        else:
            conf = getattr(ocr, "confidence", None)
            extra = f", conf {conf:.0f}" if conf is not None else ""
            log(f"[SCREEN] OCR дал {len(ocr.strip())} зн.{extra} — "
                f"vision пропущен")
        if not ocr and not vision:
            return ("Снимок сделал, но ни текста, ни описания получить не "
                    "удалось. Проверь tesseract и vision-модель.")
        parts = []
        if vision:
            parts.append("Что на экране: " + vision)
        if ocr:
            parts.append("Распознанный текст:\n" + ocr)
        return _truncate("\n".join(parts), 4500)
    except Exception as e:                        # noqa: BLE001
        logerr(f"[SCREEN] {e}")
        return f"Не смог посмотреть экран: {e}"
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def _clipboard_text() -> str:
    """Текст из Wayland-буфера; пустая строка, если текста нет."""
    if not shutil.which("wl-paste"):
        return ""
    try:
        types = subprocess.run(
            ["wl-paste", "--list-types"], capture_output=True, text=True,
            timeout=3)
        if types.returncode != 0:
            return ""
        available = types.stdout.lower()
        if not any(t in available for t in
                   ("text/plain", "text/html", "utf8_string", "text/rtf")):
            return ""
        for mime in ("text/plain;charset=utf-8", "text/plain",
                     "UTF8_STRING"):
            proc = subprocess.run(
                ["wl-paste", "-n", "--type", mime],
                capture_output=True, text=True, timeout=3)
            if proc.returncode == 0 and proc.stdout:
                return proc.stdout
        proc = subprocess.run(["wl-paste", "-n"], capture_output=True,
                              text=True, timeout=3)
        return proc.stdout if proc.returncode == 0 else ""
    except Exception as e:                        # noqa: BLE001
        logerr(f"[CLIP] чтение: {e}")
        return ""


def clipboard(args: dict, cfg) -> str:
    """Чтение, запись и сохранение текста буфера обмена."""
    action = str(args.get("action") or "read").strip().lower()
    if action in ("read", "get", "что", "прочитать"):
        text = _clipboard_text()
        if not text.strip():
            return "В буфере обмена нет текста."
        log(f"[CLIP] прочитано {len(text)} зн.")
        return _truncate("В буфере обмена:\n" + text.strip(), 5000)

    if action in ("copy", "write", "set", "скопировать", "записать"):
        text = str(args.get("text") or "")
        if not text:
            return "Не указан текст для буфера обмена."
        if not shutil.which("wl-copy"):
            return "wl-copy не найден — буфер обмена недоступен."
        try:
            proc = subprocess.run(["wl-copy"], input=text, text=True,
                                  capture_output=True, timeout=3)
            if proc.returncode != 0:
                return f"Не удалось записать в буфер: {proc.stderr.strip()}"
        except Exception as e:                    # noqa: BLE001
            return f"Не удалось записать в буфер: {e}"
        return f"Скопировал {len(text)} знаков в буфер обмена."

    if action in ("save", "write_file", "вставить", "файл"):
        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            return "Не указан файл, куда вставить буфер."
        path = Path(raw_path).expanduser()
        if jarvis_guard.is_secret_path(path):
            return "В файл с секретами писать нельзя."
        text = _clipboard_text()
        if not text.strip():
            return "В буфере обмена нет текста — вставлять нечего."
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except Exception as e:                    # noqa: BLE001
            return f"Не удалось записать {path}: {e}"
        log(f"[CLIP] сохранено в {path} ({len(text)} зн.)")
        return f"Вставил текст из буфера в {path}."

    return "Неизвестное действие буфера. Допустимо: read, copy, save."


def _rag_extract(path: Path) -> str:
    """Извлечь текст из txt/md/pdf/odt/odp/docx; пустая строка при неудаче."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".pdf":
            if not shutil.which("pdftotext"):
                return ""
            proc = subprocess.run(
                ["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
                capture_output=True, text=True, timeout=20)
            if proc.returncode != 0:
                return ""
            text = proc.stdout
        elif suffix in (".odt", ".odp", ".docx"):
            with zipfile.ZipFile(path) as zf:
                name = ("word/document.xml" if suffix == ".docx"
                        else "content.xml")
                raw = zf.read(name).decode("utf-8", "replace")
            text = unescape(re.sub(r"<[^>]+>", " ", raw))
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:                        # noqa: BLE001
        logerr(f"[RAG] не прочитал {path}: {e}")
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    return text[:RAG_MAX_CHARS]


def _rag_connect() -> sqlite3.Connection:
    RAG_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(RAG_DB), timeout=10)
    try:
        os.chmod(RAG_DB, 0o600)
    except OSError:
        pass
    return conn


def _rag_build(force: bool = False) -> int:
    """Обновить индекс по файлам; неизменённые файлы не перечитываются."""
    global _RAG_LAST_BUILD
    conn = _rag_connect()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS docs ("
            "path TEXT PRIMARY KEY, mtime REAL NOT NULL, "
            "size INTEGER NOT NULL, text TEXT NOT NULL)")
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5("
                "path UNINDEXED, text)")
            fts = True
        except sqlite3.OperationalError as e:
            logerr(f"[RAG] FTS5 недоступен, будет обычный поиск: {e}")
            fts = False
        existing = {row[0]: (row[1], row[2]) for row in
                    conn.execute("SELECT path, mtime, size FROM docs")}
        found: dict[str, tuple[float, int, Path]] = {}
        seen: set[str] = set()
        skip_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__",
                     ".cache", ".local", "site-packages"}
        for root in RAG_DIRS:
            if not root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root,
                                                         followlinks=False):
                dirnames[:] = [d for d in dirnames
                               if not d.startswith(".") and d not in skip_dirs]
                for name in filenames:
                    if name.startswith("."):
                        continue
                    path = Path(dirpath) / name
                    if path.suffix.lower() not in RAG_EXTS:
                        continue
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    if st.st_size > RAG_MAX_BYTES:
                        continue
                    key = str(path)
                    if key in seen:
                        continue
                    seen.add(key)
                    found[key] = (st.st_mtime, st.st_size, path)
                    if len(found) >= 5000:
                        break
                if len(found) >= 5000:
                    break
            if len(found) >= 5000:
                break

        for key in list(existing):
            if key not in found:
                conn.execute("DELETE FROM docs WHERE path=?", (key,))
                if fts:
                    conn.execute("DELETE FROM docs_fts WHERE path=?", (key,))
        changed = 0
        for key, (mtime, size, path) in found.items():
            old = existing.get(key)
            if not force and old and abs(old[0] - mtime) < 0.01 and old[1] == size:
                continue
            text = _rag_extract(path)
            conn.execute(
                "INSERT OR REPLACE INTO docs(path, mtime, size, text) "
                "VALUES (?, ?, ?, ?)", (key, mtime, size, text))
            if fts:
                conn.execute("DELETE FROM docs_fts WHERE path=?", (key,))
                if text:
                    conn.execute(
                        "INSERT INTO docs_fts(path, text) VALUES (?, ?)",
                        (key, text))
            changed += 1
        conn.commit()
        _RAG_LAST_BUILD = time.time()
        log(f"[RAG] проиндексировано файлов: {len(found)}, обновлено: {changed}")
        return len(found)
    finally:
        conn.close()


def _rag_ensure(force: bool = False) -> None:
    global _RAG_LAST_BUILD
    if (force or not RAG_DB.exists()
            or time.time() - _RAG_LAST_BUILD > RAG_REFRESH_SECONDS):
        _rag_build(force=force)


def _rag_display_path(path: str) -> str:
    p = Path(path)
    try:
        return str(p.relative_to(Path.home()))
    except ValueError:
        return str(p)


def search_docs(args: dict, cfg) -> str:
    """Поиск по локальному индексу документов и заметок."""
    query = str(args.get("query") or "").strip()
    if not query:
        return "Не указан поисковый запрос по документам."
    try:
        limit = min(10, max(1, int(args.get("limit") or 5)))
    except (TypeError, ValueError):
        limit = 5
    terms = re.findall(r"[А-Яа-яЁёA-Za-z0-9]{2,}", query.lower())
    if not terms:
        return "В запросе нет слов для поиска по документам."
    try:
        _rag_ensure(bool(args.get("rebuild")))
        conn = _rag_connect()
    except Exception as e:                        # noqa: BLE001
        return f"Не удалось открыть индекс документов: {e}"
    rows: list[tuple[str, str]] = []
    try:
        try:
            fts_query = " OR ".join(t + "*" for t in terms)
            rows = list(conn.execute(
                "SELECT d.path, snippet(docs_fts, 1, '', '', ' … ', 28) "
                "FROM docs_fts JOIN docs d ON d.path=docs_fts.path "
                "WHERE docs_fts MATCH ? ORDER BY bm25(docs_fts) LIMIT ?",
                (fts_query, limit)))
        except sqlite3.Error as e:
            logerr(f"[RAG] FTS-запрос: {e}")
        if not rows:
            where = " AND ".join("lower(text) LIKE ?" for _ in terms)
            params = [f"%{t}%" for t in terms] + [limit]
            rows = list(conn.execute(
                f"SELECT path, substr(text, 1, 240) FROM docs "
                f"WHERE {where} LIMIT ?", params))
    finally:
        conn.close()
    if not rows:
        return f"В локальных документах ничего не нашёл по «{query}»."
    lines = [f"Найдено в документах ({len(rows)}):"]
    for i, (path, snippet) in enumerate(rows, 1):
        snippet = " ".join((snippet or "").split())
        lines.append(f"{i}. {_rag_display_path(path)} — {snippet[:500]}")
    out = "\n".join(lines)
    log(f"[RAG] «{query}»: {len(rows)} фрагментов")
    return _truncate(out, 3500)


def read_file(args: dict, cfg) -> str:
    path = Path(args.get("path", "")).expanduser()
    if jarvis_guard.is_secret_path(path):
        log("[TOOL] read_file: отказ — файл секретов")
        return ("Файл с секретами читать нельзя: пароль sudo и ключи "
                "используются автоматически, в контекст модели они не "
                "попадают.")
    if not path.is_file():
        return f"Файл не найден: {path}"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:                      # noqa: BLE001
        return f"Не удалось прочитать {path}: {e}"
    shown = jarvis_guard.redact(text)
    log(f"[TOOL] read_file {path} ({len(text)} зн.)")
    return _truncate(shown, cfg.exec_out_limit)


_MEMORY_STORES: dict[tuple[str, str], jarvis_memory.MemoryStore] = {}
_MEMORY_STORE_LOCK = threading.Lock()


def _memory_store(cfg):
    """Вернуть общее структурированное хранилище памяти для конфигурации.

    По умолчанию это ~/.jarvis_memory.sqlite. Старый текстовый файл
    импортируется автоматически. Для тестов и нестандартного --memory
    рядом с текстовым файлом создаётся отдельная .sqlite-база.
    """
    if not getattr(cfg, "memory", None):
        return None
    legacy = Path(str(cfg.memory)).expanduser()
    explicit = getattr(cfg, "memory_db", None)
    if explicit:
        db = Path(str(explicit)).expanduser()
        if db == legacy:
            legacy = jarvis_memory.DEFAULT_LEGACY
    elif legacy.suffix.casefold() in (".sqlite", ".db"):
        db = legacy
        legacy = jarvis_memory.DEFAULT_LEGACY
    elif legacy == MEMORY_FILE:
        db = MEMORY_DB
    else:
        db = legacy.with_suffix(".sqlite")
    key = (str(db), str(legacy))
    with _MEMORY_STORE_LOCK:
        store = _MEMORY_STORES.get(key)
        if store is None:
            store = jarvis_memory.MemoryStore(db, legacy_path=legacy)
            _MEMORY_STORES[key] = store
    return store


def _record_memory_message(cfg, role: str, text: str) -> None:
    # Транскрипт для пульта ведём независимо от памяти: он нужен и при
    # --no-memory, а jarvis_metrics сам вычищает секреты перед записью.
    _diag_transcript(cfg, role, text)
    store = _memory_store(cfg)
    session_id = getattr(cfg, "_memory_session", None)
    if not store or not session_id:
        return
    try:
        store.append_message(session_id, role, jarvis_guard.redact(text))
    except Exception as e:                      # noqa: BLE001
        logerr(f"[MEM] не сохранил реплику: {e}")


def _maybe_summarize_memory(cfg) -> None:
    store = _memory_store(cfg)
    session_id = getattr(cfg, "_memory_session", None)
    if not store or not session_id:
        return
    try:
        store.maybe_summarize(session_id, every=8)
    except Exception as e:                      # noqa: BLE001
        logerr(f"[MEM] не обновил сводку: {e}")


def _memory_finalize(cfg) -> None:
    """Сводка текущей сессии при штатном завершении процесса."""
    store = _memory_store(cfg)
    session_id = getattr(cfg, "_memory_session", None)
    if not store or not session_id:
        return
    try:
        store.ensure_summary(session_id)
    except Exception as e:                      # noqa: BLE001
        logerr(f"[MEM] не сохранил сводку при выходе: {e}")


def _memory_update_prompt(history: list[dict], cfg, query: str,
                          text_mode: bool = False) -> None:
    """Подставить в system-промпт только top-k памяти под текущую реплику.

    text_mode берёт текстовый вариант промпта — без правил озвучки.
    """
    store = _memory_store(cfg)
    if not store or not history or history[0].get("role") != "system":
        return
    try:
        persona_record = active_persona_record(store)
        persona = (persona_record[1] or None) if persona_record else None
        persona_key = persona_record[0] if persona_record else ""
        cfg._persona_key = persona_key
        if persona != getattr(cfg, "_persona_active", None):
            cfg._persona_active = persona
            cfg._memory_base_prompt = build_system_prompt(cfg, persona)
            cfg._memory_base_prompt_text = build_system_prompt(
                cfg, persona, text_mode=True)
            log(f"[PERSONA] характер обновлён: "
                f"{(persona or 'по умолчанию')[:70]}")
        if text_mode:
            base = getattr(cfg, "_memory_base_prompt_text", None)
            if base is None:
                base = build_system_prompt(cfg, persona, text_mode=True)
                cfg._memory_base_prompt_text = base
        else:
            base = getattr(cfg, "_memory_base_prompt", None)
            if base is None:
                content = history[0].get("content", "")
                marker = "\n\nРелевантная память ("
                base = content.split(marker, 1)[0]
                cfg._memory_base_prompt = base
        context = store.context(query, limit=int(
            getattr(cfg, "memory_top_k", 4) or 4))
        block = store.render_context(context)
        history[0]["content"] = base + (("\n\n" + block) if block else "")
        cfg._last_memory_hits = list(context.get("ids") or [])
        cfg._last_memory_query = query
    except Exception as e:                      # noqa: BLE001
        logerr(f"[MEM] не обновил контекст: {e}")


def _memory_startup_block(store, startup: dict | None) -> str:
    if not store or not startup:
        return ""
    context = {
        "items": startup.get("items") or [],
        "summary": startup.get("summary_item")
                   or store.latest_summary(),
    }
    return store.render_context(context)


def _normal_memory_phrase(text: str) -> str:
    low = jarvis_memory.normalize(text)
    low = re.sub(r"[^a-zа-яё0-9 ]+", " ", low)
    low = re.sub(r"\b(пожалуйста|сэр)\b", " ", low)
    return " ".join(low.split())


_PROFILE_PHRASES = {
    "что ты обо мне знаешь", "что обо мне знаешь",
    "что ты про меня знаешь", "что про меня знаешь",
    "что ты помнишь обо мне", "что помнишь обо мне",
    "что ты обо мне помнишь", "что обо мне помнишь",
    "покажи память", "что в памяти", "что ты знаешь",
}
_FORGET_PHRASES = {
    "забудь это", "забудь это из памяти", "удали это из памяти",
    "забудь последнее", "удали последнее", "забудь это пожалуйста",
}


def _memory_voice_answer(text: str, cfg) -> str | None:
    """Локальные фразы о памяти — без LLM и без задержки."""
    low = _normal_memory_phrase(text)
    if not low:
        return None
    profile = (low in _PROFILE_PHRASES
               or bool(re.search(r"\bчто\b.*\b(обо мне|про меня)\b.*"
                                 r"\b(знаешь|помнишь)\b", low)))
    forget = (low in _FORGET_PHRASES
              or bool(re.search(r"\bзабудь\s+(это|последн\w*|эту запись)\b",
                                low))
              or bool(re.search(r"\bудали\s+(это|последн\w*)\s+"
                                r"из памяти\b", low)))
    forget_query = ""
    for prefix in ("забудь что ", "забудь про ", "удали из памяти "):
        if low.startswith(prefix) and len(low) > len(prefix) + 2:
            forget_query = low[len(prefix):].strip()
            forget = True
            break
    if not profile and not forget and not forget_query:
        return None
    store = _memory_store(cfg)
    if not store:
        if profile:
            summary = _user_profile_voice_summary()
            if summary:
                return "Вот что я знаю из профиля, сэр: " + summary + "."
        return "Память отключена, сэр."
    if forget_query:
        deleted = store.forget_query(forget_query, limit=3)
        if not deleted:
            cfg._last_forget_texts = []
            return f"В памяти не нашёл «{forget_query}», сэр."
        cfg._last_memory_hits = []
        cfg._last_memory_query = ""
        cfg._last_forget_texts = [item["text"] for item in deleted]
        log(f"[MEM] забыл по запросу записей: {len(deleted)}")
        return "Забыл это, сэр."
    if profile:
        items = store.profile(limit=8)
        # Последняя произнесённая запись должна стать первой для «забудь это».
        cfg._last_memory_hits = [item["id"] for item in reversed(items[:5])]
        cfg._last_memory_query = ""
        cfg._last_forget_texts = []
        parts = []
        summary = _user_profile_voice_summary()
        if summary:
            parts.append("Вот что я знаю из профиля, сэр: " + summary + ".")
        if items:
            parts.append(store.profile_text(limit=5))
        if not parts:
            return "Пока я почти ничего о вас не знаю сэр."
        return " ".join(parts)
    hits = list(getattr(cfg, "_last_memory_hits", []) or [])
    if not hits:
        last_query = str(getattr(cfg, "_last_memory_query", "") or "")
        if last_query and last_query.strip().lower() not in _FORGET_PHRASES:
            hits = [item["id"] for item in store.search(last_query, limit=1)]
    if not hits:
        cfg._last_forget_texts = []
        return ("Не понял, что именно забыть сэр. Скажите, например: "
                "«забудь, что я люблю кофе».")
    item = store.delete(hits[0])
    if not item:
        cfg._last_forget_texts = []
        return "Не нашёл эту запись в памяти сэр."
    cfg._last_memory_hits = hits[1:]
    cfg._last_memory_query = ""
    cfg._last_forget_texts = [item["text"]]
    log(f"[MEM] забыл запись #{item['id']} ({item['kind']})")
    return "Забыл это, сэр."


def _refresh_memory_after_local(history: list[dict], cfg) -> None:
    """Убрать забытое из живого диалога и обновить системный блок памяти."""
    needles = []
    for text in getattr(cfg, "_last_forget_texts", []) or []:
        value = jarvis_memory.normalize(text)
        if value:
            needles.append(value[:40])
    if needles and history:
        def forgotten(message: dict) -> bool:
            value = jarvis_memory.normalize(message.get("content", ""))
            return any(needle in value for needle in needles)
        history[:] = [history[0]] + [m for m in history[1:]
                                     if not forgotten(m)]
    saved_ids = list(getattr(cfg, "_last_memory_hits", []) or [])
    saved_query = str(getattr(cfg, "_last_memory_query", "") or "")
    _memory_update_prompt(history, cfg, "")
    cfg._last_memory_hits = saved_ids
    cfg._last_memory_query = saved_query
    cfg._last_forget_texts = []


def remember(args: dict, cfg) -> str:
    """Запомнить факт/предпочтение/умение в структурированной памяти."""
    fact = jarvis_guard.redact((args.get("fact") or "").strip())
    if not fact:
        return "Пустая заметка — нечего запоминать, сэр."
    store = _memory_store(cfg)
    if not store:
        return "Память отключена, записать не могу."
    kind = args.get("kind")
    existing = store.find_exact(fact, kind=kind)
    if existing:
        log(f"[MEM] уже знаю запись #{existing['id']}")
        return (f"Уже знаю, сэр: «{fact}». При необходимости "
                f"перечитывайте память — она уже в контексте.")
    try:
        item = store.add(fact, kind=kind, source="tool:remember")
        if not item:
            return "Не удалось сохранить в память, сэр."
        # Старый текстовый файл остаётся человекочитаемым зеркалом. Это
        # также сохраняет совместимость с прежними версиями и резервными
        # копиями; SQLite остаётся основным хранилищем.
        path = Path(str(cfg.memory)).expanduser()
        if path.suffix.casefold() == ".txt" and path != store.db_path:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(fact + "\n")
            store.mark_legacy_synced()
    except Exception as e:                      # noqa: BLE001
        return f"Не удалось сохранить в память: {e}"
    log(f"[MEM] запомнил запись #{item['id']} ({item['kind']}, "
        f"{len(fact)} зн.)")
    return f"Запомнил: {fact}"


def forget(args: dict, cfg) -> str:
    """Удалить из памяти записи, подходящие под запрос."""
    query = " ".join(str(args.get("query") or "").split())
    if not query:
        return "Не указано, что забыть, сэр."
    store = _memory_store(cfg)
    if not store:
        return "Память отключена, забывать нечего."
    kind = args.get("kind")
    if kind not in ("fact", "preference", "skill"):
        kind = None
    hits = store.search(query, kind=kind, limit=3)
    if not hits:
        return f"В памяти не нашёл ничего по «{query}», сэр."
    deleted = store.delete_many([item["id"] for item in hits])
    if not deleted:
        return "Не удалось удалить запись из памяти, сэр."
    log(f"[MEM] забыл записей: {len(deleted)}")
    return (f"Забыл записей: {len(deleted)}, сэр. Содержимое удалено "
            f"из памяти.")


def load_memory(path) -> list[str]:
    """Прочитать факты о пользователе из файла памяти."""
    p = Path(str(path)).expanduser()
    if not p.is_file():
        return []
    try:
        return [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()
                if ln.strip()]
    except Exception:                           # noqa: BLE001
        return []


# ── пользовательские команды из редактора Astra ─────────────────────────────
# Движок команд лежит рядом с веб-сервером и работает только на stdlib:
# подключаем его напрямую, поэтому команды выполняются без облака, LLM и
# даже без доступного HTTP-сервера. Файл ~/.astra_commands.json читается
# на каждый вызов, так что правки из редактора подхватываются сразу.
_USER_COMMANDS_ENGINE = None
_USER_COMMANDS_ENGINE_FAILED = False
USER_COMMANDS_ENGINE_PATH = HERE / "new" / "command_engine.py"


def _user_commands_engine():
    """Лениво загрузить локальный движок пользовательских команд."""
    global _USER_COMMANDS_ENGINE, _USER_COMMANDS_ENGINE_FAILED
    if _USER_COMMANDS_ENGINE is not None:
        return _USER_COMMANDS_ENGINE
    if _USER_COMMANDS_ENGINE_FAILED:
        return None
    try:
        import importlib.util
        if not USER_COMMANDS_ENGINE_PATH.is_file():
            raise FileNotFoundError(str(USER_COMMANDS_ENGINE_PATH))
        spec = importlib.util.spec_from_file_location(
            "astra_user_command_engine", USER_COMMANDS_ENGINE_PATH)
        if spec is None or spec.loader is None:
            raise ImportError("не удалось создать спецификацию модуля")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _USER_COMMANDS_ENGINE = module
        return module
    except Exception as exc:                     # noqa: BLE001
        _USER_COMMANDS_ENGINE_FAILED = True
        logerr(f"[COMMANDS] движок пользовательских команд недоступен: {exc}")
        return None


def _quick_user_command_answer(text: str, cfg) -> str | None:
    """Офлайн-триггеры редактора команд: выполнить команду без LLM."""
    engine = _user_commands_engine()
    if engine is None:
        return None
    try:
        result = engine.match_and_run(text)
    except Exception as exc:                     # noqa: BLE001
        logerr(f"[COMMANDS] ошибка офлайн-команды: {exc}")
        return None
    if not isinstance(result, dict):
        return None
    name = str(result.get("command_name") or "команда")
    ok = bool(result.get("ok"))
    log(f"[QUICK] пользовательская команда «{name}» — "
        f"{'готово' if ok else 'ошибка'} без LLM")
    reply = str(result.get("reply") or
                ("Готово." if ok else "Команда не выполнена.")).strip()
    return reply or ("Готово." if ok else "Команда не выполнена.")


def _run_user_command_tool(args: dict, cfg) -> str:
    """Инструмент run_command: список или запуск пользовательской команды."""
    engine = _user_commands_engine()
    if engine is None:
        return "Не удалось загрузить локальный движок пользовательских команд."
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "run").strip().lower()
    if action in {"list", "list_commands", "список"}:
        try:
            items = engine.commands_summary()
        except Exception as exc:                 # noqa: BLE001
            return f"Не удалось прочитать пользовательские команды: {exc}"
        if not items:
            return "Сохранённых пользовательских команд нет."
        lines = []
        for item in items:
            state = "включена" if item.get("enabled") else "выключена"
            triggers = ", ".join(item.get("triggers") or []) or "без фраз"
            lines.append(
                f"- {item.get('name')} (id: {item.get('id')}, {state}, "
                f"блоков: {item.get('blocks', 0)}); триггеры: {triggers}")
        return "Пользовательские команды:\n" + "\n".join(lines)

    ref = str(args.get("name") or args.get("id") or "").strip()
    ref = ref.strip("\"'`«»“” ")
    ref = re.sub(r"^(?:команду|команда|команды)\s+", "", ref,
                 flags=re.I).strip("\"'`«»“” ")
    text = str(args.get("text") or "").strip()
    cmd_args = args.get("args")
    if isinstance(cmd_args, str):
        try:
            cmd_args = json.loads(cmd_args)
        except Exception:                          # noqa: BLE001
            cmd_args = {}
    if not isinstance(cmd_args, dict):
        cmd_args = {}
    payload: dict = {}
    if ref:
        payload["id"] = ref
    elif text:
        payload["text"] = text
    else:
        return "Не указано название команды или фраза для запуска."
    if cmd_args:
        payload["args"] = cmd_args
    try:
        result = engine.run_payload(payload)
    except Exception as exc:                     # noqa: BLE001
        return f"Не удалось выполнить пользовательскую команду: {exc}"
    if not isinstance(result, dict):
        return "Не удалось выполнить пользовательскую команду."
    name = str(result.get("command_name") or ref or text or "команда")
    ok = bool(result.get("ok"))
    reply = str(result.get("reply") or "").strip()
    error = str(result.get("error") or "").strip()
    steps = result.get("steps") or []
    if ok:
        log(f"[TOOL] пользовательская команда «{name}» выполнена "
            f"({len(steps)} шаг.)")
        return f"Команда «{name}» выполнена.\n{reply or 'Готово.'}"
    logerr(f"[TOOL] пользовательская команда «{name}» не выполнена: "
           f"{error or reply}")
    if not result.get("matched"):
        return f"Не удалось выполнить команду: {reply or error or 'не найдена'}"
    return f"Не удалось выполнить команду «{name}»: {error or reply or 'ошибка'}"


# --- Инструменты MCP (сервисы из Мастерской) ---------------------------
# Ассистент сам пользуется включёнными MCP-сервисами: схемы берём с
# локального сервера Астры (кэш 15 секунд), вызовы идут туда же.
_MCP_SERVER_BASE = (os.environ.get("ASTRA_SERVER_URL")
                    or "http://127.0.0.1:8899").rstrip("/")
_MCP_TOOLS_URL = _MCP_SERVER_BASE + "/api/mcp/assistant/tools"
_MCP_CALL_URL = _MCP_SERVER_BASE + "/api/mcp/assistant/call"
_MCP_TOOLS_TTL = 15.0
_mcp_tools_cache: list | None = None
_mcp_tools_cache_at = 0.0
_mcp_tools_lock = threading.Lock()


def _mcp_tools_schema(force: bool = False) -> list:
    """Схемы включённых MCP-инструментов для LLM; кэш на 15 секунд.

    Пустой список (MCP выключен, сервер недоступен) тоже кэшируется,
    чтобы не стучаться в сервер на каждом ходе диалога.
    """
    global _mcp_tools_cache, _mcp_tools_cache_at
    with _mcp_tools_lock:
        if (not force and _mcp_tools_cache is not None
                and time.monotonic() - _mcp_tools_cache_at < _MCP_TOOLS_TTL):
            return list(_mcp_tools_cache)
    tools: list = []
    try:
        resp = _HTTP.get(_MCP_TOOLS_URL, timeout=(1.5, 5.0))
        if resp.ok:
            data = resp.json()
            raw = data.get("tools") if isinstance(data, dict) else None
            if isinstance(raw, list):
                tools = [t for t in raw if isinstance(t, dict)
                         and t.get("type") == "function"
                         and isinstance((t.get("function") or {}).get("name"), str)]
    except Exception:                               # noqa: BLE001
        tools = []
    with _mcp_tools_lock:
        _mcp_tools_cache = tools
        _mcp_tools_cache_at = time.monotonic()
    return list(tools)


def _mcp_call_tool(name: str, args: dict) -> str:
    """Вызов инструмента MCP-сервиса через локальный сервер Астры."""
    try:
        resp = _HTTP.post(_MCP_CALL_URL,
                          json={"name": name, "arguments": args or {}},
                          timeout=(2.0, 100.0))
        data = resp.json() if resp.ok else None
    except Exception as exc:                        # noqa: BLE001
        return f"Не удалось вызвать MCP-инструмент {name}: {exc}"
    if not isinstance(data, dict):
        return f"MCP-инструмент {name}: сервер Астры не ответил"
    if not data.get("ok"):
        err = str(data.get("error") or "вызов не выполнен").strip()
        if err.lower().startswith("ошибка: "):
            err = err[8:].strip()
        return f"Ошибка MCP-инструмента {name}: {err}"
    text = str(data.get("text") or "").strip()
    return text or f"MCP-инструмент {name} выполнен"


# Инструменты, которые в режиме «Всё с подтверждением» не требуют лишнего
# вопроса: только чтение/статус и управление самим режимом/списком агентов.
_ASTRA_CONFIRM_EXEMPT_TOOLS = {
    "get_time", "get_weather", "system_status", "list_apps", "read_file",
    "web_search", "briefing", "screen", "clipboard", "search_docs",
    "mcp__astra_agents__list", "mcp__astra_agents__permission_mode",
}


def _astra_tool_gate(name: str, args: dict):
    """Проверка режимов Астры для инструментов кроме run_bash.

    Возвращает (заблокировать: bool, текст_ответа: str, очищенные_args: dict).
    """
    mode = perm_mod.normalize_mode(jarvis_guard.get_astra_mode(), "ask") or "ask"
    clean = dict(args) if isinstance(args, dict) else {}
    if mode == "deny_delete" and name != "run_bash":
        if perm_mod.is_delete_request(name):
            return True, ("Режим Астры «Без удаления»: удаление запрещено. "
                          "Не выполняй это действие и предложи безопасный вариант."), clean
        return False, "", clean
    if mode != "confirm_all" or name == "run_bash":
        return False, "", clean
    if name in _ASTRA_CONFIRM_EXEMPT_TOOLS:
        return False, "", clean
    if name == "mcp__astra_agents__session":
        action = str(clean.get("action") or "status").strip().lower()
        if action in ("list", "status", "список", "статус"):
            return False, "", clean
    marker = clean.pop("_astra_confirm", None)
    if marker is True or str(marker or "").strip().lower().startswith("!confirm"):
        return False, "", clean
    return True, (
        "Это действие требует подтверждения: включён режим Астры «Всё с "
        "подтверждением». Опиши пользователю, что именно будет сделано, и "
        "дождись явного «да». После согласия повтори вызов с теми же "
        "аргументами, добавив строковый аргумент \"_astra_confirm\": \"!confirm\"."
    ), clean


def call_tool(name: str, args: dict, cfg) -> str:
    """Диспетчер инструментов: имя -> функция. Ответ пишется в лог."""
    blocked, gate_text, args = _astra_tool_gate(name, args)
    if blocked:
        out = gate_text
    else:
        out = _dispatch_tool(name, args, cfg)
    # Сам ответ модели не логировался — теряли 175-зн. ошибки hyprctl.
    # Теперь суть видна в логе одной строкой, но содержимое буфера,
    # документов и распознанного экрана в лог не пишем.
    sensitive = {"clipboard", "screen", "search_docs", "read_file"}
    if name in sensitive:
        log(f"[TOOL] {name} -> {len(str(out))} зн. (содержимое скрыто)")
    else:
        oneline = " ".join(str(out).split())
        log(f"[TOOL] {name} -> {oneline[:220]}")
    return out


def _dispatch_tool(name: str, args: dict, cfg) -> str:
    try:
        if name.startswith("mcp__"):
            out = _mcp_call_tool(name, args)
        elif name == "run_command":
            out = _run_user_command_tool(args, cfg)
        elif name == "run_bash":
            out = run_bash(args.get("command", ""), cfg, args.get("cwd"))
        elif name == "open_app":
            out = open_app(args, cfg)
        elif name == "open_url":
            out = open_url(args, cfg)
        elif name == "close_app":
            out = close_app(args, cfg)
        elif name == "get_time":
            out = get_time(args, cfg)
        elif name == "timer":
            out = timer(args, cfg)
        elif name == "get_weather":
            out = get_weather(args, cfg)
        elif name == "install_package":
            out = _pkg_install(args, cfg)
        elif name == "web_search":
            out = web_search(args, cfg)
        elif name == "briefing":
            out = briefing(args, cfg)
        elif name == "screen":
            out = screen(args, cfg)
        elif name == "clipboard":
            out = clipboard(args, cfg)
        elif name == "search_docs":
            out = search_docs(args, cfg)
        elif name == "list_apps":
            out = list_apps(args, cfg)
        elif name == "read_file":
            out = read_file(args, cfg)
        elif name == "remember":
            out = remember(args, cfg)
        elif name == "forget":
            out = forget(args, cfg)
        elif name == "media_control":
            out = media_control(args, cfg)
        elif name in ("volume", "app_volume"):
            # Старое имя app_volume тоже ведёт в общий инструмент: без app
            # он меняет громкость всей системы, а не просит уточнить.
            out = volume(args, cfg)
        elif name == "type_dictation":
            out = type_dictation(args, cfg)
        elif name == "system_status":
            out = system_status(args, cfg)
        else:
            logerr(f"[TOOL] неизвестный инструмент: {name}")
            out = f"Неизвестный инструмент: {name}"
    except Exception as e:                       # noqa: BLE001
        import traceback
        out = f"Ошибка внутри инструмента {name}: {e}"
        logerr(f"[TOOL] {name} упал:\n" + traceback.format_exc())
    return out


_SPEECH_SUBS = [
    (r"°C", " градусов"), (r"°", " градусов"),
    (r"\bУФ[-‑]индекс\b", " ультрафиолетовый индекс"),
    (r"\bУФ\b", " ультрафиолетовый"),
    (r"\b[гГ]Па\b", " гектопаскалей"),
    (r"\bмм\s*рт\.?\s*ст\.?", " миллиметров ртутного столба"),
    (r"\bкм/ч\b", " километров в час"),
    (r"\bм/с\b", " метров в секунду"),
    (r"\bкм\b", " километров"),
    (r"\bТБ\b|\bТб\b", " терабайт"),
    (r"\bГБ\b|\bГб\b", " гигабайт"),
    (r"\bМБ\b|\bМб\b", " мегабайт"),
    (r"\bКБ\b|\bКб\b", " килобайт"),
    (r"\bГГц\b", " гигагерц"),
    (r"\bМГц\b", " мегагерц"),
    (r"№", " номер "), (r"%", " процентов"), (r"&", " и "),
]


# латиница, которую синтезатор читает буквально: подменяем на русское звучание
_LATIN_WORDS = {
    r"\barch\b": "Арч", r"\blinux\b": "Линукс", r"\bdocker\b": "Докер",
    r"\bgithub\b": "Гитуб", r"\bgoogle\b": "Гугл", r"\bfirefox\b": "Файрфокс",
    r"\bchrome\b": "Хром", r"\bnvidia\b": "Нвидиа", r"\bintel\b": "Интел",
    r"\bpython\b": "Пайтон", r"\bbash\b": "Баш", r"\bmanjaro\b": "Манджаро",
    r"\bollama\b": "Оллама", r"\byoutube\b": "Ютуб",
    r"\btelegram\b": "Телеграм", r"\bdiscord\b": "Дискорд",
    r"\bcpu\b": "процессор", r"\bgpu\b": "видеокарта",
    r"\bram\b": "оперативная память", r"\bssd\b": "эс-эс-ди",
    r"\bhdd\b": "жёсткий диск", r"\busb\b": "ю-эс-би",
    r"\bwi-?fi\b": "вай-фай", r"\bssh\b": "эс-эс-эйч",
    r"\bapi\b": "эй-пи-ай", r"\burl\b": "ссылка", r"\bjson\b": "джейсон",
}


def _speech_sir(text: str) -> str:
    """Убрать запятые вокруг «сэр» — и в тексте, и перед озвучкой.

    TTS делает на запятой паузу, и обращение звучит оторванно: «Готово…
    сэр». Без запятой — «Готово сэр» — слышится слитнее и живее. Поэтому
    ответ нормализуется ещё до лога, чтобы и в тексте было так же.
    """
    text = re.sub(r"\s*,\s*(сэр)\b", r" \1", text, flags=re.I)
    return re.sub(r"\b(сэр)\s*,\s*(?=[.!?…]|$)", r"\1 ", text, flags=re.I)


_CHAT_MD_STRIP = (
    (re.compile(r"```[a-zA-Z0-9_+.-]*\n?(.*?)```", re.S), r"\1"),
    (re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.S), r"\1"),
    (re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)"), r"\1"),
    (re.compile(r"__([^_\n]+)__"), r"\1"),
    (re.compile(r"`([^`\n]+)`"), r"\1"),
    (re.compile(r"(?m)^#{1,6}\s+"), ""),
)


def _plain_chat_text(text: str) -> str:
    """Текст для чата: без Markdown-звёздочек, но с цифрами и символами."""
    if not text:
        return text
    for pat, rep in _CHAT_MD_STRIP:
        text = pat.sub(rep, text)
    return text


def _has_speech_content(text: str) -> bool:
    """Есть ли в куске что-то, что стоит произносить.

    Точки, пробелы и markdown-обрывки синтезатор превращает в пустой
    файл/долгую паузу. Такой кусок нельзя отдавать в TTS: иначе плеер
    «молчит», а пульт всё это время остаётся в режиме speaking.
    """
    return any(ch.isalnum() for ch in (text or ""))


def for_speech(text: str) -> str:
    """Убрать markdown и символы — иначе озвучка читает их буквально."""
    t = re.sub(r"```.*?```", " ", text, flags=re.S)
    t = re.sub(r"https?://\S+", " ссылка ", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"[\#*`_~>|\[\]{}]", " ", t)
    for pat, rep in _SPEECH_SUBS:
        t = re.sub(pat, rep, t)
    for pat, rep in _LATIN_WORDS.items():
        t = re.sub(pat, rep, t, flags=re.I)
    t = re.sub(r"\.{3,}", "…", t)
    t = _speech_sir(t)
    return re.sub(r"\s+", " ", t).strip()


def is_stop(text: str) -> bool:
    norm = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    return norm in STOP_WORDS


def _norm_utt(s: str) -> str:
    """Нормализация реплики для сравнения «я это уже говорил»."""
    return re.sub(r"[^a-zа-яё0-9 ]+", " ", (s or "").lower()).strip()


def _is_self_echo(text: str, window: float = 6.0,
                  threshold: float = 0.82) -> bool:
    """Похоже ли распознанное на недавно произнесённый ответ (эхо колонок)."""
    now = time.monotonic()
    cur = _norm_utt(text)
    if len(cur) < 5:
        return False
    for t, said in list(RECENT_SPEECH):
        if now - t > window or not said:
            continue
        if difflib.SequenceMatcher(None, cur, said).ratio() >= threshold:
            return True
        if len(cur) >= 8 and (cur in said or said in cur):
            return True
    return False


def apply_wake(text: str, cfg) -> str | None:
    """Проверить обращение. Возвращает запрос без обращения, либо None.

    None — значит, к ассистенту не обращались, и отвечать не нужно.
    Когда слова-обращение не заданы (--no-wake), текст возвращается как есть.
    """
    if not cfg.wake_words:
        return text
    called, query = split_wake(text, wake_names(cfg))
    if not called:
        return None
    if not query:
        return ""            # назвали имя одной фразой — это подтверждение
    log(f"  обращение «{called}» — работаю")
    return query


def wake_checked(stt, audio: np.ndarray, cfg, text: str) -> str | None:
    """Как apply_wake, но при неудаче переспрашивает распознавание точнее.

    Быстрый проход (beam=1 в режиме --fast) часто не разбирает имя: пишет
    «жаркость» или вовсе выбрасывает его. Промах по обращению означает,
    что ассистент промолчит целиком, поэтому на отвергнутой реплике стоит
    потратить ещё секунду и распознать с beam=5.
    """
    got = apply_wake(text, cfg)
    if got is not None or not cfg.wake_words or cfg.beam >= 5:
        return got
    better = transcribe(stt, audio, cfg, beam=5)
    if better.strip() != text.strip():
        log(f"  (beam=5 разобрал так: {better.strip()})")
    return apply_wake(better, cfg)


# --- Обращение по имени -----------------------------------------------------
# Написание имени плывёт от модели, beam size и произношения. Жёсткий
# список вариантов здесь не нужен и вреден: он привязывает ассистента к
# одному имени. Имя всегда берётся из cfg.wake_words, а сравнение — по
# близости и общему началу.
# Слова, которые можно выбросить перед обращением: «скажи Астра, время».
_WAKE_LEAD = {"скажи", "скажи-ка", "ну", "а", "эй", "слушай", "слушаю",
              "пожалуйста", "товарищ", "сэр"}


# Whisper пишет редкое имя то кириллицей, то латиницей: сказали «Астра» —
# вышел «Astra». Для сравнения приводим латиницу к кириллице по буквам,
# иначе split_wake не узнаёт обращение и слово уходит в запрос к LLM.
_WAKE_LAT2CYR = str.maketrans({
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф",
    "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к", "l": "л",
    "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р",
    "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "x": "кс",
    "y": "и", "z": "з",
})


def _wake_norm(word: str) -> str:
    w = str(word or "").lower().replace("ё", "е")
    w = re.sub(r"[^\w]", "", w)
    return w.translate(_WAKE_LAT2CYR)


def wake_names(cfg) -> list[str]:
    """Только имена из настроек, без встроенных вариантов.

    Дубликаты сравниваются после нормализации: «Астра» и «Astra» — одно
    имя, второй вариант в списке не нужен.
    """
    names: list[str] = []
    seen: set[str] = set()
    for item in (getattr(cfg, "wake_words", None) or ()):
        raw = str(item or "").strip()
        key = _wake_norm(raw)
        if not key or key in seen:
            continue
        seen.add(key)
        names.append(raw)
    return names


def wake_prompt(cfg) -> str | None:
    """Старая подсказка с именем; в распознавании не используется.

    Оставлена для совместимости и тестов. В боевом пути initial_prompt=None:
    на шуме/музыке whisper повторял эту фразу как «К тебе обращаются: …»
    и проверка имени принимала случайный звук за обращение.
    """
    if not cfg.wake_words:
        return None
    names = [w.capitalize() for w in wake_names(cfg)]
    return f"К тебе обращаются: {', '.join(dict.fromkeys(names))}."


# --- Динамический контекст для распознавания команды ------------------------
# Имена открытых окон, запущенных приложений и недавних файлов помогают
# whisper разобрать «Телеграм»/«отчёт ОГЭ», но только после того, как имя уже
# поймано. В проверку имени эти подсказки не попадают: на шуме hotwords
# легко повторяют имя и дают ложное пробуждение.
STT_REPROMPT = "Не расслышал сэр, повторите."
_STT_CONTEXT_TTL = 30.0
_STT_CONTEXT_MAX_TERMS = 12
_STT_CONTEXT_MAX_CHARS = 280
_STT_CONTEXT_CACHE: tuple[tuple, str] | None = None
_STT_CONTEXT_TS = 0.0
_STT_CONTEXT_LOCK = threading.Lock()

_STT_CONTEXT_BAD = frozenset((
    "сэр", "pult", "пульт", "assistant", "ассистент", "untitled",
    "без имени", "new tab", "новая вкладка", "loading", "загрузка",
    "screenshot", "скриншот", "image", "изображение", "document",
    "документ", "download", "загрузки", "tmp", "temp", "desktop",
    "рабочий стол", "новое", "new", "readme", "license", "logo", "icon",
))
_STT_CONTEXT_FILLERS = frozenset((
    "the", "and", "or", "with", "for", "from", "file", "window",
    "окно", "файл", "папка", "рабочий", "стол",
))
# Служебные хвосты обрезанных заголовков («Задачи на ... для») не помогают
# распознаванию команды и только удлиняют prompt.
_STT_CONTEXT_TAIL = frozenset((
    "для", "на", "по", "в", "с", "и", "или", "от", "до", "из", "к", "о",
    "об", "the", "for", "with", "and", "of", "to", "in", "on", "at",
))
_RUNNING_APP_NAMES = {
    "telegram-desktop": "Telegram", "telegramdesktop": "Telegram",
    "telegram": "Telegram", "firefox": "Firefox", "firefox-bin": "Firefox",
    "google-chrome": "Chrome", "google-chrome-stable": "Chrome",
    "chromium": "Chromium", "code": "Visual Studio Code",
    "code-oss": "Visual Studio Code", "spotify": "Spotify",
    "discord": "Discord", "mpv": "mpv", "vlc": "VLC",
    "thunderbird": "Thunderbird", "nautilus": "Files", "dolphin": "Dolphin",
    "kitty": "kitty", "alacritty": "Alacritty", "wezterm": "WezTerm",
    "foot": "foot", "steam": "Steam", "zoom": "Zoom", "slack": "Slack",
    "gimp": "GIMP", "krita": "Krita", "libreoffice": "LibreOffice",
    "obs": "OBS", "telegram-desktop": "Telegram",
}
_RECENT_STT_DIRS = ("Downloads", "Загрузки", "Documents", "Документы",
                    "Desktop", "Рабочий стол")
_STT_RECENT_EXTS = RAG_EXTS | {".html", ".htm", ".json", ".py", ".js",
                               ".sh", ".tex", ".epub"}


def _stt_term(raw: object) -> str:
    """Очистить название окна/файла до короткой фразы для hotwords."""
    s = _strip_format_chars(unescape(str(raw or ""))).strip()
    if not s:
        return ""
    s = re.sub(r"https?://\S+", " ", s, flags=re.I)
    s = re.sub(
        r"\.(?:odp|odt|ods|docx?|pdf|txt|md|markdown|rst|org|csv|log|"
        r"html?|json|xml|png|jpe?g|webp|gif|svg|mp4|mkv|mov|mp3|wav|flac|"
        r"py|js|ts|tsx|jsx|sh|bash|css|scss|toml|ya?ml|ini|conf|tex|epub|"
        r"zip|tar|gz|iso|mrpack|appimage|desktop)$", "", s, flags=re.I)
    s = re.sub(r"\s*\(\d+\)\s*$", "", s)
    s = re.sub(r"[\[\]{}<>|\\/*#]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .,:;!?—–-«»\"'@|")
    # Подчёркивания и служебные цифры в именах файлов почти никогда не
    # произносят; такие подсказки только шумят.
    if "_" in s or len(re.findall(r"\d", s)) >= 4:
        return ""
    if len(s) < 2 or len(s) > 48:
        return ""
    words = s.split()
    while words and words[-1].lower().replace("ё", "е") in _STT_CONTEXT_TAIL:
        words.pop()
    if not words:
        return ""
    if len(words) > 4:
        words = words[:4]
    s = " ".join(words)
    low = s.lower().replace("ё", "е")
    if len(words) == 1 and low.endswith(("logo", "icon", "banner")):
        return ""
    tokens = set(re.split(r"[\s\-–—]+", low))
    if low in _STT_CONTEXT_BAD or tokens & _STT_CONTEXT_BAD:
        return ""
    compact = re.sub(r"[^a-zа-яё0-9]", "", low)
    if compact in {"pult", "пульт"}:
        return ""
    if any(p in low for p in ("без имени", "new tab", "новая вкладка")):
        return ""
    if len(re.findall(r"[A-Za-zА-Яа-яЁё]", s)) < 3:
        return ""
    return s


def _stt_term_allowed(term: str, cfg) -> bool:
    """Не тащить в hotwords имя ассистента и слова-паразиты."""
    if not term:
        return False
    names = [_wake_norm(n) for n in wake_names(cfg)]
    low = _wake_norm(term)
    if any(n and (n in low or low in n) for n in names):
        return False
    if any(_is_wake(part, names) for part in term.split() if part):
        return False
    if low in _STT_CONTEXT_FILLERS:
        return False
    # Название окна/файла не должно само по себе быть командой: иначе
    # hotwords могут подтолкнуть whisper выдать «стоп» на постороннем шуме.
    if _short_command_canonical(term):
        return False
    return True


def _collect_window_terms() -> list[str]:
    """Заголовки/классы открытых окон Hyprland (без логирования текста)."""
    exe = shutil.which("hyprctl")
    if not exe:
        return []
    try:
        p = subprocess.run([exe, "clients", "-j"], capture_output=True,
                           text=True, timeout=0.8)
        if p.returncode != 0:
            return []
        data = json.loads(p.stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        logerr(f"[STT] не прочитать окна для подсказок: {e}")
        return []
    if not isinstance(data, list):
        return []
    terms: list[str] = []
    for win in data[:12]:
        if not isinstance(win, dict):
            continue
        for key in ("title", "class", "initialClass"):
            term = _stt_term(win.get(key))
            if not term:
                continue
            # Технические классы вида org.telegram.desktop переводим в
            # человеческое имя, а не тащим в hotwords слово «desktop».
            if key != "title":
                low = term.lower()
                mapped = (_RUNNING_APP_NAMES.get(low)
                          or _RUNNING_APP_NAMES.get(low.rsplit(".", 1)[-1]))
                if mapped:
                    term = mapped
                elif "." in term and " " not in term:
                    tail = term.rsplit(".", 1)[-1]
                    term = _RUNNING_APP_NAMES.get(tail.lower(), _stt_term(tail))
            if term:
                terms.append(term)
    return terms


def _collect_recent_terms() -> list[str]:
    """Имена недавних файлов: GTK recent + свежие файлы в личных папках."""
    terms: list[str] = []
    xbel = Path.home() / ".local/share/recently-used.xbel"
    try:
        if xbel.is_file():
            root = ET.parse(xbel).getroot()
            for el in root.iter():
                href = str(el.attrib.get("href") or "")
                if not href:
                    continue
                try:
                    p = Path(unquote(urlparse(href).path))
                    name = p.name
                except (TypeError, ValueError):
                    continue
                if p.suffix.lower() not in _STT_RECENT_EXTS:
                    continue
                term = _stt_term(name)
                if term:
                    terms.append(term)
                if len(terms) >= 10:
                    break
    except (OSError, ET.ParseError, ValueError) as e:
        logerr(f"[STT] recent-файлы не прочитаны: {e}")
    found: list[tuple[float, str]] = []
    for name in _RECENT_STT_DIRS:
        d = Path.home() / name
        if not d.is_dir():
            continue
        try:
            with os.scandir(d) as it:
                for i, entry in enumerate(it):
                    if i >= 300:
                        break
                    if entry.name.startswith("."):
                        continue
                    if Path(entry.name).suffix.lower() not in _STT_RECENT_EXTS:
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        mtime = entry.stat(follow_symlinks=False).st_mtime
                    except OSError:
                        continue
                    found.append((mtime, entry.name))
        except OSError:
            continue
    found.sort(reverse=True)
    for _mtime, name in found[:10]:
        term = _stt_term(name)
        if term:
            terms.append(term)
    return terms


def _collect_app_terms() -> list[str]:
    """Имена запущенных GUI-приложений из ps (без путей и аргументов)."""
    exe = shutil.which("ps")
    if not exe:
        return []
    try:
        p = subprocess.run([exe, "-eo", "comm="], capture_output=True,
                           text=True, timeout=0.6)
        if p.returncode != 0:
            return []
    except (OSError, subprocess.TimeoutExpired) as e:
        logerr(f"[STT] не прочитать список приложений: {e}")
        return []
    terms: list[str] = []
    for line in p.stdout.splitlines():
        comm = line.strip().lower()
        spoken = _RUNNING_APP_NAMES.get(comm)
        if spoken:
            terms.append(spoken)
    return terms


def _collect_stt_terms(cfg) -> list[str]:
    """Собрать уникальные безопасные подсказки в порядке важности."""
    wake_keys = [_wake_norm(w) for w in
                 (getattr(cfg, "wake_words", None) or ())]
    wake_keys = [w for w in wake_keys if w]
    raw: list[str] = []
    for collector in (_collect_window_terms, _collect_recent_terms,
                      _collect_app_terms):
        try:
            raw.extend(collector())
        except Exception as e:                     # noqa: BLE001
            logerr(f"[STT] контекст {collector.__name__}: {e}")
    out: list[str] = []
    seen: set[str] = set()
    # Один и тот же автор/проект часто даёт десяток вариантов имени файла
    # («Чехов А. П.», «Антон Чехов — собрание»). Длинное общее слово считаем
    # признаком дубля, иначе hotwords превращаются в список книг.
    seen_strong: set[str] = set()
    for item in raw:
        term = _stt_term(item)
        if not term or not _stt_term_allowed(term, cfg):
            continue
        term_key = _wake_norm(term)
        if wake_keys and any(w in term_key for w in wake_keys):
            # Обращение уже ловит Vosk, а в подсказках оно заставляет
            # whisper писать имя (и оказываться в запросе к LLM).
            continue
        key = term.lower().replace("ё", "е")
        if key in seen:
            continue
        strong = {w for w in re.findall(r"[a-zа-яё0-9]{5,}", key)}
        if strong & seen_strong:
            continue
        seen.add(key)
        seen_strong.update(strong)
        out.append(term)
        if len(out) >= _STT_CONTEXT_MAX_TERMS:
            break
    # Ограничение по длине: слишком длинный prompt замедляет whisper и
    # повышает шанс, что он повторит список вместо команды.
    limited: list[str] = []
    total = 0
    for term in out:
        if total + len(term) + 2 > _STT_CONTEXT_MAX_CHARS:
            break
        limited.append(term)
        total += len(term) + 2
    return limited


def _reset_stt_context() -> None:
    """Сбросить кэш (нужно тестам и после смены конфигурации)."""
    global _STT_CONTEXT_CACHE, _STT_CONTEXT_TS
    with _STT_CONTEXT_LOCK:
        _STT_CONTEXT_CACHE = None
        _STT_CONTEXT_TS = 0.0


def stt_context_hotwords(cfg) -> str | None:
    """Динамические hotwords для команд; кэш на 30 секунд.

    Кэш нужен, чтобы первый звук команды не ждал обхода окон и папок. При
    этом содержимое подсказок не пишется в лог: названия файлов и окон —
    личные данные.
    """
    global _STT_CONTEXT_CACHE, _STT_CONTEXT_TS
    if not getattr(cfg, "stt_context", True):
        return None
    wake = tuple(str(w) for w in (getattr(cfg, "wake_words", None) or ()))
    cache_key = (wake,)
    now = time.monotonic()
    with _STT_CONTEXT_LOCK:
        if (_STT_CONTEXT_CACHE is not None
                and _STT_CONTEXT_CACHE[0] == cache_key
                and now - _STT_CONTEXT_TS < _STT_CONTEXT_TTL):
            return _STT_CONTEXT_CACHE[1] or None
    terms = _collect_stt_terms(cfg)
    text = ", ".join(terms)
    with _STT_CONTEXT_LOCK:
        _STT_CONTEXT_CACHE = (cache_key, text)
        _STT_CONTEXT_TS = now
    if text:
        log(f"[STT] динамический контекст: {len(terms)} подсказок "
            f"(окна, приложения, файлы)")
    return text or None


def stt_prompt(cfg) -> str | None:
    """Подсказка для whisper на время распознавания команды.

    Примеры команд и «Слушаю вас сэр» сюда не возвращаем: на коротком
    шуме/эхе whisper повторял этот текст как распознанную речь. Имена
    команд и ассистента передаются через hotwords.
    """
    return None


_STT_HINT_MAX_CHARS = 280
_STT_HINT_MAX_TERMS = 24


def _stt_hint_clean(raw: object) -> str:
    """Очистить имя команды/ассистента для hotwords (без слотов и мусора)."""
    text = _strip_format_chars(str(raw or ""))
    text = re.sub(r"\{[^{}]*\}", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" .,:;!?…—–-\"'«»")
    if not text or len(text) > 64:
        return ""
    if len(re.findall(r"[A-Za-zА-Яа-яЁё]", text)) < 2:
        return ""
    return text


def _stt_command_terms(cfg) -> list[str]:
    """Имена ассистента, названия команд и их фразы-триггеры для STT."""
    terms: list[str] = []
    seen: set[str] = set()

    def add(raw: object):
        term = _stt_hint_clean(raw)
        if not term:
            return
        key = term.lower().replace("ё", "е")
        if key in seen:
            return
        seen.add(key)
        terms.append(term)

    # Имя ассистента — в человеческом регистре («Астра», «Astra»).
    for raw in wake_names(cfg):
        name = str(raw or "").strip()
        if name:
            add(name[:1].upper() + name[1:])

    engine = _user_commands_engine()
    if engine is not None:
        try:
            commands = engine.load_commands()
        except Exception as e:                       # noqa: BLE001
            logerr(f"[STT] не прочитать команды для подсказок: {e}")
            commands = []
        for cmd in commands or []:
            if not isinstance(cmd, dict) or not cmd.get("enabled", True):
                continue
            add(cmd.get("name"))
            phrases: list[str] = []
            for node in cmd.get("nodes") or []:
                if not isinstance(node, dict) or node.get("type") != "start":
                    continue
                config = node.get("config") if isinstance(node.get("config"), dict) else {}
                raw_phrases = config.get("phrases") or ""
                if isinstance(raw_phrases, (list, tuple)):
                    raw_phrases = "\n".join(str(x) for x in raw_phrases)
                phrases.extend(str(raw_phrases).splitlines())
            for phrase in list(cmd.get("triggers") or []) + phrases:
                add(phrase)
            if len(terms) >= _STT_HINT_MAX_TERMS:
                break

    limited: list[str] = []
    total = 0
    for term in terms[:_STT_HINT_MAX_TERMS]:
        if total + len(term) + 2 > _STT_HINT_MAX_CHARS:
            break
        limited.append(term)
        total += len(term) + 2
    return limited


def stt_hotwords(cfg) -> str | None:
    """Подсказки Whisper: имя ассистента, команды и их триггеры.

    Названия окон/файлов сюда не подмешиваем: они не относятся к командам
    и на шуме повышают риск ложного срабатывания.
    """
    terms = _stt_command_terms(cfg)
    return ", ".join(terms) if terms else None


def _is_wake(word: str, names: list[str]) -> bool:
    """Похоже ли слово на одно из обращений (с допуском на опечатку).

    Имя не задано списком вариантов: оно приходит из names. Поэтому
    чужое имя не пройдёт, если ассистента зовут иначе.
    """
    n = _wake_norm(word)
    if not n:
        return False
    return any(_wake_match(n, nm) for nm in names if _wake_norm(nm))


def _wake_prefix(text: str, names: list[str]) -> tuple[str, str]:
    """Взять обращение из начала реплики и вернуть остаток команды.

    Обращение может быть одним словом, двумя словами («Ас тра») или
    слипшимся с командой («Астратитут»). Имя берётся только из names.
    """
    words = (text or "").split()
    if not words:
        return "", ""
    ns = [_wake_norm(w) for w in names]
    ns = [n for n in ns if n]
    if not ns:
        return "", ""
    i = 0
    while i < len(words) and _wake_norm(words[i]) in _WAKE_LEAD:
        i += 1
    if i >= len(words):
        return "", ""
    # «А» — и слово-паразит, и первая половина имени «А стра». Поэтому
    # пробуем начало и до выброшенных слов-паразитов, и после них.
    starts = list(range(0, i)) + [i]
    for start in starts:
        max_count = min(3, len(words) - start)
        for count in range(1, max_count + 1):
            chunk = words[start:start + count]
            joined = "".join(_wake_norm(w) for w in chunk)
            if not joined:
                continue
            matched = False
            for nm in ns:
                if joined == nm:
                    matched = True
                    break
                if count == 1:
                    if _wake_match(joined, nm) or _wake_merged(joined, [nm]):
                        matched = True
                        break
                    continue
                # Имя, разбитое на два слова, может слипнуться с командой:
                # «а стратетут». Хвост проверяем только для двух слов,
                # иначе «а страус летит» тоже станет обращением.
                if count == 2 and joined.startswith(nm):
                    tail = joined[len(nm):]
                    if (3 <= len(tail) <= _WAKE_MERGED_TAIL
                            and not tail.endswith(_WAKE_NON_NAME_TAILS)):
                        matched = True
                        break
            if matched:
                called = " ".join(chunk)
                rest = " ".join(words[start + count:]).strip(" ,:;—-")
                return called, rest
    return "", ""


def split_wake(text: str, names: list[str] | None = None) -> tuple[str, str]:
    """Разобрать реплику на (обращение, запрос).

    Обращение — слово или слова из настроек. Если его нет, обращение и
    запрос пустые: к нам не обращались.

    Перед именем могут стоять только слова-паразиты («скажи Астра,
    время»). Если первое содержательное слово не имя — это не обращение,
    пусть даже слово и похоже: так «я надел джерси» не будит ассистента.
    """
    return _wake_prefix(text, list(names or ()))


def _restore_wake_word(text: str, fast_text: str,
                       names: list[str] | None = None) -> str:
    """Вернуть имя, если STT переврал или потерял обращение.

    Быстрый проход small после KWS уже подтвердил, что в начале была
    команда с именем. Основной проход иногда пишет «Жаркость, ...» или
    вовсе теряет имя. В таком случае подставляем имя из быстрого прохода
    (или каноническое), а саму команду оставляем из основного прохода.
    """
    raw = (text or "").strip()
    if not raw:
        return text
    ns = [n for n in (names or ()) if _wake_norm(n)]
    if not ns:
        return text
    fast_called, fast_query = split_wake(fast_text or "", ns)
    fast_name = fast_called.strip(" ,.;:!?—-")
    if fast_name:
        fast_name = fast_name[:1].upper() + fast_name[1:]
    else:
        fast_name = ns[0].strip()
        fast_name = fast_name[:1].upper() + fast_name[1:]
    if not fast_name:
        return text
    canon_name = ns[0].strip()
    canon_name = canon_name[:1].upper() + canon_name[1:]

    called, _query = split_wake(raw, ns)
    if called:
        # Имя уже разобрано. Точное вариант из настроек не трогаем;
        # искажённый («Астр...», «Ас тра») заменяем на услышанный KWS.
        if not fast_called:
            return text
        known = {_wake_norm(n) for n in ns}
        surface = called.strip(" ,.;:!?—-").lower().replace("ё", "е")
        surfaces = {str(n).strip(" ,.;:!?—-").lower().replace("ё", "е")
                    for n in ns}
        if _wake_norm(called) in known and surface in surfaces:
            return text
        parts = raw.split()
        i = 0
        while i < len(parts) and _wake_norm(parts[i]) in _WAKE_LEAD:
            i += 1
        called_words = called.split()
        if (called_words and i + len(called_words) <= len(parts)
                and [_wake_norm(w) for w in parts[i:i + len(called_words)]]
                == [_wake_norm(w) for w in called_words]):
            parts[i:i + len(called_words)] = [canon_name + ","]
            return " ".join(parts)
        return text

    parts = raw.split()
    i = 0
    while i < len(parts) and _wake_norm(parts[i]) in _WAKE_LEAD:
        i += 1
    fast_words = fast_query.split()
    first_fast = _wake_norm(fast_words[0]) if fast_words else ""
    first_fast_is_wake = bool(first_fast and _wake_like(first_fast, ns))

    # Сначала ищем в основном тексте команду из KWS. Всё перед ней —
    # вероятно, перевранное имя («Ас тра» / «Жаркость»).
    if fast_called and fast_query:
        qn = [_wake_norm(w) for w in fast_query.split()]
        pn = [_wake_norm(w) for w in parts]
        qlen = len(qn)
        if qlen:
            for j in range(i, len(parts) - qlen + 1):
                if pn[j:j + qlen] != qn:
                    continue
                if j == i:
                    parts.insert(i, canon_name + ",")
                    return " ".join(parts)
                # Всё перед командой из быстрого прохода — перевранное
                # имя. Заменяем его независимо от того, насколько сильно
                # его исказил основной STT.
                if j - i <= 2:
                    parts[i:j] = [canon_name + ","]
                    return " ".join(parts)
                break

    if i < len(parts) and _wake_like(parts[i], ns):
        # «Жаркость, ...» / «Ну, Жаркость, ...» — это перевранное имя.
        # Но если ровно это слово начинает и запрос быстрого прохода,
        # значит, оно относится к команде, а имя просто пропало.
        if not (first_fast and _wake_norm(parts[i]) == first_fast) \
                and not first_fast_is_wake:
            parts[i] = canon_name + ","
            return " ".join(parts)
    # Оба прохода написали имя одинаково неправильно, но KWS уже
    # подтвердил обращение. Меняем только первый токен и только если
    # быстрый проход не разобрал команду (иначе можно заменить команду).
    fast_raw_words = (fast_text or "").split()
    if (parts and fast_raw_words and not fast_called
            and _wake_norm(parts[0]) == _wake_norm(fast_raw_words[0])
            and _wake_norm(parts[0]) not in _WAKE_LEAD):
        parts[0] = canon_name + ","
        return " ".join(parts)
    if fast_called and fast_query:
        # Имя пропало целиком, но быстрый проход его слышал.
        parts.insert(i, canon_name + ",")
        return " ".join(parts)
    return text


# --- Озвучка с характером ---------------------------------------------------
def lively_params(cfg) -> tuple[str, str]:
    """Скорость и тон ответа. Лёгкий разброс, чтобы речь не звучала роботом."""
    try:
        base = int(str(cfg.rate_tts).replace("%", "").replace("+", ""))
    except ValueError:
        base = 0
    pitch = 0
    if cfg.lively:
        base += random.choice([-4, -2, 0, 0, 2, 4])
        pitch = random.choice([-3, -1, 0, 0, 1, 3])
    return f"{base:+d}%", f"{pitch:+d}Hz"


def prepare_fillers(cfg) -> list[str]:
    """Заранее озвучить короткие реплики, чтобы играть их без задержки."""
    if not (cfg.filler and cfg.tools and not cfg.no_persona):
        return []
    FILLER_CACHE.mkdir(parents=True, exist_ok=True)
    # кэш держим на движке и голосе: piper-Дмитрий и piper-Руслан звучат по-разному
    eng = cfg.tts_chain[0]
    # если выбран piper-голос без локальной модели, заранее переходим на sil:
    # иначе кэш заполнителей не соберётся и первая реплика будет с паузой
    if (eng == "piper" and "sil" in cfg.tts_chain
            and not str(cfg.piper_voice or "").startswith("sil")
            and not tts_mod.piper_available(cfg.piper_voice)):
        eng = "sil"
    key = f"{eng}_{cfg.piper_voice}_{cfg.voice}_" \
          f"{str(cfg.rate_tts).replace('%', '').replace('+', 'p')}_v3"
    paths: list[str] = []
    t = time.perf_counter()
    for i, phrase in enumerate(FILLERS):
        p = FILLER_CACHE / f"filler_{key}_{i}.mp3"
        if not p.exists() or p.stat().st_size == 0:
            try:
                _render_chunk(eng, _speech_sir(phrase), cfg, cfg.rate_tts,
                              "+0Hz", str(p), deadline=20.0)
            except Exception as e:              # noqa: BLE001
                logerr(f"[FILLER] не удалось подготовить реплику: {e}")
                return []
        paths.append(str(p))
    shown_eng = ("silero" if eng == "piper" and
                 str(cfg.piper_voice or "").startswith("sil") else eng)
    log(f"[FILLER] готово {len(paths)} реплик за {time.perf_counter() - t:.2f} с "
        f"(голос: {shown_eng})")
    return paths


def _gated_play(path: str, cfg=None) -> None:
    """Озвучить файл, не записывая микрофон (реплики-заполнители)."""
    if FORCE_INTERRUPT.is_set():
        return
    if cfg is not None:
        _start_voice_barge(cfg)
    ducking = _duck_begin(cfg) if cfg is not None else False
    MIC_GATE.set()
    try:
        if not FORCE_INTERRUPT.is_set():
            tts_mod.play_file(path)
    finally:
        _stop_voice_barge()
        _duck_end(ducking)
        time.sleep(0.15)
        MIC_GATE.clear()


def say_filler(cfg) -> None:
    """Произнести короткую реплику из кэша (пока выполняется команда)."""
    if not cfg.fillers:
        return
    try:
        _gated_play(random.choice(cfg.fillers), cfg)
    except Exception as e:                      # noqa: BLE001
        logerr(f"[FILLER] ошибка: {e}")


def _split_chunks(text: str, limit: int = 150) -> list[str]:
    """Разбить ответ на куски по предложениям (целые предложения).

    Слишком длинное предложение режется по словам до limit.
    """
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text or not _has_speech_content(text):
        return []
    if len(text) <= limit:
        return [text]
    parts = re.split(r"(?<=[.!?…])\s+", text)
    chunks: list[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if chunks and len(chunks[-1]) + 1 + len(p) <= limit:
            chunks[-1] += " " + p
        else:
            chunks.append(p)
    out: list[str] = []
    for c in chunks:
        while len(c) > limit * 1.5:              # одно очень длинное предложение
            cut = c.rfind(" ", 0, limit)
            if cut <= limit // 2:
                cut = limit
            part = c[:cut].strip()
            if _has_speech_content(part):
                out.append(part)
            c = c[cut:].strip()
        if c and _has_speech_content(c):
            out.append(c)
    return out or ([text] if _has_speech_content(text) else [])


def _render_chunk(eng: str, text: str, cfg, rate: str, pitch: str,
                  path: str, deadline: float) -> int:
    """Озвучить один кусок текста указанным движком в файл path.

    Возвращает число попыток синтеза. Ошибки не глушит — их обрабатывает
    вызывающий, чтобы переключиться на запасной движок.
    """
    lang = (cfg.lang_tts or "ru").split("-")[0].split("_")[0].lower()
    # silero-голос главнее движка: имя голоса «sil-…» диктует движок сам;
    # так же работает --engine sil (голос «ru» тогда по умолчанию xenia)
    if eng == "sil" or str(cfg.piper_voice or "").startswith("sil"):
        return tts_mod.render_silero(text, cfg.piper_voice, rate, path=path,
                                     deadline=deadline)
    if eng == "piper":
        # Если локальной модели нет, не ждём сеть/таймаут: сразу отдаём
        # слово запасному Silero. Скачивание Piper — отдельное явное действие.
        if not tts_mod.piper_available(cfg.piper_voice):
            raise RuntimeError(f"модель Piper «{cfg.piper_voice}» не скачана")
        # у piper имя голоса шире языка: «ru-ruslan» тоже допустимо
        return tts_mod.render_piper(text, cfg.piper_voice, rate, path=path,
                                    deadline=deadline)
    if eng == "edge":
        return tts_mod.render_edge(text, cfg.voice, rate, pitch, "+0%", path,
                                   deadline=deadline)
    return tts_mod.render_gtts(text, lang, path, deadline=deadline)


def _duck_begin(cfg) -> bool:
    """Приглушить музыку/видео; False — функция выключена или нечего duck'ать."""
    # Встраиваемые вызовы и тесты не должны трогать системный звук, если
    # приглушение не включено явно (CLI всегда выставляет cfg.duck).
    if not getattr(cfg, "duck", False):
        return False
    try:
        return jarvis_duck.DUCK.start(int(getattr(cfg, "duck_level", 30)))
    except Exception as e:                    # noqa: BLE001
        logerr(f"[DUCK] не смог приглушить звук: {e}")
        return False


def _duck_end(started: bool) -> None:
    if not started:
        return
    try:
        jarvis_duck.DUCK.stop()
    except Exception as e:                    # noqa: BLE001
        logerr(f"[DUCK] не смог вернуть громкость: {e}")


def speak_answer(spoken: str, cfg, tm=None) -> None:
    """Синтез + озвучка ответа кусками.

    Первый кусок озвучиваем сразу, как только он готов, а остальные синтезируем
    в фоне, пока он звучит. Иначе перед первым словом приходится ждать синтез
    всего ответа, а edge-tts на длинном тексте отваливается волнами.
    """
    if FORCE_INTERRUPT.is_set():
        state_set("listening")
        return
    spoken = _speech_sir(spoken)      # «Готово сэр», без паузы перед сэром
    chunks = _split_chunks(spoken)
    if not chunks:
        log("[TTS] нечего произносить — пропускаю пустую реплику")
        state_set("listening")
        return
    state_set("speaking", spoken, "озвучиваю ответ")
    rate, pitch = lively_params(cfg)
    detail = f", темп {rate}, тон {pitch}" if cfg.lively else ""
    log(f"Говорю ({len(spoken)} зн., {len(chunks)} кусков){detail}...")
    now = time.monotonic()
    for c in chunks:                  # для фильтра эха: что именно сказано
        RECENT_SPEECH.append((now, _norm_utt(c)))

    # производитель синтезирует в фоне, потребитель играет по мере готовности
    ready: queue.Queue = queue.Queue()
    stop_prod = threading.Event()
    made: list[str] = []                # все созданные временные файлы
    synth: list[float] = []             # длительности синтеза по кускам

    def produce() -> None:
        # цепочка движков на весь ответ: локальный piper, потом облачный
        # edge, потом gTTS. Как только движок сдался, дальше по ответу идём
        # по цепочке — голос не должен меняться посреди фразы
        chain = list(cfg.tts_chain)
        idx = 0

        for i, c in enumerate(chunks):
            if stop_prod.is_set() or FORCE_INTERRUPT.is_set():
                return
            fd, p = tempfile.mkstemp(suffix=".mp3")
            # суффикс условный: piper пишет wav, остальные — mp3, но и плеер
            # и ffprobe смотрят на содержимое файла, а не на расширение
            os.close(fd)
            made.append(p)
            t0 = time.perf_counter()
            n, err, eng = 0, None, None
            while idx < len(chain):
                eng = chain[idx]
                # тишина перед первым словом слышна сильнее всего. К тому же
                # облачные движки отдают сбой голос-специфично и быстро
                # (edge ≈2.5 с на попытку) — долгое ожидание тут не помогает,
                # поэтому первому куску отводим мало времени
                d = min(cfg.tts_deadline, 6.0) if i == 0 else cfg.tts_deadline
                try:
                    n += _render_chunk(eng, c, cfg, rate, pitch, p, d)
                    err = None
                    break
                except Exception as e:                  # noqa: BLE001
                    err = e
                    idx += 1
                    if idx < len(chain):
                        log(f"[TTS] {eng} сдался ({e}) — пробую "
                            f"{chain[idx]}")
            if err is None and i == 0:
                shown_eng = ("silero" if eng == "piper" and
                             str(cfg.piper_voice or "").startswith("sil")
                             else eng)
                log(f"[TTS] голос: {shown_eng}")
            synth.append(time.perf_counter() - t0)
            if err is not None:
                ready.put((i, p, 0, err))
            else:
                ready.put((i, p, n, None))
        ready.put(None)                             # конец очереди

    t0 = time.perf_counter()
    _start_voice_barge(cfg)           # AEC-микрофон продолжает ловить «стоп»
    MIC_GATE.set()                    # пока говорим — микрофон не слушаем
    producer = threading.Thread(target=produce, daemon=True)
    producer.start()

    attempts_total = 0
    play_total = 0.0
    first_audio = None
    ducking = False
    played = 0
    last_end = None                             # конец звучания прошлого куска
    try:
        for i in range(len(chunks)):
            if FORCE_INTERRUPT.is_set():
                break
            try:
                # Синтез не должен держать микрофон вечно: если движок
                # завис, лучше закончить реплику и снова слушать.
                item = ready.get(
                    timeout=max(30.0,
                                float(getattr(cfg, "tts_deadline", 15.0)) + 5))
            except queue.Empty:
                logerr("[TTS] синтез завис — прекращаю озвучку")
                break
            if FORCE_INTERRUPT.is_set():
                break
            if item is None:                        # очередь опустела раньше
                break
            _idx, path, n, err = item
            if err is not None:
                logerr(f"[TTS] кусок {i + 1}/{len(chunks)}: {err}")
                if i == 0:
                    # первый кусок не озвучился — ответ пропал целиком:
                    # продолжать значит начать реплику с середины фразы
                    logerr("[TTS] не отозвался ни один движок озвучки — "
                           "реплика пропущена")
                    break
                continue
            attempts_total += n
            if first_audio is None:
                first_audio = time.perf_counter() - t0
                if not ducking:
                    ducking = _duck_begin(cfg)
                _diag_metric("tts_first_audio_ms", first_audio * 1000.0,
                             cfg, {"stream": False})

            # локальный движок синтезирует быстрее, чем звучит прошлый кусок,
            # и следующий начинается в стык; держим живую паузу между кусками
            if last_end is not None and getattr(cfg, "tts_gap", 0) > 0:
                pause = cfg.tts_gap - (time.perf_counter() - last_end)
                if pause > 0:
                    time.sleep(pause)
            if FORCE_INTERRUPT.is_set():
                break
            ts = time.perf_counter()
            try:
                tts_mod.play_file(path)
            except Exception as e:                  # noqa: BLE001
                logerr(f"[TTS] ошибка плеера: {e}")
            play_total += time.perf_counter() - ts
            played += 1
            last_end = time.perf_counter()
            if FORCE_INTERRUPT.is_set():
                break

        # первого звуком может не стать, если синтез упал ещё на первом куске
        first = f"первый звук через {first_audio:.2f} с" if first_audio is not None \
            else "речи не было"
        retry = f", попыток {attempts_total}" if attempts_total > 1 else ""
        note = f", сыграно {played} из {len(chunks)} кусков" \
            if played < len(chunks) else ""
        log(f"[TTS] {first}, озвучка {play_total:.2f} с, синтез в фоне "
            f"{sum(synth):.2f} с{retry} ({len(spoken)} зн.){note}")
        _diag_metric("tts_total_ms",
                     (time.perf_counter() - t0) * 1000.0,
                     cfg, {"stream": False})
    except Exception as e:                      # noqa: BLE001
        logerr(f"Ошибка озвучки: {e}")
    finally:
        stop_prod.set()
        _stop_voice_barge()
        _duck_end(ducking)
        time.sleep(0.15)                        # хвост эха колонок
        MIC_GATE.clear()
        state_set("listening")                  # орб не пульсирует после речи
        producer.join(timeout=0.25 if FORCE_INTERRUPT.is_set() else 1)
        for p in made:                          # чистим всё созданное
            Path(p).unlink(missing_ok=True)
        if tm:
            tm.split("TTS")


# --- Цикл -------------------------------------------------------------------
def _warmup_piper(cfg) -> None:
    """Загрузить локальную модель заранее: это ~1 сек piper / ~5 с silero,
    тратим их на старте, чтобы не разогревать первый ответ."""
    fd, p = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    t0 = time.perf_counter()
    sil = (str(cfg.piper_voice or "").startswith("sil")
           or cfg.tts_chain[0] == "sil")
    # Нет локальной piper-модели, но есть sil в цепочке — греем silero, а не
    # тратим секунды на неудачную загрузку piper.
    if (not sil and "sil" in cfg.tts_chain
            and not tts_mod.piper_available(cfg.piper_voice)):
        sil = True
    try:
        if sil:
            tts_mod.render_silero("прогрев", cfg.piper_voice, path=p,
                                  deadline=60.0)
        else:
            tts_mod.render_piper("прогрев", cfg.piper_voice, path=p,
                                 deadline=30.0)
        log(f"[TTS] локальный голос готов за {time.perf_counter() - t0:.1f} с "
            f"({cfg.piper_voice})")
    except Exception as e:                       # noqa: BLE001
        logerr(f"[TTS] локальный голос не загрузился: {e}")
    finally:
        Path(p).unlink(missing_ok=True)


# --- Горячее применение настроек -------------------------------------------
# Пульт и новый интерфейс сохраняют настройки в ~/.jarvis_gui.json, а ключи —
# в ~/.jarvis_secrets.json. Раньше voice.py читал их только при запуске,
# поэтому любое изменение требовало перезапуска. Здесь файлы опрашиваются в
# фоне; изменившиеся поля сразу применяются к cfg, а то, что требует
# перезагрузки ресурсов (модели Whisper, Vosk, микрофон/AEC), выполняется
# основным циклом в безопасной точке.
_LIVE_SETTINGS_INTERVAL = 0.4
_LIVE_LOOP_RESTART_FLAGS = frozenset(("stt", "wake", "audio"))
_LIVE_LLM_PROVIDERS = ("ollama", "ollama_local", "lmstudio", "groq",
                       "openrouter")
_LIVE_LLM_DEFAULT_MODELS = {
    "ollama": OLLAMA_MODEL,
    "ollama_local": OLLAMA_LOCAL_MODEL,
    "lmstudio": LMSTUDIO_MODEL,
    "groq": GROQ_MODEL,
    "openrouter": OPENROUTER_MODEL,
}
_LIVE_LLM_KEY_FIELDS = {
    "ollama": "ollama_api_key",
    "groq": "groq_api_key",
    "openrouter": "openrouter_api_key",
}
_LIVE_LLM_KEY_ENV = {
    "ollama": "OLLAMA_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}
_LIVE_LLM_SECRET_FIELDS = frozenset((
    "ollama_api_key", "groq_api_key", "openrouter_api_key",
    "ollama_base_url", "groq_base_url",
))


class _LiveReloadRequired(Exception):
    """Сигнал основному циклу прервать ожидание и перечитать настройки."""


def _live_env_or_secret(env_name: str, secrets: dict,
                        field: str, default: str = "") -> str:
    env_value = str(os.environ.get(env_name) or "").strip()
    if env_value:
        return env_value
    value = str((secrets or {}).get(field) or "").strip()
    return value or default


def _live_refresh_llm_globals(secrets: dict) -> None:
    """Обновить глобальные ключ/адрес Groq для аварийного fallback."""
    global GROQ_API_KEY, GROQ_BASE_URL
    GROQ_API_KEY = _live_env_or_secret("GROQ_API_KEY", secrets,
                                       "groq_api_key")
    GROQ_BASE_URL = _live_env_or_secret(
        "GROQ_BASE_URL", secrets, "groq_base_url",
        "https://api.groq.com/openai/v1").rstrip("/")


def _live_apply_llm(cfg, profile: dict, secrets: dict,
                    force_model: bool,
                    changed_secrets: set[str] | None = None) -> None:
    """Применить провайдера, модель и ключ LLM без перезапуска."""
    changed_secrets = set(changed_secrets or ())
    current_provider = str(getattr(cfg, "llm_provider", "ollama")
                           or "ollama").strip().lower()
    provider = str(profile.get("llm_provider") or current_provider).strip().lower()
    if provider not in _LIVE_LLM_PROVIDERS:
        provider = "ollama"
    provider_changed = provider != current_provider

    if force_model:
        model = str(profile.get("llm_model") or "").strip()
        default_model = _LIVE_LLM_DEFAULT_MODELS.get(provider, "")
        if (not model
                or (model in _LIVE_LLM_DEFAULT_MODELS.values()
                    and model != default_model)):
            model = default_model
    else:
        if provider in ("groq", "openrouter", "lmstudio"):
            model = str(getattr(cfg, "groq_model", "") or "").strip()
        else:
            model = str(getattr(cfg, "ollama_model", "") or "").strip()
        if not model:
            model = _LIVE_LLM_DEFAULT_MODELS.get(provider, "")

    # Ключ и адрес пересчитываем только если сменился провайдер или
    # изменились относящиеся к нему секреты. Иначе сохраняем то, что
    # пришло из явных флагов запуска (их приоритет не ломаем).
    if provider == "openrouter":
        need_net = (provider_changed
                    or "openrouter_api_key" in changed_secrets
                    or "openrouter_base_url" in changed_secrets)
        old_key = str(getattr(cfg, "groq_api_key", "") or "")
        old_base = str(getattr(cfg, "groq_base_url", "") or "")
    elif provider == "groq":
        need_net = (provider_changed
                    or bool(changed_secrets & {"groq_api_key",
                                               "groq_base_url"}))
        old_key = str(getattr(cfg, "groq_api_key", "") or "")
        old_base = str(getattr(cfg, "groq_base_url", "") or "")
    elif provider == "lmstudio":
        need_net = provider_changed
        old_key = ""
        old_base = str(getattr(cfg, "groq_base_url", "") or "")
    elif provider == "ollama_local":
        need_net = provider_changed
        old_key = ""
        old_base = str(getattr(cfg, "ollama_base_url", "") or "")
    else:
        need_net = (provider_changed
                    or bool(changed_secrets & {"ollama_api_key",
                                               "ollama_base_url"}))
        old_key = str(getattr(cfg, "api_key", "") or "")
        old_base = str(getattr(cfg, "ollama_base_url", "") or "")

    if need_net or not old_base or (provider in ("groq", "openrouter", "ollama")
                                    and not old_key):
        if provider == "openrouter":
            base = str(os.environ.get("OPENROUTER_BASE_URL")
                       or OPENROUTER_BASE_URL).rstrip("/")
            if "openrouter_base_url" in changed_secrets:
                base = _live_env_or_secret(
                    "OPENROUTER_BASE_URL", secrets,
                    "openrouter_base_url", base).rstrip("/")
            key = _live_env_or_secret("OPENROUTER_API_KEY", secrets,
                                      "openrouter_api_key")
        elif provider == "groq":
            key = _live_env_or_secret("GROQ_API_KEY", secrets,
                                      "groq_api_key")
            base = _live_env_or_secret(
                "GROQ_BASE_URL", secrets, "groq_base_url",
                "https://api.groq.com/openai/v1").rstrip("/")
        elif provider == "lmstudio":
            key = ""
            base = str(os.environ.get("LMSTUDIO_BASE_URL")
                       or LMSTUDIO_BASE_URL).rstrip("/")
        elif provider == "ollama_local":
            key = ""
            base = str(os.environ.get("OLLAMA_LOCAL_BASE_URL")
                       or OLLAMA_LOCAL_BASE_URL).rstrip("/")
        else:
            key = _live_env_or_secret("OLLAMA_API_KEY", secrets,
                                      "ollama_api_key")
            base = _live_env_or_secret(
                "OLLAMA_BASE_URL", secrets, "ollama_base_url",
                "https://ollama.com").rstrip("/")
    else:
        key = old_key
        base = old_base

    cfg.llm_provider = provider
    if provider in ("groq", "openrouter", "lmstudio"):
        cfg.groq_model = model
        cfg.groq_base_url = base
        cfg.groq_api_key = key
    else:
        cfg.ollama_model = model
        cfg.ollama_base_url = base
        cfg.api_key = key
    if provider == "openrouter":
        # Как и при запуске: reasoning-модели пишут размышления в thinking,
        # поэтому маленький лимит токенов оставил бы ответ пустым.
        try:
            mt = int(getattr(cfg, "max_tokens", 0) or 0)
            if 0 < mt <= 1200:
                cfg.max_tokens = 4096
        except (TypeError, ValueError):
            pass
    # Старый аварийный переход на Groq не должен пережить смену настроек.
    try:
        _clear_llm_fallback()
    except Exception:                            # noqa: BLE001
        pass
    if provider in ("ollama_local", "lmstudio"):
        log(f"[SETTINGS] LLM: {_llm_provider_title(provider)}, модель {model}, "
            f"{base}")
    else:
        log(f"[SETTINGS] LLM: {_llm_provider_title(provider)}, модель {model}"
            + (", ключ обновлён" if key else ", ключ не задан"))


def _live_apply_voice(cfg, raw_voice) -> bool:
    """Сменить голос TTS на лету. Возвращает True, если что-то изменилось."""
    raw = str(raw_voice or "").strip()
    if not raw:
        return False
    old_piper = str(getattr(cfg, "piper_voice", "") or "")
    old_chain = list(getattr(cfg, "tts_chain", []) or [])
    if raw == "gtts":
        new_piper = old_piper
        new_chain = ["gtts"]
    else:
        resolved = tts_mod.resolve_voice(raw)
        if resolved is None:
            logerr(f"[SETTINGS] голос «{raw}» не найден — оставляю "
                   f"«{old_piper}»")
            return False
        new_piper = str(resolved)
        default_chain = list(
            getattr(cfg, "_tts_chain_default", None)
            or ["piper", "sil", "edge", "gtts"])
        if default_chain == ["gtts"]:
            # Процесс мог быть запущен из профиля с голосом gtts; при
            # переключении на локальный голос возвращаем обычную цепочку.
            default_chain = ["piper", "sil", "edge", "gtts"]
        new_chain = default_chain
    changed = (new_piper != old_piper or new_chain != old_chain)
    cfg.piper_voice = new_piper
    cfg.tts_chain = new_chain
    if changed:
        log(f"[SETTINGS] голос озвучки: {raw}"
            + (" (gTTS)" if raw == "gtts" else f" → {new_piper}"))
    return changed


def _apply_live_settings(cfg, profile: dict, secrets: dict,
                         changed_profile: set[str],
                         changed_secrets: set[str],
                         old_profile: dict | None = None,
                         old_secrets: dict | None = None) -> set[str]:
    """Применить отличия профиля/секретов. Вернуть флаги перезагрузки."""
    profile = profile if isinstance(profile, dict) else {}
    secrets = secrets if isinstance(secrets, dict) else {}
    changed_profile = set(changed_profile or ())
    changed_secrets = set(changed_secrets or ())
    flags: set[str] = set()
    prompt_dirty = False

    if changed_profile & set(USER_PROFILE_PROMPT_FIELDS):
        prompt_dirty = True
        log("[SETTINGS] профиль пользователя обновлён")

    def has(key: str) -> bool:
        return key in changed_profile and key in profile

    # Секреты не логируем ни целиком, ни значениями.
    if changed_secrets:
        if changed_secrets & _LIVE_LLM_SECRET_FIELDS:
            _live_refresh_llm_globals(secrets)
        if "google_speech_api_key" in changed_secrets:
            if str(secrets.get("google_speech_api_key") or "").strip():
                log("[SETTINGS] ключ Google Cloud Speech-to-Text обновлён")
            else:
                log("[SETTINGS] ключ Google Cloud Speech-to-Text удалён")

    llm_profile_changed = bool({"llm_provider", "llm_model"}
                               & changed_profile)
    llm_secrets_changed = bool(changed_secrets & _LIVE_LLM_SECRET_FIELDS)
    if llm_profile_changed or llm_secrets_changed:
        _live_apply_llm(cfg, profile, secrets,
                        force_model=llm_profile_changed,
                        changed_secrets=changed_secrets)

    if has("wake") or has("no_wake"):
        if "no_wake" in profile:
            no_wake = bool(profile.get("no_wake"))
        else:
            no_wake = bool(getattr(cfg, "no_wake", False))
        wake_val = str(profile.get("wake", getattr(cfg, "wake", "")) or "").strip()
        new_words = [] if no_wake else [
            w.strip().lower() for w in wake_val.split(",") if w.strip()]
        old_words = list(getattr(cfg, "wake_words", []) or [])
        old_no_wake = bool(getattr(cfg, "no_wake", False))
        if new_words != old_words or no_wake != old_no_wake:
            cfg.no_wake = no_wake
            cfg.wake = wake_val
            cfg.wake_words = new_words
            flags.add("wake")
            prompt_dirty = True
            if new_words:
                log(f"[SETTINGS] слова-обращения: {', '.join(new_words)}")
            else:
                log("[SETTINGS] обращение по имени отключено — слушаю любую речь")

    if has("wake_gender"):
        gender = str(profile.get("wake_gender") or "").strip().lower()
        if gender not in ("male", "female"):
            gender = "male"
        if gender != getattr(cfg, "wake_gender", None):
            cfg.wake_gender = gender
            prompt_dirty = True
            log(f"[SETTINGS] род имени: "
                f"{'женский' if gender == 'female' else 'мужской'}")

    if has("kws_strict"):
        strict = str(profile.get("kws_strict") or "soft").strip().lower()
        if strict not in ("soft", "strict", "off"):
            strict = "soft"
        if strict != getattr(cfg, "kws_strict", "soft"):
            cfg.kws_strict = strict
            flags.add("wake")
            log(f"[SETTINGS] проверка имени: {strict}")

    if has("wake_model"):
        wake_model = str(profile.get("wake_model") or "").strip() or None
        if wake_model != getattr(cfg, "wake_model", None):
            cfg.wake_model = wake_model
            flags.add("wake")
            log(f"[SETTINGS] детектор имени: "
                f"{wake_model or 'Vosk + Whisper'}")

    if has("stt_engine"):
        engine = str(profile.get("stt_engine") or "whisper").strip().lower()
        engine = "google" if engine == "google" else "whisper"
        if engine != getattr(cfg, "stt_engine", "whisper"):
            cfg.stt_engine = engine
            if engine == "google":
                if google_stt_api_key():
                    log("[SETTINGS] распознавание команд: Google Cloud "
                        "Speech-to-Text")
                else:
                    logerr("[SETTINGS] выбран Google Cloud Speech-to-Text, "
                           "но API-ключ не задан — используется локальный "
                           "Whisper")
            else:
                log(f"[SETTINGS] распознавание команд: локальный Whisper "
                    f"({getattr(cfg, 'stt_model', 'small')})")

    if has("stt_model"):
        model = str(profile.get("stt_model") or "").strip()
        if model and model != getattr(cfg, "stt_model", None):
            cfg.stt_model = model
            flags.add("stt")
            log(f"[SETTINGS] модель Whisper: {model} — загружаю на лету")

    if has("stt_fast"):
        fast_name = "small" if bool(profile.get("stt_fast")) else "off"
        if fast_name != str(getattr(cfg, "stt_fast_model", "small")):
            cfg.stt_fast_model = fast_name
            flags.add("stt")
            log(f"[SETTINGS] быстрый проход STT: "
                f"{'включён' if fast_name == 'small' else 'выключен'}")

    if has("aec"):
        aec = bool(profile.get("aec"))
        if aec != bool(getattr(cfg, "aec", False)):
            cfg.aec = aec
            flags.add("audio")
            log(f"[SETTINGS] AEC: {'включён' if aec else 'выключен'}")

    if has("show_thinking"):
        val = bool(profile.get("show_thinking"))
        if val != bool(getattr(cfg, "show_thinking", False)):
            cfg.show_thinking = val
            log(f"[SETTINGS] показ размышлений: "
                f"{'включён' if val else 'выключен'}")

    if has("history"):
        try:
            hist = int(profile.get("history"))
        except (TypeError, ValueError):
            hist = None
        if hist is not None:
            hist = max(0, min(1000, hist))
            if hist != getattr(cfg, "history", None):
                cfg.history = hist
                log(f"[SETTINGS] память истории: {hist} реплик")

    if has("media_default"):
        md = str(profile.get("media_default") or "music").strip().lower()
        if md not in ("music", "video", "ask"):
            md = "music"
        if md != getattr(cfg, "media_default", "music"):
            cfg.media_default = md
            prompt_dirty = True
            log(f"[SETTINGS] медиа по умолчанию: {md}")

    if has("follow_wait"):
        try:
            fw = float(profile.get("follow_wait"))
        except (TypeError, ValueError):
            fw = None
        if fw is not None and math.isfinite(fw):
            fw = max(0.0, min(300.0, fw))
            if fw != float(getattr(cfg, "follow_wait", 5.0)):
                cfg.follow_wait = fw
                log(f"[SETTINGS] ожидание продолжения: {fw:g} с")

    if has("greeting"):
        val = bool(profile.get("greeting"))
        no_greeting = not val
        if no_greeting != bool(getattr(cfg, "no_greeting", False)):
            cfg.no_greeting = no_greeting
            log(f"[SETTINGS] приветствие: "
                f"{'включено' if val else 'выключено'}")

    if has("switch_url_workspace"):
        val = bool(profile.get("switch_url_workspace"))
        if val != bool(getattr(cfg, "switch_url_workspace", True)):
            cfg.switch_url_workspace = val

    if has("tools"):
        val = bool(profile.get("tools"))
        if val != bool(getattr(cfg, "tools", False)):
            cfg.tools = val
            prompt_dirty = True
            flags.add("fillers")
            log(f"[SETTINGS] выполнение команд: "
                f"{'включено' if val else 'выключено'}")

    if has("memory"):
        val = bool(profile.get("memory"))
        if val != bool(getattr(cfg, "memory", None)):
            if val:
                default_path = (getattr(cfg, "_memory_default_path", None)
                                or str(MEMORY_FILE))
                cfg.memory = default_path
                try:
                    store = _memory_store(cfg)
                    if store and not getattr(cfg, "_memory_session", None):
                        cfg._memory_session = store.begin_session()
                    if store and not getattr(
                            cfg, "_memory_finalize_registered", False):
                        atexit.register(_memory_finalize, cfg)
                        cfg._memory_finalize_registered = True
                except Exception as exc:         # noqa: BLE001
                    logerr(f"[SETTINGS] не удалось включить память: {exc}")
            else:
                cfg.memory = None
            log(f"[SETTINGS] долговременная память: "
                f"{'включена' if val else 'выключена'}")

    if has("voice"):
        if _live_apply_voice(cfg, profile.get("voice")):
            flags.add("fillers")

    if has("rate"):
        try:
            rate = int(profile.get("rate"))
        except (TypeError, ValueError):
            rate = None
        if rate is not None:
            rate = max(-50, min(100, rate))
            new_rate = f"{rate:+d}%"
            if new_rate != str(getattr(cfg, "rate_tts", "") or ""):
                cfg.rate_tts = new_rate
                flags.add("fillers")
                log(f"[SETTINGS] темп речи: {new_rate}")

    if has("lively"):
        val = bool(profile.get("lively"))
        if val != bool(getattr(cfg, "lively", True)):
            cfg.lively = val
            log(f"[SETTINGS] живой тон: "
                f"{'включён' if val else 'выключен'}")

    if has("filler"):
        val = bool(profile.get("filler"))
        if val != bool(getattr(cfg, "filler", True)):
            cfg.filler = val
            flags.add("fillers")
            log(f"[SETTINGS] реплики-заполнители: "
                f"{'включены' if val else 'выключены'}")

    if prompt_dirty:
        cfg._live_prompt_dirty = True
    return flags


def _refresh_live_cfg_prompt(history: list[dict], cfg) -> None:
    """Пересобрать system-промпт после смены имени/рода/настроек."""
    if not getattr(cfg, "_live_prompt_dirty", False):
        return
    cfg._live_prompt_dirty = False
    if not history or history[0].get("role") != "system":
        return
    persona = getattr(cfg, "_persona_active", None)
    base = build_system_prompt(cfg, persona)
    cfg._memory_base_prompt = base
    cfg._memory_base_prompt_text = build_system_prompt(
        cfg, persona, text_mode=True)
    cfg._user_profile_sig = _user_profile_signature()
    history[0]["content"] = base
    log("[SETTINGS] системный промпт обновлён")


class _LiveSettingsSync:
    """Фоновое слежение за профилем и секретами voice.py."""

    def __init__(self, cfg, profile_path=None, secrets_path=None,
                 interval: float = _LIVE_SETTINGS_INTERVAL):
        self.cfg = cfg
        self.profile_path = Path(profile_path or GUI_PROFILE).expanduser()
        self.secrets_path = Path(secrets_path or SECRETS_FILE).expanduser()
        self.interval = max(0.1, float(interval))
        self._lock = threading.RLock()
        self._apply_lock = threading.RLock()
        self._pending: set[str] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        ok_p, prof = self._read_json(self.profile_path)
        ok_s, sec = self._read_json(self.secrets_path)
        self._profile = prof if ok_p else {}
        self._secrets = sec if ok_s else {}
        try:
            setattr(cfg, "_live_sync", self)
        except Exception:                        # noqa: BLE001
            pass
        try:
            setattr(cfg, "_live_prompt_dirty",
                    bool(getattr(cfg, "_live_prompt_dirty", False)))
        except Exception:                        # noqa: BLE001
            pass

    @staticmethod
    def _read_json(path: Path) -> tuple[bool, dict]:
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return True, {}
        except OSError:
            return False, {}
        try:
            data = json.loads(raw)
        except Exception:                        # noqa: BLE001
            # Пульт пишет профиль не атомарно: могли застать середину
            # записи. Не меняем снимок и повторим на следующем опросе.
            return False, {}
        if not isinstance(data, dict):
            return False, {}
        return True, data

    @staticmethod
    def _diff_keys(old: dict, new: dict) -> set[str]:
        return {key for key in set(old) | set(new)
                if old.get(key) != new.get(key)}

    def _stage(self, flags: set[str]) -> None:
        if not flags:
            return
        with self._lock:
            self._pending.update(flags)

    def take_flags(self) -> set[str]:
        with self._lock:
            flags = set(self._pending)
            self._pending.clear()
        return flags

    def needs_loop_restart(self) -> bool:
        with self._lock:
            return bool(self._pending & _LIVE_LOOP_RESTART_FLAGS)

    def poll(self) -> set[str]:
        """Один опрос файлов. Возвращает флаги, требующие реакции цикла."""
        with self._apply_lock:
            ok_p, prof = self._read_json(self.profile_path)
            ok_s, sec = self._read_json(self.secrets_path)
            changed_p = (self._diff_keys(self._profile, prof)
                         if ok_p else set())
            changed_s = (self._diff_keys(self._secrets, sec)
                         if ok_s else set())
            if not changed_p and not changed_s:
                if ok_p:
                    self._profile = prof
                if ok_s:
                    self._secrets = sec
                return set()
            new_profile = prof if ok_p else self._profile
            new_secrets = sec if ok_s else self._secrets
            flags: set[str] = set()
            try:
                flags = _apply_live_settings(
                    self.cfg, new_profile, new_secrets,
                    changed_p, changed_s, self._profile, self._secrets)
            except Exception as exc:             # noqa: BLE001
                logerr(f"[SETTINGS] не удалось применить настройки на лету: "
                       f"{exc}")
            if ok_p:
                self._profile = prof
            if ok_s:
                self._secrets = sec
            self._stage(flags)
            return flags

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception as exc:             # noqa: BLE001
                logerr(f"[SETTINGS] ошибка фонового чтения настроек: {exc}")
            self._stop.wait(self.interval)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="jarvis-live-settings")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)


def _raise_if_live_reload(cfg) -> None:
    """Прервать ожидание, если пришли настройки для перезагрузки ресурсов."""
    sync = getattr(cfg, "_live_sync", None)
    if sync is not None and sync.needs_loop_restart():
        raise _LiveReloadRequired()


def run(cfg) -> int:
    global BARGE_AVAILABLE, BARGE_MODEL, BARGE_STT, _TIMER_WINDOW_ENABLED
    if not hasattr(cfg, "_tts_chain_default"):
        cfg._tts_chain_default = list(getattr(cfg, "tts_chain", []) or [])
    if not hasattr(cfg, "_memory_default_path"):
        cfg._memory_default_path = str(
            getattr(cfg, "memory", None) or MEMORY_FILE)
    cfg._live_prompt_dirty = False
    live_sync = _LiveSettingsSync(cfg)
    tm_total = Timer()
    state_set("waiting")
    if _stt_engine(cfg) == "google":
        if google_stt_api_key():
            log("[STT] распознавание команд: Google Cloud Speech-to-Text "
                f"({_google_language_code(cfg)}), пробуждение локальное")
        else:
            logerr("[STT] выбран Google Cloud Speech-to-Text, но API-ключ "
                   "не задан — команды пойдут через локальный Whisper")
    else:
        log(f"[STT] распознавание команд: локальный Whisper "
            f"({getattr(cfg, 'stt_model', 'small')})")
    BARGE_AVAILABLE = False
    BARGE_MODEL = None
    BARGE_STT = None
    # Отдельное плавающее окно таймера: слушает очередь команд и
    # открывается, если активные таймеры уже есть.
    _TIMER_WINDOW_ENABLED = True
    threading.Thread(target=_timer_control_loop, daemon=True,
                     name="jarvis-timer-control").start()
    if _timers_snapshot():
        _ensure_timer_window()
    # Клик по орбу должен перебивать и во время ответа, когда основной
    # цикл занят LLM/TTS. Сторож только ставит метку и глушит плеер;
    # слушание откроет follow_up после возврата из ответа.
    threading.Thread(target=_force_listen_watcher, daemon=True,
                     name="jarvis-force-listen").start()
    threading.Thread(target=_bridge_watcher, daemon=True,
                     name="jarvis-text-bridge").start()
    stt = make_stt(cfg)
    stt_fast = make_fast_stt(cfg, stt)
    # ПОДСКАЗКИ ОТКЛЮЧЕНЫ: сбор динамического контекста не запускаем.
    # Чтобы вернуть, раскомментируйте блок ниже.
    # if getattr(cfg, "stt_context", True):
    #     threading.Thread(target=lambda: stt_hotwords(cfg), daemon=True,
    #                      name="jarvis-stt-context").start()
    kws = make_kws(cfg)              # фразовый споттер (None — как раньше)
    BARGE_MODEL = kws
    # Проверка имени идёт каскадом: свободный Vosk (почти бесплатно) →
    # base (быстрый первый проход) → small (точный добор). small уже
    # загружена для команд; base добавляем только в soft-режиме.
    # После имени small ещё разбирает, была ли это только имя или команда.
    wake_probe_stt = (make_wake_stt(cfg, stt, stt_fast)
                      if kws is not None else None)
    wake_quick_stt = (make_wake_fast_stt(cfg, stt, stt_fast)
                      if kws is not None else None)
    # Для проверки «стоп» хватает base: он уже загружен для soft-пробуждения
    # и не добавляет секунды к реакции на перебивание.
    BARGE_STT = wake_quick_stt or stt_fast or stt
    try:                             # прогреть Silero VAD, чтобы не тормозить первую команду
        _recent_speech(np.zeros(SAMPLE // 2, dtype=np.float32))
    except Exception:                # noqa: BLE001
        pass

    def hear_command(tm, tail, wait_s=None,
                     require_speech=False, wake_probe=False) -> str | None:
        """После споттера: записать и распознать реплику.

        tail — звук до срабатывания (начало фразы). Пустая строка — назвали
        только имя; None — речи или текста не было. require_speech — не
        отдавать whisper шум/эхо: на коротком окне он любит выдумывать
        команды даже без голоса. wake_probe — первый проход сразу после
        имени: base-модель быстро отличает «только имя» от команды, чтобы
        не включать thinking и не ждать medium зря.
        """
        state_set("listening")
        audio = record_command(q, rate, cfg, tail, wait_s=wait_s)
        tm.split("запись")
        if audio is None:
            return None
        if require_speech and not _recent_speech(
                audio, window_s=len(audio) / SAMPLE):
            log("  (не речь — пропускаю)")
            return None
        wake_probe_text = ""
        wake_probe_trusted = False
        if wake_probe and wake_probe_stt is not None:
            fast = _fast_wake_text(wake_probe_stt, audio, cfg)
            wake_probe_text = fast
            if _is_wake_only(fast, cfg):
                log(f"[KWS] быстрый проход: «{_clip_log(fast, 80)}» — "
                    f"только имя, жду команду")
                return ""
            if fast:
                fast_called, fast_query = split_wake(
                    fast, wake_names(cfg))
                wake_probe_trusted = bool(
                    fast_called and fast_query and _fast_text_trusted(fast))
                log(f"[KWS] быстрый проход: «{_clip_log(fast, 80)}» — "
                    f"есть команда, уточняю")
        if not wake_probe:
            state_set("thinking")

        def decode(a: np.ndarray) -> str:
            """STT + защита от мусора и отдельная проверка коротких команд."""
            text, quality = transcribe(stt, a, cfg, fast_model=stt_fast,
                                       return_quality=True)
            if text and _stt_low_confidence(text, quality):
                # Модель что-то услышала, но очень неуверенно. Сначала
                # пробуем точный добор короткой команды; если не вышло —
                # не отправляем догадку в LLM, а переспрашиваем.
                short = ""
                if _needs_stt_reprompt(a, ""):
                    short = _verify_short_command(stt, a, cfg)
                if short:
                    log("[STT] короткая команда подтверждена добором")
                    text = short
                else:
                    log("[STT] низкая уверенность — не отправляю в LLM")
                    text = ""
            elif not text and _needs_stt_reprompt(a, ""):
                # Обычный проход пуст, но речь была. Одно слово вроде
                # «тише» могло потеряться — проверяем его отдельно.
                text = _verify_short_command(stt, a, cfg)
                if text:
                    log("[STT] короткая команда подтверждена добором")
            return text

        if wake_probe_trusted:
            # «Астра, привет», «Астра, ты тут?» и другие короткие
            # фразы base уже разобрал правильно. Medium-добор здесь только
            # добавляет 2+ секунды и иногда перевирает команду.
            log(f"[STT] короткая фраза после имени — без medium: "
                f"«{_clip_log(wake_probe_text, 80)}»")
            text = wake_probe_text
        else:
            text = decode(audio)
            # Быстрый wake-probe уже мог правильно услышать «Астра, ты тут?»,
            # а medium на короткой/тихой команде иногда теряет имя и выдаёт
            # постороннюю фразу («Анжара Статуто»). Если быстрый текст — известная
            # короткая фраза с именем, а medium имя не сохранил, не отдаём мусор
            # в LLM: берём быстрый вариант.
            if wake_probe_text and _fast_text_trusted(wake_probe_text):
                fast_called, fast_query = split_wake(
                    wake_probe_text, wake_names(cfg))
                text_called, _ = split_wake(text or "", wake_names(cfg))
                if fast_called and fast_query and not text_called:
                    log(f"[STT] medium потерял имя — использую быстрый "
                        f"проход: «{_clip_log(wake_probe_text, 80)}»")
                    text = wake_probe_text
            if wake_probe_text:
                fixed = _restore_wake_word(
                    text, wake_probe_text, wake_names(cfg))
                if fixed != text:
                    log(f"[STT] восстановил имя: «{_clip_log(fixed, 80)}»")
                    text = fixed
        tm.split("STT")
        if not text:
            if _needs_stt_reprompt(audio, text):
                log("[STT] не расслышал — переспрашиваю")
                state_set("listening")
                speak_answer(STT_REPROMPT, cfg, tm)
                drain(q)
                retry_wait = wait_s if wait_s is not None else 5.0
                retry_wait = max(3.0, min(6.0, float(retry_wait)))
                audio = record_command(q, rate, cfg, None,
                                       wait_s=retry_wait)
                tm.split("переспрос")
                if audio is None:
                    log("  повторной речи не было")
                    return None
                if require_speech and not _recent_speech(
                        audio, window_s=len(audio) / SAMPLE):
                    log("  (в ответ на переспрос не речь — пропускаю)")
                    return None
                text = decode(audio)
                tm.split("STT")
                if not text:
                    log("  повторно не разобрал — молчу")
                    return None
            else:
                log("  ничего не разобрал, повторите")
                return None
        if wake_probe:
            # Только после того, как стало ясно, что команда есть, показываем
            # «думаю». Пока ждём продолжение после имени, орб остаётся listening.
            state_set("thinking")
        log(f"Вы: {text}")
        if _is_wake_repetition(text, cfg):
            log("  (повтор имени без команды — похоже на галлюцинацию, "
                "пропускаю)")
            return None
        if _is_self_echo(text):
            log("  (эхо моей же озвучки — пропускаю)")
            return None
        called, query = split_wake(text, wake_names(cfg))
        result = query if called else text
        return _correct_short_command(result)

    def handle_media_followup(tm) -> int | None:
        """Ответ на вопрос «музыка или видео?» принимаем без имени."""
        tries = 0
        while _PENDING_MEDIA_ACTION is not None and tries < 3:
            tries += 1
            if _take_force_click():
                log("[PULT] слушаю без имени — жду уточнения")
            log("  жду уточнения: музыка или видео...")
            text2 = hear_command(tm, None, wait_s=8.0,
                                 require_speech=True)
            if not text2:
                _clear_pending_media()
                return None
            if is_stop(text2):
                log("до связи!")
                return 0
            code = _respond(text2, history, cfg, speak=True, tm=tm)
            if code:
                return code
            drain(q)
        _clear_pending_media()
        return None

    memory_store = _memory_store(cfg)
    memory_startup = None
    if memory_store:
        try:
            memory_startup = memory_store.startup_context()
            cfg._memory_session = memory_store.begin_session()
            memory_store.cleanup(keep_sessions=40)
            atexit.register(_memory_finalize, cfg)
            log(f"[MEM] база готова, записей: {sum(memory_store.counts().values())}")
        except Exception as e:                  # noqa: BLE001
            logerr(f"[MEM] хранилище недоступно: {e}")
            memory_store = None
    persona_record = active_persona_record(memory_store)
    cfg._persona_active = (
        (persona_record[1] or None) if persona_record else None)
    cfg._persona_key = persona_record[0] if persona_record else ""
    if cfg._persona_active:
        log(f"[PERSONA] характер из вкладки ИИ: {cfg._persona_active[:70]}")
    prompt = build_system_prompt(cfg, cfg._persona_active)
    if cfg.tools:
        md = getattr(cfg, "media_default", "music")
        log(f"[MEDIA] если не уточнено: {md} (music/video/ask)")
    # База промпта без памяти: на каждой реплике к ней добавляется только
    # top-k релевантных записей, а не весь файл фактов.
    cfg._memory_base_prompt = prompt
    cfg._memory_base_prompt_text = build_system_prompt(
        cfg, cfg._persona_active, text_mode=True)
    cfg._user_profile_sig = _user_profile_signature()
    startup_block = _memory_startup_block(memory_store, memory_startup)
    if startup_block:
        prompt += "\n\n" + startup_block
        restored = (memory_startup or {}).get("messages") or []
        if restored and not cfg.no_history:
            log(f"[MEM] восстановлен контекст прошлой сессии: "
                f"{len(restored)} репл.")
    history: list[dict] = [{"role": "system", "content": prompt}]
    bridge_register(history, cfg)      # текстовый мост из Astra (веб-UI)
    if memory_startup and not cfg.no_history:
        restored = memory_startup.get("messages") or []
        if restored:
            history[0]["content"] += (
                "\n\nНиже — последние реплики прошлой сессии. Продолжай "
                "разговор, если это уместно; не пересказывай их без просьбы.")
            history.extend({"role": m["role"], "content": m["text"]}
                           for m in restored)
    # 30-минутный таймер диалога начинается заново при каждом запуске
    dialogue_last = 0.0

    def maybe_greet(tm: Timer) -> str | None:
        """Поздороваться в начале нового диалога, если время пришло.

        Поздравление с днём рождения звучит один раз в день, даже если
        обычное приветствие отключено (--no-greeting).
        """
        nonlocal dialogue_last
        birthday_text = _birthday_greeting_pending()
        if birthday_text:
            _mark_birthday_greeted()
            log(f"[ДР] {birthday_text}")
            history.append({"role": "assistant", "content": birthday_text})
            speak_answer(birthday_text, cfg, tm)
            drain(q)
            dialogue_last = time.monotonic()
            return birthday_text
        if getattr(cfg, "no_greeting", False):
            return None
        now_m = time.monotonic()
        new_dialogue = (dialogue_last == 0.0
                        or now_m - dialogue_last >= DIALOGUE_IDLE)
        dialogue_last = now_m
        if not new_dialogue or not _greeting_due():
            return None
        segment = _greeting_segment()
        text = _greeting_text(segment)
        _mark_greeted(segment)
        log(f"[GREET] {segment}: {text}")
        history.append({"role": "assistant", "content": text})
        speak_answer(text, cfg, tm)
        drain(q)
        return text

    def follow_up(tm: Timer) -> int | None:
        """Как у Алисы: после ответа ждать продолжение без имени.

        Каждая новая реплика в этом окне обрабатывается сразу и снова
        открывает окно ожидания. Если за ``cfg.follow_wait`` секунд речи
        не было, возвращаемся к дежурству только на слово-обращение.
        """
        wait_s = float(getattr(cfg, "follow_wait", 5.0) or 0.0)
        forced = _take_force_click()
        if forced:
            # Клик по орбу во время ответа: не ждём обычные 5 секунд
            # и не требуем имя — сразу открываем слушание.
            wait_s = max(wait_s, 5.0)
            log("[PULT] ответ перебит — слушаю без имени")
        elif cfg.once or wait_s <= 0:
            return None
        while True:
            if _announce_due_timers(cfg, history):
                flush_queue(q)
                continue
            if _take_force_click():
                wait_s = max(wait_s, 5.0)
                log("[PULT] слушаю без имени")
            log(f"  жду продолжение без имени ({wait_s:.0f} с)...")
            text = hear_command(tm, None, wait_s=wait_s,
                                require_speech=True)
            if text is None:
                log("  тишина — снова жду только имя")
                return None
            if not text:
                # имя без просьбы: отзываемся и слушаем дальше.
                log("  (обращение без вопроса — отозвался)")
                if maybe_greet(tm) is None:
                    speak_answer("Слушаю вас сэр.", cfg, tm)
                    drain(q)
                continue
            if is_stop(text):
                log("до связи!")
                return 0
            maybe_greet(tm)
            code = _respond(text, history, cfg, speak=True, tm=tm)
            if code:
                return code
            drain(q)      # гасим эхо своей же озвучки
            code = handle_media_followup(tm)
            if code:
                return code

    log("[GREET] приветствие: сразу при запуске и после паузы 30 мин, "
        "не чаще 2 ч")
    # реплики в тишину нужны только в живом режиме с микрофоном
    cfg.fillers = [] if cfg.file else prepare_fillers(cfg)
    warm_th = None
    if ("piper" in cfg.tts_chain or str(cfg.piper_voice or "").startswith("sil")
            or cfg.tts_chain[0] == "sil"):
        warm_th = threading.Thread(target=_warmup_piper, args=(cfg,),
                                   daemon=True)
        warm_th.start()
        # поток daemon: если программа выйдет, пока он грузит onnxruntime,
        # интерпретатор оборвёт расчёт посреди кадра — процесс падает
        # сегфолтом. Ждём его завершения перед разгрузкой
        atexit.register(warm_th.join, 15)
    cfg.noise_db = -50.0
    log(f"готово за {tm_total.total():.2f} с, жду голос")

    if cfg.file:
        audio = load_file(cfg.file)
        if kws is not None and not kws_heard(kws, audio, cfg):
            log("  не обращались — молчу (--file, имя не прозвучало)")
            return 0
        text = transcribe(stt, audio, cfg, fast_model=stt_fast)
        log(f"Вы: {text}")
        text = wake_checked(stt, audio, cfg, text)
        if text is None:
            log("  не обращались — молчу (--file)")
            return 0
        if not text:
            speak_answer("Слушаю вас сэр.", cfg)
            return 0
        text = _correct_short_command(text)
        return _respond(text, history, cfg, speak=True)

    # AEC: сначала пытаемся слушать виртуальный источник, из которого уже
    # вычтено всё, что играет в динамиках. Если PipeWire-модуль недоступен,
    # спокойно откатываемся на обычный микрофон.
    stream = q = None
    rate = channels = 0
    aec_source = None

    def _open_input():
        """Открыть текущий микрофон/AEC по актуальным настройкам cfg."""
        nonlocal stream, q, rate, channels, aec_source
        global BARGE_AVAILABLE
        aec_source = None
        if getattr(cfg, "aec", False):
            aec_master = _pulse_source_for(cfg.device)
            if aec_master is None:
                logerr(f"[AEC] микрофон {cfg.device!r} не найден в "
                       "PulseAudio — AEC выключен")
            else:
                aec_source = ensure_aec_source(
                    source_master=aec_master or None)
        stream = q = None
        rate = channels = 0
        if aec_source:
            try:
                stream, q, rate, channels = open_aec_mic(
                    aec_source, cfg.rate, cfg.block_ms)
            except Exception as e:             # noqa: BLE001
                logerr(f"[AEC] не удалось открыть {aec_source}: {e} — "
                       "слушаю обычный микрофон")
                aec_source = None
        if not aec_source:
            stream, q, rate, channels = open_mic(
                cfg.device, cfg.rate, cfg.block_ms)
        log(f"микрофон: {getattr(q, 'dev_name', '?')} @ {rate} Гц, "
            f"каналов {channels}"
            + ("  [AEC]" if aec_source else ""))
        BARGE_AVAILABLE = bool(aec_source and BARGE_MODEL is not None
                               and getattr(cfg, "barge", True))
        if BARGE_AVAILABLE:
            log("[BARGE] голосовое «стоп» во время ответа включено (AEC)")
        else:
            log("[BARGE] голосовое «стоп» недоступно: нужны AEC и модель Vosk")

    _open_input()

    def apply_live_runtime_reloads() -> set[str]:
        """Применить настройки, требующие загрузки ресурсов, в главном потоке."""
        nonlocal stt, stt_fast, wake_probe_stt, wake_quick_stt, kws
        global BARGE_MODEL, BARGE_STT
        sync = getattr(cfg, "_live_sync", None)
        flags = sync.take_flags() if sync is not None else set()
        if not flags:
            return flags
        stt_reloaded = False
        if "stt" in flags:
            try:
                new_stt = make_stt(cfg)
                new_fast = make_fast_stt(cfg, new_stt)
            except Exception as exc:             # noqa: BLE001
                logerr("[SETTINGS] не удалось загрузить новую модель STT: "
                       f"{exc} — оставляю прежнюю")
            else:
                stt, stt_fast = new_stt, new_fast
                stt_reloaded = True
        if "wake" in flags or stt_reloaded:
            try:
                new_kws = make_kws(cfg)
                new_probe = (make_wake_stt(cfg, stt, stt_fast)
                             if new_kws is not None else None)
                new_quick = (make_wake_fast_stt(cfg, stt, stt_fast)
                             if new_kws is not None else None)
            except Exception as exc:             # noqa: BLE001
                logerr("[SETTINGS] не удалось перестроить детектор имени: "
                       f"{exc} — оставляю прежний")
            else:
                kws, wake_probe_stt, wake_quick_stt = new_kws, new_probe, new_quick
                BARGE_MODEL = kws
                BARGE_STT = wake_quick_stt or stt_fast or stt
                if "wake" in flags:
                    log("[SETTINGS] детектор имени перестроен")
        if "fillers" in flags:
            try:
                cfg.fillers = [] if cfg.file else prepare_fillers(cfg)
                log("[SETTINGS] реплики-заполнители обновлены")
            except Exception as exc:             # noqa: BLE001
                logerr("[SETTINGS] не удалось обновить реплики-заполнители: "
                       f"{exc}")
        return flags

    live_sync.start()

    # Оба «таймера» приветствия обнуляются при каждом запуске:
    # 30 минут — dialogue_last (он и так 0 в начале run),
    # 2 часа — файл состояния, поэтому удаляем его перед приветствием.
    try:
        GREETING_FILE.unlink(missing_ok=True)
    except OSError as e:
        log(f"[GREET] не смог сбросить состояние: {e}")
    else:
        log("[GREET] таймеры приветствия сброшены при запуске")

    # не здороваемся, пока не догрелся голос
    if warm_th is not None and warm_th.is_alive():
        warm_th.join(10.0)

    # поздороваться сразу после включения, не дожидаясь обращения
    if maybe_greet(Timer()) is not None:
        drain(q)

    while True:
        try:
            with stream:
                while True:
                    _raise_if_live_reload(cfg)
                    apply_live_runtime_reloads()
                    tm = Timer()
                    poll_mic_status()
                    # Сработавший таймер важнее дежурства: говорим сразу, пока
                    # микрофон ещё закрыт, затем снова ждём обращение.
                    if _announce_due_timers(cfg, history):
                        flush_queue(q)
                    if kws is not None:
                        # ——— фразовый споттер: ждём только слово-обращение ———
                        # soft — base первым, small только на доборе; strict —
                        # основная модель (важнее не пропустить имя).
                        kws_mode = getattr(cfg, "kws_strict", "soft")
                        verify_stt = None
                        verify_fallback = None
                        if kws is not None and kws_mode != "off":
                            if kws_mode == "soft":
                                verify_stt = wake_quick_stt or wake_probe_stt or stt
                                if verify_stt is not wake_probe_stt:
                                    verify_fallback = wake_probe_stt
                            else:
                                verify_stt = stt
                        state_set("waiting")
                        log(f"слушаю... жду «{', '.join(cfg.wake_words)}» "
                            f"(Ctrl+C — выход)")
                        t_wait = time.perf_counter()
                        tail = wait_for_wake(
                            kws, q, rate, cfg, verify_stt, verify_fallback,
                            history=history, wake_stt_deep=stt)
                        poll_mic_status()
                        forced = _take_pult_force_kws()
                        if not forced:
                            log(f"  услышал обращение "
                                f"({time.perf_counter() - t_wait:.1f} с дежурства)")
                        else:
                            log("  [PULT] слушание принудительно включено без обращения")
                        text = hear_command(tm, tail, wake_probe=not forced)
                        if text is None:
                            log("  (после обращения речи не было — жду команду)")
                            text = ""
                        if not text:
                            log("  (обращение без вопроса — жду команду)")
                            text = hear_command(
                                tm, None,
                                wait_s=float(getattr(cfg, "follow_wait", 5.0)),
                                require_speech=True)
                            if not text:
                                log("  (команды не было — отозвался)")
                                speak_answer("Слушаю вас сэр.", cfg, tm)
                                drain(q)
                                if cfg.once:
                                    return 0
                                continue
                        if is_stop(text):
                            log("до связи!")
                            return 0

                        maybe_greet(tm)
                        code = _respond(text, history, cfg, speak=True, tm=tm)
                        if code:
                            return code
                        drain(q)
                        code = handle_media_followup(tm)
                        if code:
                            return code
                        code = follow_up(tm)
                        if code:
                            return code
                        log(f"ЦИКЛ: {tm.report()}")
                        if cfg.once:
                            log("--once: цикл завершён")
                            return 0
                        continue

                    # ——— KWS нет: слушаем всё и фильтруем после распознавания ———
                    state_set("listening")
                    log("слушаю... (Ctrl+C — выход)")
                    t_wait = time.perf_counter()
                    audio = listen(q, rate, cfg, history=history)
                    waited = time.perf_counter() - t_wait
                    poll_mic_status()
                    if audio is None:
                        if _take_pult_force_kws():
                            state_set("listening")
                            log("  [PULT] слушание принудительно включено без обращения")
                            text = hear_command(tm, None, wait_s=float(
                                getattr(cfg, "follow_wait", 5.0)),
                                require_speech=True)
                            if not text:
                                continue
                            if is_stop(text):
                                log("до связи!")
                                return 0
                            maybe_greet(tm)
                            code = _respond(text, history, cfg, speak=True, tm=tm)
                            if code:
                                return code
                            drain(q)
                            code = handle_media_followup(tm)
                            if code:
                                return code
                            code = follow_up(tm)
                            if code:
                                return code
                            log(f"ЦИКЛ: {tm.report()}")
                            if cfg.once:
                                log("--once: цикл завершён")
                                return 0
                            continue
                        log(f"  тишина {waited:.2f} с, жду дальше")
                        continue
                    tm.split("запись")
                    state_set("thinking")
                    text, quality = transcribe(stt, audio, cfg, fast_model=stt_fast,
                                               return_quality=True)
                    tm.split("STT")
                    if text and _stt_low_confidence(text, quality):
                        log("[STT] низкая уверенность — не отправляю в LLM")
                        text = ""
                    if not text:
                        log("  ничего не разобрал, повторите")
                        if _needs_stt_reprompt(audio, text):
                            speak_answer(STT_REPROMPT, cfg, tm)
                            drain(q)
                        continue

                    log(f"Вы: {text}")
                    if _is_self_echo(text):
                        log("  (эхо моей же озвучки — пропускаю)")
                        continue
                    text = wake_checked(stt, audio, cfg, text)
                    if text is None:
                        log("  (не обращались, пропускаю)")
                        continue
                    if text:
                        text = _correct_short_command(text)
                    if not text:
                        # назвали имя одной фразой: сначала даём окно на команду,
                        # отзываемся только если за follow_wait так и не заговорили
                        log("  (обращение без вопроса — жду команду)")
                        text = hear_command(
                            tm, None,
                            wait_s=float(getattr(cfg, "follow_wait", 5.0)),
                            require_speech=True)
                        if not text:
                            log("  (команды не было — отозвался)")
                            speak_answer("Слушаю вас сэр.", cfg, tm)
                            drain(q)              # накопленное эхо не идёт в запись
                            if cfg.once:
                                return 0
                            continue
                    if is_stop(text):
                        log("до связи!")
                        return 0

                    maybe_greet(tm)
                    code = _respond(text, history, cfg, speak=True, tm=tm)
                    if code:
                        return code
                    drain(q)      # гасим эхо своей же озвучки
                    code = handle_media_followup(tm)
                    if code:
                        return code
                    code = follow_up(tm)
                    if code:
                        return code
                    log(f"ЦИКЛ: {tm.report()}")
                    if cfg.once:
                        log("--once: цикл завершён")
                        return 0

        except _LiveReloadRequired:
            flags = apply_live_runtime_reloads()
            log("[SETTINGS] применяю настройки на лету — "
                f"переоткрываю микрофон ({', '.join(sorted(flags)) or 'reload'})")
            _open_input()
            continue

_QUICK_MEDIA_WORDS = {
    # действия
    "пауза", "паузу", "приостанови", "приостановить", "останови",
    "остановить", "стоп", "stop", "продолжи", "продолжить", "продолжай",
    "возобнови", "возобновить", "играй", "включи", "обратно", "play",
    "resume", "следующий", "следующую", "предыдущий", "предыдущую",
    "верни", "переключи", "дальше", "назад",
    # объект
    "музыку", "музыка", "музыки", "трек", "трека", "песню", "песня",
    "плеер", "проигрывание", "видео", "видеоролик", "ролик", "фильм",
    "ютуб", "браузер",
    # служебные
    "поставь", "поставить", "на", "включить", "что", "сейчас", "играет",
    "какой", "какая", "какую", "статус", "пожалуйста",
}
_PENDING_MEDIA_ACTION: str | None = None


def _clear_pending_media() -> None:
    global _PENDING_MEDIA_ACTION
    _PENDING_MEDIA_ACTION = None


def _set_pending_media(action: str) -> None:
    global _PENDING_MEDIA_ACTION
    _PENDING_MEDIA_ACTION = action


def _quick_media_norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s-]", "", text.lower()).split())


def _quick_media_target(words: set[str]) -> str:
    music = bool(words & {"музыку", "музыка", "музыки", "трек", "трека",
                          "песню", "песня", "плеер", "проигрывание"})
    video = bool(words & {"видео", "видеоролик", "ролик", "фильм", "ютуб",
                          "браузер"})
    if music and not video:
        return "music"
    if video and not music:
        return "video"
    return ""


def _quick_media_execute(action: str, target: str, cfg) -> str:
    """Выполнить точную медиа-команду без LLM и свести ответ к «Есть!»."""
    args = {"action": action}
    if target:
        args["target"] = target
    out = media_control(args, cfg)
    log(f"[QUICK] media_control {args} -> {out}")
    if action == "status":
        return out.rstrip(".") + " сэр."
    ok = {
        "pause": ("Пауза:", "Уже на паузе:", "Уже остановлен:"),
        "play": ("Продолжаю:", "Уже играет:"),
        "next": ("Следующий:",),
        "previous": ("Предыдущий:",),
    }.get(action, ())
    if out.startswith(ok):
        return "Есть!"
    return out.rstrip(".") + " сэр."


_QUICK_VOLUME_DOWN_WORDS = {
    "тише", "потише", "тихо", "убавь", "убавить", "уменьши", "уменьшить",
    "снизь", "снизить", "приглуши", "приглушить",
}
_QUICK_VOLUME_UP_WORDS = {
    "громче", "погромче", "громко", "прибавь", "прибавить", "увеличь",
    "увеличить", "подними", "поднять", "повысь", "повысить",
}
_QUICK_VOLUME_SET_WORDS = {
    "громкость", "громкости", "громкостью", "звук", "звука", "звуке",
    "звуком", "volume",
}
_QUICK_VOLUME_FILLERS = {
    "сделай", "сделайте", "пожалуйста", "чуть", "немного", "немножечко",
    "чуток", "чутка", "поставь", "поставить", "установи", "установить",
    "измени", "изменить", "систему", "системный", "системная",
    "системную", "системной", "системы", "системе", "во", "в", "всей",
    "все", "всех", "везде", "на", "до", "по", "процентов", "процента",
    "процент", "пунктов", "пункта", "пункт", "пункты", "сейчас",
    "текущую", "текущий", "общую", "общей", "общий", "уровень", "ты",
    "мне", "давай", "а", "ну", "же",
}


def _quick_volume_tokens(text: str) -> list[str]:
    s = (text or "").lower().replace("ё", "е").replace("%", " ")
    s = re.sub(r"[^\w\s+\-.,]", " ", s)
    return s.split()


def _parse_quick_volume(text: str) -> tuple[str, float] | None:
    """Разобрать «тише», «громче на 10», «громкость 50» → (режим, значение).

    Режим: «delta» (изменить на значение пунктов) или «set» (абсолютная
    громкость). Посторонние слова («тише музыку», «тише в телеграме»)
    возвращают None: ими занимается модель и инструмент volume с app.
    """
    tokens = _quick_volume_tokens(_correct_short_command(text))
    if not tokens:
        return None
    down = up = has_set_word = False
    num_tokens: list[str] = []
    for raw_tok in tokens:
        tok = raw_tok.strip(".,;:!?").lower()
        if not tok:
            continue
        if tok in _QUICK_VOLUME_DOWN_WORDS:
            down = True
            continue
        if tok in _QUICK_VOLUME_UP_WORDS:
            up = True
            continue
        if tok in _QUICK_VOLUME_SET_WORDS:
            has_set_word = True
            continue
        if tok in _QUICK_VOLUME_FILLERS:
            continue
        if tok in ("+", "-", "плюс", "минус", "полтора"):
            num_tokens.append(tok)
            continue
        if re.fullmatch(r"[+\-]?\d+(?:[.,]\d+)?", tok):
            num_tokens.append(tok.replace(",", "."))
            continue
        if tok in _RU_NUMBER_WORDS:
            num_tokens.append(tok)
            continue
        return None  # постороннее слово — пусть разбирает модель/app

    if down and up:
        return None
    parsed_num: tuple[float, bool] | None = None
    if num_tokens:
        parsed_num = _parse_number_text(" ".join(num_tokens))
        if parsed_num is None:
            return None

    if down or up:
        if parsed_num is None:
            step = 5.0              # по умолчанию ±5 пунктов
        else:
            step = abs(float(parsed_num[0]))
            if not math.isfinite(step) or step <= 0:
                return None
        step = min(100.0, step)
        return ("delta", -step if down else step)

    if not has_set_word or parsed_num is None:
        return None
    value, signed = parsed_num
    if not math.isfinite(value):
        return None
    if signed:
        # «громкость +10» / «громкость -10» — относительное изменение.
        if value == 0 or not -100 <= value <= 100:
            return None
        return ("delta", value)
    if not 0 <= value <= 150:
        return None
    return ("set", value)


def _apply_quick_volume_plan(plan: tuple[str, float]) -> str:
    mode, value = plan
    arg = f"{value:+g}%" if mode == "delta" else f"{value:g}%"
    result = _pulse(["set-sink-volume", "@DEFAULT_SINK@", arg])
    if result is None or result.returncode != 0:
        logerr(f"[QUICK] не удалось изменить громкость ({arg})")
        return "Не удалось изменить громкость сэр."
    log(f"[QUICK] системная громкость {arg} — без LLM")
    return "Есть!"


def _quick_volume_answer(text: str, cfg) -> str | None:
    """«Тише», «громче на 10», «громкость 50» — системная громкость без LLM."""
    if not getattr(cfg, "tools", False):
        return None
    plan = _parse_quick_volume(text)
    if plan is None:
        return None
    return _apply_quick_volume_plan(plan)


_QUICK_OPEN_URL_RE = re.compile(
    r"^(?:(?:пожалуйста|а|ну|мне)\s+)*"
    r"(?:открой|откройте|открыть|перейди|перейдите|перейти|"
    r"зайди|зайдите|зайти|покажи|покажите|показать|"
    r"загрузи|загрузите|загрузить)[\s,]+(?P<rest>.+)$",
    re.I)


def _quick_open_url_answer(text: str, cfg) -> str | None:
    """«Открой ютуб» / «перейди по ссылке …» — сразу open_url, без LLM.

    Перехватываем только явные ссылки, домены и известные сайты. «Открой
    браузер», «открой файл», «открой сайт погоды» и составные фразы уходят
    модели, чтобы не подменить open_app или поиск.
    """
    if not getattr(cfg, "tools", False):
        return None
    raw = " ".join(str(text or "").split())
    match = _QUICK_OPEN_URL_RE.match(raw)
    if not match:
        return None
    rest = match.group("rest").strip().strip("<>\"'«»“”")
    parts = rest.split()
    while (len(parts) > 1
           and parts[0].lower().strip(".,;:!?\"'«»()") in _URL_COMMAND_WORDS):
        parts.pop(0)
    target_raw = " ".join(parts)
    if not target_raw or _url_target(target_raw) is None:
        return None
    out = open_url({"url": target_raw}, cfg)
    log(f"[QUICK] открываю сайт/ссылку без LLM")
    if str(out).startswith("Открыл"):
        return "Есть!"
    return out


_QUICK_REOPEN_RE = re.compile(
    r"^(?:(?:а|ну|пожалуйста|мне|давай|да)\s+)*"
    r"(?:"
    r"(?:открой|откройте|открыть|перейди|перейдите|перейти|"
    r"зайди|зайдите|зайти)\s+"
    r"(?:ещ[её]|снова|опять|повторно|заново)(?:\s+раз)?"
    r"|"
    r"(?:ещ[её]|снова|опять|повторно|заново)(?:\s+раз)?\s+"
    r"(?:открой|откройте|открыть|перейди|перейдите|перейти|"
    r"зайди|зайдите|зайти)"
    r"|"
    r"повтори(?:те)?\s+(?:открытие|ссылку|сайт)"
    r")(?:\s*,?\s*(?:пожалуйста|пж))?\s*[.!?]*$",
    re.I)


def _quick_reopen_answer(text: str, cfg) -> str | None:
    """«Открой ещё раз» — повторить последнюю открытую ссылку без LLM."""
    if not getattr(cfg, "tools", False):
        return None
    raw = " ".join(str(text or "").split()).lower().replace("ё", "е")
    if not _QUICK_REOPEN_RE.match(raw):
        return None
    if not _LAST_OPENED_URL:
        log("[QUICK] повторное открытие: последней ссылки нет")
        return ("Пока нечего открывать заново: сначала попроси открыть "
                "какой-нибудь сайт или ссылку.")
    log(f"[QUICK] открываю последнюю ссылку ещё раз: {_LAST_OPENED_URL}")
    out = open_url({"url": _LAST_OPENED_URL}, cfg)
    if str(out).startswith("Открыл"):
        return "Есть!"
    return out


def _quick_shop_answer(text: str, cfg) -> str | None:
    """Товарный запрос к маркетплейсу — официальный поиск без LLM.

    Так ответ не зависит от доступности модели и не превращается в «Есть!»
    после успешного web_search. Составные просьбы с явным «открой» уходят
    дальше: там нужно и открыть ссылку, а не только показать её.
    """
    if not getattr(cfg, "tools", False):
        return None
    low = " ".join(str(text or "").lower().replace("ё", "е").split())
    if any(word in low for word in ("открой", "открыть", "перейди",
                                    "перейти", "запусти", "запустить")):
        return None
    target = _marketplace_search_target(text)
    if not target:
        return None
    name, url = target
    log(f"[QUICK] товарный запрос — официальный поиск {name} без LLM")
    return (f"Вот официальный поиск на {name} с сортировкой по цене: {url}")


# Проверка «ты тут?» после имени — не команда для инструментов. Whisper
# иногда пишет «ты» как «то» («Астра то тут?»), и модель принимала это
# за запрос списка таймеров. Отвечаем локально, не отдавая короткий мусор
# в LLM. Набор слов общий, а не одна заученная фраза: подойдут «ты здесь»,
# «меня слышно», «на месте» и похожие короткие проверки связи.
_QUICK_PRESENCE_WORDS = frozenset((
    "ты", "вы", "я", "тут", "здесь", "на", "месте", "то", "есть",
    "меня", "слышно", "слышишь", "слышите", "слышит", "ли", "же",
    "ну", "а", "уже", "ещё", "еще", "снова", "опять", "сейчас",
))
_QUICK_PRESENCE_MARKERS = frozenset((
    "тут", "здесь", "месте", "слышно", "слышишь", "слышите", "слышит",
))


def _quick_presence_answer(text: str, cfg) -> str | None:
    """Короткая проверка связи после имени — без LLM и без инструментов."""
    words = set(_quick_media_norm(text).split())
    if (not words or len(words) > 7
            or words - _QUICK_PRESENCE_WORDS
            or not (words & _QUICK_PRESENCE_MARKERS)):
        return None
    log("[QUICK] проверка присутствия — отвечаю без LLM")
    return "Да, сэр."


# Таймер — команда с побочным эффектом: ошибка STT в единице времени
# дороже задержки. Простые формы («поставь таймер на 30 секунд», «какие
# таймеры») выполняем локально, не отправляя в облако и не ждя LLM.
_QUICK_TIMER_SET_RE = re.compile(
    r"^(?:(?:поставь|поставить|включи|включить|заведи|завести|"
    r"создай|создать|мне|пожалуйста)\s+)*"
    r"(?P<kind>таймер|будильник)\s+(?P<rest>.+)$"
)

_QUICK_TIMER_WHEN_WORDS = frozenset({
    "сек", "секунда", "секунду", "секунды", "секунд",
    "мин", "минута", "минуту", "минуты", "минут",
    "час", "часа", "часов",
    "день", "дня", "дней", "сутки", "суток",
    "полчаса", "пол", "полтора",
    "утра", "вечера", "ночи", "дня",
    "завтра", "послезавтра", "сегодня",
    "и", "в", "на", "к", "через",
})

_QUICK_TIMER_LIST_WORDS = frozenset({
    "таймер", "таймеры", "таймеров", "таймерам", "таймерами",
    "таймера", "таймере",
    "напоминание", "напоминания", "напоминаний", "напоминаниям",
    "напоминаниями",
    "какие", "какой", "то", "есть", "ли", "у", "меня", "сейчас",
    "активные", "активный", "покажи", "показать", "список", "что",
    "там", "мои", "все", "по", "на", "с", "статус", "проверь",
    "пожалуйста", "а", "и", "сколько", "времени",
    "осталось", "до",
})


def _quick_timer_norm(text: str) -> str:
    low = (text or "").lower().replace("ё", "е")
    low = re.sub(r"(?<=\d),(?=\d)", ".", low)
    low = re.sub(r"[^\w\s:.]", " ", low)
    return " ".join(low.split()).strip(" .,:;")


def _quick_timer_when_ok(when: str) -> bool:
    if not when:
        return False
    for word in when.split():
        if re.fullmatch(r"\d{1,2}[:.]\d{2}", word):
            continue
        if re.fullmatch(r"\d+(?:[.,]\d+)?", word):
            continue
        if word in _QUICK_TIMER_WHEN_WORDS:
            continue
        return False
    return True


def _quick_timer_answer(text: str, cfg) -> str | None:
    """Простые таймеры/будильники и список — без LLM."""
    if not getattr(cfg, "tools", False):
        return None
    norm = _quick_timer_norm(text)
    if not norm:
        return None
    wake_list = [_quick_timer_norm(w) for w in wake_names(cfg)]
    if not wake_list:
        wake_list = [_quick_timer_norm(w) for w in
                     str(getattr(cfg, "wake", "") or "").split(",")]
    wake_list = [w for w in wake_list if w]
    for wake in wake_list:
        if norm.startswith(wake + " "):
            norm = norm[len(wake) + 1:].lstrip()
            break

    words = set(norm.split())
    timer_words = {"таймер", "таймеры", "таймеров", "таймерам",
                   "таймерами", "таймера", "таймере",
                   "напоминание", "напоминания", "напоминаний",
                   "напоминаниям", "напоминаниями"}
    if (words <= _QUICK_TIMER_LIST_WORDS
            and words & timer_words
            and words not in ({"таймер"}, {"напоминание"})):
        out = timer({"action": "list"}, cfg)
        log(f"[QUICK] timer list -> {out}")
        return out

    match = _QUICK_TIMER_SET_RE.match(norm)
    if not match:
        return None
    kind = match.group("kind")
    rest = match.group("rest").strip()
    tails = ["пожалуйста", "сэр", *wake_list]
    tail_re = r"(?:\s+(?:" + "|".join(
        re.escape(w) for w in sorted(set(tails), key=len, reverse=True)
    ) + r"))+$"
    rest = re.sub(tail_re, "", rest).strip()
    prep = ""
    when = rest
    prep_match = re.match(r"^(на|через|в|к)\s+(.+)$", rest)
    if prep_match:
        prep, when = prep_match.group(1), prep_match.group(2).strip()
    if kind == "таймер" and prep not in ("", "на", "через"):
        return None
    if kind == "будильник" and prep not in ("", "на", "через", "в", "к"):
        return None
    if not _quick_timer_when_ok(when):
        return None

    duration = _parse_duration_seconds(when)
    at = _parse_timer_at(when)
    alarm = kind == "будильник"
    args: dict
    if (at is not None
            and (prep in ("в", "к")
                 or re.fullmatch(r"\d{1,2}[:.]\d{2}", when)
                 or (alarm and duration is None)
                 or (alarm and re.fullmatch(
                     r"\d{1,2}\s*(?:час|часа|часов)", when)))):
        args = {"action": "set", "at": when, "alarm": alarm}
    elif duration is not None and duration > 0:
        args = {"action": "set", "seconds": duration, "alarm": alarm}
    elif at is not None:
        args = {"action": "set", "at": when, "alarm": alarm}
    else:
        return None

    out = timer(args, cfg)
    log(f"[QUICK] timer {args} -> {out}")
    return out


_SCREEN_QUICK_PATTERNS = (
    "что на экране", "что у меня на экране", "что сейчас на экране",
    "что ты видишь на экране", "что видно на экране",
    "посмотри на экран", "взгляни на экран", "что за ошибка",
    "что не так на экране",
)


def _quick_screen_result(text: str, cfg) -> str | None:
    """Для явного «что на экране» снять экран без первого раунда LLM.

    Модель уже не тратит 7+ секунд на выбор инструмента: результат screen
    подставляется в историю как готовый tool-result, и LLM сразу отвечает.
    """
    if not getattr(cfg, "tools", False):
        return None
    low = " ".join(re.sub(r"[^\w\s-]", " ", (text or "").lower()
                          .replace("ё", "е")).split())
    if not low or not any(p in low for p in _SCREEN_QUICK_PATTERNS):
        return None
    if "скриншот" in low or "снимок" in low:
        return None
    t0 = time.perf_counter()
    result = screen({"question": text}, cfg)
    if (not result or result.startswith("Не смог")
            or "ни текста, ни описания" in result):
        return None
    log(f"[QUICK] screen -> {len(result)} зн. за "
        f"{time.perf_counter() - t0:.2f} с — без выбора инструмента")
    return result


def _quick_media_plan(text: str, cfg) -> dict | None:
    """Разобрать короткую медиа-команду, ничего не выполняя."""
    words = set(_quick_media_norm(_correct_short_command(text)).split())
    # не перехватываем фразы с посторонними словами: «останови таймер»,
    # «включи видео в браузере» и т.п. пусть разбирает модель
    if not words or words - _QUICK_MEDIA_WORDS:
        return None

    action = ""
    if words & {"пауза", "паузу", "приостанови", "приостановить",
                "останови", "остановить", "стоп", "stop"}:
        action = "pause"
    elif words & {"продолжи", "продолжить", "продолжай", "возобнови",
                  "возобновить", "играй", "play", "resume"}:
        action = "play"
    elif "обратно" in words and "включи" in words:
        action = "play"
    elif "следующий" in words or "следующую" in words:
        action = "next"
    elif ("предыдущий" in words or "предыдущую" in words
          or "верни" in words):
        action = "previous"
    elif "статус" in words:
        action = "status"
    elif (words & {"что", "какой", "какая", "какую"}) and (
            "играет" in words or "трек" in words):
        action = "status"
    if not action:
        return None

    target = _quick_media_target(words)
    ask = (action != "status" and not target
           and str(getattr(cfg, "media_default", "music")).lower() == "ask")
    return {"action": action, "target": target, "ask": ask}


def _quick_media_answer(text: str, cfg) -> str | None:
    """Понятные короткие медиа-команды — сразу инструментом, без LLM."""
    global _PENDING_MEDIA_ACTION
    if not getattr(cfg, "tools", False):
        return None
    text = _correct_short_command(text)
    norm = _quick_media_norm(text)
    words = set(norm.split())
    if not words:
        return None

    # ответ на вопрос «Музыку или видео?» после команды по умолчанию «спрашивать»
    if _PENDING_MEDIA_ACTION:
        target = _quick_media_target(words)
        if target:
            action = _PENDING_MEDIA_ACTION
            _PENDING_MEDIA_ACTION = None
            return _quick_media_execute(action, target, cfg)
        _PENDING_MEDIA_ACTION = None

    plan = _quick_media_plan(text, cfg)
    if plan is None:
        return None
    if plan["ask"]:
        _PENDING_MEDIA_ACTION = plan["action"]
        return "Музыку или видео сэр?"
    return _quick_media_execute(plan["action"], plan["target"], cfg)


# ── офлайн-команда «танцуй»: трек + VMD-анимация для VRM-компаньона ──
_DANCE_AUDIO = Path(
    "/home/alex/Downloads/科目三动作数据包 Motion＆Camera/科目三音频.WAV")
_DANCE_ANIMATION_FILE = Path(
    "/home/alex/Downloads/科目三动作数据包 Motion＆Camera/科目三 连招版.vmd")
_DANCE_STATE_FILE = Path.home() / ".jarvis_dance.json"
_DANCE_TITLE = "科目三"
_DANCE_ANIMATION = "科目三 连招版"
_DANCE_LOCK = threading.Lock()
_DANCE_PROC = None
_DANCE_GEN = 0
_PENDING_DANCE = False
_QUICK_DANCE_WORDS = frozenset((
    "танцуй", "танцуйте", "танцуйка", "потанцуй", "потанцуйте",
    "потанцуйка", "станцуй", "станцуйте", "спляши", "спляшите",
    "танцевать", "потанцевать", "станцевать",
))
_QUICK_DANCE_FILLERS = frozenset((
    "а", "ну", "да", "же", "ка", "давай", "давайте", "пожалуйста", "пж",
    "сэр", "астра", "скорее", "побыстрее", "мне", "ты", "можешь", "бы",
))


def _write_dance_state(data: dict) -> None:
    try:
        tmp = _DANCE_STATE_FILE.with_name(
            _DANCE_STATE_FILE.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _DANCE_STATE_FILE)
    except Exception as exc:
        log(f"[DANCE] не удалось записать состояние: {exc}")


def _dance_wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            rate = w.getframerate()
            frames = w.getnframes()
            if rate > 0:
                return frames / float(rate)
    except Exception as exc:
        log(f"[DANCE] не удалось прочитать длительность WAV: {exc}")
    return 0.0


def _quick_dance_norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s-]", "", (text or "").lower()
                           .replace("ё", "е")).split())


def _quick_dance_answer(text: str, cfg) -> str | None:
    """«Танцуй» / «потанцуй» — локально, без LLM: трек и VMD-танец.

    Само воспроизведение стартует сразу после короткой озвучки ответа
    (см. _run_pending_dance), чтобы голос не перекрывал начало трека.
    """
    global _PENDING_DANCE
    tokens = _quick_dance_norm(text).split()
    if not tokens:
        return None
    words = set(tokens)
    if not (words & _QUICK_DANCE_WORDS):
        return None
    if words - _QUICK_DANCE_WORDS - _QUICK_DANCE_FILLERS:
        return None
    if len(tokens) > 7:
        return None
    _PENDING_DANCE = True
    log("[QUICK] команда «танцуй» — запускаю трек и VMD-анимацию без LLM")
    return "Танцую, сэр!"


def _start_dance_playback() -> bool:
    """Запустить 科目三音频.WAV через PipeWire/Pulse и отметить танец активным."""
    global _DANCE_PROC, _DANCE_GEN
    audio = _DANCE_AUDIO
    if not audio.is_file():
        log(f"[DANCE] аудиофайл не найден: {audio}")
        return False
    duration = _dance_wav_duration(audio)
    if duration <= 0:
        log("[DANCE] не удалось определить длительность трека")
        return False
    player = shutil.which("pw-play") or shutil.which("paplay")
    if not player:
        log("[DANCE] не найден pw-play/paplay")
        return False

    with _DANCE_LOCK:
        old = _DANCE_PROC
        if old is not None and old.poll() is None:
            try:
                old.terminate()
                old.wait(timeout=1.2)
            except Exception:
                try:
                    old.kill()
                except Exception:
                    pass
        _DANCE_GEN += 1
        gen = _DANCE_GEN
        started_at = time.time()
        try:
            proc = subprocess.Popen(
                [player, str(audio)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except Exception as exc:
            log(f"[DANCE] не удалось запустить {player}: {exc}")
            _write_dance_state({
                "active": False, "id": "", "title": _DANCE_TITLE,
                "track": str(audio), "animation": _DANCE_ANIMATION,
                "audio": str(audio), "animation_source": str(_DANCE_ANIMATION_FILE),
                "started_at": started_at, "duration": round(duration, 4),
                "ended_at": time.time(), "error": str(exc),
            })
            return False
        _DANCE_PROC = proc
        state = {
            "active": True,
            "id": f"{int(started_at * 1000)}-{os.getpid()}-{gen}",
            "title": _DANCE_TITLE,
            "track": str(audio),
            "animation": _DANCE_ANIMATION,
            "audio": str(audio),
            "animation_source": str(_DANCE_ANIMATION_FILE),
            "started_at": round(started_at, 6),
            "duration": round(duration, 4),
            "pid": proc.pid,
        }
        _write_dance_state(state)
    log(f"[DANCE] играет «{_DANCE_TITLE}» ({duration:.2f} с), pid {proc.pid}, "
        f"анимация {_DANCE_ANIMATION_FILE.name}")

    def _watch(p=proc, g=gen, st=state):
        global _DANCE_PROC
        try:
            p.wait()
        except Exception:
            pass
        with _DANCE_LOCK:
            if g != _DANCE_GEN or _DANCE_PROC is not p:
                return
            _DANCE_PROC = None
        ended = dict(st)
        ended.update({"active": False, "ended_at": round(time.time(), 6)})
        _write_dance_state(ended)
        log(f"[DANCE] трек завершён (pid {p.pid}) — анимация остановлена")

    threading.Thread(target=_watch, name="dance-watch", daemon=True).start()
    return True


def _run_pending_dance() -> bool:
    """Вызывается после озвучки быстрого ответа «Танцую, сэр!»."""
    global _PENDING_DANCE
    if not _PENDING_DANCE:
        return False
    _PENDING_DANCE = False
    return _start_dance_playback()


_QUICK_AV_SPLIT_RE = re.compile(
    r"\s*(?:,|;|\bи\b|\bа\b|\bпотом\b|\bзатем\b)\s*", re.IGNORECASE)


def _quick_compound_av_answer(text: str, cfg) -> str | None:
    """«Продолжи и тише», «пауза и громче на 10»: выполнить все части сразу.

    Сначала проверяем, что каждая часть — понятная медиа- или системная
    громкостная команда; если хоть одна не распознана (например, «и открой
    браузер»), возвращаем None и ничего не трогаем — фразу разберёт модель.
    """
    global _PENDING_MEDIA_ACTION
    if not getattr(cfg, "tools", False):
        return None
    raw = " ".join((text or "").split())
    if not raw or not _QUICK_AV_SPLIT_RE.search(raw):
        return None
    parts = [p.strip() for p in _QUICK_AV_SPLIT_RE.split(raw) if p.strip()]
    if not (2 <= len(parts) <= 4):
        return None

    plans: list[tuple[str, object]] = []
    for part in parts:
        mplan = _quick_media_plan(part, cfg)
        if mplan is not None:
            plans.append(("media", mplan))
            continue
        vplan = _parse_quick_volume(part)
        if vplan is not None:
            plans.append(("volume", vplan))
            continue
        return None

    ask_text: str | None = None
    errors: list[str] = []
    for kind, plan in plans:
        if kind == "media":
            assert isinstance(plan, dict)
            if plan.get("ask"):
                _PENDING_MEDIA_ACTION = str(plan["action"])
                ask_text = "Музыку или видео сэр?"
                continue
            out = _quick_media_execute(
                str(plan["action"]), str(plan["target"]), cfg)
            if out != "Есть!":
                errors.append(out)
        else:
            assert isinstance(plan, tuple)
            out = _apply_quick_volume_plan(plan)  # type: ignore[arg-type]
            if out != "Есть!":
                errors.append(out)
    # Даже если одна часть не удалась (например, нет плеера), остальные
    # всё равно выполнены — «продолжи и тише» не теряет громкость.
    if ask_text is not None:
        return ask_text
    if errors:
        return errors[0]
    return "Есть!"


def _group_words_stream(events, cfg, text_queue, result_box, tm=None):
    """Фоновый читатель LLM: режет поток на целые предложения.

    Предложение уходит в озвучку сразу, как только появилась точка, «!»,
    «?» или «…». Совсем длинная фраза без знаков режется около 150 знаков,
    чтобы не ждать конца абзаца. Финальный None — конец текста.
    result_box заполняется финальными данными ответа.
    """
    word_pending: list[str] = []
    partial = ""
    emitted_any = False
    try:
        for ev in events:
            if FORCE_INTERRUPT.is_set():
                break
            if ev.get("type") == "text":
                delta = ev.get("delta") or ""
                result_box.setdefault("answer_parts", []).append(delta)
                buf = partial + delta
                raw = buf.split(" ")
                if not buf.endswith(" ") and raw:
                    partial_word = raw.pop()
                    complete = [w for w in raw if w]
                else:
                    partial_word = ""
                    complete = [w for w in raw if w]
                pending = list(word_pending)
                for word in complete:
                    pending.append(word)
                    sentence_end = word.rstrip().endswith(
                        (".", "!", "?", "…"))
                    acc = " ".join(pending)
                    # Обычно эмитим целое предложение, либо кусок ~150 зн.
                    # Но первый кусок режем раньше — после 7 слов/55 зн.,
                    # чтобы TTS начал говорить, не дожидаясь конца фразы.
                    too_long = len(acc) >= 150
                    first_ready = (not emitted_any
                                   and (len(pending) >= 7 or len(acc) >= 55))
                    if pending and (sentence_end or too_long or first_ready):
                        grp = _speech_sir(acc.strip())
                        if grp and _has_speech_content(grp):
                            now = time.monotonic()
                            text_queue.put(grp)
                            emitted_any = True
                            try:
                                RECENT_SPEECH.append((now, _norm_utt(grp)))
                            except Exception:     # noqa: BLE001
                                pass
                        pending = []
                word_pending = pending
                partial = partial_word
            elif ev.get("type") == "thinking":
                tdelta = ev.get("delta") or ""
                result_box.setdefault("thinking_parts", []).append(tdelta)
                progress_update(thinking_delta=tdelta)
            elif ev.get("type") == "done":
                result_box["answer"] = ev.get("answer") or ""
                result_box["thinking"] = ev.get("thinking") or ""
                result_box["metrics"] = ev.get("metrics")
                result_box["calls"] = ev.get("calls") or []
        final_words = list(word_pending)
        if partial.strip():
            final_words.append(partial.strip())
        if final_words:
            group = _speech_sir(" ".join(final_words).strip())
            if group and _has_speech_content(group):
                now = time.monotonic()
                text_queue.put(group)
                try:
                    RECENT_SPEECH.append((now, _norm_utt(group)))
                except Exception:                 # noqa: BLE001
                    pass
    except Exception as e:                       # noqa: BLE001
        result_box["error"] = e
        logerr(f"[STREAM] ошибка чтения потока LLM: {e}")
    finally:
        text_queue.put(None)


def _record_llm_metrics(cfg, metrics: dict | None) -> None:
    if not metrics:
        return
    first = metrics.get("first_token")
    if first is not None:
        try:
            _diag_metric("llm_first_token_ms", float(first) * 1000.0, cfg,
                         {"took": metrics.get("took"),
                          "chars": metrics.get("chars")})
        except (TypeError, ValueError):
            pass
    took = metrics.get("took")
    if took is not None:
        try:
            _diag_metric("llm_total_ms", float(took) * 1000.0, cfg)
        except (TypeError, ValueError):
            pass


def _stream_llm_and_speak(history: list[dict], cfg, tm=None, speak: bool = True,
                          tools=None):
    """LLM streaming + TTS-pipeline целыми предложениями.

    Синтез следующего предложения идёт в фоне, пока играет предыдущее.
    Возвращает (answer, thinking, metrics, tool_calls).
    """
    cfg._last_stream_error = None
    events = ask_llm_stream(history, cfg, tools=tools)

    if not speak:
        answer = thinking = ""
        metrics = None
        calls = []
        try:
            for ev in events:
                if FORCE_INTERRUPT.is_set():
                    break
                if ev.get("type") == "text":
                    answer += ev.get("delta") or ""
                elif ev.get("type") == "thinking":
                    tdelta = ev.get("delta") or ""
                    thinking += tdelta
                    progress_update(thinking_delta=tdelta)
                elif ev.get("type") == "done":
                    answer = ev.get("answer") or answer
                    thinking = ev.get("thinking") or thinking
                    metrics = ev.get("metrics")
                    calls = ev.get("calls") or []
        except Exception as e:                       # noqa: BLE001
            cfg._last_stream_error = e
            _record_stream_error(cfg, e)
            logerr(f"[STREAM] ошибка чтения потока LLM: {e}")
        _record_llm_metrics(cfg, metrics)
        return (answer or "").strip(), (thinking or "").strip(), (metrics or {}), calls

    import queue as _q
    if FORCE_INTERRUPT.is_set():
        state_set("listening")
        return "", "", {}, []
    _start_voice_barge(cfg)
    MIC_GATE.set()
    text_queue = _q.Queue()
    ready_queue = _q.Queue()
    result_box: dict = {"answer_parts": [], "thinking_parts": []}
    made: list[str] = []
    chain = list(cfg.tts_chain)
    chain_idx = [0]
    lively = bool(getattr(cfg, "lively", False))
    rate, pitch = lively_params(cfg) if lively else ("+0%", "+0Hz")
    try:
        deadline_base = float(getattr(cfg, "tts_deadline", 8.0) or 8.0)
    except (TypeError, ValueError):
        deadline_base = 8.0

    feeder = threading.Thread(
        target=_group_words_stream,
        args=(events, cfg, text_queue, result_box, tm),
        daemon=True, name="jarvis-stream-feeder")
    feeder.start()

    def synth() -> None:
        group_no = 0
        while True:
            if FORCE_INTERRUPT.is_set():
                ready_queue.put(None)
                break
            group = text_queue.get()
            if group is None:
                ready_queue.put(None)
                break
            if FORCE_INTERRUPT.is_set():
                ready_queue.put(None)
                break
            fd, p = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            made.append(p)
            err = None
            n = 0
            # первый кусок — поменьше таймаут, дальше — полный
            d = (min(deadline_base, 6.0) if group_no == 0
                 else deadline_base)
            while chain_idx[0] < len(chain):
                eng = chain[chain_idx[0]]
                try:
                    # silero-голос главнее движка (как в _render_chunk)
                    if eng == "sil" or str(getattr(cfg, "piper_voice", "") or "").startswith("sil"):
                        n = tts_mod.render_silero(
                            group, cfg.piper_voice, rate, path=p,
                            deadline=d)
                    elif eng == "piper":
                        if not tts_mod.piper_available(cfg.piper_voice):
                            raise RuntimeError(
                                f"модель Piper «{cfg.piper_voice}» не скачана")
                        n = tts_mod.render_piper(
                            group, cfg.piper_voice, rate, path=p,
                            deadline=d)
                    elif eng == "edge":
                        n = tts_mod.render_edge(
                            group, cfg.voice, rate, pitch, "+0%", p,
                            deadline=d)
                    else:
                        lang = (getattr(cfg, "lang_tts", "ru") or "ru").split("-")[0].split("_")[0].lower()
                        n = tts_mod.render_gtts(group, lang, p, deadline=d)
                    err = None
                    break
                except Exception as e:                  # noqa: BLE001
                    err = e
                    chain_idx[0] += 1
                    if chain_idx[0] < len(chain):
                        log(f"[TTS] {eng} сдался ({e}) — пробую "
                            f"{chain[chain_idx[0]]}")
            if err is None and group_no == 0:
                try:
                    eng_shown = chain[chain_idx[0]] if chain_idx[0] < len(chain) else "sil"
                    if (eng_shown == "piper"
                            and str(getattr(cfg, "piper_voice", "") or "").startswith("sil")):
                        eng_shown = "silero"
                    log(f"[TTS] голос: {eng_shown}")
                except Exception:                     # noqa: BLE001
                    pass
            if err is not None:
                ready_queue.put((group_no, p, 0, err))
            else:
                ready_queue.put((group_no, p, n, None))
            group_no += 1

    synth_thread = threading.Thread(
        target=synth, daemon=True, name="jarvis-stream-synth")
    synth_thread.start()

    played = 0
    first_audio = None
    ducking = False
    t0_all = time.perf_counter()
    try:
        while True:
            if FORCE_INTERRUPT.is_set():
                break
            try:
                item = ready_queue.get(timeout=max(30.0, deadline_base + 5))
            except _q.Empty:
                logerr("[TTS] синтез завис — прекращаю озвучку")
                break
            if FORCE_INTERRUPT.is_set():
                break
            if item is None:
                break
            idx, path, n, err = item
            if err is not None:
                logerr(f"[TTS] кусок {idx + 1}: {err}")
                if idx == 0:
                    logerr("[TTS] не отозвался ни один движок озвучки — "
                           "реплика пропущена")
                    break
                continue
            if first_audio is None:
                first_audio = time.perf_counter() - t0_all
                state_set("speaking", "", "озвучиваю ответ")
                if not ducking:
                    ducking = _duck_begin(cfg)
                _diag_metric("tts_first_audio_ms", first_audio * 1000.0,
                             cfg, {"stream": True})
            if FORCE_INTERRUPT.is_set():
                break
            try:
                tts_mod.play_file(path)
            except Exception as e:                  # noqa: BLE001
                logerr(f"[TTS] ошибка плеера: {e}")
            played += 1
            if FORCE_INTERRUPT.is_set():
                break
        # показать время, если звук был
        if first_audio is not None:
            log(f"[TTS] первый звук через {first_audio:.2f} с, "
                f"сыграно {played} кусков")
    except Exception as e:                       # noqa: BLE001
        logerr(f"Ошибка озвучки: {e}")
    finally:
        # Раз речь уже не играет (main loop вышел), микрофон можно
        # возвращать сразу; синтез/xTTS-поток не должен держать пульт.
        _stop_voice_barge()
        _duck_end(ducking)
        time.sleep(0.15)                        # хвост эха колонок
        MIC_GATE.clear()
        state_set("listening")
        # При перебивании не ждём фоновые потоки: пользователь уже
        # говорит, а синтез/сеть могут ещё висеть.
        join_s = 0.25 if FORCE_INTERRUPT.is_set() else 2
        feeder.join(timeout=join_s)
        synth_thread.join(timeout=join_s)
        for p in made:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:                     # noqa: BLE001
                pass

    answer = result_box.get("answer") or "".join(result_box.get("answer_parts", []))
    answer = (answer or "").strip()
    thinking = result_box.get("thinking") or "".join(result_box.get("thinking_parts", []))
    thinking = (thinking or "").strip()
    metrics = result_box.get("metrics") or {}
    calls = result_box.get("calls") or []
    cfg._last_stream_error = result_box.get("error")
    _record_stream_error(cfg, cfg._last_stream_error)
    _record_llm_metrics(cfg, metrics)
    return answer, thinking, metrics, calls


def _stream_pack_ok(pack, cfg) -> bool:
    answer, _thinking, _metrics, calls = pack
    return bool(answer or calls or not getattr(cfg, "_last_stream_error", None))


def _stream_llm_turn(history: list[dict], cfg, tm=None, speak: bool = True,
                     tools=None):
    """Один ход LLM с коротким повтором/резервом при обрыве связи.

    OpenRouter иногда отвечает 5-15 секунд, а потом рвёт TLS. Вместо
    повторного ожидания того же провайдера сразу пробуем прямой Groq;
    его gpt-oss-20b поддерживает tool-calls. Через 5 минут возвращаемся
    к выбранному OpenRouter, чтобы не залипнуть на резерве навсегда.
    """
    fallback = _groq_fallback_cfg(cfg)
    tried_fallback = False
    if fallback is not None and _llm_fallback_active():
        tried_fallback = True
        log("[LLM] OpenRouter недавно сбоил — использую резервный Groq")
        pack = _stream_llm_and_speak(history, fallback, tm, speak, tools=tools)
        _merge_llm_errors(cfg, fallback)
        if _stream_pack_ok(pack, fallback):
            return pack
        logerr("[LLM] резервный Groq не ответил "
               f"({getattr(fallback, '_last_stream_error', None)}) — "
               "пробую OpenRouter")
        _clear_llm_fallback()
    pack = _stream_llm_and_speak(history, cfg, tm, speak, tools=tools)
    if _stream_pack_ok(pack, cfg):
        _clear_llm_fallback()
        return pack
    err = getattr(cfg, "_last_stream_error", None)
    logerr(f"[LLM] сбой связи ({err})")
    if fallback is not None and not tried_fallback:
        _mark_llm_fallback()
        logerr(f"[LLM] переключаюсь на резервный Groq "
               f"({fallback.groq_model})")
        pack = _stream_llm_and_speak(history, fallback, tm, speak,
                                     tools=tools)
        _merge_llm_errors(cfg, fallback)
        if _stream_pack_ok(pack, fallback):
            return pack
        logerr("[LLM] резервный Groq тоже не ответил "
               f"({getattr(fallback, '_last_stream_error', None)})")
        _clear_llm_fallback()
        return pack
    if fallback is None:
        cfg._last_stream_error = None
        logerr("[LLM] повторяю запрос")
        return _stream_llm_and_speak(history, cfg, tm, speak, tools=tools)
    return pack


# --- Выбор инструментов -----------------------------------------------------
# Схема инструментов занимает ~3k токенов. Для простого разговора она не
# нужна и заметно удлиняет первый токен (на CPU-машине это особенно ценно).
# Это не обход модели: решение «нужен ли инструмент» остаётся за ней, мы лишь
# не подсовываем ей каталог действий в заведомо бытовой реплике.
_TOOL_HINTS = (
    "открой", "закрой", "открыть", "закрыть", "запусти", "запустить",
    "выполни", "выполнить",
    "выключи", "включи", "переключи", "сверни", "разверни", "перейди",
    "перемести", "громкость", "громче", "тише", "звук", "яркость",
    "ярче", "темнее", "скриншот", "снимок", "сфотограф", "экран",
    "файл", "папк", "каталог", "найди", "поиск", "ищи", "скачай",
    "загрузи", "установи", "удали", "создай", "переименуй", "скопируй",
    "время", "который час", "сколько времени", "дата", "какой день",
    "погода", "температура", "прогноз", "курс", "новости", "батаре",
    "заряд", "процессор", "память", "озу", "диск", "сеть", "интернет",
    "музык", "видео", "трек", "плейлист", "пауза", "продолжи",
    "таймер", "будильник", "напомни", "напоминание", "напоминания",
    "запомни", "забудь", "что ты знаешь", "обо мне", "памят",
    "рабочий стол", "workspace", "окно", "браузер", "терминал",
    "приложен", "статус", "проверь", "посмотри", "сделай", "покажи",
    "ярлык", "настрой", "систем", "команд", "заблокируй", "перезагруз",
    "сверни", "разбуди", "позвони", "сообщение", "почт",
    "брифинг", "сводк", "утренн", "вечерн", "доброе утро",
    "с чего начать", "что важного", "что нового", "календар", "расписан",
    "буфер", "скопировал", "скопировала", "встави", "переведи",
    "заставь", "агент",
    "ошибк", "график", "документ", "заметк", "rag",
    "что я писал", "что я писала", "писал про", "писала про",
)

_CHAT_HINTS = (
    "привет", "здравствуй", "добрый день", "добрый вечер", "как дела",
    "как ты", "кто ты", "что ты умеешь", "расскажи", "объясни", "почему",
    "что такое", "как работает", "как думаешь", "твое мнение",
    "твоё мнение", "шутка", "анекдот", "спасибо", "пока", "до свидания",
    "любишь", "нравится", "скучно", "поговори", "поддержи", "совет",
    "идея", "стих", "историю", "подскажи", "помоги", "здорово",
)

_QUESTION_STARTS = (
    "как ", "что ", "кто ", "где ", "когда ", "почему ", "зачем ",
    "сколько ", "какой ", "какая ", "какие ", "каких ", "чей ", "чья ",
    "расскажи", "объясни", "подскажи",
)

# Реплики про внешние сервисы (MCP): даже вопрос «что в Discord?» должен
# получить схему инструментов, иначе модель не увидит подключённые сервисы.
_MCP_HINTS = (
    "mcp", "discord", "telegram", "телеграм", "gmail", "гмейл",
    "ютуб", "youtube", "github", "гитхаб", "календар", "dropbox",
    "пространств", "twitch", "твич", "spotify", "спотифай",
    "сообщен", "канал", "сервер", "участник", "подписк",
    "агент", "codex", "кодекс", "claude", "клод", "opencode", "опенкод",
    "gemini", "джемини", "дипсик", "deepseek", "ai agents",
    "режим разрешен", "режим", "разреши", "разрешени", "разрешать",
    "разрешение", "подтвержден", "подтверждён", "без удаления",
    "с подтверждением", "с вопросом", "запрети", "запрет",
    "разреши всё", "разреши все", "разрешать всё", "разрешать все",
)

# Результат этих инструментов уже является ответом на вопрос. После него
# незачем снова присылать модели 3k токенов схемы — она может сразу
# сформулировать фразу. Для действий (run_bash/open_app/...) схему оставляем:
# там часто нужен ещё один шаг.
_TERMINAL_TOOLS = {
    "get_time", "get_weather", "system_status", "list_apps",
    "read_file", "web_search", "timer", "briefing", "screen",
    "clipboard", "search_docs", "remember", "forget",
}


def _tool_result_answer(name: str, result: str) -> str:
    """Ответ из данных инструмента, если финальный LLM недоступен."""
    text = str(result or "").strip()
    if not text:
        return ""
    if name == "web_search":
        if text.startswith("Официальная страница поиска"):
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            if len(lines) >= 2:
                return f"{lines[0]} {lines[1]}"
        text = re.sub(r"^Результаты веб-поиска[^\n]*:\s*", "", text)
        text = re.sub(r"\s+Скажи пользователю.*$", "", text,
                      flags=re.I | re.S)
        text = re.sub(r"\s+Не выдумывай.*$", "", text,
                      flags=re.I | re.S)
        return _truncate(text, 700)
    if name in _TERMINAL_TOOLS:
        return _truncate(text, 700)
    return ""


def _needs_tools(text: str) -> bool:
    """Нужен ли этой реплике каталог инструментов.

    Явные команды/системные темы -> True. Бытовой разговор и вопросы
    «что/как/почему» -> False: модель ответит сама, а схема инструментов
    не будет тормозить первый токен. Незнакомую короткую реплику считаем
    командой, чтобы не потерять действие из-за отсутствия ключевого слова.
    """
    low = (text or "").lower().replace("ё", "е").strip()
    if not low:
        return False
    if any(h in low for h in _TOOL_HINTS):
        return True
    if any(h in low for h in _MCP_HINTS):
        return True
    if any(h in low for h in _CHAT_HINTS):
        return False
    if low.startswith(_QUESTION_STARTS):
        return False
    return True


def _respond_impl(text: str, history: list[dict], cfg, speak: bool,
                  tm: Timer | None = None) -> int:
    _refresh_live_cfg_prompt(history, cfg)
    _refresh_user_profile_prompt(history, cfg)
    state_set("thinking", text, "думаю над ответом")
    progress_update(phase="thinking", activity="думаю над ответом",
                    tool="", tool_args="", force=True)

    # «Что ты обо мне знаешь» и «забудь это» обрабатываем локально: это
    # быстрее LLM, не отправляет содержимое памяти в облако и работает даже
    # при недоступной модели. «Забудь это» использует top-k, который был
    # подставлен в предыдущем ответе.
    local_memory = _memory_voice_answer(text, cfg)
    if local_memory is not None:
        answer = _speech_sir(local_memory)
        history.append({"role": "user", "content": text})
        if cfg.no_history:
            history[:] = [history[0], history[-1]]
        else:
            history[:] = history[:1] + history[1:][-(cfg.history * 2):]
        history.append({"role": "assistant", "content": answer})
        _refresh_memory_after_local(history, cfg)
        log(f"Ассистент: {answer}")
        _record_memory_message(cfg, "user", text)
        _record_memory_message(cfg, "assistant", answer)
        _maybe_summarize_memory(cfg)
        spoken = for_speech(answer)
        if speak and spoken:
            speak_answer(spoken, cfg, tm)
        if speak:
            state_set("listening")
        return 0

    history.append({"role": "user", "content": text})
    _record_memory_message(cfg, "user", text)
    if cfg.no_history:
        # каждый вопрос без контекста: оставляем system + текущий user
        history[:] = [history[0], history[-1]]
    else:
        # system не трогаем, хвост берём без него — иначе дубли.
        # В хвосте может быть служебная заметка о восстановленном контексте;
        # она допустима, но не должна вытеснять system.
        history[:] = history[:1] + history[1:][-(cfg.history * 2):]

    # «Продолжи» и «тише» — настолько частые короткие команды, что модель
    # иногда принимает их за просьбу продолжить объяснение или уточняет
    # приложение. Для точной короткой формы выполняем действие сразу, не
    # тратя раунд LLM. Посторонние слова не перехватываем.
    # Пользовательские команды из редактора Astra: фраза-триггер
    # выполняется локально и до LLM — работает офлайн и без ключей.
    quick = _quick_user_command_answer(text, cfg)
    if quick is None:
        quick = _quick_dance_answer(text, cfg)
    if quick is None:
        quick = _quick_media_answer(text, cfg)
    if quick is None:
        quick = _quick_volume_answer(text, cfg)
    if quick is None:
        quick = _quick_compound_av_answer(text, cfg)
    if quick is None:
        quick = _quick_open_url_answer(text, cfg)
    if quick is None:
        quick = _quick_reopen_answer(text, cfg)
    if quick is None:
        quick = _quick_shop_answer(text, cfg)
    if quick is None:
        quick = _quick_presence_answer(text, cfg)
    if quick is None:
        quick = _quick_timer_answer(text, cfg)
    if quick is not None:
        answer = _speech_sir(quick)
        history.append({"role": "assistant", "content": answer})
        log(f"Ассистент: {answer}")
        _record_memory_message(cfg, "assistant", answer)
        _maybe_summarize_memory(cfg)
        spoken = for_speech(answer)
        try:
            if speak and spoken:
                speak_answer(spoken, cfg, tm)
        finally:
            _run_pending_dance()
        if speak:
            state_set("listening")
        return 0

    # Память подмешиваем только к содержательной реплике. Короткие команды
    # «тише/стоп/продолжи» уже обработаны выше и не должны менять указатель
    # «забудь это» на случайную запись.
    _memory_update_prompt(history, cfg, text, text_mode=not speak)
    use_tools = bool(cfg.tools and _needs_tools(text))
    screen_prefilled = False
    screen_data = _quick_screen_result(text, cfg) if cfg.tools else None
    if screen_data is not None:
        call_id = f"quick-screen-{time.monotonic_ns()}"
        history.append({
            "role": "assistant", "content": "",
            "tool_calls": [{
                "id": call_id, "type": "function",
                "function": {"name": "screen",
                             "arguments": json.dumps(
                                 {"question": text}, ensure_ascii=False)},
            }],
        })
        history.append({"role": "tool", "tool_call_id": call_id,
                        "content": screen_data})
        use_tools = False
        screen_prefilled = True
        log("[QUICK] экран — данные готовы, отвечаю без выбора инструмента")
    elif cfg.tools and not use_tools:
        log("[LLM] бытовой запрос — без схемы инструментов")
    cfg._llm_errors = []
    cfg._last_stream_error = None
    log("Думаю...")
    answer, thinking = "", ""
    said_filler = False
    filler_thread: threading.Thread | None = None
    tool_used = screen_prefilled
    tool_failed = False
    tool_pending = False
    try:
        if not use_tools:
            # инструменты выключены или не нужны — один запрос, без цикла
            answer, thinking, _metrics, _calls = _stream_llm_turn(
                history, cfg, tm, speak, tools=[])
            if tm:
                tm.split("LLM")
        else:
            # цикл инструментов: модель просит выполнить команду -> выполняем ->
            # возвращаем результат в диалог -> модель думает дальше
            mcp_round = _mcp_tools_schema()
            round_tools = TOOLS + mcp_round if mcp_round else TOOLS
            last_call_key: tuple[str, str] | None = None
            last_info_name = ""
            last_info_result = ""
            last_tool_error = ""
            duplicate_only_rounds = 0
            for round_no in range(1, cfg.max_tool_rounds + 1):
                answer, thinking, _metrics, calls = _stream_llm_turn(
                    history, cfg, tm, speak, tools=round_tools)
                if tm and round_no == 1:
                    tm.split("LLM")
                if not calls:
                    break
                state_set("thinking", "Выполняю…", "выполняю инструмент")
                # короткая реплика звучит ПАРАЛЛЕЛЬНО выполнению команды:
                # «проверяю, сэр» больше не задерживает инструменты
                if speak and not said_filler:
                    filler_thread = threading.Thread(
                        target=say_filler, args=(cfg,), daemon=True,
                        name="jarvis-filler")
                    filler_thread.start()
                    said_filler = True
                # ход модели с tool_calls обязан остаться в истории
                history.append({"role": "assistant", "content": answer,
                                "tool_calls": calls})
                called_names: list[str] = []
                round_duplicates = 0
                round_executed = 0
                for call in calls:
                    fn = call.get("function") or {}
                    name = fn.get("name", "?")
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):  # модель иногда отдаёт JSON-строкой
                        try:
                            args = json.loads(args)
                        except Exception:      # noqa: BLE001
                            args = {"_raw": args}
                    log(f"[TOOL] раунд {round_no}: "
                        f"{name}({json.dumps(args, ensure_ascii=False)})")
                    called_names.append(name)
                    call_key = (name, json.dumps(
                        args, ensure_ascii=False, sort_keys=True,
                        default=str))
                    if call_key == last_call_key:
                        # Модель иногда повторяет тот же вызов, игнорируя
                        # успешный результат. Не выполняем действие второй
                        # раз: возвращаем ей отказ и требуем следующий шаг.
                        round_duplicates += 1
                        log(f"[TOOL] повтор {name} отклонён — уже выполнено")
                        result = ("Повторный вызов отклонён: это действие уже "
                                  "выполнено в этом ходе. Не вызывай его снова. "
                                  "Выполни следующий шаг или ответь голосом.")
                    else:
                        round_executed += 1
                        last_call_key = call_key
                        progress_update(
                            phase="tool",
                            activity="выполняю инструмент",
                            tool=name,
                            tool_args=json.dumps(
                                args, ensure_ascii=False, default=str),
                            force=True)
                        result = call_tool(name, args, cfg)
                        if name in _TERMINAL_TOOLS:
                            last_info_name = name
                            last_info_result = str(result)
                        tool_used = True
                        _diag_incr("tool_calls", cfg)
                    low = str(result).strip().lower()
                    if low.startswith(("ждёт подтверждения",
                                       "это действие")):
                        tool_pending = True
                    elif low.startswith(("ошибка", "не удалось", "не выполню",
                                         "команда отклонена", "неизвестный "
                                         "инструмент", "файл не найден",
                                         "не указано", "не нашёл", "нет "
                                         "активного", "ничего не", "не "
                                         "найден", "не найдено",
                                         "не получилось", "невозможно",
                                         "не закрываю", "не вижу hyprland",
                                         "sudo разрешён", "файл с секретами",
                                         "хранилище")):
                        tool_failed = True
                        last_tool_error = str(result)
                        _diag_incr("tool_errors", cfg)
                        _diag_metric(
                            "tool_error", 0.0, cfg,
                            {"tool": name,
                             "error": " ".join(str(result).split())[:220]})
                    history.append({"role": "tool",
                                    "tool_call_id": call.get("id", ""),
                                    "content": result})
                    progress_update(
                        phase="thinking",
                        activity="думаю над результатом",
                        tool="", tool_args="", force=True)
                if calls and round_duplicates and not round_executed:
                    duplicate_only_rounds += 1
                else:
                    duplicate_only_rounds = 0
                if round_tools and called_names and all(
                        n in _TERMINAL_TOOLS for n in called_names):
                    round_tools = []
                    log("[TOOL] данные получены — отвечаю без схемы "
                        "инструментов")
                if duplicate_only_rounds >= 2:
                    log("[TOOL] модель зациклилась на повторах — прошу "
                        "ответ без инструментов")
                    round_tools = []
                    duplicate_only_rounds = 0
                log(f"[TOOL] раунд {round_no} отработал, думаю дальше...")
            else:
                logerr(f"[TOOL] достигнут лимит раундов ({cfg.max_tool_rounds})")
                # модель всё ещё собирает факты, а раунды кончились. Без
                # принудительного финального запроса ответа не было бы вовсе
                history.append({"role": "user", "content":
                                "Сбор данных окончен. Ответь голосом кратко, "
                                "одно-два предложения, по тому, что уже "
                                "собрано. Ничего нового не запрашивай."})
                plain = argparse.Namespace(**vars(cfg))   # копия на один звонок
                plain.tools = False
                answer, thinking, _metrics, _calls = _stream_llm_turn(
                    history, plain, tm, speak, tools=[])
                _merge_llm_errors(cfg, plain)
                history.pop()                            # подсказка была разовой
                if not answer:
                    answer = ("Собрал данные, сэр, но не уложился в лимит "
                              "раундов. Позвольте спросить ещё раз.")
    except Exception as e:                     # noqa: BLE001
        logerr(f"Ошибка LLM ({_llm_provider(cfg)}): {e}")
        detail = jarvis_guard.redact(" ".join(str(e).split()))
        if len(detail) > 300:
            detail = detail[:300].rstrip() + "…"
        if not (answer or "").strip():
            detail_answer = _llm_error_answer(cfg)
            if not detail_answer:
                detail_answer = (f"Ошибка выполнения: {detail}."
                                 if detail else "Ошибка выполнения без текста.")
            if speak:
                logerr("Ошибка при голосовом ответе — озвучиваю фразу "
                       "для активной личности.")
                answer = _voice_error_phrase(cfg)
            else:
                answer = detail_answer

    if FORCE_INTERRUPT.is_set():
        # Пользователь кликнул по орбу или сказал «стоп» во время ответа.
        # Не озвучиваем остаток и не подставляем «неполадку»: follow_up
        # сразу откроет микрофон без имени. Ответ всё же сохраняем в
        # истории и транскрипте — иначе пульт теряет реплику диалога.
        interrupted = _speech_sir(
            _plain_chat_text(answer or "") if not speak else (answer or "")
        ).strip()
        history[:] = [m for m in history
                      if m.get("role") != "tool" and not m.get("tool_calls")]
        if interrupted:
            history.append({"role": "assistant", "content": interrupted})
            _record_memory_message(cfg, "assistant", interrupted)
            log(f"Ассистент (перебит): {interrupted}")
        log("[PULT] ответ перебит — слушаю без имени")
        state_set("listening")
        return 0

    if tm:
        tm.split("LLM")

    _had_streamed_answer = bool((answer or "").strip())
    server_error = _llm_error_answer(cfg)

    if not answer:
        # В голосовом режиме HTTP-код и английский текст сервера вслух
        # бессмысленны: говорим короткую фразу в стиле активной личности.
        # В текстовом чате, наоборот, показываем точный ответ сервера.
        if server_error:
            if speak:
                logerr("Модель недоступна — озвучиваю фразу об ошибке "
                       "для активной личности.")
                logerr(f"[LLM] голосовая ошибка: {server_error}")
                answer = _voice_error_phrase(cfg)
            else:
                logerr("Модель не вернула ответ — показываю ответ сервера.")
                answer = server_error
        # У reasoning-моделей (beam:cloud) thinking иногда съедает весь
        # num_predict, но после УСПЕШНОГО инструмента пустой текст — это не
        # повод извиняться: действие уже выполнено. Подставляем честное
        # короткое подтверждение вместо ложной «неполадки».
        elif screen_prefilled:
            logerr("Модель не вернула текст после данных экрана — "
                   "подставляю сообщение.")
            answer = "Данные с экрана получил, но не смог сформулировать ответ сэр."
        elif tool_used:
            if tool_pending:
                logerr("Модель не вернула текст после запроса подтверждения "
                       "— подставляю вопрос.")
                answer = "Нужно Ваше подтверждение сэр."
            elif tool_failed:
                tool_error = " ".join(str(last_tool_error or "").split())
                if tool_error:
                    logerr("Модель не вернула текст после инструмента — "
                           "показываю его ответ.")
                    answer = _truncate(tool_error, 500)
                else:
                    logerr("Модель не вернула текст после инструмента — "
                           "подставляю сообщение об ошибке.")
                    answer = "Не удалось выполнить сэр."
            else:
                fallback = _tool_result_answer(
                    last_info_name, last_info_result)
                if fallback:
                    logerr("Модель не вернула текст после инструмента — "
                           "отдаю данные инструмента без пересказа.")
                    answer = fallback
                else:
                    logerr("Модель не вернула текст после успешного "
                           "инструмента — подставляю «Есть!».")
                    answer = "Есть!"
        else:
            logerr("Модель не вернула ответ (вероятно, урезан лимит "
                   "--max-tokens).")
            answer = ("Кажется, я столкнулся с неполадкой при обработке, сэр. "
                      "Позвольте попробовать ещё раз.")

    if not speak:
        answer = _plain_chat_text(answer)
    answer = _speech_sir(answer)      # «…сэр» без запятой и в тексте, и в логе
    # Внутренние tool-сообщения нужны были только текущему раунду. Если
    # оставить их в истории, каждая следующая реплика несёт лишние тысячи
    # токенов и первый токен приходит позже. Оставляем суть: user/assistant.
    history[:] = [m for m in history
                  if m.get("role") != "tool" and not m.get("tool_calls")]
    history.append({"role": "assistant", "content": answer})
    _record_memory_message(cfg, "assistant", answer)
    _maybe_summarize_memory(cfg)
    log(f"Ассистент: {answer}")
    if cfg.show_thinking and thinking:
        log(f"[thinking] {thinking}")

    if filler_thread is not None:
        # ответ не должен наезжать на «секунду, сэр»; сама команда уже
        # выполнена параллельно, здесь ждём только остаток реплики
        filler_thread.join()
    spoken = for_speech(answer)
    # ответ уже озвучен стримом (если он был); здесь — только подстановочные
    # фразы после пустого ответа инструмента
    if speak and spoken and not _had_streamed_answer:
        speak_answer(spoken, cfg, tm)
    if speak:
        state_set("listening")
    return 0


_TURN_LOCK = threading.Lock()


def _respond(text: str, history: list[dict], cfg, speak: bool,
             tm: Timer | None = None) -> int:
    """Обёртка _respond_impl: замер полного хода для диагностики."""
    # Один ход за раз: голосовая петля и текстовый мост (Astra) не должны
    # влезать в историю одновременно.
    with _TURN_LOCK:
        t0 = time.perf_counter()
        try:
            return _respond_impl(text, history, cfg, speak, tm)
        finally:
            try:
                _diag_metric("turn_total_ms",
                             (time.perf_counter() - t0) * 1000.0, cfg,
                             {"speak": bool(speak)})
            except Exception:                    # noqa: BLE001
                pass


# --- CLI --------------------------------------------------------------------
def list_devices() -> None:
    print(sd.query_devices())
    print(f"По умолчанию вход: {sd.query_devices(kind='input')['name']}")


def main() -> int:
    p = argparse.ArgumentParser(
        description="Голосовой ассистент: микрофон -> whisper -> LLM -> TTS")
    p.add_argument("--device", help="Индекс или подстрока имени микрофона")
    p.add_argument("--rate", type=int, help="Частота записи (по умолчанию — у устройства)")
    p.add_argument("--lang", default="ru", help="Язык распознавания: ru, en, auto")
    p.add_argument("--stt-engine", choices=("whisper", "google"),
                   default=None,
                   help="Распознаватель команд: whisper (локально) или "
                        "google (Google Cloud Speech-to-Text); без флага "
                        "берётся из профиля ~/.jarvis_gui.json")
    p.add_argument("--stt-model", default="small",
                   help="Модель whisper: tiny/base/small/medium (по умолчанию small)")
    p.add_argument("--stt-fast-model", default="small",
                   help="Быстрый первый проход команды (small); при "
                        "неуверенности transcribe повторит основной моделью; "
                        "off — сразу основная модель")
    p.add_argument("--threads", type=int, default=6,
                   help="Потоки whisper (на этом CPU 6 заметно быстрее 8: "
                        "не упираемся в SMT-конкуренцию)")
    p.add_argument("--llm-provider",
                   choices=("ollama", "ollama_local", "lmstudio",
                            "groq", "openrouter"),
                   default=os.environ.get("JARVIS_LLM_PROVIDER", "ollama"),
                   help="Провайдер LLM: ollama (облако), ollama_local "
                        "(локально), lmstudio, groq или openrouter")
    p.add_argument("--ollama-model", default=OLLAMA_MODEL)
    p.add_argument("--ollama-base-url", default=OLLAMA_LOCAL_BASE_URL,
                   help="Базовый URL локальной Ollama")
    p.add_argument("--ollama-num-ctx", type=int, default=16384,
                   help="Контекст Ollama в токенах (по умолчанию 16384; "
                        "0 — оставить серверный, обычно 4096)")
    p.add_argument("--groq-model", default=GROQ_MODEL,
                   help="Модель Groq/LM Studio/OpenRouter")
    p.add_argument("--lmstudio-base-url", default=LMSTUDIO_BASE_URL,
                   help="Базовый URL LM Studio (OpenAI-совместимый)")
    p.add_argument("--api-key", default=API_KEY,
                   help="Ключ Ollama Cloud (локальной Ollama не нужен)")
    p.add_argument("--groq-api-key", default=GROQ_API_KEY,
                   help="Ключ Groq (или GROQ_API_KEY / groq_api_key в секретах)")
    p.add_argument("--groq-base-url", default=GROQ_BASE_URL,
                   help="Базовый URL OpenAI-совместимого Groq API")
    p.add_argument("--temperature", type=float, default=0.7)
    p.add_argument("--max-tokens", type=int, default=1200,
                   help="Максимум токенов ответа. У reasoning-моделей часть "
                        "уходит на thinking — при нехватке текст обрезается")
    p.add_argument("--timeout", type=int, default=180, help="Таймаут Ollama, с")
    p.add_argument("--no-persona", action="store_true",
                   help="Отключить характер ассистента, отвечать нейтрально")
    p.add_argument("--system", default=None,
                   help="Свой системный промпт (перекрывает встроенный)")
    p.add_argument("--history", type=int, default=10, help="Сколько реплик помнить")
    p.add_argument("--no-history", action="store_true", help="Каждый вопрос без контекста")
    p.add_argument("--voice", default="ru-RU-DmitryNeural", help="Голос edge-tts")
    p.add_argument("--piper-voice", default="sil-baya",
                   help="Голос. Piper: ru (Дмитрий), ru-ruslan, ru-denis, "
                        "ru-irina (женский), en, de. Silero (34 русских): "
                        "sil, sil-xenia, sil-kseniya, sil-eugene, sil-aidar, "
                        "sil-baya + 29 голосов cis: sil-oksana, sil-igor, "
                        "sil-vika, sil-zinaida, sil-alexandr, sil-ekaterina… "
                        "Незнакомое имя сокращается до языка; русские имена "
                        " («ксения», «оксана», «игорь») тоже работают")
    p.add_argument("--wake", default="Астра",
                   help="Слова-обращения через запятую, на которые реагирует "
                        "ассистент (регистр и написание не важны)")
    p.add_argument("--wake-gender", choices=("male", "female"),
                   default="male",
                   help="Грамматический род имени ассистента для промпта: "
                        "male или female")
    p.add_argument("--no-wake", action="store_true",
                   help="Реагировать на любую речь, без обращения по имени")
    p.add_argument("--no-kws", action="store_true",
                   help="Не дежурить на слово офлайн-детектором Vosk: "
                        "распознавать всю речь и отбрасывать чужую после")
    p.add_argument("--no-aec", action="store_true",
                   help="Не вычитать из микрофона звук динамиков через "
                        "PipeWire echo-cancel (AEC)")
    p.add_argument("--no-greeting", action="store_true",
                   help="Не здороваться автоматически при запуске и после "
                        "30-минутной паузы")
    p.add_argument("--kws-strict", choices=("soft", "strict", "off"),
                   default="soft",
                   help="Проверка имени после Vosk: soft — имя или живая "
                        "речь, strict — только whisper, off — без проверки")
    p.add_argument("--no-stt-context", action="store_true",
                   help="Не подмешивать в распознавание команды названия "
                        "открытых окон, приложений и недавних файлов")
    p.add_argument("--wake-fast-model", default="base",
                   help="Первый быстрый проход проверки имени в soft-режиме "
                        "(по умолчанию base; small — точнее, но медленнее; "
                        "off — сразу использовать wake-stt-model)")
    p.add_argument("--wake-stt-model", default="small",
                   help="Запасная модель для точного добора имени после Vosk "
                        "(по умолчанию small; используется, если свободный "
                        "Vosk и быстрый проход не уверены)")
    p.add_argument("--wake-model", default="",
                   help="Экспериментальный бинарный детектор имени: каталог "
                        "с model.json/weights.npz. Пока не задан, работает "
                        "прежний каскад Vosk + whisper")
    p.add_argument("--lang-tts", default="ru", help="Язык голоса (для выбора голоса по умолчанию)")
    p.add_argument("--rate-tts", default="+0%", help="Скорость речи, напр. +10%%")
    p.add_argument("--silence", type=float, default=0.5,
                   help="Сколько секунд тишины считать концом фразы")
    p.add_argument("--vad-silence", type=float, default=0.4,
                   help="Сколько секунд тишины по Silero считать концом")
    p.add_argument("--min-speech", type=float, default=0.4,
                   help="Минимум секунд речи, чтобы не реагировать на шум")
    p.add_argument("--max-record", type=float, default=20.0,
                   help="Максимум длины реплики, с")
    p.add_argument("--max-wait", type=float, default=0,
                   help="Сколько ждать речи до перерыва, с (0 = бесконечно)")
    p.add_argument("--follow-wait", type=float, default=5.0,
                   help="Сколько секунд после ответа ждать продолжение без "
                        "имени (0 = не ждать, как только услышит имя)")
    p.add_argument("--no-metrics", action="store_true",
                   help="Не писать локальные метрики и транскрипт для пульта")
    p.add_argument("--no-duck", action="store_true",
                   help="Не приглушать музыку/видео во время ответа")
    p.add_argument("--duck-level", type=int, default=30,
                   help="Громкость чужих потоков во время речи, %% (по умолчанию 30)")
    p.add_argument("--no-barge", action="store_true",
                   help="Не слушать голосовое «стоп» во время ответа")
    p.add_argument("--margin", type=float, default=9.0,
                   help="На сколько дБ речь должна быть громче фона")
    p.add_argument("--start-s", type=float, default=0.09,
                   help="Сколько секунд подряд громкого звука, чтобы считать началом речи")
    p.add_argument("--preroll", type=float, default=0.5,
                   help="Сколько аудио сохранять перед началом речи, с")
    p.add_argument("--calibrate", type=float, default=0.5, help="Замер шума, с")
    p.add_argument("--block-ms", type=float, default=40.0,
                   help="Размер аудиоблока, мс. Больше — меньше шанс на "
                        "input overflow при просадках CPU, но грубее VAD")
    p.add_argument("--file", help="Распознать файл вместо микрофона (для проверки)")
    p.add_argument("--once", action="store_true", help="Один цикл и выход")
    p.add_argument("--show-vad", action="store_true", help="Показывать решения VAD")
    p.add_argument("--show-thinking", action="store_true", help="Показывать thinking модели")
    p.add_argument("--no-tools", action="store_true",
                   help="Отключить выполнение команд (bash/файлы/время)")
    p.add_argument("--switch-url-workspace", dest="switch_url_workspace",
                   action="store_true", default=None,
                   help="Переходить на рабочий стол, где открылась ссылка "
                        "(по умолчанию — из настроек ~/.jarvis_gui.json)")
    p.add_argument("--no-switch-url-workspace", dest="switch_url_workspace",
                   action="store_false", default=None,
                   help="Не переключать рабочий стол после открытия ссылки")
    p.add_argument("--media-default", choices=("music", "video", "ask"),
                   default=None,
                   help="Что делать, если в медиа-команде не сказано «музыка» "
                        "или «видео»: music — музыку, video — видео, ask — "
                        "спросить. По умолчанию — из ~/.jarvis_gui.json")
    p.add_argument("--exec-timeout", type=float, default=25.0,
                   help="Таймаут одной bash-команды, с")
    p.add_argument("--exec-out-limit", type=int, default=2000,
                   help="Максимум символов вывода команды, уходит модели")
    p.add_argument("--max-tool-rounds", type=int, default=5,
                   help="Сколько раундов вызовов инструментов за один ответ")
    p.add_argument("--memory", default=str(MEMORY_FILE),
                   help="Старый текстовый файл памяти; импортируется в SQLite "
                        "и служит человекочитаемым зеркалом")
    p.add_argument("--memory-db", default=None,
                   help="SQLite-база структурированной памяти (по умолчанию "
                        "рядом с --memory или ~/.jarvis_memory.sqlite)")
    p.add_argument("--no-memory", action="store_true",
                   help="Не читать и не писать долговременную память")
    p.add_argument("--no-filler", action="store_true",
                   help="Не говорить «секунду, сэр» перед выполнением команды")
    p.add_argument("--no-lively", action="store_true",
                   help="Ровный темп и тон без живого разброса")
    p.add_argument("--fast", action="store_true",
                   help="Скорость важнее точности: whisper base, beam=1, "
                        "без VAD внутри whisper, речь на +15%% быстрее")
    p.add_argument("--beam", type=int, default=5, help="Beam size распознавания")
    p.add_argument("--tts-deadline", type=float, default=15.0,
                   help="Сколько секунд синтезировать один кусок ответа, прежде "
                        "чем сдаться (edge-tts отваливается волнами)")
    p.add_argument("--tts-gap", type=float, default=0.30,
                   help="Минимальная пауза между кусками ответа, с: свежий "
                        "локальный движок играет кусы в стык, а это звучит "
                        "спотыкаясь; 0 — играть в стык")
    p.add_argument("--no-tts-fallback", action="store_true",
                   help="Не переключаться на запасные движки, если основной "
                        "не отвечает")
    p.add_argument("--engine", default="piper,sil,edge,gtts",
                   help="Движок речи и запасные через запятую. По умолчанию "
                        "«piper,sil,edge,gtts»: локальный piper, затем "
                        "локальный silero, затем облачный edge и gtts. "
                        "Доступны: piper (офлайн), sil (офлайн silero: 34 "
                        "русских голоса), edge, gtts")
    p.add_argument("--no-stt-vad", action="store_true",
                   help="Отключить VAD внутри whisper (мы уже режем тишину сами)")
    p.add_argument("--list-devices", action="store_true", help="Список микрофонов")
    p.add_argument("--doctor", action="store_true",
                   help="Проверить модели, микрофон, голос и место на диске")
    p.add_argument("--log-file", help="Дописывать лог в файл (с теми же метками)")
    args = p.parse_args()
    try:
        signal.signal(signal.SIGTERM, _sigterm_aec)
        signal.signal(signal.SIGHUP, _sigterm_aec)
    except (ValueError, OSError):
        pass
    # Явный флаг --switch-url-workspace/--no-... фиксирует поведение; без
    # флага open_url читает переключатель из профиля на лету (чтобы он
    # действовал сразу после сохранения в настройках, без перезапуска).
    args._switch_url_workspace_override = args.switch_url_workspace
    if args.switch_url_workspace is None:
        args.switch_url_workspace = True
        try:
            prof_ws = json.loads(GUI_PROFILE.read_text(encoding="utf-8"))
            if (isinstance(prof_ws, dict)
                    and "switch_url_workspace" in prof_ws):
                args.switch_url_workspace = bool(
                    prof_ws.get("switch_url_workspace"))
        except Exception:                        # noqa: BLE001
            pass
    if args.stt_engine is None:
        # Прямой запуск voice.py тоже должен уважать выбор в настройках.
        # Явный --stt-engine по-прежнему главнее профиля.
        args.stt_engine = "whisper"
        try:
            prof_stt = json.loads(
                (Path.home() / ".jarvis_gui.json").read_text(encoding="utf-8"))
            if str(prof_stt.get("stt_engine") or "").strip().lower() == "google":
                args.stt_engine = "google"
        except Exception:                        # noqa: BLE001
            pass
    if args.media_default is None:
        args.media_default = "music"
        try:
            prof = json.loads((Path.home() / ".jarvis_gui.json").read_text(
                encoding="utf-8"))
            md = str(prof.get("media_default") or "")
            if md in ("music", "video", "ask"):
                args.media_default = md
        except Exception:                        # noqa: BLE001
            pass
    args.tools = not args.no_tools
    args.aec = not args.no_aec
    args.stt_context = not args.no_stt_context
    args.metrics = not args.no_metrics
    args.duck = not args.no_duck
    args.duck_level = max(1, min(100, int(args.duck_level)))
    args.barge = not args.no_barge
    # цепочка движков речи: основной + запасные. При --no-tts-fallback
    # остаётся только выбранный основной
    chain = [e.strip().lower() for e in args.engine.split(",") if e.strip()]
    known = ("piper", "sil", "edge", "gtts")
    bad = [e for e in chain if e not in known]
    if bad:
        p.error(f"неизвестный движок речи: {', '.join(bad)} "
                f"(доступны: {', '.join(known)})")
    args.tts_chain = chain[:1] if args.no_tts_fallback else chain
    args._tts_chain_default = list(args.tts_chain)
    args._memory_default_path = str(args.memory or MEMORY_FILE)
    args.memory = None if args.no_memory else args.memory
    # слова-обращения: реагируем только на них; пусто = реагировать на всё
    args.wake_words = [] if args.no_wake else [
        w.strip().lower() for w in args.wake.split(",") if w.strip()]
    args.wake_model = (args.wake_model.strip() or None)
    if args.wake_model:
        log(f"[WAKE] выбран бинарный детектор: {args.wake_model}")
    if args.wake_words:
        log(f"[WAKE] реагирую на: {', '.join(args.wake_words)}")
    log(f"[WAKE] род имени: "
        f"{'женский' if args.wake_gender == 'female' else 'мужской'}")
    if tts_mod.resolve_voice(args.piper_voice) is None:
        p.error(f"нет локального голоса «{args.piper_voice}» "
                f"(piper: {', '.join(tts_mod.PIPER_VOICES)}; silero: "
                f"{len(tts_mod.SILERO_SPEAKERS)} голосов, напр. sil-xenia/"
                f"sil-oksana/sil-igor, список: tts.py --voices --engine silero)")
    args.piper_voice = tts_mod.resolve_voice(args.piper_voice)
    args.filler = not args.no_filler
    args.lively = not args.no_lively
    args.stt_vad = not args.no_stt_vad
    # Провайдер LLM: выбор из GUI/CLI. Ключи не печатаем.
    args.llm_provider = str(args.llm_provider or "ollama").strip().lower()
    if args.llm_provider not in ("ollama", "ollama_local", "lmstudio",
                                 "groq", "openrouter"):
        args.llm_provider = "ollama"
    args.groq_model = (str(args.groq_model or GROQ_MODEL).strip()
                       or GROQ_MODEL)
    args.groq_api_key = str(args.groq_api_key or "").strip()
    args.groq_base_url = (str(args.groq_base_url or GROQ_BASE_URL).strip()
                          or GROQ_BASE_URL).rstrip("/")
    args.ollama_base_url = (str(getattr(args, "ollama_base_url", "")
                                or OLLAMA_LOCAL_BASE_URL).strip()
                            or OLLAMA_LOCAL_BASE_URL).rstrip("/")
    args.lmstudio_base_url = (str(getattr(args, "lmstudio_base_url", "")
                                  or LMSTUDIO_BASE_URL).strip()
                              or LMSTUDIO_BASE_URL).rstrip("/")
    if args.llm_provider == "openrouter":
        # OpenRouter — тот же OpenAI-совместимый поток, что и Groq.
        # Ключ OpenRouter главнее: у --groq-api-key по умолчанию лежит
        # ключ Groq из секретов, и раньше он уходил на openrouter.ai (401).
        args.groq_base_url = OPENROUTER_BASE_URL
        args.groq_api_key = (os.environ.get("OPENROUTER_API_KEY")
                             or _secret_value("openrouter_api_key")
                             or args.groq_api_key)
        if args.groq_model == GROQ_MODEL:
            args.groq_model = OPENROUTER_MODEL
        # Reasoning-модели (nemotron, deepseek-r1 и т.п.) пишут весь ответ
        # в thinking и при лимите 1200 токенов не оставляют видимого текста.
        if args.max_tokens and args.max_tokens <= 1200:
            args.max_tokens = 4096
    elif args.llm_provider == "ollama_local":
        # Локальная Ollama не требует ключа; адрес по умолчанию 11434.
        args.ollama_base_url = (str(getattr(args, "ollama_base_url", "")
                                    or OLLAMA_LOCAL_BASE_URL).strip()
                                or OLLAMA_LOCAL_BASE_URL).rstrip("/")
        if args.ollama_model == OLLAMA_MODEL:
            args.ollama_model = OLLAMA_LOCAL_MODEL
        args.api_key = ""
    elif args.llm_provider == "lmstudio":
        # LM Studio — OpenAI-совместимый /v1, ключ не нужен.
        args.groq_base_url = (str(getattr(args, "lmstudio_base_url", "")
                                  or LMSTUDIO_BASE_URL).strip()
                              or LMSTUDIO_BASE_URL).rstrip("/")
        args.groq_api_key = ""
        if args.groq_model == GROQ_MODEL:
            args.groq_model = LMSTUDIO_MODEL
    else:
        # Облачная Ollama: --ollama-base-url не должен уводить её на localhost.
        args.ollama_base_url = BASE_URL
    _log_setup(args)               # ЛОГ РАНЬШЕ ВСЕГО ОСТАЛЬНОГО
    if args.llm_provider == "groq":
        log(f"[LLM] провайдер: Groq API, модель {args.groq_model}")
        if not args.groq_api_key:
            logerr("[LLM] нет ключа Groq: задайте GROQ_API_KEY или "
                   "groq_api_key в ~/.jarvis_secrets.json")
    elif args.llm_provider == "openrouter":
        log(f"[LLM] провайдер: OpenRouter, модель {args.groq_model}")
        if not args.groq_api_key:
            logerr("[LLM] нет ключа OpenRouter: задайте OPENROUTER_API_KEY "
                   "или openrouter_api_key в ~/.jarvis_secrets.json")
    elif args.llm_provider == "ollama_local":
        log(f"[LLM] провайдер: Ollama локально, модель {args.ollama_model}, "
            f"{args.ollama_base_url}")
    elif args.llm_provider == "lmstudio":
        log(f"[LLM] провайдер: LM Studio, модель {args.groq_model}, "
            f"{args.groq_base_url}")
    else:
        log(f"[LLM] провайдер: Ollama Cloud, модель {args.ollama_model}")
    if args.fast:
        args.stt_model = "base"
        args.beam = 1
        args.stt_vad = False
        args.rate_tts = "+15%"
        log("[fast] режим скорости: whisper base, beam=1, без STT-VAD, темп +15%")

    global _LOG_FP                 # оставлен для совместимости; ставится в _log_setup
    if args.list_devices:
        list_devices()
        return 0
    if args.doctor:
        import jarvis_doctor
        checks = jarvis_doctor.check_all()
        print(jarvis_doctor.format_report(checks))
        return 0 if all(c["ok"] for c in checks) else 1

    try:
        code = run(args)
    except KeyboardInterrupt:
        log("выход")
        code = 0
    except Exception as e:                       # noqa: BLE001
        import traceback
        logerr(f"Ошибка: {e}")
        logerr("трейсбек:\n" + traceback.format_exc())
        code = 1
    finally:
        state_set("offline")
        if _LOG_FP:
            _LOG_FP.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
