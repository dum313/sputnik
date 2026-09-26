#!/bin/bash
# Пересобирает индекс git так, чтобы наружу ушёл только код,
# и проверяет результат ДО того, как что-то уедет на GitHub.
#
# Почему это нужно: в индекс когда-то попали 268 файлов, включая
# data/knowledge/застройщики.json с 66 телефонами менеджеров. На уже
# добавленные файлы .gitignore не действует — они ушли бы в первый коммит.
#
# Запуск: двойной клик, либо ./Подготовить-к-GitHub.command

cd "$(dirname "$0")" || exit 1
echo "╔════════════════════════════════════════════╗"
echo "║   Подготовка Джарвиса к публикации         ║"
echo "╚════════════════════════════════════════════╝"
echo

if [ -n "$(git log --oneline 2>/dev/null)" ]; then
    echo "⚠ В репозитории уже есть коммиты."
    echo "  Этот скрипт рассчитан на чистую историю. Останавливаюсь."
    echo; read -n 1 -s -r -p "Enter для выхода"; exit 1
fi

echo "· Пересобираю индекс с нуля (файлы на диске не трогаются)…"
rm -f .git/index .git/index.lock
git add . || { echo "✗ git add не прошёл"; read -n 1 -s -r; exit 1; }

echo "· Проверяю, не просочилось ли лишнее…"
echo
УТЕЧКА=0
while IFS= read -r шаблон; do
    # Из data/ разрешены ровно два файла-примера, остальное — рабочие данные.
    НАЙДЕНО=$(git -c core.quotepath=false ls-files | grep -E "$шаблон" \
        | grep -vE '^data/(\.gitkeep|mcp-servers\.example\.json)$')
    if [ -n "$НАЙДЕНО" ]; then
        echo "  ✗ НАЙДЕНО ПО ШАБЛОНУ «$шаблон»:"
        echo "$НАЙДЕНО" | sed 's/^/      /'
        УТЕЧКА=1
    fi
done <<'ШАБЛОНЫ'
^data/
^design/
^\.env$
klienty
АУДИТ
ШАБЛОНЫ

# Отдельно — поиск живых секретов и телефонов в том, что реально уйдёт.
python3 - <<'PY'
import subprocess, re, io, os, sys
файлы = subprocess.run(["git","-c","core.quotepath=false","ls-files"],
                       capture_output=True, text=True).stdout.split("\n")
тел = re.compile(r"(?:\+7|\b8)[\s\-(]?\d{3}[\s\-)]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")
сек = re.compile(r"(sk-ant-api|ghp_[A-Za-z0-9]{20,}|\d{8,10}:AA[\w\-]{30,})")
плохо = []
for p in файлы:
    p = p.strip()
    if not p or not os.path.isfile(p) or p.startswith("tests/"):
        continue
    if os.path.splitext(p)[1].lower() in (".png",".jpg",".jpeg",".gif"):
        continue
    try: t = io.open(p, encoding="utf-8", errors="replace").read()
    except Exception: continue
    ф = []
    if сек.search(t): ф.append("секрет")
    # Явные заглушки не считаем утечкой: 000-00-00, 999 000 11 22 и подобные.
    # Признак — длинная цепочка нулей или повтор одной цифры в номере.
    def заглушка(ном):
        ц = re.sub(r"\D", "", ном)
        return "0000" in ц or "1111" in ц or "999000" in ц or len(set(ц)) <= 3
    н = {x for x in тел.findall(t) if not заглушка(x)}
    if н: ф.append(f"телефон: {sorted(н)[:2]}")
    if ф: плохо.append(f"      {p} — {', '.join(ф)}")
if плохо:
    print("  ✗ ЖИВЫЕ ДАННЫЕ В ФАЙЛАХ:"); print("\n".join(плохо)); sys.exit(1)
PY
[ $? -ne 0 ] && УТЕЧКА=1

echo
if [ "$УТЕЧКА" -eq 1 ]; then
    echo "✗ НЕ ПУБЛИКУЙ. Сначала убери найденное выше."
    echo; read -n 1 -s -r -p "Enter для выхода"; exit 1
fi

echo "✓ Чисто. К публикации готово: $(git -c core.quotepath=false ls-files | wc -l | tr -d ' ') файлов."
echo
echo "Дальше сделай первый коммит:"
echo "    git commit -m \"Джарвис: локальный ИИ-помощник риелтора\""
echo
echo "Затем создай пустой репозиторий на github.com (без README) и:"
echo "    git remote add origin https://github.com/ТВОЙ-ЛОГИН/jarvis.git"
echo "    git push -u origin master"
echo
read -n 1 -s -r -p "Enter для выхода"
