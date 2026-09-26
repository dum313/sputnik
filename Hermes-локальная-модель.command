#!/bin/bash
# ============================================================
#  Финальная починка: Hermes → локальная LM Studio
#
#  Настоящая причина всех 404: Hermes считает провайдера
#  LM Studio ненастроенным, пока в ~/.hermes/.env нет ключа
#  LM_API_KEY. Для локального сервера ключ не нужен по сути,
#  но Hermes требует его наличия — иначе провайдер невидим,
#  и "lmstudio:модель" уходит в облако Nous как имя модели.
#
#  Скрипт прописывает LM_API_KEY и адрес локального сервера.
# ============================================================

set -u
export PATH="$HOME/.local/bin:$PATH"
HDIR="$HOME/.hermes"
ENVF="$HDIR/.env"
CONFIG="$HDIR/config.yaml"
LMS="http://127.0.0.1:1234/v1"

echo ""
echo "=========================================="
echo "  Hermes → твоя локальная модель"
echo "=========================================="
echo ""

[ -d "$HDIR" ] || { echo "❌ Нет папки ~/.hermes — Hermes не установлен."; read -r -p "Enter — закрыть. " _; exit 1; }

# --- 1. Модель из LM Studio ---
echo "── Проверяю LM Studio ──────────────────────────"
if ! curl -s --max-time 5 "$LMS/models" >/dev/null 2>&1; then
    echo "❌ LM Studio не отвечает на порту 1234."
    echo "   Запусти её (Developer → Start Server) и повтори."
    read -r -p "Enter — закрыть. " _
    exit 1
fi

MODEL_ID=$(curl -s --max-time 5 "$LMS/models" |
    python3 -c "import json,sys; d=json.load(sys.stdin).get('data',[]); print(d[0]['id'] if d else '')" 2>/dev/null)
[ -n "$MODEL_ID" ] || { echo "❌ Модель в LM Studio не загружена."; read -r -p "Enter — закрыть. " _; exit 1; }
echo "✅ Модель: $MODEL_ID"

# --- 2. Прописываем ключ и адрес в ~/.hermes/.env ---
echo ""
echo "── Активирую провайдера LM Studio ──────────────"

touch "$ENVF"
cp "$ENVF" "$ENVF.backup-$(date +%Y%m%d-%H%M%S)" 2>/dev/null

set_env_var() {  # set_env_var КЛЮЧ значение
    local key="$1" val="$2"
    if grep -qE "^${key}=" "$ENVF" 2>/dev/null; then
        python3 - "$ENVF" "$key" "$val" <<'PY'
import re, sys
path, key, val = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(path, encoding="utf-8").read()
text = re.sub(rf'(?m)^{re.escape(key)}=.*', f'{key}={val}', text, count=1)
open(path, "w", encoding="utf-8").write(text)
PY
    else
        printf '%s=%s\n' "$key" "$val" >> "$ENVF"
    fi
}

# Локальному серверу ключ не нужен, но Hermes требует непустое значение
set_env_var "LM_API_KEY" "lm-studio"
set_env_var "LM_BASE_URL" "$LMS"
chmod 600 "$ENVF" 2>/dev/null
echo "✅ Ключ и адрес прописаны в ~/.hermes/.env"

# --- 3. Модель по умолчанию в конфиге ---
echo ""
echo "── Ставлю модель по умолчанию ──────────────────"
if [ -f "$CONFIG" ]; then
    cp "$CONFIG" "$CONFIG.backup-$(date +%Y%m%d-%H%M%S)"
    python3 - "$CONFIG" "$MODEL_ID" <<'PY'
import sys
try:
    import yaml
except ImportError:
    sys.exit(2)
path, model_id = sys.argv[1], sys.argv[2]
cfg = yaml.safe_load(open(path, encoding="utf-8")) or {}
cfg["model"] = f"lmstudio:{model_id}"
d = cfg.get("display");  d = d if isinstance(d, dict) else {}
d["language"] = "ru"; cfg["display"] = d
yaml.safe_dump(cfg, open(path, "w", encoding="utf-8"),
               allow_unicode=True, sort_keys=False)
PY
    echo "✅ model = lmstudio:$MODEL_ID · язык русский"
fi

# --- 4. Проверка ---
echo ""
echo "── Проверяю ────────────────────────────────────"
hermes ping 2>&1 | tail -4 | sed 's/^/   /'

echo ""
echo "=========================================="
echo "  Дальше"
echo "=========================================="
echo ""
echo "  1. Закрой запущенный Hermes (Ctrl+C или /exit)"
echo "  2. Запусти заново:  hermes"
echo "  3. В шапке слева должно стать: lmstudio (не Nous Research)"
echo ""
echo "  Если всё ещё лезет в облако — внутри Hermes набери:"
echo "     /model lmstudio:$MODEL_ID --global"
echo ""
echo "  Не сработало и это — запусти мастер:  hermes setup"
echo "     там выбери LM Studio, ключ впиши любой (lm-studio),"
echo "     адрес оставь http://127.0.0.1:1234/v1"
echo ""
read -r -p "Нажми Enter, чтобы закрыть окно. " _
