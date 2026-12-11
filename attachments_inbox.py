"""Вложения общих входящих: оригинал, страницы и распознанный на Mac текст."""
from __future__ import annotations

import base64
import binascii
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unicodedata
import uuid
from datetime import datetime

from flask import abort, jsonify, request, send_file

import db
import inbox
import mobile_companion

MAX_BYTES = 20 * 1024 * 1024
FORMATS = {"application/pdf": b"%PDF-", "image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}
_HELPER = Path(__file__).parent / "scripts/macos/attachment-ocr.js"
_guard = threading.Lock()
_working = False
_again = False


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS inbox_attachments (
        id TEXT PRIMARY KEY REFERENCES inbox_entries(id), name TEXT NOT NULL, mime TEXT NOT NULL,
        stamp TEXT NOT NULL, digest TEXT NOT NULL, original BLOB NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending', page_count INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS inbox_attachment_pages (
        id TEXT NOT NULL REFERENCES inbox_attachments(id), page INTEGER NOT NULL,
        text TEXT NOT NULL, folded TEXT NOT NULL, PRIMARY KEY(id,page))""")


def _fold(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().replace("ё", "е").split())


def receive(handler, folder, token):
    h = handler.headers
    try:
        identity = str(uuid.UUID(h.get("X-Sputnik-Id", "")))
        if identity != h.get("X-Sputnik-Id"):
            raise ValueError
        raw_stamp = h.get("X-Sputnik-Captured-At", "")
        stamp = datetime.fromisoformat(raw_stamp) if 16 <= len(raw_stamp) <= 45 else None
        if not stamp or stamp.tzinfo is None or not 1970 <= stamp.year <= 2100:
            raise ValueError
        encoded = h.get("X-Sputnik-Filename", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,1400}", encoded):
            raise ValueError
        name = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode().strip()
        if (not name or len(name) > 255 or any(c in "/\\" or unicodedata.category(c).startswith("C") for c in name)):
            raise ValueError
    except (ValueError, TypeError, binascii.Error):
        raise mobile_companion.MobileError("Не удалось прочитать реквизиты вложения.") from None
    mime, length = h.get("Content-Type", ""), h.get("Content-Length", "")
    if mime not in FORMATS or h.get("Transfer-Encoding") or not re.fullmatch(r"[1-9][0-9]{0,9}", length):
        raise mobile_companion.MobileError("Выберите PNG, JPEG или PDF.")
    if int(length) > MAX_BYTES:
        raise mobile_companion.MobileError("Максимальный размер вложения — 20 МБ.", 413)
    data = handler.rfile.read(int(length))
    if len(data) != int(length) or not data.startswith(FORMATS[mime]):
        raise mobile_companion.MobileError("Содержимое не соответствует типу вложения.")
    digest = hashlib.sha256(data).hexdigest()
    # Проверяем право ещё раз после приёма тела и сохраняем квитанцию вместе с оригиналом.
    with mobile_companion._state(folder) as devices:
        mobile_companion._authorize(devices, token)
        with db.transaction() as conn:
            inbox._schema(conn)
            _schema(conn)
            old = conn.execute("SELECT digest,name,mime,stamp FROM inbox_attachments WHERE id=?", (identity,)).fetchone()
            if old:
                if tuple(old) != (digest, name, mime, stamp.isoformat()):
                    raise mobile_companion.MobileError("Под этим номером уже сохранено другое вложение.", 409)
            else:
                try:
                    inbox.add(identity, name, source="attachment", captured_at=stamp, conn=conn)
                except inbox.Conflict as exc:
                    raise mobile_companion.MobileError(str(exc), 409) from None
                conn.execute("""INSERT INTO inbox_attachments(id,name,mime,stamp,digest,original)
                                VALUES(?,?,?,?,?,?)""", (identity, name, mime, stamp.isoformat(), digest, data))
    resume()
    return {"id": identity, "ok": True}


def _native(data, mime, operation, page):
    with tempfile.TemporaryDirectory(prefix="sputnik-attachment-") as folder:
        source, preview = Path(folder, "input"), Path(folder, "preview.jpg")
        source.write_bytes(data)
        process = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", str(_HELPER), str(source), mime, operation, str(page), str(preview)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=150, check=True)
        if operation == "preview":
            return preview.read_bytes()
        return json.loads(process.stdout)


def _drain():
    path = Path(db.DB_FILE).with_suffix(".attachments.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        while True:
            with db.transaction() as conn:
                _schema(conn)
                row = conn.execute("""SELECT id,original,mime, COALESCE((SELECT max(page) FROM inbox_attachment_pages
                    WHERE id=a.id),0)+1 AS next FROM inbox_attachments a WHERE state='pending' ORDER BY rowid LIMIT 1""").fetchone()
            if not row:
                break
            try:
                result = _native(row["original"], row["mime"], "extract", row["next"])
                total, pages = result["count"], result["pages"]
                if not 1 <= len(pages) <= 3 or not row["next"] <= total or row["next"]+len(pages)-1 > total:
                    raise ValueError
                with db.transaction() as conn:
                    for index, text in enumerate(pages, start=row["next"]):
                        conn.execute("INSERT INTO inbox_attachment_pages VALUES(?,?,?,?)",
                                     (row["id"], index, text, _fold(text)))
                    state = "ready" if index == total else "pending"
                    conn.execute("UPDATE inbox_attachments SET state=?, page_count=? WHERE id=?", (state,total,row["id"]))
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                with db.transaction() as conn:
                    conn.execute("UPDATE inbox_attachments SET state='error' WHERE id=?", (row["id"],))
    finally:
        os.close(fd)


def _run():
    global _working, _again
    while True:
        try:
            _drain()
        finally:
            with _guard:
                again, _again = _again, False
                if not again:
                    _working = False
        if not again:
            return


def resume():
    global _working, _again
    with db.transaction() as conn:
        _schema(conn)
        if not conn.execute("SELECT 1 FROM inbox_attachments WHERE state='pending' LIMIT 1").fetchone():
            return
    with _guard:
        if _working:
            _again = True
        else:
            _working = True
            threading.Thread(target=_run, name="sputnik-attachment-ocr", daemon=True).start()


def details(identity):
    with db.transaction() as conn:
        _schema(conn)
        row = conn.execute("SELECT mime,state,page_count FROM inbox_attachments WHERE id=?", (identity,)).fetchone()
    return dict(row) if row else None


def search(query):
    query = _fold(query)
    if not 1 <= len(query) <= 250:
        return []
    with db.transaction() as conn:
        _schema(conn)
        rows = conn.execute("""SELECT p.id,p.page,a.name,substr(p.folded,max(1,instr(p.folded,?)-70),length(?)+150) snippet
            FROM inbox_attachment_pages p JOIN inbox_attachments a ON p.id=a.id WHERE instr(p.folded,?)>0
            ORDER BY a.rowid DESC,p.page LIMIT 50""", (query,query,query))
        return [dict(r) for r in rows]


def register(app):
    @app.get("/api/inbox/attachments/search")
    def inbox_attachment_search():
        resume()
        return jsonify(items=search(request.args.get("q", "")))

    @app.get("/api/inbox/<uuid:identity>/attachment")
    def inbox_attachment_entry(identity):
        try:
            item = inbox.get(str(identity))
        except KeyError:
            abort(404)
        item["attachment"] = details(str(identity))
        if not item["attachment"]:
            abort(404)
        return jsonify(item=item)

    @app.post("/api/inbox/<uuid:identity>/attachment/retry")
    def inbox_attachment_retry(identity):
        if not details(str(identity)):
            abort(404)
        with db.transaction() as conn:
            conn.execute("UPDATE inbox_attachments SET state='pending' WHERE id=? AND state='error'", (str(identity),))
        resume()
        return jsonify(ok=True)

    @app.get("/api/inbox/<uuid:identity>/attachment/original")
    @app.get("/api/inbox/<uuid:identity>/attachment/page/<int:page>")
    def inbox_attachment_content(identity, page=None):
        with db.transaction() as conn:
            _schema(conn)
            row = conn.execute("SELECT original,mime,name,page_count FROM inbox_attachments WHERE id=?", (str(identity),)).fetchone()
        if not row:
            abort(404)
        if page is None:
            response = send_file(io.BytesIO(row["original"]), download_name=row["name"], mimetype=row["mime"], as_attachment=True)
        else:
            if not 1 <= page <= max(1, row["page_count"]):
                abort(404)
            try:
                image = _native(row["original"], row["mime"], "preview", page)
            except (OSError, subprocess.SubprocessError):
                return jsonify(error="Не удалось показать страницу. Можно сохранить оригинал."), 422
            response = send_file(io.BytesIO(image), mimetype="image/jpeg")
        response.headers["Cache-Control"] = "private, no-store"
        return response
