"""Карточки явных обещаний из исходных реплик локального дневника."""

from datetime import datetime, timedelta
import hashlib
import os
import re
import stat

import config
import db
import repo_tasks
import tasks_planner
import utils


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


def _recordings(content, recording_filter=None):
    lines = content.splitlines()
    boundaries = [i for i, line in enumerate(lines) if line.startswith("## 🎙")]
    section_counts = {}
    for section, stop in zip(boundaries, boundaries[1:] + [len(lines)]):
        end = next((i for i in range(section+1, stop)
                    if lines[i].startswith(("<!-- diary-run:", "<!-- diary-audio:", "> 🧠", "> ✅", "## "))), stop)
        block = lines[section+1:end]
        recorded_time = lines[section].removeprefix("## 🎙").strip()
        recording = (recorded_time, next((line for line in block if line.startswith("*Запись:")), ""))
        # Координата проверяет текущую цитату. Состояние привязано к записи и
        # тексту, чтобы вставленный выше абзац не породил вторую задачу.
        occurrence = section_counts.get(recording, 0)
        section_counts[recording] = occurrence + 1
        if recording_filter is not None and not recording_filter("\n".join(block)):
            continue
        marker = re.fullmatch(r"<!-- diary-(?:run|audio):([a-f0-9]{32}) -->", lines[end]) if end < stop else None
        origin = ("audio", marker[1]) if marker else ("note", *recording, str(occurrence))
        yield section, recorded_time, origin, block


def _cards(name, content, recording_filter=None):
    for section, recorded_time, origin, block in _recordings(content, recording_filter):
        seen = {}
        if origin[0] == "note":
            origin = (*origin, name)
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
                key = (actor, quote)
                repeat = seen.get(key, 0)
                seen[key] = repeat + 1
                parts = (*origin, actor, quote, str(repeat))
                source_key = hashlib.sha256("\0".join(parts).encode()).hexdigest()
                yield {
                    "note": name, "anchor": anchor, "source_key": source_key, "line": number, "column": column,
                    "actor": actor, "group": group, "quote": quote, "due": due,
                    "recorded_time": recorded_time,
                }
            if line.startswith(("—", "–", "- ")):
                speaker = None
            for sentence in _SENTENCE.finditer(line):
                label = _LABEL.match(sentence[0].lstrip("—–- "))
                if label:
                    speaker = _speaker(label[1])


def _questions(name, content, recording_filter=None):
    for section, _, _, block in _recordings(content, recording_filter):
        for number, raw in enumerate(block, section + 2):
            if raw.lstrip().startswith(("*Запись:", ">", "#", "<!--")):
                continue
            for sentence in _SENTENCE.finditer(raw):
                text = sentence.group().strip()
                if not text.endswith("?"):
                    continue
                column = sentence.start() + len(sentence.group()) - len(sentence.group().lstrip())
                anchor = hashlib.sha256(f"?:{number}:{column}:{text}".encode()).hexdigest()
                yield {"note": name, "line": number, "column": column, "anchor": anchor, "quote": text}


def without_pledges(text, source_file):
    """Удалить отдельные явные обещания из текста для автоматического разбора задач."""
    prefix = f"## 🎙\n*Запись: {source_file}*\n"
    lines = (prefix + text).splitlines()
    spans = {}
    for card in _cards("", "\n".join(lines)):
        spans.setdefault(card["line"] - 1, []).append((card["column"], len(card["quote"])))
    if not spans:
        return text
    for row, ranges in spans.items():
        for start, length in reversed(ranges):
            lines[row] = lines[row][:start] + lines[row][start+length:]
        label = _LABEL.match(lines[row].strip())
        rest = lines[row].strip()[label.end():] if label else lines[row]
        if not re.sub(r"\b(?:а|но|и)\b|[\s,;:.—–-]+", "", rest, flags=re.I):
            lines[row] = ""
    return "\n".join(lines[2:]).strip()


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


_TRACKING_SELECT = """
    SELECT p.source_key, p.received, p.revision, t.id AS task_id, t.done, t.due
    FROM pledge_tracking AS p LEFT JOIN tasks AS t ON t.id = p.task_id
"""


class PledgeConflict(ValueError):
    """Карточка уже изменилась в другом окне."""


def _tracking(group, row):
    task_id = row["task_id"] if row else None
    status = "open"
    if row and row["received"]:
        status = "received"
    elif task_id is not None:
        if group == "mine":
            status = "done" if row["done"] else "planned"
        else:
            status = "checked" if row["done"] else "watching"
    return {"status": status, "closed": status in {"done", "received"},
            "task_id": task_id, "check_due": row["due"] if status == "watching" else None,
            "revision": row["revision"] if row else 0}


def _own_due(card):
    # Относительный срок считается от записи, даже если её разобрали через неделю.
    when = datetime.fromisoformat(card["note"][:-3])
    recorded_time = card["recorded_time"]
    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", recorded_time):
        hour, minute = map(int, recorded_time.split(":"))
        when = when.replace(hour=hour, minute=minute)
    phrase = re.sub(r"^(?:к|до|во?|на) ", "", card["due"].lower())
    simple = tasks_planner._parse_due(phrase, now=when)
    if simple:
        return simple
    offsets = {"через день": 1, "через неделю": 7}
    if phrase in offsets:
        return (when + timedelta(days=offsets[phrase])).strftime("%Y-%m-%d")
    if phrase == "через час" and recorded_time:
        return (when + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    # При словах «утром» или «вечером» сохраняем день без выдуманного часа.
    months = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
    month_day = re.fullmatch(r"(\d{1,2}) (" + "|".join(months) + r")(?: в (\d{1,2}:\d{2}))?", phrase)
    if month_day:
        date = f"{month_day[1]}.{months.index(month_day[2])+1}"
        return tasks_planner._parse_due(date + (" " + month_day[3] if month_day[3] else ""), now=when)
    weekdays = ("понедельник", "вторник", "сред", "четверг", "пятниц", "суббот", "воскресень")
    for weekday, stem in enumerate(weekdays):
        if phrase.startswith(stem):
            day = when + timedelta(days=(weekday - when.weekday()) % 7)
            clock = re.search(r" в (\d{1,2}:\d{2})$", phrase)
            return tasks_planner._parse_due(day.date().isoformat() + (" " + clock[1] if clock else ""))
    return None


def change_tracking(note, anchor, action, revision, due=None, existing_task_id=None):
    if not isinstance(note, str) or not isinstance(anchor, str) or type(revision) is not int or revision < 0:
        raise ValueError("Обновите карточку обещания.")
    card = source(note, anchor)
    waiting = card["group"] == "waiting"
    if action not in (("watch", "receive") if waiting else ("plan", "link")) + ("reopen",):
        raise ValueError("Недоступное действие для этой карточки.")
    if action == "link" and (type(existing_task_id) is not int or not 0 < existing_task_id < 2**63):
        raise ValueError("Выберите существующую задачу.")
    if action == "watch":
        if not isinstance(due, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}", due):
            raise ValueError("Укажите дату и время проверки по Красноярску.")
        due = tasks_planner._parse_due(due)
        if not due:
            raise ValueError("Укажите существующие дату и время.")
    with db.transaction() as conn:
        args = (card["source_key"],)
        def read():
            row = conn.execute(_TRACKING_SELECT + " WHERE p.source_key=?", args).fetchone()
            return _tracking(card["group"], row)
        old = read()
        status, task_id = old["status"], old["task_id"]
        already_applied = ((action == "receive" and status == "received")
                           or (action == "plan" and status in {"planned", "done"})
                           or (action == "link" and task_id == existing_task_id)
                           or (action == "watch" and status == "watching" and old["check_due"] == due)
                           or (action == "reopen" and status == "open"))
        if already_applied:
            return old
        if revision != old["revision"] or (old["closed"] != (action == "reopen")):
            raise PledgeConflict("Карточка уже изменилась. Обновите список обещаний.")
        if action == "watch":
            if due <= utils.krasnoyarsk_now().strftime("%Y-%m-%d %H:%M"):
                raise ValueError("Выберите будущее время проверки по Красноярску.")
            if status == "watching":
                repo_tasks.set_due(task_id, due, conn=conn)
            else:
                task_id = repo_tasks.add_task("Проверить обещание: " + card["quote"], due, conn=conn)["id"]
        elif action == "link":
            candidate = repo_tasks.get_task(existing_task_id)
            occupied = conn.execute("SELECT 1 FROM pledge_tracking WHERE task_id=?", (existing_task_id,)).fetchone()
            if not candidate or candidate["done"] or occupied or task_id:
                raise PledgeConflict("Эта задача закрыта, удалена или уже связана с обещанием.")
            task_id = existing_task_id
        elif action == "plan":
            task_id = repo_tasks.add_task(card["quote"], _own_due(card), conn=conn)["id"]
        elif action == "receive" and task_id:
            repo_tasks.complete_task(task_id, conn=conn,
                                     activity_at=utils.krasnoyarsk_now().replace(tzinfo=None).isoformat(timespec="seconds"),
                                     activity_data={"source": "pledges"})
        elif action == "reopen":
            task_id = None
        conn.execute("""
            INSERT INTO pledge_tracking (source_key,task_id,received,revision) VALUES (?,?,?,1)
            ON CONFLICT(source_key) DO UPDATE SET task_id=excluded.task_id,
                received=excluded.received, revision=pledge_tracking.revision+1
        """, (*args, task_id, int(action == "receive")))
        return read()


def list_page(before="", *, recording_filter=None):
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
    questions = []
    for name in names[:_PAGE_SIZE]:
        try:
            content = _read_note(name)
        except FileNotFoundError:  # заметку удалили во время обхода
            continue
        except (OSError, UnicodeError):
            unreadable += 1
            continue
        items.extend(reversed(list(_cards(name, content, recording_filter))))
        if recording_filter is not None:
            questions.extend(reversed(list(_questions(name, content, recording_filter))))
    # Повторная расшифровка одного аудиофайла ссылается на прежнюю задачу.
    unique = {}
    for item in items:
        unique.setdefault(item["source_key"], item)
    items = list(unique.values())
    keys = list(unique)
    for start in range(0, len(keys), 500):
        batch = keys[start:start+500]
        placeholders = ",".join("?" for _ in batch)
        rows = db.get_connection().execute(_TRACKING_SELECT + f" WHERE p.source_key IN ({placeholders})", batch)
        tracked = {row["source_key"]: row for row in rows}
        for key in batch:
            item = unique[key]
            item.update(_tracking(item["group"], tracked.get(key)))
    page = {"items": items, "unreadable": unreadable, "before": names[_PAGE_SIZE - 1] if len(names) > _PAGE_SIZE else ""}
    if recording_filter is not None:
        page["questions"] = questions
    return page


def source(name, anchor, *, question=False):
    if not re.fullmatch(r"[0-9a-f]{64}", anchor):
        raise ValueError("Некорректная ссылка на реплику")
    content = _read_note(name)
    entries = _questions if question else _cards
    card = next((item for item in entries(name, content) if item["anchor"] == anchor), None)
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
    items = [item for item in page["items"] if not item["closed"]]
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
