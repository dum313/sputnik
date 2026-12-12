"""Локальные предложения действий по исходному тексту и распознанным страницам."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import re

from flask import jsonify, request

import db
import inbox
import utils


_WEEKDAYS = (
    r"понедельник[ау]?", r"вторник[ау]?", r"сред[ауые]", r"четверг[ау]?",
    r"пятниц[ауые]", r"суббот[ауые]", r"воскресень[еюя]",
)
_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
           "августа", "сентября", "октября", "ноября", "декабря")
_RELATIVE = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
_DAY = (r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}(?:\.\d{4})?|\d{1,2}\s+(?:"
        + "|".join(_MONTHS) + r")(?:\s+\d{4})?|" + "|".join((*_RELATIVE, *_WEEKDAYS)) + r")")
_DATE = re.compile(rf"(?<![\w.])(?:(?:в|во|на|к|ко|до)\s+)?(?P<day>{_DAY})(?!\w|\.\d)"
                   r"(?:\s+(?:в\s+|к\s+|до\s+)?(?P<h>\d{1,2}):(?P<m>\d{2})(?!\d)"
                   r"|\s+(?:в|к|до)\s+(?P<hour>\d{1,2})(?![\w.:]))?", re.I)
_UNCERTAIN = re.compile(r"\b(?:или|либо|ориентировочно|примерно|около|наверное|возможно|"
                        r"вечером|утром|после обеда|следующ\w+|прошл\w+|через|при условии|если)\b", re.I)
_REFERENCE = re.compile(r"\b(?:версия|версии|договор от|счёт от|счет от|пункт|раздел)\s*$", re.I)
# Императив адресата и обещание автора дают разные предложения даже в одной фразе.
_FORMS = {
    "Отправить": ("пришл", "пришли", "присла", "отправ", "отошл", "вышл", "высл", "направ", "скин"),
    "Подготовить": ("подготов",), "Согласовать": ("согласу", "согласова"),
    "Подтвердить": ("подтверд", "подтверж"), "Проверить": ("провер",),
    "Уточнить": ("уточн",), "Позвонить": ("позвон", "перезвон"),
    "Оплатить": ("оплат",), "Передать": ("переда", "передай"),
    "Написать": ("напиш", "напис"), "Подписать": ("подпиш", "подпис"),
    "Ответить": ("ответи", "ответь", "ответим", "отвеч"), "Показать": ("покаж", "показа"),
    "Заказать": ("закаж", "заказа"), "Забрать": ("забер", "забра"),
    "Купить": ("купи", "купл"), "Сверить": ("свер",),
    "Дать": ("дад", "дай", "дайте", "дам", "дать"),
}
_PREFIXES = tuple((stem, title) for title, stems in _FORMS.items() for stem in stems)
_VERB = "(?:" + "|".join(re.escape(s) for s, _ in _PREFIXES) + r")[а-яё]*"
_ACTION = re.compile(rf"\b{_VERB}\b", re.I)
_NOUN = re.compile(r"\b(?:ответ|оплата|подтверждение|решение|звонок)\b", re.I)
_OBLIGATION = re.compile(r"\b(?:нужно|прошу|просим|необходимо|требуется)\s+([а-яё]+(?:ть|ти)(?:ся)?)\b", re.I)
_NEW_ACTION = rf"(?:(?:{_DAY}|(?:до|к|в|во|на)\s+{_DAY})\s+)?(?:(?:я|мы|вы|ты|они|вам|нам)\s+)?{_VERB}\b"
_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[^\W\d_]|[«—–-])|\n\s*\n|"
                    rf"(?:,\s*(?:(?:а|и)\s+)?|\s+и\s+|\n\s*)(?={_NEW_ACTION})|"
                    r"\n(?=\s*(?:[-•]|[^\n:]{1,35}:\s))", re.I)


def _date_value(raw, today):
    raw = raw.casefold()
    if raw in _RELATIVE:
        return today + timedelta(days=_RELATIVE[raw])
    for weekday, pattern in enumerate(_WEEKDAYS):
        if re.fullmatch(pattern, raw):
            return today + timedelta(days=(weekday - today.weekday()) % 7)
    if "-" in raw:
        return date.fromisoformat(raw)
    if "." in raw:
        parts = raw.split(".")
        day, month = map(int, parts[:2])
    else:
        parts = raw.split()
        day, month = int(parts[0]), 1 + _MONTHS.index(parts[1])
    year = int(parts[2]) if len(parts) == 3 else today.year + int((month, day) < (today.month, today.day))
    return date(year, month, day)


def _deadline(quote, captured):
    matches = [m for m in _DATE.finditer(quote) if not _REFERENCE.search(quote[:m.start()])]
    if len(matches) != 1 or _UNCERTAIN.search(quote):
        return "", "Уточните срок." if matches or _UNCERTAIN.search(quote) else "Срок в цитате не указан."
    match = matches[0]
    try:
        value = _date_value(match["day"], captured.date())
        hour = match["h"] or match["hour"]
        if hour is None:
            return value.isoformat(), ""
        at = datetime(value.year, value.month, value.day, int(hour), int(match["m"] or 0))
        return at.strftime("%Y-%m-%d %H:%M"), ""
    except (ValueError, OverflowError):
        return "", "Уточните дату и время."


_SPEAKER = re.compile(r"^(?:\[?[0-2]?\d:[0-5]\d\]?\s+)?([А-ЯЁа-яёA-Za-z][\w .-]{0,34}):\s+", re.I)


def _suggest(quote, captured, speaker):
    word = _ACTION.search(quote)
    noun = _NOUN.search(quote)
    obligation = _OBLIGATION.search(quote)
    due, note = _deadline(quote, captured)
    if not word and not obligation and not (noun and (due or _DATE.search(quote))):
        return None
    # Вопрос о прошлом или отказ не создают даже предварительного обещания.
    if quote.rstrip("»” ").endswith("?") and not re.search(r"\b(?:прошу|просим|пожалуйста)\b", quote, re.I):
        return None
    if re.search(r"\b(?:не\s+(?:надо|нужн[оы]|следует|потребуется|смож\w*|мог\w*|мож\w*|буд\w*|успе\w*)|"
                 r"отмен(?:ён|ен|яется)|уже\s+(?:отправ|получ|оплат))", quote, re.I):
        return None
    kind = ""
    title = " ".join(quote.split())
    if word:
        form = word[0].casefold()
        past = form.endswith(("ли", "ла", "ло", "ил", "ал", "ено", "ена", "лен", "лены", "лено")) and form != "пришли"
        if past or re.search(r"\bне\s+$", quote[:word.start()], re.I):
            return None
        base = next(label for prefix, label in _PREFIXES if form.startswith(prefix))
        if re.search(r"\b(?:мы|я)\s*$", quote[:word.start()], re.I) or form.endswith(("ём", "ем", "им", "шлю", "лю", "чу", "шу", "ню", "жаю")) or form == "дам":
            kind = "watch"
        elif form.endswith(("йте", "ите", "ьте", "шь", "ть", "ти")) or re.search(r"\bвы\s*$", quote[:word.start()], re.I):
            kind = "task"
        if speaker == "own":
            kind = {"task": "watch", "watch": "task"}.get(kind, "")
        elif speaker == "unknown":
            kind = ""
        rest = quote[word.end():]
        if due:
            rest = _DATE.sub("", rest)
        rest = " ".join(rest.strip(" ,.;:!?—–»«").split())
        title = (base + " " + rest).strip()
        if kind == "watch":
            title = "Проверить ответ" if base == "Ответить" or (base == "Дать" and rest.lower() == "ответ") else "Проверить результат — " + title
    elif obligation:
        kind = "task"
    if not kind:
        note = "Уточните, кто выполняет действие. " + note
    return {"kind": kind, "title": title[:500], "due": due, "note": note.strip(), "quote": quote}


def candidates(text, captured_at, page):
    captured = datetime.fromisoformat(captured_at)
    rows = {}
    speaker = "incoming"
    for segment in _SPLIT.split(text):
        quote = segment.strip(" \t\r\n,;•")
        if not quote:
            continue
        label = _SPEAKER.match(quote)
        if label:
            name = label[1].casefold()
            if name in {"вы", "я", "от меня", "исходящее", "me"}:
                speaker = "own"
            elif name in {"собеседник", "собеседница", "входящее", "отправитель"}:
                speaker = "incoming"
            else:
                speaker = "unknown"
        draft = _suggest(quote, captured, speaker)
        if draft:
            # PDFKit и OCR могут прочитать одну строку с отличиями в пробелах/регистре.
            normal = " ".join(quote.casefold().replace("ё", "е").strip(".!?").split())
            key = hashlib.sha256(f"{page}/{normal}".encode()).hexdigest()
            rows.setdefault(key, {"key": key, **draft})
    return rows


def _source(conn, identity, page):
    entry = conn.execute("SELECT source,text,source_url,captured_at,reviewed_at FROM inbox_entries WHERE id=?",
                         (identity,)).fetchone()
    if not entry:
        raise KeyError
    if entry["source"] == "attachment":
        from attachments_inbox import _schema as attachments_schema
        attachments_schema(conn)
        file = conn.execute("SELECT page_count,state FROM inbox_attachments WHERE id=?", (identity,)).fetchone()
        if not file or not 1 <= page <= max(file["page_count"], 1):
            raise KeyError
        row = conn.execute("SELECT text FROM inbox_attachment_pages WHERE id=? AND page=?", (identity, page)).fetchone()
        if not row:
            raise inbox.Conflict("На этой странице ещё нет распознанного текста. Проверьте состояние вложения.")
        return entry, row["text"], max(1, file["page_count"])
    if page or entry["source"] == "voice":
        raise ValueError("Выберите текст переписки или страницу вложения.")
    return entry, entry["text"], 0


def _confirm(conn, identity, page, entry, rows, items, known):
    if not isinstance(items, list) or not 1 <= len(items) <= 30:
        raise ValueError("Выберите от одного до 30 предложений.")
    now = utils.krasnoyarsk_now()
    position = conn.execute("SELECT COALESCE(MAX(position)+1,0) FROM inbox_tasks WHERE entry_id=?", (identity,)).fetchone()[0]
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str) or item["key"] not in rows:
            raise ValueError("Предложение не найдено в источнике.")
        key, action = item["key"], item.get("kind")
        if action not in ("task", "watch"):
            raise ValueError("Укажите, кто выполняет действие.")
        [(title, due, _)] = inbox._tasks(action, [item])
        digest = hashlib.sha256(json.dumps([action,title,due],ensure_ascii=False).encode()).hexdigest()
        if key in known:
            if known[key] != digest:
                raise inbox.Conflict("Это предложение уже подтвердили с другими значениями.")
            continue
        if entry["reviewed_at"]:
            raise inbox.Conflict("Входящее уже разобрано.")
        draft = rows[key]
        if not due and _DATE.search(draft["quote"]) and item.get("without_due") is not True:
            raise ValueError("Уточните дату или явно выберите «Без срока».")
        inbox._create_review_task(conn, identity, position, action, title, due, None, draft["quote"], entry["source_url"], now)
        conn.execute("INSERT INTO intake_confirmations VALUES(?,?,?,?,?,?)",
                     (identity, position, key, page, draft["quote"], digest))
        conn.execute("INSERT INTO inbox_decisions VALUES(?,?,?,?)", (identity, "intake-" + key, now.isoformat(), action))
        known[key] = digest
        position += 1


def evidence(task_id):
    with db.transaction() as conn:
        inbox._schema(conn)
        row = conn.execute("""SELECT c.entry_id,c.page,e.text AS name FROM intake_confirmations c
                              JOIN inbox_tasks t ON t.entry_id=c.entry_id AND t.position=c.position
                              JOIN inbox_entries e ON e.id=c.entry_id WHERE t.task_id=?""", (task_id,)).fetchone()
        return dict(row) if row else None


def register(app):
    @app.route("/api/inbox/<uuid:identity>/actions", methods=["GET", "POST"])
    def actions(identity):
        try:
            page = int(request.args.get("page", "0"))
            offset = int(request.args.get("after", "0"))
            if not 0 <= page <= 2**31-1 or not 0 <= offset <= 100000:
                raise ValueError("Проверьте номер страницы.")
            identity = str(identity)
            with db.transaction() as conn:
                inbox._schema(conn)
                entry, source, count = _source(conn, identity, page)
                rows = candidates(source, entry["captured_at"], page)
                known = dict(conn.execute("SELECT candidate,signature FROM intake_confirmations WHERE entry_id=?", (identity,)))
                if request.method == "POST":
                    body = request.get_json(silent=True)
                    if not isinstance(body, dict):
                        raise ValueError("Выберите действия.")
                    _confirm(conn, identity, page, entry, rows, body.get("items"), known)
                remaining = [v for k,v in rows.items() if k not in known]
                return jsonify(items=remaining[offset:offset+30], next=offset+30 if len(remaining)>offset+30 else None,
                               page=page, pages=count, confirmed=sum(k in known for k in rows),
                               reviewed=bool(entry["reviewed_at"]), source_url=entry["source_url"])
        except KeyError:
            return jsonify(error="Источник не найден."),404
        except inbox.Conflict as error:
            return jsonify(error=str(error)),409
        except (TypeError, ValueError, OverflowError) as error:
            return jsonify(error=str(error)),400
