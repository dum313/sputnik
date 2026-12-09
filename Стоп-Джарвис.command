#!/bin/bash
# Аккуратное выключение Джарвиса. Работает двумя способами:
#   · двойной клик по файлу в Finder;
#   · из терминала:  ./Стоп-Джарвис.command
#
# Останавливает только подтверждённый сервер этой папки. Чужие процессы
# и блокировки не изменяет. Завершившийся launcher сам освобождает свой lock.

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
PORT="${PORT:-5050}"
PY="$PROJECT_DIR/.venv/bin/python3"

echo "╔════════════════════════════════════════════╗"
echo "║        🤖  ДЖАРВИС — выключение            ║"
echo "╚════════════════════════════════════════════╝"
echo

if [ ! -x "$PY" ]; then
    echo "Не найден Python проекта. Процессы и блокировки не изменены."
    exit 1
fi
"$PY" -I "$PROJECT_DIR/scripts/launcher_lifecycle.py" stop --project "$PROJECT_DIR" --port "$PORT"
STOP_STATUS=$?
[ "$STOP_STATUS" -eq 0 ] || exit "$STOP_STATUS"

echo
echo "Запустить снова — двойной клик по Джарвис.app"
echo "(изменения в .env подхватятся при новом запуске)."
echo
