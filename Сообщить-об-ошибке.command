#!/bin/bash
# Безопасный диагностический пакет — для разбора самому или в поддержку.
#
# Собирает журнал ошибок и сведения о машине в один архив.
# Телефоны, почту, ключи и пути вырезает автоматически — архив
# можно переслать, не разглядывая.

cd "$(dirname "$0")" || exit 1

echo ""
echo "🐞 Отчёт об ошибке"
echo "=================="
echo ""

if [ -x .venv/bin/python3 ]; then
    PY=.venv/bin/python3
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    echo "❌ Python не найден."
    read -r -p "Enter — закрыть"
    exit 1
fi

read -r -p "Как тебя зовут? " WHO
echo ""
echo "Опиши в двух словах: что делал и что ожидал увидеть."
read -r -p "> " WHAT
echo ""

$PY отчёт.py "$WHO" "$WHAT"

echo ""
echo "Файл лежит в папке data/отчёты — открываю её."
open data/отчёты 2>/dev/null
echo "Личные данные вырезаны — архив можно отправить в поддержку или сохранить для себя."
echo ""
read -r -p "Enter — закрыть"
