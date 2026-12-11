# -*- coding: utf-8 -*-
"""Безопасный локальный адаптер Google Calendar для Джарвиса."""

from __future__ import annotations

import importlib.util
import json
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import action_center
import storage

BASE = os.path.dirname(os.path.abspath(__file__))
CALENDAR_DIR = os.environ.get(
    "GOOGLE_CALENDAR_DIR", os.path.join(BASE, "data", "google-calendar")
)
CLIENT_SECRET_FILE = os.environ.get(
    "GOOGLE_CALENDAR_CREDENTIALS_FILE",
    os.path.join(CALENDAR_DIR, "client_secret.json"),
)
TOKEN_FILE = os.environ.get(
    "GOOGLE_CALENDAR_TOKEN_FILE", os.path.join(CALENDAR_DIR, "token.json")
)
DEFAULT_TIMEZONE = os.environ.get("GOOGLE_CALENDAR_TIMEZONE", "Asia/Krasnoyarsk")
# Desktop OAuth официально использует корень loopback-адреса. Flask перехватит
# code/state в index(), завершит обмен и очистит строку адреса.
CALLBACK_URL = "http://127.0.0.1:5050/"
SCOPES = ("https://www.googleapis.com/auth/calendar.events",)
MAX_SECRET_BYTES = 64 * 1024
_FLOW_TTL_SECONDS = 10 * 60
_flow_lock = threading.RLock()
_flows: dict[str, tuple[Any, float]] = {}
_service_lock = threading.RLock()


class CalendarError(RuntimeError):
    """Безопасная пользовательская ошибка календаря."""


class CalendarNotReady(CalendarError):
    """Компоненты или подключение ещё не готовы."""


def _components_available() -> bool:
    try:
        return all(
            importlib.util.find_spec(module) is not None
            for module in (
                "googleapiclient.discovery",
                "google_auth_oauthlib.flow",
                "google.oauth2.credentials",
            )
        )
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _private_directory() -> None:
    os.makedirs(CALENDAR_DIR, mode=0o700, exist_ok=True)
    try:
        os.chmod(CALENDAR_DIR, 0o700)
    except OSError:
        pass


def _read_json_structure(path: str) -> dict[str, Any] | None:
    try:
        data = storage.load_json_strict(path)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def status() -> dict[str, Any]:
    """Только локальная проверка: не обновляет токен и не обращается в сеть."""
    available = _components_available()
    secret = _read_json_structure(CLIENT_SECRET_FILE)
    installed = secret.get("installed") if secret else None
    configured = isinstance(installed, dict) and all(
        installed.get(key) for key in ("client_id", "client_secret", "auth_uri", "token_uri")
    )
    token = _read_json_structure(TOKEN_FILE)
    connected = bool(available and configured and token and token.get("refresh_token"))
    if not available:
        detail = "Компоненты Google установятся при следующем запуске Джарвиса."
    elif not configured:
        detail = "Нужен OAuth-файл типа Desktop app из Google Cloud."
    elif not connected:
        detail = "Файл Google принят. Осталось разрешить доступ к календарю."
    else:
        detail = "Google Calendar подключён."
    return {
        "available": available,
        "configured": bool(configured),
        "connected": connected,
        "timezone": DEFAULT_TIMEZONE,
        "detail": detail,
    }


def save_client_secret(content: bytes) -> dict[str, Any]:
    """Принять небольшой Desktop OAuth JSON и сохранить только локально."""
    if not isinstance(content, (bytes, bytearray)) or not content:
        raise ValueError("Выбери JSON-файл Google OAuth.")
    if len(content) > MAX_SECRET_BYTES:
        raise ValueError("OAuth-файл слишком большой.")
    try:
        payload = json.loads(bytes(content).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Это не корректный JSON-файл Google.") from exc
    installed = payload.get("installed") if isinstance(payload, dict) else None
    if not isinstance(installed, dict) or not all(
        installed.get(key) for key in ("client_id", "client_secret", "auth_uri", "token_uri")
    ):
        raise ValueError("Нужен OAuth client типа Desktop app.")
    _private_directory()
    storage.save_json(CLIENT_SECRET_FILE, {"installed": installed})
    storage.harden_private_file(CLIENT_SECRET_FILE)
    return status()


def _imports():
    if not _components_available():
        raise CalendarNotReady("Компоненты Google ещё не установлены. Перезапусти Джарвис.")
    from google.auth.transport.requests import Request as GoogleRequest
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import Flow
    from googleapiclient.discovery import build
    return GoogleRequest, Credentials, Flow, build


def begin_oauth() -> str:
    current = status()
    if not current["available"]:
        raise CalendarNotReady(current["detail"])
    if not current["configured"]:
        raise CalendarNotReady("Сначала загрузи OAuth-файл Desktop app.")
    _request_cls, _credentials_cls, flow_cls, _build = _imports()
    flow = flow_cls.from_client_secrets_file(
        CLIENT_SECRET_FILE,
        scopes=list(SCOPES),
        redirect_uri=CALLBACK_URL,
    )
    authorization_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    with _flow_lock:
        now = time.monotonic()
        for old_state, (_old_flow, created) in list(_flows.items()):
            if now - created > _FLOW_TTL_SECONDS:
                _flows.pop(old_state, None)
        _flows[state] = (flow, now)
    return authorization_url


def finish_oauth(state: str, code: str) -> dict[str, Any]:
    if not state or not code:
        raise ValueError("Google не вернул код подключения.")
    with _flow_lock:
        item = _flows.pop(state, None)
    if item is None or time.monotonic() - item[1] > _FLOW_TTL_SECONDS:
        raise ValueError("Ссылка подключения устарела. Начни подключение ещё раз.")
    flow = item[0]
    try:
        flow.fetch_token(code=code)
        token = json.loads(flow.credentials.to_json())
    except Exception as exc:
        raise CalendarError("Google не подтвердил подключение. Попробуй ещё раз.") from exc
    _private_directory()
    storage.save_json(TOKEN_FILE, token)
    storage.harden_private_file(TOKEN_FILE)
    return status()


def disconnect() -> None:
    try:
        os.remove(TOKEN_FILE)
    except FileNotFoundError:
        pass


def _credentials():
    google_request, credentials_cls, _flow_cls, _build = _imports()
    if not os.path.isfile(TOKEN_FILE):
        raise CalendarNotReady("Google Calendar ещё не подключён.")
    try:
        credentials = credentials_cls.from_authorized_user_file(TOKEN_FILE, list(SCOPES))
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(google_request())
            storage.save_json(TOKEN_FILE, json.loads(credentials.to_json()))
            storage.harden_private_file(TOKEN_FILE)
        if not credentials.valid:
            raise CalendarNotReady("Разрешение Google истекло. Подключи календарь снова.")
        return credentials
    except CalendarError:
        raise
    except Exception as exc:
        raise CalendarNotReady("Не удалось прочитать подключение Google. Подключи календарь снова.") from exc


def _service():
    _request_cls, _credentials_cls, _flow_cls, build = _imports()
    return build("calendar", "v3", credentials=_credentials(), cache_discovery=False)


def _timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Неизвестный часовой пояс.") from exc


def _parse_datetime(value: Any, timezone_name: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ValueError("Укажи дату и время начала и окончания.")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Дата должна быть в понятном формате.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_timezone(timezone_name))
    return parsed


def normalize_event(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Неверные данные события.")
    title = str(payload.get("title") or "").strip()
    description = str(payload.get("description") or "").strip()
    location = str(payload.get("location") or "").strip()
    timezone_name = str(payload.get("timezone") or DEFAULT_TIMEZONE).strip()
    _timezone(timezone_name)
    if not title or len(title) > 200:
        raise ValueError("Название события должно быть от 1 до 200 символов.")
    if len(description) > 4000 or len(location) > 500:
        raise ValueError("Описание или место слишком длинные.")
    start = _parse_datetime(payload.get("start"), timezone_name)
    end = _parse_datetime(payload.get("end"), timezone_name)
    duration = end - start
    if duration.total_seconds() <= 0:
        raise ValueError("Окончание должно быть позже начала.")
    if duration > timedelta(hours=24):
        raise ValueError("Для одного события выбери длительность не более 24 часов.")
    return {
        "title": title,
        "description": description,
        "location": location,
        "timezone": timezone_name,
        "start": start.isoformat(timespec="minutes"),
        "end": end.isoformat(timespec="minutes"),
    }


def _public_event(item: dict[str, Any], timezone_name: str) -> dict[str, Any]:
    start_data = item.get("start") or {}
    end_data = item.get("end") or {}
    all_day = bool(start_data.get("date") and not start_data.get("dateTime"))
    return {
        "id": str(item.get("id") or ""),
        "series_id": str(item.get("recurringEventId") or ""),
        "title": str(item.get("summary") or "Без названия"),
        "start": str(start_data.get("dateTime") or start_data.get("date") or ""),
        "end": str(end_data.get("dateTime") or end_data.get("date") or ""),
        "all_day": all_day,
        "location": str(item.get("location") or ""),
        "timezone": timezone_name,
    }


def list_upcoming(days: int = 7) -> list[dict[str, Any]]:
    try:
        bounded_days = int(days)
    except (TypeError, ValueError) as exc:
        raise ValueError("days должен быть числом от 1 до 30.") from exc
    if bounded_days < 1 or bounded_days > 30:
        raise ValueError("days должен быть числом от 1 до 30.")
    zone = _timezone(DEFAULT_TIMEZONE)
    now = datetime.now(zone)
    end = now + timedelta(days=bounded_days)
    query = dict(calendarId="primary", timeMin=now.isoformat(), timeMax=end.isoformat(),
                 singleEvents=True, orderBy="startTime", maxResults=50, timeZone=DEFAULT_TIMEZONE)
    events = []
    try:
        with _service_lock:
            service = _service().events()
            while True:
                response = service.list(**query).execute()
                for item in response.get("items", []):
                    if not isinstance(item, dict) or item.get("status") == "cancelled":
                        continue
                    if any(person.get("self") and person.get("responseStatus") == "declined"
                           for person in item.get("attendees", [])):
                        continue
                    events.append(_public_event(item, DEFAULT_TIMEZONE))
                token = response.get("nextPageToken")
                if not token:
                    break
                query["pageToken"] = token
    except CalendarError:
        raise
    except Exception as exc:
        raise CalendarError("Не удалось прочитать Google Calendar.") from exc
    return events


def busy_intervals(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Прочитать все занятые интервалы основного календаря, включая повторения."""
    intervals = []
    page = None
    try:
        with _service_lock:
            events = _service().events()
            while True:
                result = events.list(
                    calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(),
                    singleEvents=True, maxResults=2500, pageToken=page,
                    fields="timeZone,nextPageToken,items(start,end,status,transparency,attendees(self,responseStatus))",
                ).execute()
                for event in result.get("items", []):
                    if event.get("status") == "cancelled" or event.get("transparency") == "transparent":
                        continue
                    if any(person.get("self") and person.get("responseStatus") == "declined"
                           for person in event.get("attendees", [])):
                        continue
                    bounds = []
                    for name in ("start", "end"):
                        bound = event[name]
                        value = bound.get("dateTime") or bound["date"]
                        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=_timezone(bound.get("timeZone") or result["timeZone"]))
                        bounds.append(dt.astimezone(start.tzinfo))
                    if bounds[1] <= bounds[0]:
                        raise CalendarError("Календарь вернул неполный интервал занятости.")
                    intervals.append(tuple(bounds))
                page = result.get("nextPageToken")
                if not page:
                    break
    except CalendarError:
        raise
    except Exception as exc:
        raise CalendarError("Не удалось проверить все занятые интервалы календаря.") from exc
    return intervals


def find_conflicts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    event = normalize_event(payload)
    start = _parse_datetime(event["start"], event["timezone"])
    end = _parse_datetime(event["end"], event["timezone"])
    try:
        with _service_lock:
            response = _service().events().list(
                calendarId="primary",
                timeMin=start.isoformat(),
                timeMax=end.isoformat(),
                singleEvents=True,
                orderBy="startTime",
                maxResults=20,
                timeZone=event["timezone"],
            ).execute()
    except CalendarError:
        raise
    except Exception as exc:
        raise CalendarError("Не удалось проверить занятость календаря.") from exc
    return [
        _public_event(item, event["timezone"])
        for item in response.get("items", [])
        if isinstance(item, dict) and item.get("status") != "cancelled"
    ]


def create_event(payload: dict[str, Any]) -> dict[str, Any]:
    event = normalize_event(payload)
    body = {
        "summary": event["title"],
        "description": event["description"],
        "location": event["location"],
        "start": {"dateTime": event["start"], "timeZone": event["timezone"]},
        "end": {"dateTime": event["end"], "timeZone": event["timezone"]},
        "reminders": {"useDefault": True},
    }
    try:
        with _service_lock:
            created = _service().events().insert(
                calendarId="primary", body=body, sendUpdates="none"
            ).execute()
    except CalendarError:
        raise
    except Exception as exc:
        raise CalendarError("Google не смог создать событие.") from exc
    return _public_event(created, event["timezone"])


_MONTHS = (
    "", "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def _event_description(event: dict[str, Any], conflicts: int) -> str:
    start = _parse_datetime(event["start"], event["timezone"])
    end = _parse_datetime(event["end"], event["timezone"])
    interval = (
        f"{start.day} {_MONTHS[start.month]} {start.year}, "
        f"{start.strftime('%H:%M')}–{end.strftime('%H:%M')} · {event['timezone']}."
    )
    conflict_text = (
        f" Пересечений с календарём: {conflicts}."
        if conflicts
        else " Пересечений не найдено."
    )
    return f"«{event['title']}» · {interval}{conflict_text}"


def queue_create_action(payload: dict[str, Any]) -> dict[str, Any]:
    event = normalize_event(payload)
    conflicts = find_conflicts(event)
    return action_center.create_action(
        title="Создать событие Google Calendar",
        description=_event_description(event, len(conflicts)),
        kind="calendar.create",
        payload=event,
        handler=create_event,
    )


def upcoming_as_text(days: int = 7) -> str:
    events = list_upcoming(days)
    if not events:
        return f"В Google Calendar на ближайшие {days} дн. событий нет."
    lines = []
    for event in events:
        start = event["start"]
        lines.append(f"- {start}: {event['title']}")
    return "\n".join(lines)
