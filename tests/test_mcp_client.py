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
    assert mcp_client.call_tool("mcp_тест_привет", {"имя": "Примеров"}) == "Привет, Примеров!"


def test_error_from_server(fake_server):
    mcp_client.connect_all()
    answer = mcp_client.call_tool("mcp_тест_нет", {})
    assert "Ошибка инструмента" in answer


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
