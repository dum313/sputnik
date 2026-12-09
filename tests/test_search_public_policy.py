"""HTML search uses the same guarded GET as public pages; no live DNS/HTTP."""

import socket
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

import web_policy
import web_tools


BACKENDS = [
    ("_bing_fallback", "www.bing.com", "<li class='b_algo'><h2><a href='https://public.example/project'>Проект</a></h2><p>Публичное описание</p></li>"),
    ("_ddg_html_fallback", "html.duckduckgo.com", "<div class='result'><a class='result__a' href='https://public.example/project'>Проект</a><div class='result__snippet'>Публичное описание</div></div>"),
]


@pytest.fixture
def search_session(monkeypatch):
    session = requests.Session()
    session.verify = "synthetic-ca.pem"
    session.proxies = {"https": "http://127.0.0.1:9"}
    closed = []
    original_close = session.close

    def close():
        closed.append(True)
        original_close()

    monkeypatch.setattr(session, "close", close)
    monkeypatch.setattr(web_tools, "сетевая_сессия", lambda: session)
    return session, closed


@pytest.mark.parametrize("backend,host,html", BACKENDS)
def test_html_search_parses_guarded_result_and_closes_session(monkeypatch, search_session, backend, host, html):
    session, closed = search_session
    query = 'проект & цена "А"'
    calls = []

    def fetch(actual_session, url):
        assert actual_session is session
        assert actual_session.verify == "synthetic-ca.pem"
        assert not closed
        parsed = urlsplit(url)
        assert parsed.scheme == "https" and parsed.hostname == host
        assert parse_qs(parsed.query)["q"] == [query]
        calls.append(url)
        return {"text": html + html, "final_url": url, "trust": web_policy.TRUST_UNTRUSTED_EXTERNAL_CONTENT}

    monkeypatch.setattr(web_policy, "fetch", fetch)
    monkeypatch.setattr(session, "get", lambda *_a, **_k: pytest.fail("Direct search GET bypassed web_policy"))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: pytest.fail("Mocked policy must not resolve DNS"))

    result = getattr(web_tools, backend)(query, max_results=1)

    assert result == [{"title": "Проект", "href": "https://public.example/project", "body": "Публичное описание"}]
    assert len(calls) == 1
    assert closed == [True]


@pytest.mark.parametrize("backend,host,_html", BACKENDS)
@pytest.mark.parametrize("status", [302, 500])
def test_html_search_protective_pipeline_pins_dns_and_rejects_bad_source(monkeypatch, search_session, backend, host, _html, status):
    session, closed = search_session
    dns_calls = []
    get_calls = []
    response_closed = []
    public_ip = "93.184.216.34"

    def resolve(name, port, *args, **kwargs):
        dns_calls.append((name, port))
        assert name == host
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (public_ip, port))]

    class Response:
        status_code = status
        headers = {"Content-Type": "text/html", "Location": "http://127.0.0.1:5050/api/clients"}

        def close(self):
            response_closed.append(True)

        def iter_content(self, **kwargs):
            pytest.fail("A rejected response must not be parsed as search results")

    def get(url, **kwargs):
        get_calls.append(url)
        assert urlsplit(url).hostname == host
        assert kwargs == {"timeout": web_policy.REQUEST_TIMEOUT, "stream": True, "allow_redirects": False}
        assert session.trust_env is False and session.proxies == {}
        assert session.verify == "synthetic-ca.pem"
        assert socket.getaddrinfo(host, 443)[0][4][0] == public_ip
        return Response()

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(session, "get", get)

    with pytest.raises(web_policy.PolicyError, match="приватный|HTTP 500"):
        getattr(web_tools, backend)("публичный проект")

    assert dns_calls == [(host, None)]
    assert len(get_calls) == 1
    assert response_closed == [True]
    assert closed == [True]
