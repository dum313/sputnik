"""Узкое сетевое разрешение для публичных цен в локальном owner-процессе.

Импорт использует только stdlib и сам ничего не устанавливает. Bootstrap
сохраняет исходные socket-функции, создаёт gate и явно ставит его wrappers.
Разрешение коллектора само по себе не открывает сеть: публичный DNS доступен
только валидатору web_policy, TCP — одному проверенному GET и точным IP:443.
Это Python-ограничение, не песочница для сторонних нативных процессов.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import ipaddress
import socket
import threading
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit


_AUTH_QUERY_KEYS = frozenset({
    "access_token", "api_key", "apikey", "auth", "authorization", "key", "token",
})


class PublicPriceReadGate:
    """По умолчанию только loopback; публичный HTTPS только через policy.GET."""

    def __init__(
        self,
        raw_connect: Callable[..., Any],
        raw_connect_ex: Callable[..., Any],
        raw_getaddrinfo: Callable[..., Any],
        raw_sendto: Callable[..., Any],
    ) -> None:
        self._raw_connect = raw_connect
        self._raw_connect_ex = raw_connect_ex
        self._raw_getaddrinfo = raw_getaddrinfo
        self._raw_sendto = raw_sendto
        self._prices: ContextVar[bool] = ContextVar("public_price_scope", default=False)
        self._scope_thread: ContextVar[int | None] = ContextVar("public_price_thread", default=None)
        self._dns_host: ContextVar[str | None] = ContextVar("public_price_dns", default=None)
        self._validated: ContextVar[tuple | None] = ContextVar("public_price_validated", default=None)
        self._peers: ContextVar[frozenset[tuple[str, int]]] = ContextVar(
            "public_price_peers", default=frozenset(),
        )
        self._get_nonce: ContextVar[object | None] = ContextVar("public_price_get", default=None)

    def _in_price_scope(self) -> bool:
        return self._prices.get() and self._scope_thread.get() == threading.get_ident()

    @staticmethod
    def _host(value: Any) -> str:
        if isinstance(value, bytes):
            value = value.decode("ascii", errors="strict")
        return str(value).strip("[]").lower()

    @classmethod
    def _loopback(cls, address: Any) -> bool:
        # Unix-domain сокеты не выходят в сеть.
        if not isinstance(address, tuple):
            return True
        if not address:
            return False
        host = cls._host(address[0])
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    @staticmethod
    def _public_ip(value: Any) -> bool:
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_global and not (
            ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified
        )

    def _allowed_tcp(self, sock: Any, address: Any) -> bool:
        if self._loopback(address):
            return True
        if not self._in_price_scope() or not isinstance(address, tuple) or len(address) < 2:
            return False
        # Не выдавать разрешение UDP.connect под видом HTTPS.
        if int(getattr(sock, "type", 0)) & 0xF != int(socket.SOCK_STREAM):
            return False
        try:
            peer = (str(ipaddress.ip_address(self._host(address[0]))), int(address[1]))
        except (ValueError, TypeError):
            return False
        return peer in self._peers.get()

    def connect(self, sock: Any, address: Any) -> Any:
        if not self._allowed_tcp(sock, address):
            raise OSError("Внешняя сеть разрешена только защищённому чтению публичных цен")
        return self._raw_connect(sock, address)

    def connect_ex(self, sock: Any, address: Any) -> Any:
        if not self._allowed_tcp(sock, address):
            raise OSError("Внешняя сеть разрешена только защищённому чтению публичных цен")
        return self._raw_connect_ex(sock, address)

    def getaddrinfo(self, host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is None or self._loopback((host, 0)):
            return self._raw_getaddrinfo(host, *args, **kwargs)
        if self._in_price_scope() and self._host(host) == self._dns_host.get():
            return self._raw_getaddrinfo(host, *args, **kwargs)
        raise socket.gaierror("Внешний DNS разрешён только проверке источника публичных цен")

    def sendto(self, sock: Any, *args: Any) -> Any:
        if args and not self._loopback(args[-1]):
            raise OSError("Внешний UDP отключён")
        return self._raw_sendto(sock, *args)

    @contextmanager
    def price_scope(self):
        """Scope входит именно в потоке коллектора и всегда очищается."""
        tokens = (
            (self._prices, self._prices.set(True)),
            (self._scope_thread, self._scope_thread.set(threading.get_ident())),
            (self._dns_host, self._dns_host.set(None)),
            (self._validated, self._validated.set(None)),
            (self._peers, self._peers.set(frozenset())),
            (self._get_nonce, self._get_nonce.set(None)),
        )
        try:
            yield
        finally:
            for variable, token in reversed(tokens):
                variable.reset(token)

    def wrap_collector(self, collector: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(collector)
        def collect(*args: Any, **kwargs: Any) -> Any:
            with self.price_scope():
                return collector(*args, **kwargs)
        return collect

    def install_web_policy(self, policy: Any) -> None:
        """Сохранить реальную SSRF-политику и ограничить её разрешение контекстом."""
        marker = getattr(policy, "_owner_price_read_gate", None)
        if marker is self:
            return
        if marker is not None:
            raise RuntimeError("Для web_policy уже установлен другой gate публичных цен")
        original_validate = policy.validate_url
        original_resolve = policy._resolve_public_ips
        original_single_get = policy._guarded_single_get

        @wraps(original_resolve)
        def resolve(hostname: str):
            if not self._in_price_scope():
                return original_resolve(hostname)
            token = self._dns_host.set(self._host(hostname))
            try:
                return original_resolve(hostname)
            finally:
                self._dns_host.reset(token)

        @wraps(original_validate)
        def validate(url: str):
            self._validated.set(None)
            if self._in_price_scope():
                try:
                    parsed = urlsplit(url)
                    port = parsed.port or 443
                except ValueError as exc:
                    raise policy.PolicyError("Некорректный URL публичного источника") from exc
                if parsed.scheme != "https" or port != 443:
                    raise policy.PolicyError("Публичные цены читаются только по HTTPS:443")
                if parsed.username is not None or parsed.password is not None:
                    raise policy.PolicyError("Публичный источник не должен содержать учётные данные")
                if any(key.lower() in _AUTH_QUERY_KEYS for key, _value in parse_qsl(parsed.query)):
                    raise policy.PolicyError("Публичный источник не должен содержать ключи доступа")
            hostname, ips = original_validate(url)
            if self._in_price_scope():
                self._validated.set((url, hostname, tuple(ips)))
            return hostname, ips

        @wraps(original_single_get)
        def single_get(session: Any, url: str, hostname: str, ips: list[str]):
            if not self._in_price_scope():
                return original_single_get(session, url, hostname, ips)
            if self._validated.get() != (url, hostname, tuple(ips)):
                raise policy.PolicyError("GET не соответствует проверенному публичному источнику")
            if not ips or not all(self._public_ip(ip) for ip in ips):
                raise policy.PolicyError("Разрешены только проверенные публичные IP")
            headers = getattr(session, "headers", {})
            if getattr(session, "auth", None) or any(
                str(key).lower() in {"authorization", "proxy-authorization"} for key in headers
            ):
                raise policy.PolicyError("Публичное чтение выполняется без авторизации")
            peers = frozenset((str(ipaddress.ip_address(ip)), 443) for ip in ips)
            peer_token = self._peers.set(peers)
            nonce_token = self._get_nonce.set(object())
            validation_token = self._validated.set(None)
            try:
                return original_single_get(session, url, hostname, ips)
            finally:
                self._validated.reset(validation_token)
                self._get_nonce.reset(nonce_token)
                self._peers.reset(peer_token)

        def pinned_getaddrinfo(hostname: str, ips: list[str]):
            original = socket.getaddrinfo
            nonce = self._get_nonce.get()

            def pinned(host: Any, port: Any, *args: Any, **kwargs: Any):
                if (nonce is not None and self._in_price_scope()
                        and self._get_nonce.get() is nonce and self._host(host) == hostname):
                    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET,
                             socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
                # Глобальная временная подмена policy не выдаёт DNS соседнему потоку.
                return self.getaddrinfo(host, port, *args, **kwargs)

            return original, pinned

        policy._resolve_public_ips = resolve
        policy.validate_url = validate
        policy._guarded_single_get = single_get
        policy._pinned_getaddrinfo = pinned_getaddrinfo
        policy._owner_price_read_gate = self
