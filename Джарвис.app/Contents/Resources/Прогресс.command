#!/bin/bash
# Отдельное видимое окно прогресса для уже запущенной загрузки модели.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
EXPECTED_PROJECT="${JARVIS_PROJECT_DIR:-$PROJECT_DIR}"
if [ ! -f "$PROJECT_DIR/model_progress.py" ] && [ -f "$EXPECTED_PROJECT/model_progress.py" ]; then
    PROJECT_DIR="$EXPECTED_PROJECT"
fi
cd "$PROJECT_DIR" || exit 1

PY="$PROJECT_DIR/.venv/bin/python3"
MODEL_DIR="$HOME/.lmstudio/models/mlx-community/Qwen3.5-9B-4bit"
LMSTUDIO_4BIT_DIR="$HOME/.lmstudio/models/lmstudio-community/Qwen3.5-9B-MLX-4bit"
if "$PY" -c 'import embedded_model, sys; raise SystemExit(not embedded_model._is_mlx_model_dir(sys.argv[1]))' "$LMSTUDIO_4BIT_DIR" >/dev/null 2>&1; then
    MODEL_DIR="$LMSTUDIO_4BIT_DIR"
fi

clear
echo "╔══════════════════════════════════════╗"
echo "║     Загрузка модели для Джарвиса     ║"
echo "╚══════════════════════════════════════╝"
echo

while pgrep -f 'hf download mlx-community/Qwen3.5-9B-4bit' >/dev/null 2>&1; do
    "$PY" model_progress.py "$MODEL_DIR"
    sleep 5
done

echo
if "$PY" -c 'import embedded_model, sys; raise SystemExit(not embedded_model._is_mlx_model_dir(sys.argv[1]))' "$MODEL_DIR" >/dev/null 2>&1; then
    echo "✅ Модель полностью загружена. Основное окно продолжает запуск Джарвиса."
else
    echo "⚠️ Загрузка остановилась. Дважды нажмите Джарвис.app для продолжения."
fi
echo
read -n 1 -s -r -p "Нажмите любую клавишу, чтобы закрыть это окно…"
echo
