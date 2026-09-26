#!/bin/bash
# Собственный браузер Джарвиса.
#
# Зачем. Обычный поиск ходит голым запросом, и половина сайтов такие запросы
# не обслуживает — отдаёт капчу или пустую страницу. Настоящий браузер
# выглядит как человек за компьютером, его пускают. Он же нужен для сайтов,
# которые рисуются скриптами: без браузера там пусто.
#
# Что ставится: Playwright (управление браузером) и Chromium (сам браузер,
# около 150 МБ). Ставится один раз, интернет нужен только сейчас.

cd "$(dirname "$0")" || exit 1

echo "🌐 Собственный браузер Джарвиса"
echo "================================"
echo

# Тот же Python, на котором работает Джарвис, — иначе он браузера не увидит
if [ -x .venv/bin/python3 ]; then
    PY=.venv/bin/python3
    echo "Python: рабочее окружение Джарвиса (.venv)"
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
    echo "Python: системный"
else
    echo "❌ Python не найден. Сначала запусти Джарвиса — он всё настроит."
    read -r -p "Enter — закрыть"
    exit 1
fi
echo

if $PY -c "import playwright" 2>/dev/null; then
    echo "✅ Playwright уже стоит"
else
    echo "📦 Ставлю Playwright…"
    if ! $PY -m pip install --quiet playwright; then
        echo "❌ Не установился. Проверь интернет и попробуй ещё раз."
        read -r -p "Enter — закрыть"
        exit 1
    fi
    echo "✅ Playwright готов"
fi
echo

echo "📥 Качаю Chromium (~150 МБ, один раз)…"
if $PY -m playwright install chromium; then
    echo "✅ Браузер на месте"
else
    echo "❌ Chromium не скачался. Проверь интернет и запусти ещё раз."
    read -r -p "Enter — закрыть"
    exit 1
fi
echo

echo "🔍 Проверяю на живом поиске…"
$PY - <<'PYTHON'
import sys
sys.path.insert(0, ".")
try:
    import web_tools
    результаты = web_tools._браузер_поиск("новостройки Красноярск цена", max_results=3)
except Exception as e:
    print(f"⚠️  Браузер поставлен, но поиск не прошёл: {e}")
    print("   Джарвис будет работать — просто без этого запасного пути.")
    sys.exit(0)

if результаты:
    print(f"✅ Работает: нашлось {len(результаты)} результатов. Например:")
    print(f"   • {результаты[0]['title'][:70]}")
else:
    print("⚠️  Браузер открылся, но результатов не вернул.")
    print("   Возможно, поисковик сменил разметку — скажи об этом, поправлю.")
PYTHON

echo
echo "Готово. Теперь, если обычный поиск упрётся в капчу,"
echo "Джарвис откроет страницу собственным браузером."
echo
read -r -p "Enter — закрыть"
