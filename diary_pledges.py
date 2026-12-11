"""Карточки явных обещаний из исходных реплик локального дневника."""

import hashlib
import os
import re
import stat

import config


_NOTE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.md")
_PAGE_SIZE = 20  # дней дневника на страницу
# Первое лицо без метки в личной голосовой заметке — автор заметки.
# В размеченном диалоге имя говорящего берём именно из метки.
_LABEL = re.compile(r"^([A-Za-zА-Яа-яЁё][\w-]*(?: [\w-]+){0,2}):(?=\s|$)\s*")
_OWNER_LABELS = {"я", "автор", "я сам", "я сама", "владелец"}
_UNKNOWN_LABEL = re.compile(r"(?:спикер|участник|голос|говорящий|speaker)\s*[-_]?\s*\d+", re.I)
_VERBS = (
    ("обещаю", "обещает"), ("обязуюсь", "обязуется"), ("берусь", "берётся"),
    ("пришлю", "пришлёт"), ("вышлю", "вышлет"), ("отправлю", "отправит"),
    ("передам", "передаст"), ("покажу", "покажет"), ("дам", "даст"),
    ("позвоню", "позвонит"), ("перезвоню", "перезвонит"), ("напишу", "напишет"),
    ("подготовлю", "подготовит"), ("сделаю", "сделает"), ("проверю", "проверит"),
    ("принесу", "принесёт"), ("привезу", "привезёт"), ("верну", "вернёт"),
    ("заберу", "заберёт"), ("куплю", "купит"), ("оплачу", "оплатит"),
    ("уточню", "уточнит"), ("согласую", "согласует"), ("запишу", "запишет"),
    ("закажу", "закажет"), ("заеду", "заедет"), ("схожу", "сходит"),
    ("закончу", "закончит"), ("загружу", "загрузит"), ("подпишу", "подпишет"),
    ("отвечу", "ответит"), ("распечатаю", "распечатает"), ("исправлю", "исправит"),
)


def _verb_pattern(words):
    return re.compile(r"\b(?:" + "|".join(word.replace("ё", "[её]") for word in words) + r")\b", re.I)


_FIRST = _verb_pattern(first for first, _ in _VERBS)
_THIRD = _verb_pattern([third for _, third in _VERBS] + ["обещал", "обещала", "пообещал", "пообещала"])
_UNCERTAIN = re.compile(
    r"\b(?:не|если|бы|возможно|наверное|может быть|вряд ли|попробую|постараюсь|"
    r"кажется|может|надеюсь|думал|думала|хотел|хотела|мечтаю|будто|якобы|кажись|неужели|разве)\b", re.I,
)
_DUE = re.compile(
    r"\b(?:(?:до|к|в|во|на)\s+)?(?:сегодня|завтра|послезавтра|"
    r"понедельник[ау]?|вторник[ау]?|сред[уеы]|четверг[ау]?|пятниц[уеы]|"
    r"суббот[уеы]|воскресень[еяю]|выходны[емх]|"
    r"\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)|"
    r"\d{1,2}[.]\d{1,2}(?:[.]\d{4})?)(?:\s+(?:утром|вечером|днём|днем|в\s+\d{1,2}:\d{2}))?\b"
    r"|\b(?:на следующей неделе|к концу (?:дня|недели|месяца)|через (?:час|день|неделю))\b"
    r"|\b(?:к|в|до)\s+\d{1,2}:\d{2}\b|\b(?:утром|вечером|дн[её]м)\b", re.I,
)
_ROLE = re.compile(r"\b(?:мастер|коллега|курьер|менеджер|продавец|покупатель|редактор|"
                   r"дизайнер|координатор|организатор|исполнитель|тренер|методист|"
                   r"преподаватель|партн[её]р|заказчик|подрядчик|инженер|врач|"
                   r"собеседни[кц]а?|он|она)\b", re.I)
_DIALOGUE = re.compile(
    r"(?mi)^\s*[-–—]\s+|(?:^|\s)[—–]\s+[Яя]\b|"
    r"(?:^|запись\s+|расшифровка\s+|\*Запись:\s*)(?:встреч[аи]|совещани[ея]|"
    r"переговор(?:ы|ов)|диалог[аи]?|собеседование)\b"
)
_SENTENCE = re.compile(r".+?(?:[!?]+|[.](?!\d)|$)", re.S)
_CLAUSE_BREAK = re.compile(r";\s*|,\s*(?:а|но|и)\s+", re.I)


def _classify(clause, speaker):
    if _UNCERTAIN.search(clause):
        return None
    first = _FIRST.search(clause)
    third = _THIRD.search(clause)
    if third and first:  # косвенная речь или несколько исполнителей
        return None
    if first:
        if speaker is None:
            return None
        return ("mine", "Я") if speaker.casefold() in _OWNER_LABELS else ("waiting", speaker)
    if third:
        prefix = clause[:third.start()]
        if re.search(r"\bя\s*$", prefix, re.I):
            return "mine", "Я"
        actors = list(_ROLE.finditer(prefix))
        if actors:
            return "waiting", actors[-1].group()
        # Собственное имя допускаем только непосредственно перед глаголом.
        actor = re.search(r"(?:^|\s)([А-ЯЁ][а-яё-]{1,30})\s*$", prefix)
        if actor and not _DUE.fullmatch(actor[1]) and actor[1].casefold() not in {
            "это", "всё", "все", "тогда", "потом", "письмо", "заказ", "заявка",
        }:
            return "waiting", actor[1]
    return None


def _speaker(label):
    if _UNKNOWN_LABEL.fullmatch(label) or _DIALOGUE.search(label):
        return None
    return label


def _line_pledges(line, speaker):
    prefix = re.match(r"^[-–—]\s+", line)
    prefix_len = prefix.end() if prefix else 0
    if prefix:
        speaker = None
    label = _LABEL.match(line[prefix_len:])
    if label:
        speaker = _speaker(label[1])
        start = prefix_len + label.end()
    else:
        start = prefix_len
    for sentence in _SENTENCE.finditer(line, start):
        sentence_start = sentence.start() + len(sentence[0]) - len(sentence[0].lstrip())
        new_label = _LABEL.match(line[sentence_start:sentence.end()])
        if new_label:
            speaker = _speaker(new_label[1])
            sentence_start += new_label.end()
        if "?" in sentence[0]:
            continue
        # Условие или отрицание в одной части предложения не отбрасывает
        # независимое обещание после «а/но». Запятые внутри условия сохраняем.
        pos = sentence_start
        for boundary in [*_CLAUSE_BREAK.finditer(line, pos, sentence.end()), None]:
            end = boundary.start() if boundary else sentence.end()
            clause = line[pos:end].strip()
            offset = pos + len(line[pos:end]) - len(line[pos:end].lstrip())
            owner = _classify(clause, speaker)
            if owner:
                due = _DUE.search(clause)
                yield offset, clause, owner, due[0] if due else ""
            if boundary:
                pos = boundary.end()


def _cards(name, content):
    lines = content.splitlines()
    boundaries = [i for i, line in enumerate(lines) if line.startswith("## 🎙")]
    for section, stop in zip(boundaries, boundaries[1:] + [len(lines)]):
        end = next((i for i in range(section+1, stop)
                    if lines[i].startswith(("<!-- diary-run:", "> 🧠", "> ✅", "## "))), stop)
        block = lines[section+1:end]
        # Первый голос не обязан быть владельцем Mac. Для встреч и
        # многоголосых записей используем лишь явную атрибуцию реплики.
        dialogue = any(_DIALOGUE.search(line.replace("_", " ")) or _LABEL.match(line.lstrip("—–- "))
                       for line in block)
        speaker = None if dialogue else "Я"
        for number, raw in enumerate(block, section+2):
            line = raw.strip()
            if not line or line.startswith(("*Запись:", ">", "#", "<!--")):
                continue
            for start, quote, (group, actor), due in _line_pledges(line, speaker):
                column = len(raw) - len(raw.lstrip()) + start
                anchor = hashlib.sha256(f"{number}:{column}:{actor}:{quote}".encode()).hexdigest()
                yield {
                    "note": name, "anchor": anchor, "line": number, "column": column,
                    "actor": actor, "group": group, "quote": quote, "due": due,
                }
            if line.startswith(("—", "–", "- ")):
                speaker = None
            for sentence in _SENTENCE.finditer(line):
                label = _LABEL.match(sentence[0].lstrip("—–- "))
                if label:
                    speaker = _speaker(label[1])


def _read_note(name):
    if not _NOTE.fullmatch(name):
        raise ValueError("Некорректное имя заметки")
    # Не следуем по ссылке и не открываем устройство вместо файла расшифровки.
    fd = os.open(os.path.join(config.DIARY_NOTES_DIR, name),
                 os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise FileNotFoundError
        return stream.read()


def list_page(before=""):
    if before and not _NOTE.fullmatch(before):
        raise ValueError("Некорректная страница")
    try:
        with os.scandir(config.DIARY_NOTES_DIR) as entries:
            names = sorted((e.name for e in entries if _NOTE.fullmatch(e.name)
                            and (not before or e.name < before) and e.is_file(follow_symlinks=False)),
                           reverse=True)
    except FileNotFoundError:
        names = []
    items = []
    unreadable = 0
    for name in names[:_PAGE_SIZE]:
        try:
            content = _read_note(name)
        except FileNotFoundError:  # заметку удалили во время обхода
            continue
        except (OSError, UnicodeError):
            unreadable += 1
            continue
        items.extend(reversed(list(_cards(name, content))))
    return {"items": items, "unreadable": unreadable, "before": names[_PAGE_SIZE - 1] if len(names) > _PAGE_SIZE else ""}


def source(name, anchor):
    if not re.fullmatch(r"[0-9a-f]{64}", anchor):
        raise ValueError("Некорректная ссылка на реплику")
    content = _read_note(name)
    card = next((item for item in _cards(name, content) if item["anchor"] == anchor), None)
    if not card:
        raise FileNotFoundError
    lines = content.splitlines()
    i = card["line"] - 1
    start = card["column"]
    end = start + len(card["quote"])
    before = [line for line in lines[max(0, i-2):i] if not line.startswith("<!--")]
    after = []
    for line in lines[i+1:i+3]:
        if line.startswith(("<!--", ">", "#")):
            break
        after.append(line)
    return dict(card, before="\n".join(before + [lines[i][:start]]),
                after="\n".join([lines[i][end:]] + after))


def chat_group(message):
    query = str(message or "").lower().strip(" ?.!")
    return {
        "что я обещал": "mine", "что я обещала": "mine",
        "чего жду от других": "waiting", "чего я жду от других": "waiting",
        "что мне обещали": "waiting",
        "что я обещал и чего жду от других": "all",
        "что я обещал и что обещали мне": "all",
    }.get(" ".join(query.split()))


def chat_answer(group):
    page = list_page()
    items = page["items"]
    titles = {"mine": "Сделать мне", "waiting": "Жду от других"}
    groups = list(titles) if group == "all" else [group]
    lines = [f"{titles[key]} — {sum(item['group'] == key for item in items)}."
             for key in groups]
    if page["unreadable"]:
        lines.append("Часть заметок не удалось прочитать.")
    if page["before"]:
        lines.append("Показаны последние 20 дней с записями.")
    lines.append("Откройте обещания, чтобы посмотреть исходные реплики.")
    return "\n".join(lines)
