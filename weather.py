#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Погода по городу — бесплатно и без API-ключей.

Источник данных: wttr.in — публичный бесплатный сервис, отдаёт JSON по адресу
    https://wttr.in/<город>?format=j1
Никакой регистрации и ключей не требуется.

Зависимости: только стандартная библиотека Python (3.8+).

Использование:
    python3 weather.py Москва
    python3 weather.py "Нижний Новгород"
    python3 weather.py            # спросит город вручную
"""

import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://wttr.in"
HEADERS = {"User-Agent": "weather-cli/1.0"}
TIMEOUT = 15  # секунд


def fetch_weather(city: str, lang: str = "ru") -> dict:
    """Запрашивает сырой JSON с wttr.in по названию города."""
    url = f"{BASE_URL}/{urllib.parse.quote(city)}?format=j1&lang={lang}"
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)


def describe(city: str, data: dict) -> str:
    """Превращает JSON от wttr.in в человекочитаемый текст на русском."""
    current = data["current_condition"][0]
    area = (data.get("nearest_area") or [{}])[0]

    def first(field: str) -> str:
        values = area.get(field) or []
        return values[0].get("value", "") if values else ""

    # Уточнённое название места: «Москва, Россия»
    place = ", ".join(filter(None, (first("areaName"), first("country"))))
    title = f"Погода: {city}" + (f" ({place})" if place else "")

    # Описание на русском лежит в lang_ru, английское — в weatherDesc
    descriptions = current.get("lang_ru") or current.get("weatherDesc") or [{}]
    desc = descriptions[0].get("value", "—").strip().capitalize()

    lines = [
        title,
        f"  Сейчас:      {current['temp_C']} °C (ощущается как {current['FeelsLikeC']} °C)",
        f"  Описание:    {desc}",
        f"  Влажность:   {current['humidity']} %",
        f"  Ветер:       {current['windspeedKmph']} км/ч, {current['winddir16Point']}",
        f"  Давление:    {current['pressure']} гПа",
        f"  Видимость:   {current['visibility']} км",
        f"  УФ-индекс:   {current['uvIndex']}",
        "  Прогноз на 3 дня:",
    ]

    for day in data.get("weather", [])[:3]:
        lines.append(
            f"    {day['date']}:  от {day['mintempC']} °C до {day['maxtempC']} °C"
        )

    return "\n".join(lines)


def main() -> int:
    city = " ".join(sys.argv[1:]).strip()
    if not city:
        city = input("Введите город: ").strip()
    if not city:
        print("Город не указан.", file=sys.stderr)
        return 1

    try:
        data = fetch_weather(city)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print(f"Город «{city}» не найден.", file=sys.stderr)
        else:
            print(f"Сервис погоды ответил ошибкой: HTTP {exc.code}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"Не удалось получить данные (нет сети?): {exc}", file=sys.stderr)
        return 1
    except json.JSONDecodeError:
        # wttr.in иногда отвечает plain-text'ом под нагрузкой
        print("Сервис вернул не JSON, попробуйте ещё раз через пару секунд.", file=sys.stderr)
        return 1

    print(describe(city, data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
