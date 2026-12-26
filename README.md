# Астра

Локальный ИИ-ассистент «Астра»: голосовой помощник, веб-интерфейс, редактор
пользовательских команд, Agent Manager для внешних CLI-агентов, MCP-инструменты,
3D-компаньон и статическая сайт-витрина.

Подробная памятка по возможностям, настройкам и запуску — в
[`README_JARVIS.md`](README_JARVIS.md).

## Что в репозитории

- Корневые Python-модули — ядро ассистента: `voice.py`, `jarvis_*.py`,
  `tts.py`, `weather.py`, `astra_*.py`, `aec_holder.py`, `_deps.py`.
- `new/` — веб-приложение и API:
  - `server.py` — HTTP-сервер интерфейса, виджетов, команд и Agent Manager;
  - `app.js`, `agents.js`, `avatar.js`, `index.html`, `styles.css` — интерфейс;
  - `agent_manager.py`, `agent_chat_tools.py` — адаптеры CLI-агентов;
  - `command_engine.py` — движок пользовательских команд;
  - `ai_providers.py` — прямые ИИ-провайдеры для блока «ИИ-запрос»;
  - `mcp_*.py` — MCP-клиент, каталог и коннекторы;
  - `assets/` — 3D-модели, анимации и изображения;
  - `site/` — статическая витрина проекта для Netlify;
  - `tests/` — модульные тесты;
  - `vendor/` — JavaScript-библиотеки Three.js/VRM;
  - `vendor_py/` — вендоренные Python-зависимости для Telegram-коннектора.
- `new/tools/convert_vmd_dance.py` — конвертер танцевальных анимаций VMD → VRMA.

## Запуск

Веб-интерфейс:

```bash
cd new
python3 server.py 8899
# открыть http://127.0.0.1:8899/
```

Голосовой ассистент (в окружении с зависимостями, например `~/.venvs/tts`):

```bash
~/.venvs/tts/bin/python voice.py
```

Пульт и отдельные сервисы описаны в `README_JARVIS.md`.

## Настройки и секреты

Пользовательские настройки, история, логи, базы данных и секреты **не входят**
в репозиторий и создаются локально при работе:

- `~/.jarvis_gui.json` — настройки ассистента;
- `~/.jarvis_secrets.json` — ключи API (права `600`);
- `~/.astra_commands.json` — пользовательские команды;
- `~/.astra_agents/` — сессии и настройки Agent Manager.

Для облачных провайдеров ключи можно задавать через переменные окружения:
`OLLAMA_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY` (а также
`GOOGLE_SPEECH_API_KEY` для Google STT).

## Тесты

```bash
cd new
python3 -m unittest discover -s tests -v
```

## Витрина

Статический сайт лежит в `new/site/` (точка входа — `index.html`, конфигурация
Netlify — `netlify.toml`). Публикация витрины выполняется отдельно и вручную.

## Лицензии и ограничения

- Сторонние JavaScript-библиотеки в `new/vendor/` распространяются по своим
  лицензиям (файлы `LICENSE` рядом с библиотеками).
- Условия использования 3D-моделей указаны в метаданных VRM-файлов.
- Вендоренные Python-пакеты в `new/vendor_py/` распространяются по лицензиям
  соответствующих пакетов (см. `*.dist-info/METADATA`).
