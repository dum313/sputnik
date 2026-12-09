"""Команда чата: одна история, точные настройки и честная ошибка стадии."""
import pytest

import app as server
import agent_team
import embedded_model
import progress


@pytest.fixture
def chat_context(monkeypatch):
    progress._reset_for_tests()
    saved = []
    monkeypatch.setattr(server, '_load_chat', lambda: [{'role': 'user', 'text': 'Синтетическая предыдущая реплика'}])
    monkeypatch.setattr(server, '_save_chat', lambda rows: saved.append([dict(x) for x in rows]))
    monkeypatch.setattr(server.utils, 'system_fact_answer', lambda *a, **k: None)
    monkeypatch.setattr(server.utils, 'load_user_context', lambda: '')
    monkeypatch.setattr(server.diary, 'get_personal_memory', lambda: '')
    import сжатие
    import tool_hints
    monkeypatch.setattr(сжатие, 'контекст', lambda rows: 'Синтетический контекст')
    monkeypatch.setattr(tool_hints, 'hint_for', lambda text: '')
    yield server.app.test_client(), saved
    progress._reset_for_tests()


def test_api_передаёт_режимы_каждому_агенту_и_сохраняет_один_итог(chat_context, monkeypatch):
    client, saved = chat_context
    calls = []
    outputs = ['Внутренний черновик', 'Результат проверки', 'Готовый итог']
    monkeypatch.setattr(agent_team.models, 'query_agent', lambda **kw: calls.append(kw) or outputs[len(calls)-1])
    r = client.post('/api/chat', json={'message': 'Синтетическая задача команды', 'team': {'reasoning': {'assistant': True, 'analyst': False, 'editor': True}}})
    assert r.status_code == 200
    data = r.get_json()
    assert [x['reasoning'] for x in calls] == [True, False, True]
    assert [x['web_search'] for x in calls] == [True, False, False]
    assert all(x['provider'] == 'local' for x in calls)
    assert data['answer'] == 'Готовый итог' and len(data['team_steps']) == 3
    assert all(x['status'] == 'success' for x in data['team_steps'])
    assert len(saved) == 1 and len(saved[0]) == 3
    assert saved[0][-2:] == [{'role':'user','text':'Синтетическая задача команды'}, {'role':'assistant','text':'Готовый итог'}]
    assert 'Внутренний черновик' not in r.get_data(as_text=True)
    assert 'Результат проверки' not in r.get_data(as_text=True)


def test_ошибка_проверки_не_повторяет_исполнителя_и_не_пишет_ложный_успех(chat_context, monkeypatch):
    client, saved = chat_context
    calls = []
    def query(**kw):
        calls.append(kw)
        if len(calls) == 2: raise RuntimeError('synthetic-secret-do-not-expose')
        return 'Скрытый черновик'
    monkeypatch.setattr(agent_team.models, 'query_agent', query)
    r = client.post('/api/chat', json={'message':'Синтетическая задача','team':{}})
    assert r.status_code == 502 and saved == [] and len(calls) == 2
    assert [x['status'] for x in r.get_json()['team_steps']] == ['success','error','skipped']
    assert 'synthetic-secret' not in r.get_data(as_text=True)
    assert 'Скрытый черновик' not in r.get_data(as_text=True)


def test_отмена_команды_не_сохраняет_ответ(chat_context, monkeypatch):
    client, saved = chat_context
    calls = []
    def query(**kw):
        calls.append(kw)
        if len(calls) == 2: raise progress.RunCancelled('cancel')
        return 'Черновик'
    monkeypatch.setattr(agent_team.models, 'query_agent', query)
    r = client.post('/api/chat', json={'message':'Синтетическая задача','team':{}})
    assert r.status_code == 409 and r.get_json()['cancelled'] and len(calls) == 2 and saved == []


@pytest.mark.parametrize('bad', [{'enabled':1}, {'reasoning':{'analyst':'false'}}, {'provider':'openai'}, {'reasoning':{'unknown':True}}, []])
def test_невалидные_настройки_не_читают_историю_и_не_вызывают_модель(monkeypatch, bad):
    monkeypatch.setattr(server, '_load_chat', lambda: pytest.fail('history read before validation'))
    monkeypatch.setattr(agent_team.models, 'query_agent', lambda **kw: pytest.fail('model called'))
    r = server.app.test_client().post('/api/chat', json={'message':'Синтетическая задача','team':bad})
    assert r.status_code == 400


@pytest.mark.parametrize('team', [None, {'enabled':False}])
def test_старый_одиночный_чат_остаётся_доступным(chat_context, monkeypatch, team):
    client,saved = chat_context
    calls = []
    monkeypatch.setattr(agent_team.models, 'query_agent', lambda **kw: calls.append(kw) or 'Один ответ')
    body = {'message':'Синтетическая задача'}
    if team is not None: body['team'] = team
    r = client.post('/api/chat', json=body)
    assert r.status_code == 200 and len(calls) == 1 and len(saved) == 1
    assert 'reasoning' not in calls[0] and 'team_steps' not in r.get_json()


def test_описание_команды_показывает_локальные_роли():
    r = server.app.test_client().get('/api/agent-team')
    assert r.status_code == 200
    data = r.get_json()
    assert data['local_only'] and [x['id'] for x in data['agents']] == ['assistant','analyst','editor']
    assert data['defaults']['reasoning'] == {'assistant':False,'analyst':True,'editor':False}


@pytest.mark.parametrize('embedded, team_default', [(False, True), (True, False)])
def test_режим_чата_по_умолчанию_учитывает_локальный_движок(monkeypatch, embedded, team_default):
    monkeypatch.setattr(server.config, 'MODE', 'offline')
    monkeypatch.setattr(embedded_model, 'ENABLED', embedded)
    monkeypatch.setattr(embedded_model, 'available', lambda: True)
    client = server.app.test_client()
    defaults = client.get('/api/agent-team').get_json()['defaults']
    assert defaults['enabled'] is team_default
    response = client.get('/')
    assert response.status_code == 200
    assert f'window.JarvisAgentTeamDefaultEnabled={str(team_default).lower()};' in response.get_data(as_text=True)


def test_встроенная_команда_отклоняет_размышления_до_первой_роли(chat_context, monkeypatch):
    client, saved = chat_context
    monkeypatch.setattr(embedded_model, 'ENABLED', True)
    monkeypatch.setattr(embedded_model, 'available', lambda: True)
    calls = []
    monkeypatch.setattr(agent_team.models, 'query_agent', lambda **kw: calls.append(kw) or 'Готово')
    payload = {'message': 'Синтетическая задача', 'team': {}}
    response = client.post('/api/chat', json=payload)
    assert response.status_code == 422
    assert response.get_json()['error_code'] == 'agent_team_reasoning_unsupported'
    assert not calls and not saved

    payload['team'] = {'reasoning': {'analyst': False}}
    response = client.post('/api/chat', json=payload)
    assert response.status_code == 200
    assert [call['reasoning'] for call in calls] == [False, False, False]
    assert len(saved) == 1
