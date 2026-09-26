#!/bin/bash
# ============================================================
#  Уборка проекта — безопасная
#
#  Удаляет только то, что создаётся заново или заведомо мусор:
#  кэш Python, .DS_Store, старые резервные копии настроек,
#  временные файлы проверок, лишние бэкапы данных.
#
#  НЕ ТРОГАЕТ: клиентов, дневник, разговоры, память, навыки,
#  настройки, код. Последние 10 бэкапов остаются.
# ============================================================

set -u
cd "$(dirname "$0")" || exit 1

BEFORE=$(du -sk . 2>/dev/null | cut -f1)
FREED=0

echo ""
echo "=========================================="
echo "  Уборка проекта"
echo "=========================================="
echo ""

размер_кб() { du -sk "$1" 2>/dev/null | cut -f1 || echo 0; }

# --- 1. Кэш Python (создаётся заново при запуске) ---
echo "── Кэш Python ──────────────────────────────────"
CACHE_KB=$(find . -type d -name "__pycache__" -not -path "./.venv*" -not -path "./.whisper-venv*" \
           -exec du -sk {} + 2>/dev/null | awk '{s+=$1} END {print s+0}')
find . -type d -name "__pycache__" -not -path "./.venv*" -not -path "./.whisper-venv*" \
     -exec rm -rf {} + 2>/dev/null
find . -name "*.pyc" -not -path "./.venv*" -not -path "./.whisper-venv*" -delete 2>/dev/null
echo "  ✅ Освобождено: ${CACHE_KB} КБ"
FREED=$((FREED + CACHE_KB))

# --- 2. Мусор macOS ---
echo ""
echo "── Служебные файлы macOS ───────────────────────"
DS_COUNT=$(find . -name ".DS_Store" -not -path "./.venv*" -not -path "./.whisper-venv*" 2>/dev/null | wc -l | tr -d ' ')
find . -name ".DS_Store" -not -path "./.venv*" -not -path "./.whisper-venv*" -delete 2>/dev/null
echo "  ✅ Удалено .DS_Store: $DS_COUNT"

# --- 3. Старые копии настроек ---
echo ""
echo "── Резервные копии настроек ────────────────────"
ENV_BAK=$(ls .env.backup-* 2>/dev/null | wc -l | tr -d ' ')
if [ "$ENV_BAK" -gt 2 ]; then
    ls -t .env.backup-* 2>/dev/null | tail -n +3 | xargs rm -f 2>/dev/null
    echo "  ✅ Оставил 2 свежие копии .env, удалил $((ENV_BAK - 2))"
else
    echo "  ✓ Копий .env немного ($ENV_BAK) — оставляю"
fi

# --- 4. Резервные копии данных: оставляем последние 10 ---
echo ""
echo "── Резервные копии данных ──────────────────────"
if [ -d data/backups ]; then
    TOTAL=$(ls data/backups/*.zip 2>/dev/null | wc -l | tr -d ' ')
    if [ "$TOTAL" -gt 10 ]; then
        OLD_KB=$(ls -t data/backups/*.zip 2>/dev/null | tail -n +11 | xargs du -sk 2>/dev/null | awk '{s+=$1} END {print s+0}')
        ls -t data/backups/*.zip 2>/dev/null | tail -n +11 | xargs rm -f 2>/dev/null
        echo "  ✅ Оставил 10 свежих, удалил $((TOTAL - 10)) старых (${OLD_KB} КБ)"
        FREED=$((FREED + OLD_KB))
    else
        echo "  ✓ Бэкапов $TOTAL — все свежие, оставляю"
    fi
fi

# --- 5. Мои тестовые файлы ---
echo ""
echo "── Файлы от проверок ───────────────────────────"
CLEANED=0
for f in data/подборки/Проверка-*.pdf data/подборки/тест-*.pdf; do
    [ -f "$f" ] && rm -f "$f" && CLEANED=$((CLEANED + 1))
done
# следы тестовых клиентов из живых проверок
if [ -f klienty.json ] && grep -q '"name": *"Тест' klienty.json 2>/dev/null; then
    echo "  ⚠️  В базе есть записи с именем «Тест» — проверь вручную, не удаляю"
fi
echo "  ✅ Удалено тестовых файлов: $CLEANED"

# --- 6. Логи: подрезаем, не удаляем ---
echo ""
echo "── Логи ────────────────────────────────────────"
LOG_KB=$(размер_кб logs)
for f in logs/*.log; do
    [ -f "$f" ] || continue
    LINES=$(wc -l < "$f" 2>/dev/null || echo 0)
    if [ "$LINES" -gt 2000 ]; then
        tail -1000 "$f" > "$f.tmp" 2>/dev/null && mv "$f.tmp" "$f"
        echo "  · $(basename "$f"): было $LINES строк → оставил 1000"
    fi
done
echo "  ✅ Логи в порядке (${LOG_KB} КБ)"

# --- 7. Итог ---
AFTER=$(du -sk . 2>/dev/null | cut -f1)
DIFF=$((BEFORE - AFTER))

echo ""
echo "=========================================="
echo "  Готово"
echo "=========================================="
echo ""
printf "  Было:  %s МБ\n" "$((BEFORE / 1024))"
printf "  Стало: %s МБ\n" "$((AFTER / 1024))"
if [ "$DIFF" -gt 0 ]; then
    printf "  Освободилось: %s МБ\n" "$((DIFF / 1024))"
fi
echo ""
echo "  Данные, навыки и настройки не тронуты."
echo ""
if [ -d .venv ] && [ ! -L .venv ]; then
    echo "  💡 Основной вес — служебные папки .venv и .whisper-venv."
    echo "     Вынести их из синхронизации iCloud: Наведи-порядок.command"
    echo ""
fi
read -r -p "Нажми Enter, чтобы закрыть окно. " _
