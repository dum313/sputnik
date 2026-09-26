#!/bin/bash
# ============================================================
#  Включить русский язык в Hermes
#
#  Переводить ничего не нужно: в Hermes 0.19+ русский каталог
#  уже встроен (locales/ru.yaml, 416 строк). Скрипт просто
#  прописывает display.language: ru в ~/.hermes/config.yaml
#
#  Откат: запусти скрипт ещё раз и выбери «вернуть английский»
# ============================================================

set -u
export PATH="$HOME/.local/bin:$PATH"
CONFIG="$HOME/.hermes/config.yaml"

echo ""
echo "=========================================="
echo "  Hermes · язык интерфейса"
echo "=========================================="
echo ""

if [ ! -f "$CONFIG" ]; then
    echo "❌ Конфиг не найден: ~/.hermes/config.yaml"
    echo "   Сначала установи Hermes (Поставить-Hermes.command)."
    read -r -p "Нажми Enter, чтобы закрыть. " _
    exit 1
fi

# --- версия должна быть 0.19 или новее ---
VER=$(hermes --version 2>/dev/null | grep -oE "[0-9]+\.[0-9]+(\.[0-9]+)?" | head -1)
if [ -n "$VER" ]; then
    MAJ=${VER%%.*}; REST=${VER#*.}; MIN=${REST%%.*}
    if [ "$MAJ" -eq 0 ] && [ "$MIN" -lt 19 ] 2>/dev/null; then
        echo "⚠️  У тебя версия $VER — русского каталога в ней может не быть."
        echo "   Обнови сначала:  hermes update"
        echo ""
        read -r -p "Всё равно попробовать? (Enter — да, Ctrl+C — отмена) " _
    else
        echo "  Версия Hermes: $VER  ✅"
    fi
fi

# --- текущий язык ---
CURRENT=$(python3 - "$CONFIG" <<'PY' 2>/dev/null
import sys, re
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r'(?m)^\s*language:\s*[\x22\x27]?(\w[\w-]*)', text)
print(m.group(1) if m else "en")
PY
)
echo "  Сейчас язык: ${CURRENT:-en}"
echo ""

if [ "${CURRENT:-en}" = "ru" ]; then
    echo "  Русский уже включён."
    echo ""
    read -r -p "  Вернуть английский? (Enter — оставить русский, y — вернуть en) " ans
    [ "${ans:-}" != "y" ] && { echo "  Оставляю как есть."; read -r -p "Enter — закрыть. " _; exit 0; }
    TARGET="en"
else
    echo "  Что переведётся на русский:"
    echo "    · запросы подтверждения опасных команд"
    echo "    · сообщения бота в Telegram и других мессенджерах"
    echo "    · настройки модели, уведомления о перезапуске"
    echo ""
    echo "  Что останется английским (так задумано разработчиками):"
    echo "    · тексты ошибок и технические логи"
    echo "    · описания инструментов и вывод самих инструментов"
    echo ""
    echo "  Ответы самого агента и так будут русскими — за это"
    echo "  отвечает модель и файл SOUL.md, он уже на русском."
    echo ""
    read -r -p "  Включить русский? (Enter — да, Ctrl+C — отмена) " _
    TARGET="ru"
fi

# --- бэкап и правка ---
cp "$CONFIG" "$CONFIG.backup-$(date +%Y%m%d-%H%M%S)"

python3 - "$CONFIG" "$TARGET" <<'PY'
import re, sys
path, lang = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()

if re.search(r'(?m)^\s*language:\s*', text):
    # заменить существующее значение
    text = re.sub(r'(?m)^(\s*language:\s*).*', lambda m: m.group(1) + lang, text, count=1)
elif re.search(r'(?m)^display:\s*$', text):
    # секция display есть, ключа нет
    text = re.sub(r'(?m)^(display:\s*)$', r'\1\n  language: ' + lang, text, count=1)
else:
    # добавить секцию целиком
    if not text.endswith("\n"):
        text += "\n"
    text += f"\ndisplay:\n  language: {lang}\n"

open(path, "w", encoding="utf-8").write(text)
PY

# --- проверка ---
NEW=$(python3 - "$CONFIG" <<'PY' 2>/dev/null
import sys, re
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r'(?m)^\s*language:\s*[\x22\x27]?(\w[\w-]*)', text)
print(m.group(1) if m else "?")
PY
)

echo ""
if [ "$NEW" = "$TARGET" ]; then
    if [ "$TARGET" = "ru" ]; then
        echo "  ✅ Русский включён."
    else
        echo "  ✅ Вернул английский."
    fi
    echo "     Старый конфиг сохранён рядом с пометкой backup."
    echo ""
    echo "  Изменения увидишь при следующем запуске:"
    echo "     hermes                 — обычный режим"
    echo "     hermes gateway run     — если работает бот, перезапусти его"
else
    echo "  ⚠️  Не удалось поменять язык. Конфиг не тронут (есть backup)."
    echo "     Можно вписать вручную в ~/.hermes/config.yaml:"
    echo ""
    echo "       display:"
    echo "         language: ru"
fi
echo ""
read -r -p "Нажми Enter, чтобы закрыть окно. " _
