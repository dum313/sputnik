import json
import io
import os
import shutil
from types import SimpleNamespace
from urllib.error import URLError
import subprocess
import sys

import pytest

import app
import config
import db
import embedded_model
import local_model_setup
from local_model_setup import lmstudio_models as read_catalog


@pytest.fixture
def isolated_models(tmp_path, monkeypatch):
    model_dir = tmp_path / "lmstudio" / "models"
    hf_cache = tmp_path / "hf" / "hub"
    monkeypatch.setattr(db, "DB_FILE", str(tmp_path / "profile" / "work.db"))
    monkeypatch.setattr(config, "MODE", "offline")
    monkeypatch.setattr(config, "LOCAL_MODEL_PREFERENCE", None)
    monkeypatch.setattr(embedded_model, "LMSTUDIO_DIRS", [str(model_dir)])
    monkeypatch.setattr(embedded_model, "DEFAULT_MODEL", "auto")
    monkeypatch.setattr(embedded_model, "ENABLED", False)
    monkeypatch.setattr(embedded_model, "available", lambda: False)
    monkeypatch.setattr(local_model_setup, "lmstudio_models", lambda _url, **_kwargs: None)
    monkeypatch.setenv("HF_HUB_CACHE", str(hf_cache))
    return model_dir, hf_cache


def _mlx_model(path):
    path.mkdir(parents=True)
    (path / "config.json").write_text("{}", encoding="utf-8")
    (path / "model.safetensors").write_bytes(b"fake weights")


def test_empty_profile_without_any_model(isolated_models):
    client = app.app.test_client()
    response = client.get("/api/local-models")
    data = response.get_json()

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert data["status"] == "unavailable"
    assert data["options"] == []
    assert data["current_id"] is data["pending_id"] is data["recommended_id"] is None
    assert data["preference_saved"] is False

    client.environ_base.pop("HTTP_AUTHORIZATION")
    assert client.get("/api/local-models").status_code == 401


def test_scans_mlx_and_lmstudio_without_disclosing_paths(isolated_models, monkeypatch):
    models, cache = isolated_models
    first = models / "publisher" / "Модель-1-MLX"
    second = cache / "models--mlx-community--Модель-2" / "snapshots" / ("a" * 40)
    _mlx_model(first)
    _mlx_model(second)
    partial = models / "publisher" / "Неполная-MLX"
    _mlx_model(partial)
    (partial / "model.safetensors.index.json").write_text(
        '{"weight_map":{"one":"missing.safetensors"}}', encoding="utf-8"
    )
    monkeypatch.setattr(embedded_model, "available", lambda: True)
    monkeypatch.setattr(local_model_setup, "lmstudio_models", lambda _url, **_kwargs: ["vendor/model-3", "vendor/model-4"])

    data, _ = local_model_setup.inspect_models()

    assert {option["label"] for option in data["options"]} == {
        "Модель-1-MLX", "mlx-community/Модель-2", "vendor/model-3", "vendor/model-4",
    }
    assert data["recommended_id"] in {option["id"] for option in data["options"]}
    assert all(option["ready"] for option in data["options"])
    assert str(models) not in json.dumps(data)
    assert str(cache) not in json.dumps(data)


def test_detected_weights_without_runtime_cannot_be_selected(isolated_models):
    models, _cache = isolated_models
    _mlx_model(models / "vendor" / "available-mlx")
    gguf = models / "vendor" / "available-gguf"
    gguf.mkdir()
    (gguf / "one.gguf").write_bytes(b"fake gguf weights")

    client = app.app.test_client()
    data = client.get("/api/local-models").get_json()

    assert {option["backend"] for option in data["options"]} == {"mlx", "lmstudio"}
    assert not any(option["ready"] for option in data["options"])
    assert data["recommended_id"] is None
    assert "mlx-lm" in data["detail"]
    for option in data["options"]:
        assert client.post("/api/local-models", json={"id": option["id"]}).status_code == 409
    assert local_model_setup.load_preference(db.DB_FILE) is None


def test_missing_preference_does_not_label_another_mlx_model_as_active(isolated_models, monkeypatch):
    models, _cache = isolated_models
    _mlx_model(models / "vendor" / "alternative-mlx")
    removed = models / "vendor" / "removed-mlx"
    preference = local_model_setup.ModelChoice("mlx", str(removed))
    monkeypatch.setattr(config, "LOCAL_MODEL_PREFERENCE", preference)
    monkeypatch.setattr(embedded_model, "DEFAULT_MODEL", preference.target)
    monkeypatch.setattr(embedded_model, "ENABLED", True)
    monkeypatch.setattr(embedded_model, "available", lambda: True)

    data, _ = local_model_setup.inspect_models()

    assert data["status"] == "unavailable"
    assert data["current_id"] is None
    assert data["options"][0]["id"] == data["recommended_id"]


@pytest.mark.parametrize("backend", ["mlx", "lmstudio"])
def test_selection_is_applied_by_new_process_only(isolated_models, monkeypatch, backend):
    models, _cache = isolated_models
    installed = models / "vendor" / "ready-mlx"
    _mlx_model(installed)
    monkeypatch.setattr(embedded_model, "available", lambda: True)
    monkeypatch.setattr(config, "MODEL_LOCAL", "vendor/original")
    monkeypatch.setattr(local_model_setup, "lmstudio_models", lambda _url, **_kwargs: ["vendor/selected"])
    client = app.app.test_client()
    data = client.get("/api/local-models").get_json()
    choice = next(option for option in data["options"] if option["backend"] == backend)

    response = client.post("/api/local-models", json={"id": choice["id"]})

    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "restart_required": True}
    assert config.MODEL_LOCAL == "vendor/original"
    assert embedded_model.ENABLED is False
    assert client.get("/api/local-models").get_json()["pending_id"] == choice["id"]
    saved_path = os.path.join(os.path.dirname(db.DB_FILE), "work.db.model.json")
    assert os.stat(saved_path).st_mode & 0o777 == 0o600

    probe = """import json, config, embedded_model
print(json.dumps([config.MODEL_LOCAL, embedded_model.ENABLED, embedded_model.DEFAULT_MODEL]))"""
    env = os.environ | {"JARVIS_DB_FILE": db.DB_FILE, "LOCAL_MODEL": "vendor/original",
                        "EMBEDDED_MODEL": "1", "EMBEDDED_MODEL_PATH": "auto"}
    result = subprocess.check_output([sys.executable, "-c", probe], env=env, text=True)
    selected_id, mlx_enabled, mlx_path = json.loads(result)
    assert mlx_enabled is (backend == "mlx")
    if backend == "mlx":
        assert selected_id == "vendor/original"
        assert mlx_path == str(installed.resolve())
    else:
        assert selected_id == "vendor/selected"


def test_lmstudio_discovery_rejects_non_loopback_and_credentials(monkeypatch):
    def unexpected_network(*_args):
        pytest.fail("model discovery tried networking for a non-local server")

    monkeypatch.setattr(local_model_setup, "build_opener", unexpected_network)
    for url in ("http://model.example/v1", "http://person@localhost:1234/v1", "file:///tmp/models"):
        assert local_model_setup.lmstudio_models(url) is None


def test_lists_disk_files_alongside_models_served_by_lmstudio(isolated_models, monkeypatch):
    models, _cache = isolated_models
    for name in ["first", "second"]:
        directory = models / "vendor" / name
        directory.mkdir(parents=True)
        (directory / "weights.gguf").write_bytes(b"synthetic")
    monkeypatch.setattr(local_model_setup, "lmstudio_models", lambda _url, **_kwargs: ["vendor/first"])

    data, choices = local_model_setup.inspect_models()
    assert [(item["label"], item["ready"]) for item in data["options"]] == [
        ("vendor/first", True), ("vendor/second", False),
    ]
    assert set(choices) == {data["options"][0]["id"]}


def test_cloud_mode_explains_unavailable_models_without_claiming_missing_engine(isolated_models, monkeypatch):
    monkeypatch.setattr(config, "MODE", "cloud")
    monkeypatch.setattr(local_model_setup, "lmstudio_models", lambda _url, **_kwargs: ["vendor/first"])
    data, choices = local_model_setup.inspect_models()
    assert choices == {}
    assert data["options"][0]["ready"] is False
    assert data["options"][0]["unavailable_reason"] == "offline_required"


def test_new_process_reports_saved_model_that_is_no_longer_available(isolated_models):
    choice = local_model_setup.ModelChoice("lmstudio", "demo/removed")
    local_model_setup.save_preference(db.DB_FILE, choice)
    probe = """
import json, config, local_model_setup
local_model_setup.lmstudio_models = lambda url, **_kwargs: ["demo/other"]
data, _ = local_model_setup.inspect_models()
print(json.dumps([config.MODEL_LOCAL, data['current_id'], data['pending_id'], data['unavailable_saved_label']]))
"""
    result = subprocess.check_output(
        [sys.executable, "-c", probe], text=True,
        env=os.environ | {"JARVIS_DB_FILE": db.DB_FILE},
    )
    assert json.loads(result) == ["demo/removed", None, None, "demo/removed"]


def test_failed_mlx_load_is_not_offered_as_ready(isolated_models, monkeypatch):
    model_dir, _ = isolated_models
    broken = model_dir / "vendor" / "broken-mlx"
    _mlx_model(broken)
    monkeypatch.setattr(embedded_model, "available", lambda: True)
    monkeypatch.setattr(embedded_model, "ENABLED", True)
    monkeypatch.setattr(embedded_model, "DEFAULT_MODEL", str(broken))
    monkeypatch.setattr(embedded_model, "_load_failed", True)

    data, choices = local_model_setup.inspect_models()
    assert not choices
    assert data["current_id"] is data["recommended_id"] is None
    assert data["options"][0]["ready"] is False
    assert data["options"][0]["unavailable_reason"] == "load_failed"

@pytest.mark.parametrize("reply, expected_error", [
    (URLError(ConnectionRefusedError()), False),
    (URLError(TimeoutError()), True),
    (b'{"wrong_field":[]}', True),
])
def test_unavailable_catalog_leaves_other_sources_usable(isolated_models, monkeypatch, reply, expected_error):
    root, _ = isolated_models
    _mlx_model(root / "demo" / "local-mlx")
    monkeypatch.setattr(embedded_model, "available", lambda: True)
    monkeypatch.setattr(local_model_setup, "lmstudio_models", read_catalog)

    def fake_open(*_args, **_kwargs):
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply)

    monkeypatch.setattr(local_model_setup, "build_opener", lambda *args: SimpleNamespace(open=fake_open))
    client = app.app.test_client()
    data = client.get("/api/local-models").get_json()
    assert data["lmstudio_error"] == expected_error
    assert data["options"][0]["label"] == "local-mlx" and data["options"][0]["ready"]
    assert client.post("/api/local-models", json={"id": data["options"][0]["id"]}).status_code == 200
    missing = local_model_setup.ModelChoice("lmstudio", "demo/unverified")
    assert client.post("/api/local-models", json={"id": missing.id}).status_code == (503 if expected_error else 409)


def test_complete_lmstudio_catalog_and_explicit_selection(isolated_models, monkeypatch):
    import models
    ids = [f"demo/variant-{num}" for num in range(34)] + ["demo/CASE", "demo/case"]
    body = json.dumps({"data": [{"id": key} for key in [*ids, ids[-1]]]}).encode()
    monkeypatch.setattr(local_model_setup, "build_opener", lambda *args: SimpleNamespace(
        open=lambda *_args, **_kwargs: io.BytesIO(body)))
    assert read_catalog("http://localhost:9/v1") == ids
    assert local_model_setup.match_lmstudio_model("demo/case", ids) == "demo/case"

    choice = local_model_setup.ModelChoice("lmstudio", "demo/variant")
    monkeypatch.setattr(config, "MODEL_LOCAL", choice.target)
    monkeypatch.setattr(config, "LOCAL_MODEL_PREFERENCE", choice)
    monkeypatch.setattr(local_model_setup, "lmstudio_models", lambda *args, **kwargs: ids)
    monkeypatch.setattr(models, "_local_model_cache", {})
    monkeypatch.setattr(models, "_local_model_id", None)
    catalog = SimpleNamespace(list=lambda: SimpleNamespace(data=[SimpleNamespace(id=i) for i in ids]))
    monkeypatch.setattr(models, "_local_client", SimpleNamespace(models=catalog))
    assert local_model_setup.inspect_models()[0]["current_id"] is None
    assert models.resolve_local_model() == choice.target


def test_automatic_mlx_reports_loaded_weights_after_rescan(isolated_models, monkeypatch):
    root, _ = isolated_models
    first = root / "demo" / "first"
    _mlx_model(first)
    monkeypatch.setattr(embedded_model, "available", lambda: True)
    monkeypatch.setattr(embedded_model, "ENABLED", True)
    for name, value in {"_model": None, "_tokenizer": None, "_runtime_path": None, "_load_failed": False}.items():
        monkeypatch.setattr(embedded_model, name, value)
    monkeypatch.setattr(embedded_model, "_configure_mlx_memory", lambda: None)
    monkeypatch.setattr(embedded_model, "_clear_mlx_cache", lambda: None)
    monkeypatch.setitem(sys.modules, "mlx_lm", SimpleNamespace(load=lambda _path: (object(), object())))
    monkeypatch.setitem(sys.modules, "mlx.core", None)
    embedded_model._load()
    _mlx_model(root / "demo" / "qwen-9b-4bit")
    expected = local_model_setup.ModelChoice("mlx", str(first.resolve()))
    data, _ = local_model_setup.inspect_models()
    assert data["current_id"] == expected.id
    shutil.rmtree(first)
    data, choices = local_model_setup.inspect_models()
    assert data["current_id"] == expected.id and expected.id not in choices
    assert data["running_without_files"] == expected.label
    assert embedded_model.unload(force=True)
    assert local_model_setup.inspect_models()[0]["current_id"] != expected.id


def test_disk_catalog_keeps_all_models_across_publishers_and_snapshots(isolated_models):
    root, cache = isolated_models
    for i in range(70):
        _mlx_model(root / f"publisher-{i:02}" / f"model-{i:02}")
        gguf = root / "gguf-publisher" / f"model-{i:02}"
        gguf.mkdir(parents=True)
        (gguf / "weights.gguf").write_bytes(b"x")
    repo = cache / "models--mlx-community--late"
    for i in range(140):
        (cache / f"other-{i:03}").mkdir(parents=True)
    for i in range(40):
        (repo / "snapshots" / f"{i:040x}").mkdir(parents=True)
    _mlx_model(repo / "snapshots" / ("f" * 40))
    data, _ = local_model_setup.inspect_models()
    assert {o["label"] for o in data["options"] if o["backend"] == "mlx"} == {
        *(f"model-{i:02}" for i in range(70)), "mlx-community/late",
    }
    assert {o["label"] for o in data["options"] if o["backend"] == "lmstudio"} == {
        f"gguf-publisher/model-{i:02}" for i in range(70)
    }


def test_discovery_does_not_traverse_linked_model_directories(isolated_models, tmp_path, monkeypatch):
    root, cache = isolated_models
    root.mkdir(parents=True)
    other = tmp_path / "other-profile"
    foreign = other / "models" / "author" / "outside"
    _mlx_model(foreign)
    (foreign / "weights.gguf").write_bytes(b"x")
    (root / "publisher-link").symlink_to(foreign.parent, target_is_directory=True)
    home = tmp_path / "profile-home"
    home.mkdir()
    (home / ".lmstudio").symlink_to(other, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(embedded_model, "LMSTUDIO_DIRS", [str(root), str(home / ".lmstudio" / "models")])
    linked_repo = cache / "models--mlx-community--outside"
    linked_repo.mkdir(parents=True)
    (linked_repo / "snapshots").symlink_to(foreign.parent, target_is_directory=True)
    assert embedded_model.find_local_models() == []
    assert embedded_model.lmstudio_downloaded_gguf() == []
