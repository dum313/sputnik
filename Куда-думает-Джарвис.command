#!/bin/bash
# ============================================================
#  Куда Джарвис отправляет мысли: в LM Studio или во встроенную?
#
#  Делает живой пробный запрос и показывает, кто на него ответил.
#  Ничего не меняет.
# ============================================================

set -u
cd "$(dirname "$0")" || exit 1
LMS="http://127.0.0.1:1234/v1"

echo ""
echo "=========================================="
echo "  Куда думает Джарвис"
echo "=========================================="
echo ""

# --- 1. Что записано в настройках ---
echo "── Настройки на диске ──────────────────────────"
EMB=$(grep -E "^EMBEDDED_MODEL=" .env 2>/dev/null | cut -d= -f2 | tr -d ' ')
MODEL=$(grep -E "^LOCAL_MODEL=" .env 2>/dev/null | cut -d= -f2 | tr -d ' ')
if [ "${EMB:-1}" = "0" ]; then
    echo "  ✅ EMBEDDED_MODEL=0 — должен идти в LM Studio"
else
    echo "  ⚠️  EMBEDDED_MODEL=${EMB:-не задан} — думает сам, в LM Studio не пойдёт"
fi
echo "     Имя модели в настройках: ${MODEL:-не задано}"

# --- 2. LM Studio ---
echo ""
echo "── LM Studio ───────────────────────────────────"
if curl -s --max-time 5 "$LMS/models" >/dev/null 2>&1; then
    LIVE=$(curl -s --max-time 5 "$LMS/models" |
      python3 -c "import json,sys; d=json.load(sys.stdin).get('data',[]); print(d[0]['id'] if d else '')" 2>/dev/null)
    if [ -n "$LIVE" ]; then
        echo "  ✅ Работает, загружена: $LIVE"
    else
        echo "  ⚠️  Работает, но модель не загружена (загрузится сама при запросе)"
    fi
else
    echo "  ❌ Не отвечает на порту 1234 — Джарвису будет нечем думать"
fi

# --- 3. Запущенный Джарвис ---
echo ""
echo "── Запущенный Джарвис ──────────────────────────"
PID=$(lsof -ti :5050 2>/dev/null | head -1)
if [ -n "$PID" ]; then
    STARTED=$(ps -p "$PID" -o lstart= 2>/dev/null)
    echo "  Работает с: $STARTED"
    ENV_TIME=$(date -r .env '+%a %b %e %H:%M:%S %Y' 2>/dev/null)
    echo "  Настройки правились: $ENV_TIME"
    echo ""
    echo "  ⚠️  ВАЖНО: настройки читаются ОДИН РАЗ при запуске."
    echo "     Если Джарвис запущен раньше правки — он их не видит."
    echo "     Нужен перезапуск: закрой окно Терминала Джарвиса и открой заново."
else
    echo "  Сейчас не запущен."
fi

# --- 4. Живая проверка: кто ответит ---
echo ""
echo "── Пробный вопрос (кто ответит?) ───────────────"
echo "   Спрашиваю «сколько будет 2+2» и смотрю, куда ушёл запрос…"
echo ""

PYBIN="python3"
[ -x ".venv/bin/python3" ] && PYBIN=".venv/bin/python3"

"$PYBIN" - <<'PY'
import sys, time
sys.path.insert(0, ".")
try:
    import config, embedded_model, models
except Exception as e:
    print(f"   ❌ Не смог загрузить Джарвиса: {e}")
    sys.exit(0)

print(f"   встроенная модель включена: {embedded_model.ENABLED}")

if embedded_model.ENABLED:
    print("   → значит думать будет САМ, LM Studio не увидит запроса.")
    print("     Поставь EMBEDDED_MODEL=0 в .env и перезапусти.")
    sys.exit(0)

print(f"   → адрес: {config.LOCAL_BASE_URL}")
start = time.time()
try:
    answer = models.query_agent(
        provider="local", model=config.MODEL_LOCAL,
        role="Отвечай одним числом, без пояснений.",
        task="Сколько будет 2+2?")
    took = time.time() - start
    print(f"   ✅ Ответ получен за {took:.1f} с: {answer.strip()[:60]}")
    print()
    print("   Загляни в LM Studio → Developer Logs — там должен быть")
    print("   свежий запрос POST /v1/chat/completions. Если он есть —")
    print("   связка работает.")
except Exception as e:
    print(f"   ❌ Ошибка: {str(e)[:200]}")
    print()
    print("   Частые причины:")
    print("   · LM Studio не запущена или сервер не включён")
    print("   · в LM Studio не загружена модель и выключена JIT-загрузка")
    print("   · имя модели в .env не совпадает с тем, что в LM Studio")
PY

echo ""
read -r -p "Нажми Enter, чтобы закрыть окно. " _
