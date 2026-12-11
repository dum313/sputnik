"""Встреча, связанные с темой дела и переходы к локальным первоисточникам."""

import re
from datetime import datetime

import agent_core
import db
import diary_pledges
import document_index
import google_calendar
import repo_tasks
import utils


def requested(message):
    return re.fullmatch(r"(?:подготовь(?: меня)? к|подготовка к) (?:следующей |ближайшей )?встрече",
                        " ".join(message.casefold().strip(" .!?").split())) is not None


def select_event(event_id="", source=""):
    import local_agenda
    if source not in ("", "local", "google"):
        raise ValueError("Неизвестный календарь.")
    source = source or ("local" if local_agenda.configured() else "google")
    provider = local_agenda if source == "local" else google_calendar
    events = provider.list_upcoming(30)
    if event_id:
        event = next((item for item in events if item["id"] == event_id), None)
        if not event:
            raise LookupError("Встреча исчезла из ближайших 30 дней. Обновите календарь.")
        return source, event
    now = utils.krasnoyarsk_now()
    next_events = []
    for item in events:
        if item.get("all_day") or not item.get("id"):
            continue
        start = datetime.fromisoformat(item["start"].replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=now.tzinfo)
        if start >= now:
            next_events.append((start, item))
    return source, min(next_events, key=lambda pair: pair[0])[1] if next_events else None


def _contains(text, groups):
    words = re.findall(r"[^\W_]+", document_index.normalize(text))
    return bool(groups) and all(any(word.startswith(prefix) for prefix in alternatives for word in words)
                                for alternatives in groups)


def prepare(event_id="", source="", choice=None):
    source, event = select_event(event_id, source)
    return prepare_event(source, event, choice)


def prepare_event(source, event, choice=None):
    if not event:
        return {"source": source, "event": None}
    series = event.get("series_id")
    key = "series:" + series if series else "event:" + event["id"]
    scope, projects = agent_core.document_projects()
    if choice is not None:
        project = choice.get("project", "")
        kind = choice.get("kind")
        if not isinstance(project, str) or kind not in ("folder", "topic"):
            raise ValueError("Выберите папку проекта или укажите его тему.")
        project = " ".join(project.split())
        if not 1 <= len(project) <= 150 or not document_index.query_groups(project):
            raise ValueError("Введите название проекта или тему встречи (до 150 символов).")
        if kind == "folder" and (project not in projects or choice.get("scope") != scope):
            raise ValueError("Папка проекта изменилась. Откройте карточку заново.")
        with db.transaction() as conn:
            conn.execute("""INSERT INTO meeting_projects VALUES (?, ?, ?, ?)
                ON CONFLICT(calendar_source, event_key) DO UPDATE SET project=excluded.project,
                folder_scope=excluded.folder_scope""", (source, key, project, scope if kind == "folder" else ""))

    saved = db.get_connection().execute(
        "SELECT project, folder_scope FROM meeting_projects WHERE calendar_source=? AND event_key=?",
        (source, key)).fetchone()
    result = {"event": event, "source": source, "projects": projects, "scope": scope, "project": None}
    folder = False
    if saved:
        if saved["folder_scope"] and (saved["folder_scope"] != scope or saved["project"] not in projects):
            return result
        project, folder = saved["project"], bool(saved["folder_scope"])
    else:
        candidates = [name for name in projects if _contains(event["title"], document_index.query_groups(name))]
        if len(candidates) != 1:
            return result
        project, folder = candidates[0], True

    groups = document_index.query_groups(project)
    # Берём последние открытые обещания отдельно от истории, чтобы выполненные
    # записи не вытеснили ожидающий ответ. Метки закрытия берёт сам дневник.
    other_groups = [document_index.query_groups(name) for name in projects if name != project]

    def belongs_to_meeting(content):
        # Если одна запись касается двух проектов, её реплики нельзя уверенно
        # приписать одному из них. Остальные записи того же дня проверяем отдельно.
        return _contains(content, groups) and not any(_contains(content, other) for other in other_groups)

    before = ""
    opened, closed, questions = [], [], []
    unreadable = 0
    linked = set()
    while True:
        page = diary_pledges.list_page(before, recording_filter=belongs_to_meeting)
        unreadable += page["unreadable"]
        for card in page["items"]:
            linked.add(card.get("task_id"))
            target = closed if card["closed"] else opened
            if len(target) < 8:
                target.append(card)
        questions.extend(page["questions"][:max(0, 5-len(questions))])
        before = page["before"]
        if not before:
            break
    tasks = [task for task in repo_tasks.list_tasks()
             if task["id"] not in linked and _contains(task["text"], groups)]
    # Путь папки участвует в общем индексе. Ищем содержательные слова повестки
    # внутри неё, затем дополняем результат последними документами проекта.
    if folder:
        skip = {"встреча", "встрече", "совещание", "созвон", "проект", "обсуждение", "по", "о", "с"}
        agenda = " ".join(word for word in re.findall(r"[^\W_]+", document_index.normalize(event["title"]))
                          if word not in skip and not any(word.startswith(p) for group in groups for p in group))
        docs = agent_core.search_index(agenda, 5, locations=True, project=project) if agenda else []
        seen = {d["source_id"] for d in docs}
        docs.extend(d for d in agent_core.recent_project_documents(project) if d["source_id"] not in seen)
    else:
        docs = agent_core.search_index(project, 5, locations=True)
    result.update(project=project, kind="folder" if folder else "topic", agreements=opened+closed, questions=questions,
                  tasks=tasks[:10], documents=docs[:5], unreadable=unreadable)
    return result
