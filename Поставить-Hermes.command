#!/bin/bash
# ============================================================
#  Установка Hermes Agent на локальную модель (проба)
#
#  Ничего не трогает в Джарвисе. Hermes ставится отдельно,
#  в свою папку ~/.hermes, и работает через LM Studio.
#  Удалить потом: rm -rf ~/.hermes ~/.local/bin/hermes
# ============================================================

set -u
cd "$(dirname "$0")" || exit 1

LMS="http://127.0.0.1:1234/v1"

echo ""
echo "=========================================="
echo "  Hermes Agent · установка для пробы"
echo "=========================================="
echo ""
echo "Что будет сделано:"
echo "  1. Проверю LM Studio и модель"
echo "  2. Поставлю Hermes (официальный установщик Nous Research)"
echo "  3. Настрою его на твою локальную модель"
echo "  4. Проверю, что связка работает"
echo ""
echo "Джарвис не пострадает — Hermes живёт отдельно в ~/.hermes"
echo ""
read -r -p "Продолжить? (Enter — да, Ctrl+C — отмена) " _

# ============================================================
# ШАГ 1. LM Studio
# ============================================================
echo ""
echo "── Шаг 1: проверяю LM Studio ───────────────────"

if ! curl -s --max-time 5 "$LMS/models" >/dev/null 2>&1; then
    echo ""
    echo "❌ LM Studio не отвечает на порту 1234."
    echo ""
    echo "   Что сделать:"
    echo "   1. Открой LM Studio"
    echo "   2. Загрузи модель (Qwen3.5-9B — та же, что у Джарвиса)"
    echo "   3. ВАЖНО: шестерёнка рядом с моделью → Context Length → 65536"
    echo "      (Hermes не запустится, если контекст меньше 64000)"
    echo "   4. Вкладка Developer → Start Server"
    echo "   5. Запусти эту установку снова"
    echo ""
    read -r -p "Нажми Enter, чтобы выйти. " _
    exit 1
fi

MODEL_ID=$(curl -s --max-time 5 "$LMS/models" |
    python3 -c "import json,sys; d=json.load(sys.stdin).get('data',[]); print(d[0]['id'] if d else '')" 2>/dev/null)

if [ -z "$MODEL_ID" ]; then
    echo "❌ LM Studio отвечает, но модель не загружена."
    echo "   Загрузи модель в LM Studio и запусти снова."
    read -r -p "Нажми Enter, чтобы выйти. " _
    exit 1
fi

echo "✅ LM Studio работает. Модель: $MODEL_ID"

# Память: Джарвис с MLX + LM Studio одновременно — тесновато на 24 ГБ
if lsof -ti :5050 >/dev/null 2>&1; then
    echo ""
    echo "⚠️  Джарвис сейчас запущен. Обе модели в памяти сразу — впритык."
    echo "   Совет: закрой окно Терминала Джарвиса на время пробы Hermes."
    echo ""
    read -r -p "Всё равно продолжить? (Enter — да) " _
fi

# ============================================================
# ШАГ 2. Установка Hermes
# ============================================================
echo ""
echo "── Шаг 2: ставлю Hermes ────────────────────────"

if command -v hermes >/dev/null 2>&1; then
    echo "✅ Hermes уже установлен: $(hermes --version 2>/dev/null || echo 'версия неизвестна')"
else
    echo "   Скачиваю официальный установщик Nous Research…"
    echo "   (исходник: https://hermes-agent.nousresearch.com/install.sh)"
    if curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash; then
        echo "✅ Hermes установлен."
    else
        echo ""
        echo "❌ Установка не удалась. Возможные причины:"
        echo "   · нет интернета или сайт недоступен из России без VPN"
        echo "   · установщик изменил адрес"
        echo ""
        echo "   Ручной путь: https://github.com/NousResearch/hermes-agent"
        read -r -p "Нажми Enter, чтобы выйти. " _
        exit 1
    fi
    # команда появляется в PATH только в новой сессии
    export PATH="$HOME/.local/bin:$PATH"
fi

if ! command -v hermes >/dev/null 2>&1; then
    export PATH="$HOME/.local/bin:$PATH"
fi

if ! command -v hermes >/dev/null 2>&1; then
    echo "⚠️  Команда hermes не найдена в PATH."
    echo "   Закрой это окно, открой заново и запусти установку ещё раз."
    read -r -p "Нажми Enter, чтобы выйти. " _
    exit 1
fi

# ============================================================
# ШАГ 3. Настройка на локальную модель
# ============================================================
echo ""
echo "── Шаг 3: настраиваю на твою модель ────────────"

mkdir -p "$HOME/.hermes"
CONFIG="$HOME/.hermes/config.yaml"

if [ -f "$CONFIG" ]; then
    cp "$CONFIG" "$CONFIG.backup-$(date +%Y%m%d-%H%M%S)"
    echo "   Старый конфиг сохранён рядом с пометкой backup."
fi

cat > "$CONFIG" <<EOF
# Hermes Agent · локальная модель через LM Studio
# Создано установщиком Джарвиса $(date '+%d.%m.%Y %H:%M')
model:
  default: lmstudio

providers:
  lmstudio:
    type: openai
    base_url: "$LMS"
    api_key: "lm-studio"
    model: "$MODEL_ID"
EOF

echo "✅ Настроен на $MODEL_ID (локально, без интернета)."

# SOUL.md — кто он и с кем работает
SOUL="$HOME/.hermes/SOUL.md"
if [ ! -f "$SOUL" ]; then
    cat > "$SOUL" <<'EOF'
# Identity
Ты — локальный ассистент, работаешь на компьютере пользователя через LM Studio.
Отвечай по-русски, кратко и по делу.

# About the user
Язык: русский

# Behavior
- Пиши кратко, без воды и лишних вступлений.
- Не выдумывай факты. Если данных нет — так и скажи.
- Используй инструменты, когда они реально улучшают ответ.
- При неоднозначной задаче задай один уточняющий вопрос.

# Capabilities
Вся работа модели идёт локально через LM Studio. Данные не уходят
с компьютера, если инструмент явно не обращается в интернет.
EOF
    echo "✅ Создан SOUL.md — кто ты и с кем работаешь."
else
    echo "   SOUL.md уже есть — не трогаю."
fi

# ============================================================
# ШАГ 4. Доустановка и проверка
# ============================================================
echo ""
echo "── Шаг 4: доустановка компонентов ──────────────"
echo "   (браузер для веб-задач, 2-3 минуты)"
hermes postinstall 2>&1 | tail -5

echo ""
echo "── Проверка связки ─────────────────────────────"
hermes doctor 2>&1 | tail -12
echo ""
hermes ping 2>&1 | tail -3

# ============================================================
# Итог
# ============================================================
echo ""
echo "=========================================="
echo "  Готово"
echo "=========================================="
echo ""
echo "  Запуск Hermes:  открой Терминал и набери  hermes"
echo ""
echo "  Первая проба — попроси что-нибудь простое, например:"
echo "     Найди 5 самых больших файлов в моей папке Загрузки"
echo ""
echo "  Мессенджеры (Telegram и др.):  hermes gateway setup"
echo "     Токен Telegram-бота у тебя уже есть в .env Джарвиса."
echo ""
echo "  Если не понравится — удалить целиком:"
echo "     rm -rf ~/.hermes ~/.local/bin/hermes"
echo ""
read -r -p "Нажми Enter, чтобы закрыть окно. " _
