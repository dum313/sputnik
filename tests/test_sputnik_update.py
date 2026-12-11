"""Публичный канал обновлений, загрузка и запуск без профиля владельца."""

from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import stat
from urllib.request import Request
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from scripts import sputnik_update as updater


def release_zip(number):
    files = {updater.VERSION: (number + "\n").encode(), "app.py": f"# {number}\n".encode()}
    manifest = {"format": 1, "version": number, "files": {
        name: {"sha256": sha256(body).hexdigest(), "mode": 0o644} for name, body in files.items()
    }}
    files[updater.MANIFEST] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    result = BytesIO()
    with ZipFile(result, "w") as archive:
        for name, body in files.items():
            item = ZipInfo(updater.PREFIX + name)
            item.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(item, body, compress_type=ZIP_DEFLATED)
    return result.getvalue(), files


@pytest.fixture
def releases(tmp_path, monkeypatch):
    old, current = release_zip("1.0.0")
    new, _ = release_zip("1.0.1")
    for name, body in current.items():
        (tmp_path / name).write_bytes(body)
    profile = tmp_path / "data" / "private.txt"
    profile.parent.mkdir()
    profile.write_text("synthetic")
    items = {}
    for ident, version, blob in [(1, "1.0.0", old), (2, "1.0.1", new)]:
        metadata = {"tag_name": updater.TAG + version, "draft": False, "prerelease": False,
                    "assets": [{"name": updater.ASSET, "id": ident, "state": "uploaded",
                                "size": len(blob), "digest": "sha256:" + sha256(blob).hexdigest()}]}
        items["/tags/" + updater.TAG + version] = metadata
        items["/assets/" + str(ident)] = blob
    items["/latest"] = items["/tags/" + updater.TAG + "1.0.1"]

    @contextmanager
    def response(url, accept):
        assert url.startswith(updater.API + "/")
        value = items[url.removeprefix(updater.API)]
        yield BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode("utf-8"))
    monkeypatch.setattr(updater, "_response", response)
    return tmp_path, items


def test_stage_apply_and_rollback_with_no_network_after_stage(releases, monkeypatch):
    project, _ = releases
    assert updater.execute("check", project)["state"] == "available"
    assert not list((project / ".sputnik-release").glob("*.zip"))
    pending = updater.execute("sync", project)
    assert pending["state"] == "pending" and pending["current"] == "1.0.0" and pending["pending"] == "1.0.1"
    with monkeypatch.context() as offline:
        offline.setattr(updater, "_response", lambda *a: pytest.fail("Вызов должен работать без сети"))
        assert updater.execute("status", project)["pending"] == "1.0.1"
        assert updater.execute("activate", project)["changed"]
        assert updater.execute("activate", project)["changed"] is False
        assert (project / "app.py").read_text() == "# 1.0.1\n"
        assert updater.execute("status", project)["rollback_available"]
        assert updater.execute("rollback", project)["changed"]
        assert updater.execute("recover", project)["changed"] is False
    held = updater.execute("sync", project)
    assert held["state"] == "rollback_held" and held["pending"] is None
    assert (project / "app.py").read_text() == "# 1.0.0\n"
    assert (project / "data" / "private.txt").read_text() == "synthetic"


@pytest.mark.parametrize(("field", "value"), [("draft", True), ("prerelease", True),
                                               ("tag_name", "sputnik-v01.2.3"), ("tag_name", "beta")])
def test_only_stable_numeric_tags(releases, field, value):
    project, items = releases
    items["/latest"][field] = value
    with pytest.raises(updater.ReleaseError):
        updater.execute("sync", project)


def test_checks_size_hash_and_marker_before_staging(releases):
    project, items = releases
    original = items["/assets/2"]
    asset = items["/latest"]["assets"][0]
    for bad in (original[:-1], bytes(len(original)), items["/assets/1"]):
        items["/assets/2"] = bad
        if bad == items["/assets/1"]:
            asset.update(size=len(bad), digest="sha256:" + sha256(bad).hexdigest())
        with pytest.raises(updater.ReleaseError):
            updater.execute("sync", project)
        assert not updater.execute("status", project)["pending"]
    assert (project / "app.py").read_text() == "# 1.0.0\n"


def test_staging_and_activation_protect_local_edits(releases):
    project, _ = releases
    manifest = project / updater.MANIFEST
    original = manifest.read_bytes()
    manifest.write_bytes(original + b" ")
    with pytest.raises(updater.ReleaseError, match="исходного"):
        updater.execute("sync", project)
    manifest.write_bytes(original)
    updater.execute("sync", project)
    (project / "app.py").write_text("# local changes\n")
    with pytest.raises(updater.update_install.UpdateError):
        updater.execute("activate", project)
    assert (project / "app.py").read_text() == "# local changes\n"
    assert (project / updater.VERSION).read_text() == "1.0.0\n"


def test_local_archive_tampering_and_older_feed_are_rejected(releases):
    project, items = releases
    updater.execute("sync", project)
    staged, = (project / ".sputnik-release").glob("*.zip")
    staged.write_bytes(b"corrupt")
    with pytest.raises(updater.ReleaseError, match="сумма"):
        updater.execute("activate", project)
    items["/latest"]["tag_name"] = "sputnik-v0.9.9"
    with pytest.raises(updater.ReleaseError, match="старее"):
        updater.execute("sync", project)


@pytest.mark.parametrize("destination", ["http://release-assets.githubusercontent.com/a",
                                          "https://untrusted.invalid/a",
                                          "https://release-assets.githubusercontent.com@untrusted.invalid/a"])
def test_download_redirect_is_limited_to_github_cdn(destination):
    handler = updater._GitHubRedirect()
    request = Request(updater.API + "/assets/1", headers={"Accept": "application/octet-stream"})
    with pytest.raises(updater.ReleaseError):
        handler.redirect_request(request, None, 302, "", {}, destination)
    cdn = "https://release-assets.githubusercontent.com/example"
    assert handler.redirect_request(request, None, 302, "", {}, cdn).full_url == cdn
    metadata = Request(updater.API + "/latest", headers={"Accept": "application/vnd.github+json"})
    with pytest.raises(updater.ReleaseError):
        handler.redirect_request(metadata, None, 302, "", {}, cdn)


def test_sync_keeps_prepared_artifact_offline_and_repairs_damaged_cache(releases, monkeypatch):
    project, items = releases
    updater.execute("sync", project)
    with monkeypatch.context() as only_metadata:
        only_metadata.setattr(updater, "download", lambda *_: pytest.fail("Проверенный ZIP уже загружен"))
        assert updater.execute("sync", project)["pending"] == "1.0.1"
    staged, = (project / ".sputnik-release").glob("*.zip")
    staged.write_bytes(b"damaged")
    updater.execute("sync", project)
    assert staged.read_bytes() == items["/assets/2"]
    (project / ".sputnik-release/pending.json").write_text("invalid", encoding="utf-8")
    assert updater.execute("recover", project)["ok"]
    assert updater.execute("sync", project)["pending"] == "1.0.1"



def test_direct_activation_requires_runner_lease(releases, monkeypatch, capsys):
    import fcntl

    project, _ = releases
    monkeypatch.setattr(updater, "PROJECT", project)
    monkeypatch.delenv("SPUTNIK_UPDATE_LOCK_FD", raising=False)
    updater.execute("sync", project)
    assert updater.main(["activate"]) == 1
    assert json.loads(capsys.readouterr().out)["state"] == "install_error"
    assert (project / updater.VERSION).read_text() == "1.0.0\n"
    logs = project / "logs"
    logs.mkdir()
    with (logs / ".sputnik-runtime.lock").open("wb") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)
        monkeypatch.setenv("SPUTNIK_UPDATE_LOCK_FD", str(lease.fileno()))
        assert updater.main(["activate"]) == 0
        assert json.loads(capsys.readouterr().out)["changed"]
