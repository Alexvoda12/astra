#!/bin/sh
# Запуск команды Астры по глобальной горячей клавише (Hyprland hl.bind).
# Вызов: hotkey_run.sh <порт сервера> <id команды> [id стартового блока]
PORT="$1"
ID="$2"
NODE="$3"
[ -n "$PORT" ] && [ -n "$ID" ] || exit 0
if [ -n "$NODE" ]; then
  DATA="{\"id\":\"$ID\",\"node\":\"$NODE\"}"
else
  DATA="{\"id\":\"$ID\"}"
fi
curl -s -m 15 -X POST "http://127.0.0.1:${PORT}/api/commands/run" \
  -H 'Content-Type: application/json' -d "$DATA" >/dev/null 2>&1
exit 0
