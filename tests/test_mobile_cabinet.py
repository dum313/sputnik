from contextlib import closing
from http.client import HTTPConnection
from urllib.parse import parse_qs, urlsplit

from flask.testing import FlaskClient
import pytest

import app
import mobile_cabinet as cabinet
import mobile_companion as mobile


def test_owner_socket_serves_same_cabinet_and_revocation(tmp_path):
    invitation = mobile.create_pairing(tmp_path, "127.0.0.1")
    code = parse_qs(urlsplit(invitation).query)["code"][0]
    phone = mobile._pair(tmp_path / ".sputnik-mobile", {"code": code})["token"]
    service = cabinet.start_owner_socket(app.app, tmp_path)

    def request(method, path, token=phone, **kwargs):
        with closing(HTTPConnection("localhost", timeout=4)) as client:
            client.sock = cabinet._open(tmp_path)
            client.request(method, path, headers={"Authorization": "Bearer " + token}, **kwargs)
            response = client.getresponse()
            return response.status, response.read()

    try:
        status, html = request("GET", "/")
        assert status == 200 and b'productivity-shell' in html
        assert app.app.config["JARVIS_API_TOKEN"].encode() not in html
        assert phone.encode() not in html
        assert request("GET", "/api/agent-team")[0] == 200
        assert request("HEAD", "/assets/productivity-shell.js") == (200, b"")
        assert request("POST", "/api/mobile/pair", body=b"{}")[0] == 403
        assert request("GET", "/", token="invalid")[0] == 401
        outsiders = FlaskClient(app.app, app.app.response_class)
        assert outsiders.get("/api/agent-team", headers={"Sputnik.Paired_Device": "true"}).status_code != 200
        mobile.revoke_all(tmp_path)
        assert request("GET", "/api/agent-team")[0] == 401
    finally:
        service.close()


@pytest.mark.parametrize("path", [
    "/api/mobile", "/api/mobile/revoke", "/api/%6dobile/pair", "/api/%2e%2e/secret",
    "/api//x", "/api/%5cdata", "/api/%252e%252e/data", "/vendor/local-profile.json",
    "//outside.invalid/asset", "https://outside.invalid/",
])
def test_forwarding_is_limited_to_cabinet(path):
    assert not cabinet._allowed(path)


def test_all_packed_interface_assets_can_be_served():
    assert all(cabinet._allowed(path) for path in cabinet.ASSETS)
    assert cabinet._allowed("/api/chat/history?limit=1")
