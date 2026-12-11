"""Настройка локальной модели без загрузки весов и редактирования .env."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPException
from ipaddress import ip_address
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


_MAX_MODELS_RESPONSE = 65536
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/@:+-]{0,239}")


def _is_model_id(value: str) -> bool:
    return _MODEL_ID.fullmatch(value) is not None and not re.match(r"[A-Za-z]:/", value)


@dataclass(frozen=True)
class ModelChoice:
    backend: str
    target: str

    @property
    def id(self) -> str:
        return sha256(f"{self.backend}\0{self.target}".encode()).hexdigest()

    @property
    def label(self) -> str:
        if self.backend == "lmstudio":
            return self.target
        path = Path(self.target)
        repo = path.parent.parent.name
        if path.parent.name == "snapshots" and repo.startswith("models--"):
            return repo.removeprefix("models--").replace("--", "/", 1)
        return path.name

    def as_option(self, *, ready: bool) -> dict:
        return {"id": self.id, "label": self.label, "backend": self.backend, "ready": ready}


def preference_path(db_file: str) -> Path:
    path = Path(db_file)
    return path.with_name(path.name + ".model.json")


def load_preference(db_file: str) -> ModelChoice | None:
    path = preference_path(db_file)
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return None
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    backend, target = data.get("backend"), data.get("target")
    if not isinstance(target, str) or any(ord(ch) < 32 for ch in target):
        return None
    if backend == "lmstudio" and _is_model_id(target):
        return ModelChoice(backend, target)
    if backend == "mlx" and Path(target).is_absolute():
        return ModelChoice(backend, target)
    return None


def save_preference(db_file: str, choice: ModelChoice) -> None:
    import storage

    path = preference_path(db_file)
    if path.is_symlink():
        raise OSError("Ссылка вместо файла настройки модели")
    storage.save_json(path, {"backend": choice.backend, "target": choice.target})


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _lmstudio_models_url(base_url: str) -> str | None:
    if any(ord(ch) <= 32 for ch in base_url):
        return None
    try:
        address = urlsplit(base_url)
        if (address.scheme not in {"http", "https"} or not address.hostname
                or address.username is not None or address.query or address.fragment):
            return None
        if address.hostname != "localhost" and not ip_address(address.hostname).is_loopback:
            return None
        if address.port == 0:
            return None
    except ValueError:
        return None
    return base_url.rstrip("/") + "/models"


class ModelListError(Exception):
    """Локальный сервер не подтвердил содержимое каталога."""


def lmstudio_models(base_url: str, *, timeout: float = 0.75, report_errors: bool = False) -> list[str] | None:
    """Ответ локального /models. Остановленный сервер — обычное отсутствие источника."""
    try:
        url = _lmstudio_models_url(base_url)
        if url is None:
            raise ValueError("Недопустимый локальный адрес")
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        with opener.open(url, timeout=timeout) as response:
            body = response.read(_MAX_MODELS_RESPONSE + 1)
        if len(body) > _MAX_MODELS_RESPONSE:
            raise ValueError("Превышен размер списка")
        data = json.loads(body)
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("Не получен список моделей")
        return list(dict.fromkeys(
            item["id"] for item in items
            if isinstance(item, dict) and isinstance(item.get("id"), str)
            and _is_model_id(item["id"])
        ))
    except (OSError, HTTPException, ValueError, RecursionError) as error:
        if report_errors and not isinstance(getattr(error, "reason", error), ConnectionRefusedError):
            raise ModelListError("Не удалось обновить список LM Studio.") from error
        return None


def match_lmstudio_model(
    requested: str, available: list[str], preference: ModelChoice | None = None,
) -> str | None:
    if requested in available:
        return requested
    if preference == ModelChoice("lmstudio", requested):
        return None
    exact = next((item for item in available if item.lower() == requested.lower()), None)
    if exact:
        return exact

    def normalize(name: str) -> str:
        return name.lower().replace("_", "-").replace("/", "-")

    name = normalize(requested)
    match = next((item for item in available if name in normalize(item)), None)
    if match:
        return match
    if requested.lower() in {"auto", "local-model"} and len(available) == 1:
        return available[0]
    return None


def inspect_models() -> tuple[dict, dict[str, ModelChoice]]:
    """Публичные владельцу названия плюс проверенные варианты для сохранения."""
    import config
    import db
    import embedded_model

    paths = embedded_model.find_local_models()
    model = embedded_model.status(local_paths=paths)
    library = model["library"]
    mlx = [ModelChoice("mlx", path) for path in paths]
    lmstudio_error = False
    try:
        ids = lmstudio_models(config.LOCAL_BASE_URL, report_errors=True) or []
    except ModelListError:
        ids = []
        lmstudio_error = True
    lmstudio = [ModelChoice("lmstudio", model_id) for model_id in ids]
    failed_mlx_path = (
        Path(model["path"]).resolve() if model.get("state") == "error" and model.get("path")
        else None
    )
    choices = {choice.id: choice for choice in mlx
               if library and Path(choice.target) != failed_mlx_path}
    choices.update((choice.id, choice) for choice in lmstudio)

    current = None
    if config.MODE == "offline":
        if library and model["enabled"] and model["state"] in {"ready", "installed", "loading"}:
            path = Path(model["path"]).resolve() if model["path"] else None
            current = next((choice for choice in mlx if Path(choice.target) == path), None)
            if current is None and path and model["state"] == "ready":
                # Уже загруженные веса работают до выгрузки даже при исчезнувшем каталоге.
                current = ModelChoice("mlx", str(path))
        elif not model["enabled"] or not library or model["state"] in {"error", "missing"}:
            match = match_lmstudio_model(config.MODEL_LOCAL, ids, config.LOCAL_MODEL_PREFERENCE)
            if match:
                current = ModelChoice("lmstudio", match)

    saved = load_preference(db.DB_FILE)
    pending = saved if saved and saved != current and saved != config.LOCAL_MODEL_PREFERENCE else None
    recommended = current or next(iter(choices.values()), None)
    options = []
    for choice in mlx:
        option = choice.as_option(ready=choice.id in choices)
        if Path(choice.target) == failed_mlx_path:
            option["unavailable_reason"] = "load_failed"
        options.append(option)
    options.extend(choice.as_option(ready=True) for choice in lmstudio)
    # Сервер может отдавать одну модель, пока другие есть только на диске.
    listed = {model_id.casefold() for model_id in ids}
    options.extend(ModelChoice("lmstudio", name).as_option(ready=False)
                   for name in embedded_model.lmstudio_downloaded_gguf()
                   if name.casefold() not in listed)
    if config.MODE != "offline":
        choices = {}
        for option in options:
            option["ready"] = False
            option["unavailable_reason"] = "offline_required"
        recommended = None
        detail = "Для выбора модели нужен локальный режим."
    elif current:
        detail = "Локальная модель доступна."
    elif mlx and not library:
        detail = "Веса MLX найдены. Для их запуска нужен пакет mlx-lm."
    else:
        detail = "Локальная модель недоступна."
    return {
        "ok": True,
        "status": "ready" if current else "unavailable",
        "detail": detail,
        "current_id": current.id if current else None,
        "running_without_files": (current.label if current and current.id not in choices else None),
        "recommended_id": recommended.id if recommended else None,
        "pending_id": pending.id if pending else None,
        "preference_saved": saved is not None,
        "lmstudio_error": lmstudio_error,
        "unavailable_saved_label": (saved.label if saved and saved.id not in choices
                                    and not (saved.backend == "lmstudio" and lmstudio_error) else None),
        "options": options,
    }, choices
