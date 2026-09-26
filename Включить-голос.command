#!/bin/bash
# Голос Джарвиса.
#
# Ставит piper — маленький синтезатор речи, который работает офлайн
# и бесплатно. Один раз скачивается голос (~60 МБ), дальше интернет
# не нужен вообще.
#
# Если что-то не поставится — не страшно: Джарвис будет говорить
# встроенным голосом macOS. Хуже, но работает.

cd "$(dirname "$0")" || exit 1

echo ""
echo "🔊 Голос Джарвиса"
echo "=================="
echo ""

if [ -x .venv/bin/python3 ]; then
    PY=.venv/bin/python3
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    echo "❌ Python не найден. Сначала запусти Джарвиса."
    read -r -p "Enter — закрыть"
    exit 1
fi

if command -v piper >/dev/null 2>&1 || command -v piper-tts >/dev/null 2>&1; then
    echo "✅ piper уже стоит"
else
    echo "📦 Ставлю piper…"
    if ! $PY -m pip install --quiet piper-tts; then
        echo "⚠️  Не установился. Джарвис будет говорить голосом macOS."
        read -r -p "Enter — закрыть"
        exit 0
    fi
    echo "✅ piper готов"
fi
echo ""

VOICES="data/голоса"
mkdir -p "$VOICES"

if ls "$VOICES"/*.onnx >/dev/null 2>&1; then
    echo "✅ Голос уже скачан"
else
    echo "📥 Качаю русский голос (~60 МБ, один раз)…"
    BASE="https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/dmitri/medium"
    NAME="ru_RU-dmitri-medium"
    ok=1
    curl -fL --progress-bar -o "$VOICES/$NAME.onnx"      "$BASE/$NAME.onnx"      || ok=0
    curl -fL --silent      -o "$VOICES/$NAME.onnx.json" "$BASE/$NAME.onnx.json" || ok=0
    if [ "$ok" = "1" ] && [ -s "$VOICES/$NAME.onnx" ]; then
        echo "✅ Голос на месте"
    else
        rm -f "$VOICES/$NAME.onnx" "$VOICES/$NAME.onnx.json"
        echo "⚠️  Голос не скачался. Джарвис будет говорить голосом macOS."
    fi
fi
echo ""

echo "🔍 Проверяю вслух…"
$PY - <<'PYTHON'
import sys
sys.path.insert(0, ".")
try:
    import озвучка
    print("   " + озвучка.состояние())
    озвучка.сказать("Проверка связи. Джарвис на месте.")
except Exception as e:
    print(f"⚠️  Проверка не прошла: {e}")
PYTHON

echo ""
echo "Готово. Скажи Джарвису «прочитай вслух» — озвучит последний ответ."
echo ""
read -r -p "Enter — закрыть"
