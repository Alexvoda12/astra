#!/usr/bin/env python3
"""Нативное окно веб-пульта JARVIS: WebKit в собственном процессе.

Это не браузер и не вкладка: отдельное приложение со своим app_id и
значком (jarvis-pult), внутри — WebKit2GTK, показывающий страницу
локального сервера jarvis_web.py. Закрытие окна не глушит сервер.

Запуск: ~/.venvs/webui/bin/python jarvis_window.py [URL]
"""

import sys
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib

GLib.set_prgname("jarvis-pult")          # app_id (Wayland) / WM_CLASS (X11)
GLib.set_application_name("Пульт JARVIS")

import webview

url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
# Если сервер занял соседний порт (8765 занят чужим сайтом), он оставляет
# фактический адрес в ~/.jarvis_pult_port. Явный нестандартный URL уважаем.
if url.rstrip("/") == "http://127.0.0.1:8765":
    try:
        saved = (Path.home() / ".jarvis_pult_port").read_text(
            encoding="utf-8").strip()
        if saved.startswith("http://127.0.0.1:"):
            url = saved
    except OSError:
        pass
webview.create_window("Пульт JARVIS", url, width=1150, height=820,
                      min_size=(820, 560))
webview.start(gui="gtk")
