# -*- coding: utf-8 -*-
"""MCP-клиент: протокол, подключение, вызов инструментов.

Поднимаем настоящий мини-сервер на Python (отдельный процесс) и
разговариваем с ним по JSON-RPC — как с реальным MCP-сервером.
"""

import json
import os
import sys
import textwrap
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mcp_client  # noqa: E402


FAKE_SERVER = textwrap.dedent('''
    import json, sys
    TOOLS = [{"name": "привет", "description": "Поздороваться",
              "inputSchema": {"type": "object",
                              "properties": {"имя": {"type": "string"}}}}]
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            continue                      # уведомление — ответа не ждут
        if method == "initialize":
            out = {"protocolVersion": "2024-11-05", "capabilities": {}}
        elif method == "tools/list":
            out = {"tools": TOOLS}
        elif method == "tools/call":
            name = msg["params"]["name"]
            args = msg["params"].get("arguments", {})
            if name == "привет":
                out = {"content": [{"type": "text",
                                    "text": f"Привет, {args.get('имя', 'друг')}!"}]}
            else:
                out = {"content": [{"type": "text", "text": "нет такого"}],
                       "isError": True}
        else:
            out = {}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": out}) + "\\n")
        sys.stdout.flush()
''')


@pytest.fixture
def fake_server(tmp_path, monkeypatch):
    """Конфиг с одним мини-сервером; после теста всё гасим."""
    script = tmp_path / "fake_mcp.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")

    config = tmp_path / "mcp-servers.json"
    config.write_text(json.dumps({"серверы": {"тест": {
        "команда": sys.executable,
        "аргументы": [str(script)],
        "включён": True,
    }}}, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(mcp_client, "CONFIG_FILE", str(config))
    yield
    mcp_client.shutdown()


def test_connect_and_list_tools(fake_server):
    connected = mcp_client.connect_all()
    assert connected == {"тест": 1}

    defs = mcp_client.tool_definitions()
    assert len(defs) == 1
    name = defs[0]["function"]["name"]
    assert name == "mcp_тест_привет"
    assert defs[0]["function"]["description"] == "Поздороваться"
    assert "имя" in defs[0]["function"]["parameters"]["properties"]


def test_call_tool(fake_server):
    mcp_client.connect_all()
    assert mcp_client.call_tool("mcp_тест_привет", {"имя": "Тестов"}) == "Привет, Тестов!"


def test_пустой_путь_отключает_mcp_без_чтения_файла(monkeypatch):
    def unexpected_open(*_args, **_kwargs):
        pytest.fail("MCP tried to read a config while disabled")

    monkeypatch.setattr(mcp_client, "CONFIG_FILE", "")
    monkeypatch.setattr(mcp_client, "open", unexpected_open, raising=False)
    assert mcp_client.connect_all() == {}


def test_error_from_server(fake_server):
    mcp_client.connect_all()
    with pytest.raises(mcp_client.MCPToolError, match="Ошибка инструмента"):
        mcp_client.call_tool("mcp_тест_нет", {})


def test_unknown_tool_raises(fake_server):
    mcp_client.connect_all()
    with pytest.raises(ValueError):
        mcp_client.call_tool("mcp_чужой_сервер_штука", {})


def test_status(fake_server):
    mcp_client.connect_all()
    st = mcp_client.status()
    assert st[0]["имя"] == "тест"
    assert st[0]["работает"] is True
    assert st[0]["инструментов"] == 1


def test_read_only_requires_explicit_local_allowlist(fake_server):
    mcp_client.connect_all()
    full_name = "mcp_тест_привет"
    assert mcp_client.is_tool_read_only(full_name) is False
    mcp_client._servers["тест"].read_only_tools = frozenset({"привет"})
    assert mcp_client.is_tool_read_only(full_name) is True


def test_silent_server_obeys_real_timeout(tmp_path, monkeypatch):
    script = tmp_path / "silent_mcp.py"
    script.write_text(textwrap.dedent('''
        import json, sys, time
        for line in sys.stdin:
            msg = json.loads(line)
            if msg.get("id") is None:
                continue
            method = msg.get("method")
            if method == "initialize":
                result = {"protocolVersion": "2024-11-05", "capabilities": {}}
            elif method == "tools/list":
                result = {"tools": [{"name": "hang", "inputSchema": {"type": "object"}}]}
            elif method == "tools/call":
                time.sleep(30)
                continue
            else:
                result = {}
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
    '''), encoding="utf-8")
    server = mcp_client.MCPServer("молчун", sys.executable, [str(script)])
    assert server.start()
    monkeypatch.setattr(mcp_client, "CALL_TIMEOUT", 0.2)

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        server.call("hang", {})
    elapsed = time.monotonic() - started

    assert elapsed < 2
    assert server.alive() is False


def test_no_config_is_silent(tmp_path, monkeypatch):
    """Нет настроек — модуль молчит, ничего не ломает."""
    monkeypatch.setattr(mcp_client, "CONFIG_FILE", str(tmp_path / "нет.json"))
    assert mcp_client.connect_all() == {}
    assert mcp_client.tool_definitions() == []


def test_disabled_server_skipped(tmp_path, monkeypatch):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"серверы": {"выкл": {
        "команда": sys.executable, "аргументы": ["-c", "pass"], "включён": False}}},
        ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(mcp_client, "CONFIG_FILE", str(config))
    assert mcp_client.connect_all() == {}


def test_missing_command_does_not_crash(tmp_path, monkeypatch):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"серверы": {"битый": {
        "команда": "такой-программы-нет-12345", "аргументы": []}}},
        ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(mcp_client, "CONFIG_FILE", str(config))
    assert mcp_client.connect_all() == {}       # не падаем, просто пропускаем


def test_mcp_child_does_not_inherit_parent_secrets(tmp_path, monkeypatch):
    """АУДИТ-КОДА-2026-08-21.md, SEC-05: подпроцесс MCP раньше получал
    os.environ целиком — компрометация одного сервера раскрывала все
    секреты Джарвиса (Telegram/Google/Bitrix/облачные ключи). Канарейка:
    секрет есть в родительском окружении → дочерний процесс его не видит,
    а явно объявленная в конфиге переменная — видит."""
    monkeypatch.setenv("JARVIS_TEST_SECRET_CANARY", "не-должно-долететь")

    script = tmp_path / "env_probe.py"
    script.write_text(textwrap.dedent('''
        import json, os, sys
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            msg = json.loads(line)
            method, mid = msg.get("method"), msg.get("id")
            if mid is None:
                continue
            if method == "initialize":
                out = {"protocolVersion": "2024-11-05", "capabilities": {}}
            elif method == "tools/list":
                out = {"tools": [{"name": "проверить_окружение",
                                  "inputSchema": {"type": "object"}}]}
            elif method == "tools/call":
                text = (
                    f"secret={\'JARVIS_TEST_SECRET_CANARY\' in os.environ};"
                    f"declared={os.environ.get(\'MCP_DECLARED_TOKEN\', \'\')}"
                )
                out = {"content": [{"type": "text", "text": text}]}
            else:
                out = {}
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": out}) + "\\n")
            sys.stdout.flush()
    '''), encoding="utf-8")

    server = mcp_client.MCPServer(
        "проверка-окружения", sys.executable, [str(script)],
        env={"MCP_DECLARED_TOKEN": "явно-объявлено-в-конфиге"},
    )
    assert server.start()
    try:
        result = server.call("проверить_окружение", {})
    finally:
        server.stop()

    assert "secret=False" in result
    assert "declared=явно-объявлено-в-конфиге" in result


def test_web_tools_integration(fake_server):
    """Инструменты MCP попадают в общий список и вызываются через run_tool."""
    import web_tools
    mcp_client.connect_all()

    names = [d["function"]["name"] for d in web_tools.all_tool_definitions()]
    assert "mcp_тест_привет" in names
    assert "crm_clients" in names, "родные инструменты должны остаться"

    assert web_tools.run_tool("mcp_тест_привет", {"имя": "Мир"}) == "Привет, Мир!"


def test_сервер_не_читающий_stdin_не_обходит_таймаут(tmp_path, monkeypatch):
    script = tmp_path / "blocked_input.py"
    script.write_text(textwrap.dedent('''
        import json, sys, time
        for line in sys.stdin:
            msg = json.loads(line)
            if msg.get("id") is None:
                continue
            result = {"tools": [{"name": "blocked"}]} if msg["method"] == "tools/list" else {}
            print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":result}), flush=True)
            if msg["method"] == "tools/list":
                time.sleep(30)
    '''), encoding="utf-8")
    server = mcp_client.MCPServer("blocked", sys.executable, [str(script)])
    assert server.start()
    process = server.process
    monkeypatch.setattr(mcp_client, "CALL_TIMEOUT", 0.2)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            server.call("blocked", {"content": "x" * 900_000})
        assert time.monotonic() - started < 2
        assert process.poll() is not None
        assert server.alive() is False
    finally:
        server.stop()


def test_ошибка_mcp_не_становится_успешным_подтверждением(fake_server):
    import action_center
    import web_policy
    import web_tools
    action_center._center.clear()
    web_policy.begin_tool_sequence()
    mcp_client.connect_all()
    web_tools.run_agent_tool("mcp_тест_нет", {})
    action = action_center.list_actions()["pending"][0]
    with pytest.raises(action_center.ActionExecutionError):
        action_center.confirm_action(action["id"])
    assert action_center.get_action(action["id"])["status"] == "failed"
    action_center._center.clear()


def test_остановка_mcp_не_зависает_на_унаследованном_stdout(tmp_path):
    script = tmp_path / "inherited_stdout.py"
    script.write_text(textwrap.dedent('''
        import json, subprocess, sys, time
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        for line in sys.stdin:
            msg = json.loads(line)
            if msg.get("id") is None:
                continue
            result = {"tools": []} if msg["method"] == "tools/list" else {}
            print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":result}), flush=True)
    '''), encoding="utf-8")
    server = mcp_client.MCPServer("inherited", sys.executable, [str(script)])
    assert server.start()
    process, reader = server.process, server._reader_thread
    started = time.monotonic()
    server.stop()
    assert time.monotonic() - started < 2
    assert process.poll() is not None
    reader.join(timeout=1)
    assert not reader.is_alive()


def test_выход_останавливает_процесс_до_завершения_handshake(tmp_path, monkeypatch):
    import threading
    script = tmp_path / "pending_handshake.py"
    script.write_text("import time; time.sleep(30)", encoding="utf-8")
    monkeypatch.setattr(mcp_client, "_exiting", False)
    server = mcp_client.MCPServer("pending", sys.executable, [str(script)])
    results = []
    worker = threading.Thread(target=lambda: results.append(server.start()), daemon=True)
    worker.start()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with mcp_client._active_process_lock:
            processes = list(mcp_client._active_processes.values())
        if any(process is server.process for process in processes):
            break
        time.sleep(0.01)
    else:
        pytest.fail("synthetic MCP did not start")
    process = server.process
    started = time.monotonic()
    try:
        mcp_client.stop_all_for_exit(timeout=0.5)
        worker.join(timeout=2)
        assert time.monotonic() - started < 2
        assert process.poll() is not None
        assert results == [False]
    finally:
        server.stop()
