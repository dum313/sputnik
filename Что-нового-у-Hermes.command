#!/bin/bash
# ============================================================
#  Что нового у Hermes — разведка, а не переезд
#
#  Смотрит свежие релизы Nous Research и показывает, что они
#  добавили с прошлой проверки. Дальше ты решаешь, что из этого
#  стоит перенести в Джарвиса, и просишь Клода сделать.
#
#  Ничего не устанавливает и не меняет. Только читает.
# ============================================================

set -u
cd "$(dirname "$0")" || exit 1
STATE="data/hermes-последняя-проверка.txt"
API="https://api.github.com/repos/NousResearch/hermes-agent/releases"

echo ""
echo "=========================================="
echo "  Что нового у Hermes"
echo "=========================================="
echo ""

if ! curl -s --max-time 15 "$API?per_page=1" >/dev/null 2>&1; then
    echo "❌ Не достучался до GitHub. Проверь интернет."
    read -r -p "Enter — закрыть. " _
    exit 1
fi

LAST_SEEN=""
[ -f "$STATE" ] && LAST_SEEN=$(head -1 "$STATE" | tr -d '[:space:]')

if [ -n "$LAST_SEEN" ]; then
    echo "  Прошлая проверка: версия $LAST_SEEN"
else
    echo "  Проверяем впервые — покажу три последних выпуска."
fi
echo ""

TMP_JSON=$(mktemp)
curl -s --max-time 20 "$API?per_page=10" > "$TMP_JSON"

python3 - "$LAST_SEEN" "$TMP_JSON" <<'PY'
import json, sys

last_seen = sys.argv[1] if len(sys.argv) > 1 else ""
try:
    with open(sys.argv[2], encoding="utf-8") as f:
        releases = json.load(f)
except Exception:
    print("  Не смог разобрать ответ GitHub.")
    sys.exit(0)

if not isinstance(releases, list) or not releases:
    print("  Выпусков не нашлось.")
    sys.exit(0)

fresh = []
for rel in releases:
    tag = str(rel.get("tag_name", "")).lstrip("v")
    if last_seen and tag == last_seen:
        break
    fresh.append(rel)

if not fresh:
    print(f"  ✅ Ничего нового — у них по-прежнему {last_seen}.")
    sys.exit(0)

if not last_seen:
    fresh = releases[:3]

print(f"  Новых выпусков: {len(fresh)}\n")

# что нам интересно переносить
KEYWORDS = {
    "инструмент": ["tool", "toolset"],
    "память": ["memory", "memories", "recall"],
    "навыки": ["skill"],
    "голос": ["voice", "tts", "speech", "whisper"],
    "мессенджеры": ["telegram", "whatsapp", "gateway", "messaging"],
    "модели": ["model", "provider", "lmstudio", "local"],
    "русский": ["i18n", "locale", "language", "translat"],
}

for rel in fresh:
    tag = str(rel.get("tag_name", "?"))
    date = str(rel.get("published_at", ""))[:10]
    body = str(rel.get("body") or "")
    print(f"  ── {tag}   ({date})")

    hits = {}
    low = body.lower()
    for label, words in KEYWORDS.items():
        lines = [ln.strip(" -*#") for ln in body.splitlines()
                 if any(w in ln.lower() for w in words) and len(ln.strip()) > 12]
        if lines:
            hits[label] = lines[:3]

    if hits:
        for label, lines in hits.items():
            print(f"     [{label}]")
            for ln in lines:
                print(f"       · {ln[:110]}")
    else:
        first = [ln.strip(" -*#") for ln in body.splitlines() if len(ln.strip()) > 20][:2]
        for ln in first:
            print(f"       · {ln[:110]}")
    print()

PY

# запоминаем последнюю версию (из того же ответа, повторно в сеть не ходим)
NEWEST=$(python3 -c "
import json,sys
try:
    d=json.load(open(sys.argv[1], encoding='utf-8'))
    print(str(d[0].get('tag_name','')).lstrip('v') if d else '')
except Exception:
    print('')
" "$TMP_JSON" 2>/dev/null)
rm -f "$TMP_JSON"

if [ -n "$NEWEST" ]; then
    mkdir -p data
    printf '%s\n# последняя проверка: %s\n' "$NEWEST" "$(date '+%d.%m.%Y %H:%M')" > "$STATE"
fi

echo ""
echo "=========================================="
echo "  Что дальше"
echo "=========================================="
echo ""
echo "  Приглянулось что-то — скажи Клоду:"
echo "     «у Hermes появилось <название>, сделай похожее в Джарвисе»"
echo ""
echo "  Полный список изменений:"
echo "     https://github.com/NousResearch/hermes-agent/releases"
echo ""
read -r -p "Нажми Enter, чтобы закрыть окно. " _
