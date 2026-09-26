#!/bin/bash
# Аккуратное выключение Джарвиса. Работает двумя способами:
#   · двойной клик по файлу в Finder;
#   · из терминала:  ./Стоп-Джарвис.command
#
# Гасит сервер на 5050 (вместе с Telegram-ботом) и чистит блокировку запуска,
# чтобы следующий двойной клик по Джарвис.app поднял всё заново.

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
PORT="${PORT:-5050}"
LOCK_DIR="$PROJECT_DIR/logs/.jarvis-launch.lock"

echo "╔════════════════════════════════════════════╗"
echo "║        🤖  ДЖАРВИС — выключение            ║"
echo "╚════════════════════════════════════════════╝"
echo

PIDS=$(/usr/sbin/lsof -ti tcp:"$PORT" -sTCP:LISTEN 2>/dev/null)

if [ -z "$PIDS" ]; then
    echo "· Сервер на порту $PORT не работает — гасить нечего."
else
    echo "· Останавливаю сервер (PID: $(echo $PIDS | tr '\n' ' '))…"
    kill $PIDS 2>/dev/null

    # Даём до 10 секунд на штатное завершение.
    for i in $(seq 1 10); do
        sleep 1
        STILL=$(/usr/sbin/lsof -ti tcp:"$PORT" -sTCP:LISTEN 2>/dev/null)
        [ -z "$STILL" ] && break
        [ "$i" -eq 5 ] && echo "  жду завершения… ${i} с"
    done

    STILL=$(/usr/sbin/lsof -ti tcp:"$PORT" -sTCP:LISTEN 2>/dev/null)
    if [ -n "$STILL" ]; then
        echo "· Не отвечает, завершаю принудительно."
        kill -9 $STILL 2>/dev/null
        sleep 1
    fi
    echo "✓ Сервер остановлен."
fi

# Блокировка запуска: без её очистки Джарвис.app откажется стартовать заново.
if [ -d "$LOCK_DIR" ]; then
    rm -f "$LOCK_DIR"/pid "$LOCK_DIR"/pid\ * 2>/dev/null
    rmdir "$LOCK_DIR" 2>/dev/null
    echo "✓ Блокировка запуска снята."
fi
rm -rf "${TMPDIR:-/tmp}/local.sputnik.jarvis-app-start.lock" 2>/dev/null

echo
echo "Готово. Запустить снова — двойной клик по Джарвис.app"
echo "(изменения в .env подхватятся при новом запуске)."
echo
