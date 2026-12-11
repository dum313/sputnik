"""Локальный полнотекстовый индекс и адресуемые фрагменты документов."""

from __future__ import annotations

from contextlib import contextmanager
import io
from itertools import chain
import os
from pathlib import Path
import re
import sqlite3
import stat
import unicodedata
import xml.etree.ElementTree as ET
import zipfile


FORMATS = {".md", ".txt", ".py", ".json", ".pdf", ".docx"}
PASSAGE_LENGTH = 900
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
QUESTION_WORDS = {"где", "когда", "какой", "какая", "какие", "какое", "как", "что",
                  "какого", "каком", "какую", "которого", "сколько", "можно", "должен",
                  "должна", "мы", "мне", "у", "нас", "по", "на", "до", "из", "в", "с",
                  "и", "а", "ли", "найди", "покажи"}
# Разные части речи у обычных вопросов к документу имеют разную основу.
WORD_FAMILIES = (("верну", "возврат"), ("оплат", "платеж"), ("стоимост", "цен"))


def normalize(text):
    return unicodedata.normalize("NFC", text).casefold().replace("ё", "е")


def query_groups(query):
    words = list(dict.fromkeys(re.findall(r"[^\W_]+", normalize(query))))
    if "числа" in words and any(words[i:i+3] == ["до", "какого", "числа"] for i in range(len(words) - 2)):
        words.remove("числа")
    important = [w for w in words if w not in QUESTION_WORDS] or words
    return [_variants(word) for word in important]


def _prefix(word):
    # Для русских падежей ищем общий префикс; короткие слова оставляем целыми.
    if len(word) >= 5 and re.fullmatch("[а-я]+", word):
        stem = re.sub(r"(ыми|ими|ого|его|ому|ему|ами|ями|ов|ев|ей|ам|ям|ах|ях|ой|ий|ый|ая|ое|ые|ие|у|ю|а|я|ы|и|е|о)$", "", word)
        if len(stem) >= 3:
            return stem
    return word


def _variants(word):
    prefix = _prefix(word)
    for family in WORD_FAMILIES:
        if any(word.startswith(stem) for stem in family):
            return family
    return (prefix,)


def _pieces(text):
    text = unicodedata.normalize("NFC", text.strip())
    start = 0
    while start < len(text):
        stop = min(start + PASSAGE_LENGTH, len(text))
        if stop < len(text):
            space = text.rfind(" ", start + PASSAGE_LENGTH // 2, stop)
            if space >= 0:
                stop = space
        yield text[start:stop]
        if stop == len(text):
            break
        # Перекрытие сохраняет фразы, проходящие через границу длинного абзаца.
        next_start = text.find(" ", max(start + 1, stop - 120), stop)
        start = next_start + 1 if next_start >= 0 else stop
        while start < len(text) and text[start].isspace():
            start += 1


def _docx_paragraphs(stream):
    with zipfile.ZipFile(stream) as archive:
        info = archive.getinfo("word/document.xml")
        if info.file_size > 64 * 1024 * 1024:
            raise ValueError("Основная часть DOCX слишком велика")
        with archive.open(info) as content:
            number = 0
            for _, node in ET.iterparse(content, events=("end",)):
                if node.tag != WORD + "p":
                    continue
                number += 1
                fragments = []
                for child in node.iter():
                    if child.tag == WORD + "t":
                        fragments.append(child.text or "")
                    elif child.tag in (WORD + "tab", WORD + "br"):
                        fragments.append(" ")
                text = "".join(fragments)
                yield f"Абзац {number}", text
                node.clear()


def _pages_or_paragraphs(stream, extension):
    if extension == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(stream)
        for number, page in enumerate(reader.pages, 1):
            yield f"Страница {number}", page.extract_text() or ""
    elif extension == ".docx":
        yield from _docx_paragraphs(stream)
    else:
        reader = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace")
        try:
            lines = []
            number = 0
            for line in reader:
                if line.strip():
                    lines.append(line.rstrip("\r\n"))
                elif lines:
                    number += 1
                    yield f"Абзац {number}", "\n".join(lines)
                    lines = []
            if lines:
                yield f"Абзац {number + 1}", "\n".join(lines)
        finally:
            reader.detach()


def read_passages(stream, extension):
    for label, block in _pages_or_paragraphs(stream, extension):
        for text in _pieces(block):
            yield label, text


@contextmanager
def connection(path, *, writable=False):
    if writable:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError("Некорректный файл индекса")
    uri = Path(path).absolute().as_uri() + ("?mode=rw" if writable else "?mode=ro")
    db = sqlite3.connect(uri, uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        if writable:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("""CREATE TABLE IF NOT EXISTS documents (
                token TEXT PRIMARY KEY, path TEXT NOT NULL, first_row INTEGER NOT NULL,
                last_row INTEGER NOT NULL, snippet TEXT NOT NULL)""")
            db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(
                token UNINDEXED, label UNINDEXED, original UNINDEXED, title, body)""")
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS vocabulary USING fts5vocab(passages, row)")
        db.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
        yield db
        if writable:
            db.commit()
    finally:
        db.close()


def put_document(db, token, relative, stream, extension):
    title = normalize(relative)
    first_row = last_row = None
    snippet = ""
    for label, text in read_passages(stream, extension):
        last_row = db.execute("INSERT INTO passages VALUES (?,?,?,?,?)",
                              (token, label, text, title, normalize(text))).lastrowid
        if first_row is None:
            first_row = last_row
            snippet = text[:800].replace("\n", " ")
    if first_row is None:
        # Даже пустой или сканированный документ можно найти по имени.
        first_row = last_row = db.execute("INSERT INTO passages VALUES (?,?,?,?,?)",
                                          (token, "Начало документа", "", title, "")).lastrowid
    db.execute("INSERT INTO documents VALUES (?,?,?,?,?)", (token, relative, first_row, last_row, snippet))
    return snippet


def remove_missing(db, retained):
    for row in db.execute("SELECT token,first_row,last_row FROM documents").fetchall():
        if row["token"] not in retained:
            db.execute("DELETE FROM passages WHERE rowid BETWEEN ? AND ?", (row["first_row"], row["last_row"]))
            db.execute("DELETE FROM documents WHERE token=?", (row["token"],))


def _query(db, groups):
    conditions = ["(" + " OR ".join(f'"{prefix}"*' for prefix in variants) + ")" for variants in groups]
    return db.execute("""
        SELECT p.rowid - d.first_row + 1 AS position, p.label, p.original, d.token, d.path
        FROM passages p JOIN documents d ON p.token=d.token
        WHERE passages MATCH ? AND rank MATCH 'bm25(0,0,0,12,1)'
        ORDER BY rank, p.rowid
    """, (" AND ".join(conditions),))


def _one_edit(word, candidate):
    if len(word) > len(candidate):
        return _one_edit(candidate, word)
    if len(candidate) - len(word) > 1:
        return False
    offset = next((i for i, (a, b) in enumerate(zip(word, candidate)) if a != b), len(word))
    if len(word) < len(candidate):
        return word[offset:] == candidate[offset+1:]
    if word[offset+1:] == candidate[offset+1:]:
        return True
    return word[offset:offset+2] == candidate[offset:offset+2][::-1] and word[offset+2:] == candidate[offset+2:]


def _spelling_variants(db, group):
    if len(group) != 1 or len(group[0]) < 5:
        return group
    word = group[0]
    existing = db.execute("SELECT term FROM vocabulary WHERE term >= ? AND term < ? LIMIT 1",
                          (word, word + chr(0x10ffff))).fetchone()
    if existing:
        return group
    # Исправляем одну опечатку среди близких слов; текст документов не перечитывается.
    first = word[:2]
    nearby = db.execute("SELECT term FROM vocabulary WHERE term >= ? AND term < ? AND length(term) BETWEEN ? AND ? LIMIT 256",
                        (first, first + chr(0x10ffff), len(word)-1, len(word)+1))
    replacements = tuple(row[0] for row in nearby if _one_edit(word, row[0]))
    return replacements[:4] or group


def search_rows(db, groups):
    rows = _query(db, groups)
    first = rows.fetchone()
    if first is not None:
        return chain((first,), rows), tuple(chain.from_iterable(groups))
    corrected = [_spelling_variants(db, group) for group in groups]
    if corrected == groups:
        return (), ()
    return _query(db, corrected), tuple(chain.from_iterable(corrected))


def _token_key(text):
    normalized = normalize(text)
    if normalized.isascii():
        return normalized
    # unicode61 по умолчанию снимает диакритику латинских букв.
    return "".join(unicodedata.normalize("NFD", char)[0] if unicodedata.name(char, "").startswith("LATIN ")
                   else char for char in normalized)


def highlight_ranges(text, prefixes):
    """Смещения фактических совпадений в исходном абзаце, в кодовых точках Unicode."""
    keys = tuple(_token_key(prefix) for prefix in prefixes)
    return [[m.start(), m.end()] for m in re.finditer(r"[^\W_]+", text)
            if _token_key(m.group()).startswith(keys)]


def excerpt(text, highlights):
    anchor = highlights[0][0] if highlights else 0
    start = max(0, min(anchor - 50, len(text) - 200))
    end = start + 200
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def get_passage(db, token, position):
    doc = db.execute("SELECT * FROM documents WHERE token=?", (token,)).fetchone()
    if not doc:
        return None
    wanted = doc["first_row"] + position - 1
    if position < 1 or wanted > doc["last_row"]:
        return None
    nearby = {row["rowid"]: row for row in db.execute(
        "SELECT rowid, label, original FROM passages WHERE rowid BETWEEN ? AND ? AND token=?",
        (max(wanted - 1, doc["first_row"]), min(wanted + 1, doc["last_row"]), token))}
    row = nearby.get(wanted)
    if row is None:
        return None
    return {"path": doc["path"], "position": position, "label": row["label"], "text": row["original"],
            "before": nearby[wanted-1]["original"] if wanted-1 in nearby else "",
            "after": nearby[wanted+1]["original"] if wanted+1 in nearby else ""}
