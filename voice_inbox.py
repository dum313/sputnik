"""Локальная очередь голосовых входящих. Телефон получает квитанцию после записи в SQLite."""
from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import config
import db
import inbox
import mobile_companion
import tasks_planner
import utils

HEADER = struct.Struct("<4sI4s4sIHHIIHH4sI")
RATE = 16000
MAX_SIZE = HEADER.size + RATE * 2 * 120
MIN_SIZE = HEADER.size + RATE // 2
_MESSAGES = {
    "pending": "Запись на Mac. Ожидает расшифровки.",
    "processing": "Mac расшифровывает запись.",
    "unavailable": "Запись сохранена. На Mac нужен установленный faster-whisper и локальная модель. Папку модели можно задать в WHISPER_MODEL. Затем нажмите «Повторить расшифровку».",
    "empty": "Речь не распознана. Можно прослушать запись и повторить.",
    "error": "Запись сохранена. Не удалось завершить расшифровку. Попробуйте ещё раз.",
    "ready": "Расшифровка готова.",
}
_worker_guard = threading.Lock()
_worker = None
_another_pass = False


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS voice_inbox (
        id TEXT PRIMARY KEY, captured_at TEXT NOT NULL, digest TEXT NOT NULL,
        audio BLOB NOT NULL, state TEXT NOT NULL)""")


def _valid_wav(data):
    if not MIN_SIZE <= len(data) <= MAX_SIZE or len(data) % 2:
        return False
    return HEADER.unpack_from(data) == (
        b"RIFF", len(data) - 8, b"WAVE", b"fmt ", 16, 1, 1, RATE, 2 * RATE, 2, 16,
        b"data", len(data) - HEADER.size)


def _identity(value):
    try:
        identity = str(uuid.UUID(str(value)))
    except ValueError:
        identity = ""
    if not identity or identity != value:
        raise mobile_companion.MobileError("Проверьте идентификатор голосовой заметки.")
    return identity


def receive(handler, folder, token):
    h = handler.headers
    identity = _identity(h.get("X-Sputnik-Id"))
    try:
        raw_stamp = h.get("X-Sputnik-Captured-At", "")
        if not 16 <= len(raw_stamp) <= 45:
            raise ValueError
        stamp = datetime.fromisoformat(raw_stamp.replace("Z", "+00:00"))
        if stamp.tzinfo is None or not 1970 <= stamp.year <= 2100:
            raise ValueError
    except (ValueError, OverflowError):
        raise mobile_companion.MobileError("Проверьте время записи заметки.") from None
    length = h.get("Content-Length", "")
    if (h.get("Content-Type") != "audio/wav" or h.get("Transfer-Encoding") or
            not re.fullmatch(r"[1-9][0-9]{0,7}", length)):
        raise mobile_companion.MobileError("Нужна WAV-запись с указанной длиной.")
    if not MIN_SIZE <= int(length) <= MAX_SIZE:
        raise mobile_companion.MobileError("Длина записи должна быть от четверти секунды до двух минут.", 413)
    data = handler.rfile.read(int(length))
    if len(data) != int(length) or not _valid_wav(data):
        raise mobile_companion.MobileError("Нужна одноканальная запись PCM 16 бит, 16 кГц.")
    digest = hashlib.sha256(data).hexdigest()
    with mobile_companion._state(folder) as devices:
        mobile_companion._authorize(devices, token)
        with db.transaction() as conn:
            _schema(conn)
            old = conn.execute("SELECT captured_at,digest FROM voice_inbox WHERE id=?", (identity,)).fetchone()
            if old:
                if (old["captured_at"], old["digest"]) != (stamp.isoformat(), digest):
                    raise mobile_companion.MobileError("Эта заметка уже сохранена с другим содержимым.", 409)
            else:
                try:
                    inbox.add(identity, "", source="voice", captured_at=stamp, conn=conn)
                except inbox.Conflict as exc:
                    raise mobile_companion.MobileError(str(exc), 409) from None
                conn.execute("INSERT INTO voice_inbox VALUES (?,?,?,?,'pending')",
                             (identity, stamp.isoformat(), digest, data))
    resume()
    return {"ok": True, "id": identity}


def details(identity):
    with db.transaction() as conn:
        _schema(conn)
        row = conn.execute("SELECT state FROM voice_inbox WHERE id=?", (identity,)).fetchone()
    if row is None:
        raise KeyError("Запись не найдена.")
    state = row["state"]
    return {"state": state, "message": _MESSAGES[state], "can_retry": state in ("error", "empty", "unavailable")}


def retry(identity):
    try:
        status = details(identity)
    except KeyError:
        from flask import abort
        abort(404)
    if status["can_retry"]:
        with db.transaction() as conn:
            conn.execute("UPDATE voice_inbox SET state='pending' WHERE id=? AND state IN ('unavailable','empty','error')",
                         (identity,))
    resume()
    return {"ok": True, **details(identity)}


def audio(identity):
    from flask import abort, send_file
    with db.transaction() as conn:
        _schema(conn)
        row = conn.execute("SELECT audio FROM voice_inbox WHERE id=?", (identity,)).fetchone()
    if row is None:
        abort(404)
    response = send_file(io.BytesIO(row["audio"]), mimetype="audio/wav", download_name="voice.wav", conditional=False)
    response.headers["Cache-Control"] = "no-store, private"
    return response


_WEEKDAYS = (
    r"понедельник[ау]?", r"вторник[ау]?", r"сред[ауые]", r"четверг(?:[ау])?",
    r"пятниц[ауые]", r"суббот[ауые]", r"воскресень[еяю]",
)
_RELATIVE = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
_DAY_PATTERN = "|".join((*_RELATIVE, *_WEEKDAYS))
_DATE = re.compile(rf"\b(?:(?:в|во|на|до|к|ко)\s+)?(?P<day>{_DAY_PATTERN})\b"
                   r"(?:\s+(?:в|к)\s+(?P<hour>[0-2]?\d)(?::(?P<minute>\d{2}))?\b)?", re.I)
_VERB = r"(?:отправ|провер|уточн|позвон|перезвон|запрос|подготов|обсуд|соглас|запис|сдела|переда|присла|разобра|заказ|показ|купи|встрет|напомн|оплат|ответ|забра|поговор|узна|свер|заброни|найти|связа|напис|верну|получ|обнов|собра|принес|подтверд|постав)\w*"
# Split coordinated actions only at a new action or a new explicit deadline.
_SPLIT = re.compile(rf"(?<!\d)\.(?:\s+|$)|[!?;\n]+|\b(?:а\s+)?(?:затем|потом|далее)\s+|"
                    rf"(?:,\s*(?:(?:а|и)\s+)?|\s+и\s+)(?=(?:{_VERB}|(?:(?:в|во|на|до|к)\s+)?(?:{_DAY_PATTERN})\b(?:\s+в\s+\d{{1,2}}(?::\d{{2}})?)?\s+{_VERB}))",
                    re.I)
_ACTION = re.compile(rf"\b(?:{_VERB}|[а-яё]{{2,}}(?:ить|ать|ять|нуть|ти)(?:ся)?|надо|нужно)\b", re.I)


def drafts(transcript, captured_at):
    now = datetime.fromisoformat(captured_at)
    results = []
    for clause in _SPLIT.split(transcript):
        title = clause.strip(" \t\r\n,.:–—-")
        if not title or not _ACTION.search(title):
            continue
        due = None
        matches = list(_DATE.finditer(title))
        if len(matches) == 1:
            match = matches[0]
            day = match["day"].lower()
            if day in _RELATIVE:
                offset = _RELATIVE[day]
            else:
                weekday = next(i for i, pattern in enumerate(_WEEKDAYS) if re.fullmatch(pattern, day))
                offset = (weekday - now.weekday()) % 7
            date = now.date() + timedelta(days=offset)
            if match["hour"] is None:
                due = date.isoformat()
            elif int(match["hour"]) < 24 and int(match["minute"] or 0) < 60:
                local = datetime.combine(date, datetime.min.time(), tzinfo=now.tzinfo).replace(
                    hour=int(match["hour"]), minute=int(match["minute"] or 0))
                due = local.astimezone(utils.krasnoyarsk_now().tzinfo).strftime("%Y-%m-%d %H:%M")
            if due:
                title = (title[:match.start()].rstrip(" ,") + " " + title[match.end():].lstrip(" ,")).strip()
        elif not matches:
            preview = tasks_planner.preview_quick_task(title, now=now)
            if preview.get("due") and not preview.get("clarification"):
                due, title = preview["due"], preview["text"]
        if title:
            results.append({"title": title[:500], "due": due})
        if len(results) == 30:
            break
    return results


class _Unavailable(Exception):
    pass


def _model():
    import diary
    name = str(config.WHISPER_MODEL)
    direct = Path(name).expanduser()
    if direct.is_dir():
        candidates = [direct]
    else:
        repo = name if "/" in name else "Systran/faster-whisper-" + name
        folder = "models--" + repo.replace("/", "--")
        candidates = [path for root in diary._iter_whisper_snapshot_roots()
                      for path in sorted((Path(root) / folder / "snapshots").glob("*"))]
    for path in candidates:
        if all((path / f).is_file() for f in ("model.bin", "config.json", "tokenizer.json")):
            return str(path.resolve())
    raise _Unavailable()


def _transcribe(data):
    model = _model()
    python = config.WHISPER_PYTHON
    if not python or not os.access(python, os.X_OK):
        if not importlib.util.find_spec("faster_whisper"):
            raise _Unavailable()
        python = sys.executable
    env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               PYTHON_DOTENV_DISABLED="1")
    with tempfile.TemporaryDirectory(prefix="sputnik-voice-") as scratch:
        wav = Path(scratch) / "input.wav"
        wav.write_bytes(data)
        result = subprocess.run([python, "-B", str(Path(__file__).with_name("whisper_worker.py")), str(wav),
                                 model, config.WHISPER_DEVICE, config.WHISPER_COMPUTE_TYPE],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=600, env=env)
    response = json.loads(result.stdout)
    if result.returncode:
        if "No module named" in str(response.get("error", "")):
            raise _Unavailable()
        raise RuntimeError("Whisper")
    text = response["text"]
    if not isinstance(text, str) or len(text) > 65536:
        raise ValueError("Whisper")
    return text.strip()


def _drain():
    lock = Path(db.DB_FILE).with_suffix(".voice.lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        while True:
            with db.transaction() as conn:
                row = conn.execute("""SELECT id,audio,captured_at FROM voice_inbox WHERE state IN ('pending','processing')
                                      ORDER BY rowid LIMIT 1""").fetchone()
                if not row:
                    return
                conn.execute("UPDATE voice_inbox SET state='processing' WHERE id=?", (row["id"],))
            # Whisper may run for minutes. SQLite remains available to the app.
            text, suggestions = "", []
            try:
                text = _transcribe(row["audio"])
                suggestions = drafts(text, row["captured_at"])
                state = "ready" if text else "empty"
            except _Unavailable:
                state = "unavailable"
            except Exception:
                state = "error"
            with db.transaction() as conn:
                if state == "ready":
                    inbox.set_transcript(row["id"], text, suggestions, conn=conn)
                conn.execute("UPDATE voice_inbox SET state=? WHERE id=?", (state, row["id"]))
    finally:
        os.close(fd)


def _run():
    global _worker, _another_pass
    while True:
        try:
            _drain()
        finally:
            with _worker_guard:
                again, _another_pass = _another_pass, False
                if not again:
                    _worker = None
        if not again:
            return


def resume():
    global _worker, _another_pass
    with db.transaction() as conn:
        _schema(conn)
        if not conn.execute("SELECT 1 FROM voice_inbox WHERE state IN ('pending','processing') LIMIT 1").fetchone():
            return
    with _worker_guard:
        if _worker is not None and _worker.is_alive():
            _another_pass = True
        else:
            _worker = threading.Thread(name="sputnik-voice", target=_run, daemon=True)
            _worker.start()
