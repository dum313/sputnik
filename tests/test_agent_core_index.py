# -*- coding: utf-8 -*-
"""Регрессия: ночной индекс не должен копировать кэши и личные данные."""

import json

import agent_core


def test_index_workspace_skips_runtime_generated_and_private_files(
        tmp_path, monkeypatch):
    root = tmp_path / "project"
    knowledge = tmp_path / "knowledge"
    diary = tmp_path / "diary"
    logs = tmp_path / "logs"
    root.mkdir()

    (root / "main.py").write_text("print('ok')", encoding="utf-8")
    (root / "README.md").write_text("# Документация", encoding="utf-8")
    (root / "klienty.json").write_text('{"phone": "private"}', encoding="utf-8")

    for dirname in (".venv", ".whisper-venv", ".git", "graphify-out",
                    "__pycache__", "data", "logs"):
        directory = root / dirname
        directory.mkdir()
        (directory / "noise.py").write_text("SECRET = True", encoding="utf-8")

    monkeypatch.setattr(agent_core, "DATA_DIR", str(tmp_path / "data-out"))
    monkeypatch.setattr(agent_core, "DIARY_DIR", str(diary))
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(knowledge))
    monkeypatch.setattr(agent_core, "LOG_DIR", str(logs))

    entries = agent_core.index_workspace(str(root))
    paths = {entry["path"] for entry in entries}

    assert paths == {"main.py", "README.md"}
    saved = json.loads((knowledge / "index.json").read_text(encoding="utf-8"))
    assert {entry["path"] for entry in saved["files"]} == paths


def test_fresh_profile_search_and_nightly_update_do_not_import_project_files(tmp_path, monkeypatch):
    import app
    import config

    project = tmp_path / "project"
    profile = tmp_path / "profile"
    source = tmp_path / "selected"
    (project / "tests").mkdir(parents=True)
    (project / "tests" / "example.py").write_text("fixture_marker", encoding="utf-8")
    source.mkdir()
    (source / "note.md").write_text("owner_marker", encoding="utf-8")
    (source / "link.md").symlink_to(project / "tests" / "example.py")

    monkeypatch.setattr(agent_core, "BASE", str(project))
    monkeypatch.setattr(app, "BASE", str(project))
    for name, relative in [("DATA_DIR", "data"), ("KNOW_DIR", "knowledge"),
                           ("DIARY_DIR", "diary"), ("LOG_DIR", "logs")]:
        monkeypatch.setattr(agent_core, name, str(profile / relative))
    monkeypatch.setattr(config, "PAMYAT_FILE", str(profile / "shared.json"))
    monkeypatch.setattr(config, "PERSONAL_MEMORY_FILE", str(profile / "knowledge" / "memory.md"))
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", "")

    assert agent_core.daily_update() == {"index_count": 0}
    index = profile / "knowledge" / "index.json"
    assert not index.exists()
    client = app.app.test_client()
    response = client.post("/api/index/run")
    assert response.status_code == 400 and response.get_json()["error"]
    assert not index.exists()
    for term in ["fixture_marker", "owner_marker"]:
        results = client.get("/api/memory/search/all", query_string={"q": term}).get_json()
        assert results["counts"] == {"shared": 0, "personal": 0, "graph_lines": 0, "documents": 0, "attachments": 0, "total": 0}
    assert not index.exists()

    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))
    response = client.post("/api/index/run")
    assert response.status_code == 200 and response.get_json() == {"ok": True, "count": 1}
    files = json.loads(index.read_text(encoding="utf-8"))["files"]
    assert [(item["path"], item["snippet"]) for item in files] == [("note.md", "owner_marker")]
    assert agent_core.daily_update()["index_count"] == 1
    files = json.loads(index.read_text(encoding="utf-8"))["files"]
    assert [(item["path"], item["snippet"]) for item in files] == [("note.md", "owner_marker")]

    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(tmp_path / "missing"))
    response = client.post("/api/index/run")
    assert response.status_code == 400 and response.get_json()["error"]
    assert json.loads(index.read_text(encoding="utf-8"))["files"] == files


def _selected_folder(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    source.mkdir()
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))
    for name in ("DATA_DIR", "KNOW_DIR", "LOG_DIR", "DIARY_DIR"):
        monkeypatch.setattr(agent_core, name, str(tmp_path / "profile" / name))
    return source


def test_search_returns_relative_titles_and_matching_excerpts(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    (source / "планы").mkdir()
    (source / "планы" / "Отчёт.md").write_text("Итоги работ", encoding="utf-8")
    (source / "заметка.txt").write_text("описание " * 50 + "отчёт по расходам", encoding="utf-8")
    (source / "нет.md").write_text("сводка по расходам", encoding="utf-8")
    agent_core.index_workspace(source)

    matches = agent_core.search_index("ОТЧЕТ")
    assert [m["path"] for m in matches] == ["планы/Отчёт.md", "заметка.txt"]
    assert "отчёт" in matches[1]["snippet"]
    assert len(matches[1]["snippet"]) <= 202
    assert agent_core.search_index("планы итоги", limit=1) == [matches[0]]
    assert agent_core.search_index("отчёт", locations=True)[0]["highlights"] == []
    assert agent_core.search_index("отчёт расходы несуществующее") == []
    assert agent_core.search_index("") == []


def test_search_never_returns_stale_documents_or_another_profile(tmp_path, monkeypatch):
    import os

    source = _selected_folder(tmp_path, monkeypatch)
    doc = source / "заметка.txt"
    doc.write_text("видимая запись", encoding="utf-8")
    agent_core.index_workspace(source)
    assert agent_core.search_index("запись")

    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "empty-profile"))
    assert agent_core.search_index("запись") == []
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(tmp_path / "profile" / "KNOW_DIR"))
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", "")
    assert agent_core.search_index("запись") == []
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(other))
    assert agent_core.search_index("запись") == []
    monkeypatch.setattr(agent_core, "INDEX_SOURCE_DIR", str(source))

    before = doc.stat()
    replacement = source / "new.txt"
    replacement.write_text("архивна запись", encoding="utf-8")
    assert replacement.stat().st_size == before.st_size
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(replacement, doc)
    assert agent_core.search_index("запись") == []
    agent_core.index_workspace(source)
    assert agent_core.search_index("запись") == [{"path": doc.name, "snippet": "архивна запись"}]
    doc.unlink()
    assert agent_core.search_index("запись") == []
    source.rename(tmp_path / "old-source")
    source.mkdir()
    assert agent_core.search_index("запись") == []


def test_reindex_reads_only_new_or_modified_files_and_never_walks_during_search(tmp_path, monkeypatch):
    import builtins

    source = _selected_folder(tmp_path, monkeypatch)
    docs = [source / f"заметка-{i}.md" for i in range(4)]
    for doc in docs:
        doc.write_text("сводка", encoding="utf-8")
    legacy = tmp_path / "profile" / "KNOW_DIR" / "index.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"files": [{"path": "old.md", "snippet": "сводка"}]}), encoding="utf-8")
    assert agent_core.search_index("сводка") == []
    agent_core.index_workspace(source)
    assert legacy.stat().st_mode & 0o077 == 0
    reads = []
    original = builtins.open

    def counted(path, *args, **kwargs):
        if str(path) in {str(doc) for doc in docs}:
            reads.append(str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counted)
    agent_core.index_workspace(source)
    assert reads == []
    docs[1].write_text("сводка обновлена", encoding="utf-8")
    docs[2].unlink()
    agent_core.index_workspace(source)
    assert reads == [str(docs[1])]
    reads.clear()

    def unexpected_walk(*args, **kwargs):
        raise AssertionError("Поиск не должен обходить выбранную папку.")

    monkeypatch.setattr(agent_core.os, "walk", unexpected_walk)
    assert len(agent_core.search_index("сводка")) == 3
    assert reads == []


def test_copied_profile_index_requires_rebuild_and_links_respect_exclusions(tmp_path, monkeypatch):
    import shutil

    source = _selected_folder(tmp_path, monkeypatch)
    (source / "public.md").write_text("открытый материал", encoding="utf-8")
    (source / "alias.md").symlink_to(source / "public.md")
    hidden = source / ".local.md"
    hidden.write_text("закрытый материал", encoding="utf-8")
    (source / "hidden-link.md").symlink_to(hidden)
    agent_core.index_workspace(source)

    assert len(agent_core.search_index("открытый")) == 2
    assert agent_core.search_index("закрытый") == []

    profile = tmp_path / "copy"
    profile.mkdir()
    index = tmp_path / "profile" / "KNOW_DIR" / "index.json"
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(profile))
    shutil.copy2(index, profile / "index.json")
    assert agent_core.search_index("материал") == []
    agent_core.index_workspace(source)
    assert len(agent_core.search_index("открытый")) == 2


def test_find_end_of_document_and_open_exact_place(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    note = source / "условия.md"
    note.write_text("Черновой пример. " * 160 + "\n\nВозврат чайника возможен до 15 мая.\n\nПримечания.", encoding="utf-8")
    agent_core.index_workspace(source)
    result, = agent_core.search_index("До какого числа можно вернуть чайник?", locations=True)
    assert result["label"] == "Абзац 2" and "15 мая" in result["snippet"]
    page = agent_core.document_passage(result["source_id"], result["position"])
    assert page["text"] == "Возврат чайника возможен до 15 мая."
    assert [page["text"][a:b] for a, b in result["highlights"]] == ["Возврат", "чайника"]
    assert page["after"] == "Примечания."
    assert agent_core.document_passage(result["source_id"], 0) is None
    note.write_text("Заменено.", encoding="utf-8")
    assert agent_core.document_passage(result["source_id"], result["position"]) is None
    agent_core.index_workspace(source)
    assert agent_core.document_passage(result["source_id"], result["position"]) is None
    assert agent_core.search_index("чайник", locations=True) == []
    assert agent_core.search_index("заменено", locations=True)


def test_format_specific_locations_and_broken_file_isolation(tmp_path, monkeypatch):
    import zipfile
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    source = _selected_folder(tmp_path, monkeypatch)
    writer = PdfWriter()
    for phrase in ("Welcome.", "Reference blue umbrella."):
        page = writer.add_blank_page(width=256, height=256)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 10 Tf 10 20 Td ({phrase}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = stream
    writer.write(source / "manual.pdf")
    (source / "damaged.pdf").write_bytes(b"empty")
    with zipfile.ZipFile(source / "guide.docx", "w") as package:
        xml = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
               '<w:body><w:p><w:r><w:t>Оглавление</w:t></w:r></w:p>'
               '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Летний </w:t></w:r>'
               '<w:r><w:t>фестиваль</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>')
        package.writestr("word/document.xml", xml.encode("utf-8"))

    entries = agent_core.index_workspace(source)
    assert {entry["path"] for entry in entries} == {"guide.docx", "manual.pdf"}
    for query, name, location in [("umbrella", "manual.pdf", "Страница 2"),
                                   ("фестиваль", "guide.docx", "Абзац 2")]:
        result, = agent_core.search_index(query, locations=True)
        assert (result["path"], result["label"]) == (name, location)
        opened = agent_core.document_passage(result["source_id"], result["position"])
        assert query in opened["text"] and opened["label"] == location
        (source / name).unlink()
        assert agent_core.document_passage(result["source_id"], result["position"]) is None


def test_migrate_registered_legacy_index_once_and_reject_moved_link(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    note = source / "sample.txt"
    note.write_text("Материал " * 250 + "Уход за орхидеей.", encoding="utf-8")
    link = source / "copy.txt"
    link.symlink_to(note)
    legacy = tmp_path / "profile" / "KNOW_DIR" / "index.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"source_id": agent_core._source_id(str(source.resolve())),
                                  "files": [{"path": note.name, "snippet": "Материал"}]}))
    hits = agent_core.search_index("орхидеей", locations=True)
    assert len(hits) == 2
    result = next(hit for hit in hits if hit["path"] == link.name)
    assert "орхидеей" in agent_core.document_passage(result["source_id"], result["position"])["text"]
    outside = tmp_path / "outside.txt"
    outside.write_text("Другая запись.", encoding="utf-8")
    link.unlink()
    link.symlink_to(outside)
    assert agent_core.document_passage(result["source_id"], result["position"]) is None
    assert [hit["path"] for hit in agent_core.search_index("орхидеей", locations=True)] == [note.name]


def test_ten_queries_open_right_passage_in_hundred_synthetic_documents(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    topics = (("возврат чайника", "До какого числа можно вернуть чайник?"),
              ("репетиция хора", "репетиция хора"), ("поездка на фестиваль", "фестиваль"),
              ("проверка велосипеда", "проверка велосипеда"), ("розовый блокнот", "розовый блокнот"),
              ("план маршрута", "план маршрута"), ("каталог выставки", "каталог выставки"),
              ("кружок рисования", "кружок рисования"), ("подбор пряжи", "подбор пряжи"),
              ("утренний спектакль", "утренний спектакль"))
    for number in range(100):
        text = "Общее вступление. " * 100
        if number % 10 == 0:
            text += "\n\n" + topics[number // 10][0] + "."
        (source / f"образец-{number}.md").write_text(text, encoding="utf-8")
    assert len(agent_core.index_workspace(source)) == 100
    for number, (expected, query) in enumerate(topics):
        result = agent_core.search_index(query, locations=True)[0]
        assert result["path"] == f"образец-{10 * number}.md"
        place = agent_core.document_passage(result["source_id"], result["position"])
        assert place["label"] == "Абзац 2" and expected in place["text"]


def test_search_typo_uses_indexed_words_and_highlights_late_match(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    (source / "sample.md").write_text("Содержание. " * 40 + "Спектакль начнётся в полдень.", encoding="utf-8")
    agent_core.index_workspace(source)
    hit, = agent_core.search_index("спектаклль", locations=True)
    assert "Спектакль" in hit["snippet"]
    text = agent_core.document_passage(hit["source_id"], hit["position"])["text"]
    assert [text[a:b] for a, b in hit["highlights"]] == ["Спектакль"]
    assert agent_core.search_index("спектаклль несуществующее") == []


def test_nested_knowledge_profile_and_alias_are_excluded(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    knowledge = source / "служебная папка"
    knowledge.mkdir()
    monkeypatch.setattr(agent_core, "KNOW_DIR", str(knowledge))
    (knowledge / "document-source.json").write_text(json.dumps(str(source)))
    internal = knowledge / "образец.txt"
    internal.write_text("Закрытый маркер", encoding="utf-8")
    (source / "alias.txt").symlink_to(internal)
    (source / "note.txt").write_text("Открытая заметка", encoding="utf-8")
    for _ in range(2):
        assert [item["path"] for item in agent_core.index_workspace(source)] == ["note.txt"]
    assert agent_core.search_index("закрытый") == []
    assert agent_core.search_index("заметка")


def test_highlight_uses_unicode_codepoints_of_original_words(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    text = "🧭 Übersicht Café eilt. Возврат чайника."
    (source / "note.txt").write_text(text, encoding="utf-8")
    agent_core.index_workspace(source)
    hit, = agent_core.search_index("cafe чайник", locations=True)
    assert [text[a:b] for a, b in hit["highlights"]] == ["Café", "чайника"]


def test_registered_folder_rebuilds_missing_derived_database(tmp_path, monkeypatch):
    source = _selected_folder(tmp_path, monkeypatch)
    (source / "sample.txt").write_text("Подготовка к выставке.", encoding="utf-8")
    agent_core.index_workspace(source)
    (tmp_path / "profile" / "KNOW_DIR" / "documents.sqlite3").unlink()
    hit, = agent_core.search_index("выставке", locations=True)
    assert "выставке" in agent_core.document_passage(hit["source_id"], hit["position"])["text"]
