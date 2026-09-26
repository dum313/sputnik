#!/bin/bash
# ============================================================
#  Джарвис · разовая уборка (двойной клик — и готово)
#
#  Делает три вещи, каждая безопасна и обратима:
#   1. Убирает персональные данные клиентов из git (до первого коммита)
#   2. Выносит служебные окружения из синхронизации iCloud (914 МБ)
#   3. Оставляет один источник навыков вместо двух копий
#
#  Ничего не удаляет безвозвратно: только переименовывает и убирает
#  из индекса git. Файлы остаются на месте.
# ============================================================

cd "$(dirname "$0")" || exit 1
PROJECT="$(pwd)"

echo ""
echo "=========================================="
echo "  Джарвис · разовая уборка"
echo "=========================================="
echo "Папка: $PROJECT"
echo ""
echo "Будет сделано:"
echo "  1. Персональные данные клиентов — вон из git"
echo "  2. Служебные папки .venv — вон из синхронизации iCloud"
echo "  3. Навыки — один источник вместо двух"
echo ""
read -r -p "Продолжить? (Enter — да, Ctrl+C — отмена) " _

# --- Если Джарвис запущен, лучше остановить ---
if lsof -ti :5050 >/dev/null 2>&1; then
    echo ""
    echo "⚠️  Джарвис сейчас запущен (порт 5050)."
    echo "   Закрой окно Терминала Джарвиса и запусти эту уборку снова."
    echo ""
    read -r -p "Нажми Enter, чтобы выйти. " _
    exit 1
fi

# ============================================================
# ШАГ 1. Персональные данные — из git
# ============================================================
echo ""
echo "── Шаг 1: защита персональных данных ───────────"

if [ -d .git ]; then
    PII_FILES=(
        "klienty.json"
        "Контекст.md"
        "data/finance.json"
        "data/покупки.json"
        "data/задачи.json"
        "data/история-действий.jsonl"
        "data/day_dispatcher_state.json"
        "data/knowledge/личная-память.md"
        "data/knowledge/граф.json"
        "data/knowledge/diary-index.json"
        "data/knowledge/опыт.jsonl"
        "data/knowledge/стиль.md"
        "data/Единая-рабочая-база.xlsx"
    )
    REMOVED=0
    for f in "${PII_FILES[@]}"; do
        if git ls-files --error-unmatch "$f" >/dev/null 2>&1; then
            git rm --cached --quiet "$f" 2>/dev/null && REMOVED=$((REMOVED + 1))
        fi
    done
    # каталоги целиком
    for d in "data/diary" "data/разговоры" "data/скриншоты" "data/подборки" \
             "data/экспорт" "data/знания-источники"; do
        if git ls-files --error-unmatch "$d" >/dev/null 2>&1; then
            git rm -r --cached --quiet "$d" 2>/dev/null && REMOVED=$((REMOVED + 1))
        fi
    done

    if [ "$REMOVED" -gt 0 ]; then
        echo "✅ Убрано из git: $REMOVED позиций с личными данными."
        echo "   Сами файлы на месте — Джарвис работает как работал."
    else
        echo "✅ Личных данных в git не было. Всё чисто."
    fi
    echo "   Впредь их не пустит .gitignore."
else
    echo "ℹ️  Git в проекте не используется — защищать нечего."
fi

# ============================================================
# ШАГ 2. Окружения — из iCloud
# ============================================================
echo ""
echo "── Шаг 2: разгрузка iCloud ─────────────────────"

move_out_of_icloud() {
    local name="$1"
    local target="${name}.nosync"

    if [ -L "$name" ]; then
        echo "✅ $name уже вынесен из синхронизации."
        return 0
    fi
    if [ ! -d "$name" ]; then
        echo "ℹ️  $name пока нет — пропускаю (создастся при запуске)."
        return 0
    fi
    if [ -e "$target" ]; then
        echo "⚠️  $target уже существует — пропускаю, разберись вручную."
        return 1
    fi

    local size
    size=$(du -sh "$name" 2>/dev/null | cut -f1)
    echo "   Переношу $name ($size)…"
    if mv "$name" "$target" 2>/dev/null && ln -s "$target" "$name" 2>/dev/null; then
        echo "✅ $name — больше не синхронизируется (папки .nosync iCloud игнорирует)."
        return 0
    else
        echo "❌ Не удалось перенести $name. Оставил как было."
        [ -d "$target" ] && [ ! -e "$name" ] && mv "$target" "$name" 2>/dev/null
        return 1
    fi
}

move_out_of_icloud ".venv"
move_out_of_icloud ".whisper-venv"

# проверяем, что Python в окружении жив после переноса
if [ -x ".venv/bin/python3" ]; then
    if .venv/bin/python3 -c "import sys" >/dev/null 2>&1; then
        echo "✅ Проверка: Python в окружении работает."
    else
        echo "⚠️  Python в .venv не отвечает. Скажи об этом Клоду."
    fi
fi

# ============================================================
# ШАГ 3. Навыки — один источник
# ============================================================
echo ""
echo "── Шаг 3: порядок в навыках ────────────────────"

ACTIVE_SKILLS=$(grep -E '^SKILLS_DIR=' .env 2>/dev/null | cut -d= -f2- | tr -d '"' | tr -d "'")

if [ -n "$ACTIVE_SKILLS" ] && [ -d "$ACTIVE_SKILLS" ]; then
    COUNT=$(ls "$ACTIVE_SKILLS"/*.md 2>/dev/null | wc -l | tr -d ' ')
    echo "   Рабочие навыки ($COUNT шт.): $ACTIVE_SKILLS"

    if [ -L "skills" ]; then
        echo "✅ Локальная папка уже связана с рабочей."
    elif [ -d "skills" ]; then
        if mv "skills" "skills-старые-шаблоны" 2>/dev/null &&
           ln -s "$ACTIVE_SKILLS" "skills" 2>/dev/null; then
            echo "✅ Теперь skills/ ведёт прямо в рабочую папку навыков."
            echo "   Старые шаблоны сохранены в skills-старые-шаблоны/."
        else
            echo "⚠️  Не смог связать папки. Старые шаблоны на месте;"
            echo "   помни: система читает только $ACTIVE_SKILLS"
            [ -d "skills-старые-шаблоны" ] && [ ! -e "skills" ] &&
                mv "skills-старые-шаблоны" "skills" 2>/dev/null
        fi
    fi
else
    echo "ℹ️  Рабочая папка навыков — skills/ внутри проекта. Дублей нет."
fi

# ============================================================
# Итог
# ============================================================
echo ""
echo "=========================================="
echo "  Готово"
echo "=========================================="
du -sh "$PROJECT" 2>/dev/null | awk '{print "  Размер проекта в iCloud: " $1}'
echo ""
echo "  Запускай Джарвиса как обычно — двойной клик по Джарвис.app"
echo ""
read -r -p "Нажми Enter, чтобы закрыть окно. " _
