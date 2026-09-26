#!/bin/bash
# ============================================================
#  Проверка: всё ли встало правильно и готово ли к работе
#  Ничего не меняет — только смотрит и подсказывает.
# ============================================================

set -u
export PATH="$HOME/.local/bin:$PATH"
LMS="http://127.0.0.1:1234/v1"
OK=0
FAIL=0

check() {  # check "название" "команда"
    if eval "$2" >/dev/null 2>&1; then
        echo "  ✅  $1"
        OK=$((OK + 1))
    else
        echo "  ❌  $1"
        FAIL=$((FAIL + 1))
    fi
}

echo ""
echo "=========================================="
echo "  Hermes · проверка установки"
echo "=========================================="
echo ""

# --- 1. Сам Hermes ---
echo "── Программа ───────────────────────────────────"
check "команда hermes доступна" "command -v hermes"

if command -v hermes >/dev/null 2>&1; then
    VER=$(hermes --version 2>/dev/null | head -1)
    echo "     версия: ${VER:-неизвестна}"
else
    echo ""
    echo "  ❌ Hermes не найден."
    echo ""
    echo "     Скорее всего установка не завершилась или команда"
    echo "     не попала в PATH. Что попробовать:"
    echo "     1. Закрой ВСЕ окна Терминала и открой заново"
    echo "     2. Запусти эту проверку ещё раз"
    echo "     3. Если снова пусто — запусти Поставить-Hermes.command"
    echo ""
    read -r -p "Нажми Enter, чтобы закрыть. " _
    exit 1
fi

# --- 2. Настройки ---
echo ""
echo "── Настройки ───────────────────────────────────"
check "конфиг ~/.hermes/config.yaml" "[ -f \"$HOME/.hermes/config.yaml\" ]"
check "личность SOUL.md" "[ -f \"$HOME/.hermes/SOUL.md\" ]"

if [ -f "$HOME/.hermes/config.yaml" ]; then
    CFG_MODEL=$(grep -E "^\s+model:" "$HOME/.hermes/config.yaml" | tail -1 | sed 's/.*model: *//' | tr -d '"')
    CFG_URL=$(grep -E "base_url:" "$HOME/.hermes/config.yaml" | tail -1 | sed 's/.*base_url: *//' | tr -d '"')
    echo "     модель в конфиге: ${CFG_MODEL:-не указана}"
    echo "     адрес модели:     ${CFG_URL:-не указан}"
fi

# --- 3. LM Studio ---
echo ""
echo "── Локальная модель ────────────────────────────"
check "LM Studio отвечает" "curl -s --max-time 5 $LMS/models"

LIVE_MODEL=""
if curl -s --max-time 5 "$LMS/models" >/dev/null 2>&1; then
    LIVE_MODEL=$(curl -s --max-time 5 "$LMS/models" |
        python3 -c "import json,sys; d=json.load(sys.stdin).get('data',[]); print(d[0]['id'] if d else '')" 2>/dev/null)
    echo "     загружена сейчас: ${LIVE_MODEL:-нет модели}"

    if [ -n "${CFG_MODEL:-}" ] && [ -n "$LIVE_MODEL" ] && [ "$CFG_MODEL" != "$LIVE_MODEL" ]; then
        echo ""
        echo "  ⚠️  Модель в конфиге и загруженная НЕ совпадают."
        echo "     Hermes выдаст ошибку «model not found»."
        echo "     Поправлю? Впишу '$LIVE_MODEL' в конфиг."
        read -r -p "     Исправить? (Enter — да, n — нет) " ans
        if [ "${ans:-}" != "n" ]; then
            python3 - "$HOME/.hermes/config.yaml" "$LIVE_MODEL" <<'PY'
import re, sys
path, model = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
text = re.sub(r'(\n\s+model:\s*).*', lambda m: m.group(1) + f'"{model}"', text, count=1)
open(path, "w", encoding="utf-8").write(text)
PY
            echo "     ✅ Исправлено."
        fi
    fi
else
    echo ""
    echo "  ⚠️  LM Studio не запущена — Hermes не сможет думать."
    echo "     Открой LM Studio → загрузи модель → Context Length 65536"
    echo "     → вкладка Developer → Start Server"
fi

# --- 4. Живая связь ---
echo ""
echo "── Связь Hermes ↔ модель ───────────────────────"
PING=$(hermes ping 2>&1 | tail -3)
echo "$PING" | sed 's/^/     /'

if echo "$PING" | grep -qiE "connected|подключ|ok"; then
    echo "  ✅ Связка работает."
    OK=$((OK + 1))
else
    echo "  ⚠️  Связь не подтвердилась — смотри сообщение выше."
    FAIL=$((FAIL + 1))
fi

# --- 5. Компоненты ---
echo ""
echo "── Компоненты (hermes doctor) ──────────────────"
hermes doctor 2>&1 | tail -15 | sed 's/^/     /'

# --- Итог ---
echo ""
echo "=========================================="
if [ "$FAIL" -eq 0 ]; then
    echo "  Всё готово ✅"
    echo "=========================================="
    echo ""
    echo "  Как запустить:"
    echo "     открой Терминал и набери:  hermes"
    echo ""
    echo "  Что спросить для первой пробы (по-русски):"
    echo "     Какие 5 файлов в моей папке Загрузки самые большие?"
    echo ""
    echo "  Telegram-бот:"
    echo "     hermes gateway setup   (нужен токен от @BotFather)"
    echo "     hermes gateway run     (запустить приём сообщений)"
else
    echo "  Есть замечания: $FAIL"
    echo "=========================================="
    echo ""
    echo "  Покажи Клоду то, что выше — разберёмся."
fi
echo ""
read -r -p "Нажми Enter, чтобы закрыть окно. " _
