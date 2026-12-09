"""Публичный HTTPS цен не открывает соседние потоки или платные SDK."""

from contextvars import copy_context
import importlib.util
from pathlib import Path
import socket
import threading
from types import SimpleNamespace

import pytest

from scripts.owner_price_reads import PublicPriceReadGate


PUBLIC_IP = "93.184.216.34"
URL = "https://developer.example/project"


@pytest.fixture
def gated_policy(monkeypatch):
    # Свой экземпляр настоящего policy: установка не меняет остальные тесты.
    path = Path(__file__).resolve().parents[1] / "web_policy.py"
    spec = importlib.util.spec_from_file_location("price_policy_test_copy", path)
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    calls = []
    dns_answers = {"developer.example": [PUBLIC_IP], "next.example": ["8.8.8.8"]}

    def raw_dns(host, port, *_args, **_kwargs):
        calls.append(("dns", host, port))
        if host == "localhost":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
                for ip in dns_answers.get(host, [PUBLIC_IP])]

    def connect(sock, address):
        calls.append(("tcp", address))
        return 0

    def sendto(sock, *args):
        calls.append(("udp", args[-1]))
        return len(args[0])

    gate = PublicPriceReadGate(connect, connect, raw_dns, sendto)
    monkeypatch.setattr(socket, "getaddrinfo", gate.getaddrinfo)
    gate.install_web_policy(policy)
    return gate, policy, calls, dns_answers


class Response:
    def __init__(self, status=200, body=b"price from public source", location=None):
        self.status_code = status
        self.body = body
        self.closed = False
        self.headers = {"Content-Type": "text/html"}
        if location:
            self.headers["Location"] = location

    def iter_content(self, **_kwargs):
        yield self.body

    def close(self):
        self.closed = True


class Session:
    def __init__(self, get):
        self.get = get
        self.auth = None
        self.headers = {"User-Agent": "synthetic"}
        self.verify = "synthetic-ca.pem"
        self.proxies = {"https": "http://127.0.0.1:9"}
        self.trust_env = True


def test_вне_цен_доступен_только_loopback(gated_policy):
    gate, _policy, calls, _answers = gated_policy
    sock = SimpleNamespace(type=socket.SOCK_STREAM)
    assert gate.connect(sock, ("127.0.0.1", 1234)) == 0
    assert gate.connect_ex(sock, ("::1", 5050)) == 0
    for destination in [(PUBLIC_IP, 443), ("api.openai.com", 443), ("api.telegram.org", 443)]:
        with pytest.raises(OSError):
            gate.connect(sock, destination)
    with pytest.raises(socket.gaierror):
        gate.getaddrinfo("developer.example", 443)
    assert all(x[1] in {("127.0.0.1", 1234), ("::1", 5050)} for x in calls)


def test_scope_коллектора_сам_не_даёт_dns_или_tcp(gated_policy):
    gate, _policy, calls, _answers = gated_policy
    with gate.price_scope():
        with pytest.raises(socket.gaierror):
            gate.getaddrinfo("developer.example", 443)
        with pytest.raises(OSError):
            gate.connect(SimpleNamespace(type=socket.SOCK_STREAM), (PUBLIC_IP, 443))
    assert calls == []


def test_защищённый_get_получает_ровно_проверенный_ip_и_порт(gated_policy):
    gate, policy, calls, _answers = gated_policy
    response = Response()
    sock = SimpleNamespace(type=socket.SOCK_STREAM)

    def get(url, **kwargs):
        assert url == URL
        assert kwargs == {"timeout": 20, "stream": True, "allow_redirects": False}
        assert session.verify == "synthetic-ca.pem"
        assert session.trust_env is False and session.proxies == {}
        assert socket.getaddrinfo("developer.example", 443)[0][4] == (PUBLIC_IP, 443)
        gate.connect(sock, (PUBLIC_IP, 443))
        for address in [(PUBLIC_IP, 80), (PUBLIC_IP, 444), ("8.8.8.8", 443), ("developer.example", 443)]:
            with pytest.raises(OSError):
                gate.connect(sock, address)
        with pytest.raises(OSError):
            gate.connect(SimpleNamespace(type=socket.SOCK_DGRAM), (PUBLIC_IP, 443))
        with pytest.raises(OSError):
            gate.sendto(SimpleNamespace(type=socket.SOCK_DGRAM), b"not sent", (PUBLIC_IP, 443))
        return response

    session = Session(get)
    with gate.price_scope():
        result = policy.fetch(session, URL)
    assert result["text"] == "price from public source"
    assert response.closed
    assert calls == [("dns", "developer.example", None), ("tcp", (PUBLIC_IP, 443))]
    with pytest.raises(OSError):
        gate.connect(sock, (PUBLIC_IP, 443))


@pytest.mark.parametrize("url", [
    "http://developer.example/project", "https://developer.example:444/project",
    "https://user:secret@developer.example/project", "https://developer.example/project?api_key=synthetic",
    "https://127.0.0.1/project", "https://[::ffff:127.0.0.1]/project",
])
def test_закрытый_или_авторизованный_url_не_открывается(gated_policy, url):
    gate, policy, _calls, _answers = gated_policy
    session = Session(lambda *_a, **_k: pytest.fail("source must be rejected"))
    with gate.price_scope(), pytest.raises(policy.PolicyError):
        policy.fetch(session, url)


def test_смешанный_dns_не_выдаёт_tcp_разрешение(gated_policy):
    gate, policy, calls, answers = gated_policy
    answers["developer.example"] = [PUBLIC_IP, "127.0.0.1"]
    with gate.price_scope(), pytest.raises(policy.PolicyError, match="приватный"):
        policy.fetch(Session(lambda *_a, **_k: pytest.fail("mixed DNS source opened")), URL)
    assert calls == [("dns", "developer.example", None)]


@pytest.mark.parametrize("redirect", ["https://127.0.0.1/private", "https://developer.example:444/private"])
def test_редирект_перепроверяется_до_следующего_запроса(gated_policy, redirect):
    gate, policy, calls, _answers = gated_policy
    response = Response(302, location=redirect)
    requests = []

    def get(url, **_kwargs):
        requests.append(url)
        gate.connect(SimpleNamespace(type=socket.SOCK_STREAM), (PUBLIC_IP, 443))
        return response

    with gate.price_scope(), pytest.raises(policy.PolicyError):
        policy.fetch(Session(get), URL)
    assert requests == [URL] and response.closed
    assert [x for x in calls if x[0] == "tcp"] == [("tcp", (PUBLIC_IP, 443))]


def test_новый_публичный_редирект_получает_свою_проверку(gated_policy):
    gate, policy, calls, _answers = gated_policy
    responses = [Response(302, location="https://next.example/project"), Response()]
    requested = []

    def get(url, **_kwargs):
        requested.append(url)
        ip = PUBLIC_IP if len(requested) == 1 else "8.8.8.8"
        gate.connect(SimpleNamespace(type=socket.SOCK_STREAM), (ip, 443))
        return responses[len(requested)-1]

    with gate.price_scope():
        result = policy.fetch(Session(get), URL)
    assert result["final_url"] == "https://next.example/project"
    assert all(x.closed for x in responses)
    assert [x for x in calls if x[0] == "dns"] == [
        ("dns", "developer.example", None), ("dns", "next.example", None),
    ]


def test_вложенный_или_поддельный_get_без_валидации_не_выдаёт_разрешение(gated_policy):
    gate, policy, _calls, _answers = gated_policy
    session = Session(lambda *_a, **_k: pytest.fail("unvalidated GET"))
    with gate.price_scope():
        with pytest.raises(policy.PolicyError, match="не соответствует"):
            policy._guarded_single_get(session, URL, "developer.example", [PUBLIC_IP])
        hostname, ips = policy.validate_url(URL)
        with pytest.raises(policy.PolicyError, match="не соответствует"):
            policy._guarded_single_get(session, URL, hostname, ["8.8.8.8"])


@pytest.mark.parametrize("copied_context", [False, True])
def test_соседний_поток_не_получает_глобальную_dns_пиновку(gated_policy, copied_context):
    gate, policy, _calls, _answers = gated_policy
    denials = []

    def get(_url, **_kwargs):
        def neighbor():
            for operation in (
                lambda: socket.getaddrinfo("developer.example", 443),
                lambda: gate.connect(SimpleNamespace(type=socket.SOCK_STREAM), (PUBLIC_IP, 443)),
            ):
                try:
                    operation()
                except OSError:
                    denials.append(True)
        callback = (lambda: context.run(neighbor)) if copied_context else neighbor
        context = copy_context()
        thread = threading.Thread(target=callback)
        thread.start(); thread.join(timeout=2)
        assert not thread.is_alive()
        return Response()

    with gate.price_scope():
        policy.fetch(Session(get), URL)
    assert denials == [True, True]


def test_ошибка_get_и_коллектора_закрывает_разрешение(gated_policy):
    gate, policy, _calls, _answers = gated_policy

    def fail(_url, **_kwargs):
        raise RuntimeError("synthetic source failure")

    @gate.wrap_collector
    def collect():
        return policy.fetch(Session(fail), URL)

    with pytest.raises(RuntimeError, match="synthetic"):
        collect()
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("developer.example", 443)
    with pytest.raises(OSError):
        gate.connect(SimpleNamespace(type=socket.SOCK_STREAM), (PUBLIC_IP, 443))


def test_явная_авторизация_не_передаётся_публичному_источнику(gated_policy):
    gate, policy, _calls, _answers = gated_policy
    session = Session(lambda *_a, **_k: pytest.fail("authorized source opened"))
    session.headers["Authorization"] = "Bearer synthetic-never-sent"
    with gate.price_scope(), pytest.raises(policy.PolicyError, match="без авторизации"):
        policy.fetch(session, URL)


def test_повторная_установка_того_же_gate_безопасна(gated_policy):
    gate, policy, _calls, _answers = gated_policy
    wrapper = policy.validate_url
    gate.install_web_policy(policy)
    assert policy.validate_url is wrapper
