#!/bin/bash
# ============================================================
#  Починка: Hermes ходит в облако Nous вместо твоей LM Studio
#
#  Причина: в конфиге было "lmstudio" в поле модели, а Hermes
#  ждёт формат  провайдер:модель  →  lmstudio:имя-модели
#
#  LM Studio у Hermes встроенный провайдер, отдельно описывать
#  его не нужно (моя прошлая ошибка — лишняя секция providers).
# ============================================================

set -u
export PATH="$HOME/.local/bin:$PATH"
CONFIG="$HOME/.hermes/config.yaml"
LMS="http://127.0.0.1:1234/v1"

echo ""
echo "=========================================="
echo "  Hermes · подключаю к локальной модели"
echo "=========================================="
echo ""

[ -f "$CONFIG" ] || { echo "❌ Нет ~/.hermes/config.yaml — сначала установи Hermes."; read -r -p "Enter — закрыть. " _; exit 1; }

# --- 1. Узнаём точное имя модели в LM Studio ---
echo "── Ищу модель в LM Studio ──────────────────────"
if ! curl -s --max-time 5 "$LMS/models" >/dev/null 2>&1; then
    echo "❌ LM Studio не отвечает на порту 1234."
    echo "   Открой LM Studio → загрузи модель → Developer → Start Server"
    echo "   и запусти этот скрипт снова."
    read -r -p "Enter — закрыть. " _
    exit 1
fi

MODEL_ID=$(curl -s --max-time 5 "$LMS/models" |
    python3 -c "import json,sys; d=json.load(sys.stdin).get('data',[]); print(d[0]['id'] if d else '')" 2>/dev/null)

[ -n "$MODEL_ID" ] || { echo "❌ В LM Studio не загружена модель."; read -r -p "Enter — закрыть. " _; exit 1; }
echo "✅ Нашёл: $MODEL_ID"

# --- 2. Чиним конфиг ---
echo ""
echo "── Правлю конфиг ───────────────────────────────"
cp "$CONFIG" "$CONFIG.backup-$(date +%Y%m%d-%H%M%S)"

python3 - "$CONFIG" "$MODEL_ID" <<'PY'
import sys
try:
    import yaml
except ImportError:
    print("NO_YAML"); sys.exit(2)

path, model_id = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as f:
    cfg = yaml.safe_load(f) or {}

# Правильный формат: провайдер:модель одной строкой
cfg["model"] = f"lmstudio:{model_id}"

# Убираем самодельную секцию providers.lmstudio — LM Studio встроенный,
# описывать его вручную не нужно (иначе Hermes путается с провайдером).
prov = cfg.get("providers")
if isinstance(prov, dict):
    prov.pop("lmstudio", None)
    if not prov:
        cfg.pop("providers", None)

# Язык интерфейса — русский (каталог ru.yaml уже внутри Hermes)
display = cfg.get("display")
if not isinstance(display, dict):
    display = {}
display["language"] = "ru"
cfg["display"] = display

with open(path, "w", encoding="utf-8") as f:
    yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
print("OK")
PY

RC=$?
if [ "$RC" -eq 2 ]; then
    echo "⚠️  Нет модуля yaml — правлю простым способом."
    python3 - "$CONFIG" "$MODEL_ID" <<'PY'
import re, sys
path, model_id = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
if re.search(r'(?m)^model:\s*', text):
    text = re.sub(r'(?m)^model:.*', f'model: "lmstudio:{model_id}"', text, count=1)
else:
    text = f'model: "lmstudio:{model_id}"\n' + text
open(path, "w", encoding="utf-8").write(text)
print("OK")
PY
fi

echo "✅ Готово: model = lmstudio:$MODEL_ID"
echo "   Язык интерфейса — русский."
echo "   Старый конфиг сохранён рядом с пометкой backup."

# --- 3. Проверка ---
echo ""
echo "── Проверяю связь ──────────────────────────────"
hermes ping 2>&1 | tail -4 | sed 's/^/   /'

echo ""
echo "=========================================="
echo "  Что дальше"
echo "=========================================="
echo ""
echo "  Запусти:  hermes"
echo "  Спроси:   Привет! Ты работаешь на локальной модели?"
echo ""
echo "  Если снова полезет в облако — прямо внутри Hermes набери:"
echo "     /model lmstudio:$MODEL_ID"
echo ""
read -r -p "Нажми Enter, чтобы закрыть окно. " _
