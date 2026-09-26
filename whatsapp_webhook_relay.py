# -*- coding: utf-8 -*-
"""Узкий публичный вход только для официального webhook WhatsApp.

Основной Джарвис остаётся на 127.0.0.1:5050. HTTPS-туннель разрешено
направлять только на этот relay (127.0.0.1:5051), где нет CRM/API кабинета.
"""

from __future__ import annotations

import hmac
import logging
import os
import threading

import requests
from flask import Flask, Response, jsonify, request
from werkzeug.serving import make_server

import config
import whatsapp_cloud


MAX_BODY_BYTES = 1024 * 1024
_LOCAL_SESSION = requests.Session()
_LOCAL_SESSION.trust_env = False
logging.getLogger("werkzeug").setLevel(logging.ERROR)
_SERVER_LOCK = threading.Lock()
_SERVER = None
_READY = threading.Event()

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES


def _internal_webhook_url() -> str:
    try:
        port = int(os.environ.get("PORT", "5050"))
    except (TypeError, ValueError):
        port = 5050
    if not 1 <= port <= 65535:
        port = 5050
    return f"http://127.0.0.1:{port}/webhooks/whatsapp"


@app.route("/webhooks/whatsapp", methods=["GET"])
def verify_webhook():
    probe = str(request.args.get("jarvis_probe") or "")
    if probe:
        signature = str(request.headers.get("X-Jarvis-Relay-Probe") or "")
        if not config.WHATSAPP_CLOUD_APP_SECRET or not 16 <= len(probe) <= 128:
            return jsonify({"error": "Проверка relay не пройдена"}), 403
        expected = hmac.new(
            config.WHATSAPP_CLOUD_APP_SECRET.encode("utf-8"),
            f"jarvis-relay|{probe}".encode("utf-8"),
            "sha256",
        ).hexdigest()
        if hmac.compare_digest(signature, expected):
            response_proof = hmac.new(
                config.WHATSAPP_CLOUD_APP_SECRET.encode("utf-8"),
                f"jarvis-relay-response|{probe}".encode("utf-8"),
                "sha256",
            ).hexdigest()
            return response_proof, 200, {"Content-Type": "text/plain; charset=utf-8"}
        return jsonify({"error": "Проверка relay не пройдена"}), 403
    mode = str(request.args.get("hub.mode") or "")
    token = str(request.args.get("hub.verify_token") or "")
    challenge = str(request.args.get("hub.challenge") or "")
    expected = config.WHATSAPP_CLOUD_VERIFY_TOKEN
    if mode == "subscribe" and expected and hmac.compare_digest(token, expected):
        whatsapp_cloud.record_meta_webhook_verification()
        return challenge, 200, {"Content-Type": "text/plain; charset=utf-8"}
    return jsonify({"error": "Проверка webhook не пройдена"}), 403


@app.route("/webhooks/whatsapp", methods=["POST"])
def receive_webhook():
    if request.content_length and request.content_length > MAX_BODY_BYTES:
        return jsonify({"error": "Событие слишком большое"}), 413
    raw = request.get_data(cache=False)
    if len(raw) > MAX_BODY_BYTES:
        return jsonify({"error": "Событие слишком большое"}), 413
    signature = str(request.headers.get("X-Hub-Signature-256") or "")
    if not whatsapp_cloud.verify_webhook_signature(raw, signature):
        return jsonify({"error": "Неверная подпись webhook"}), 401
    try:
        upstream = _LOCAL_SESSION.post(
            _internal_webhook_url(),
            data=raw,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": signature,
            },
            timeout=10,
        )
    except requests.RequestException:
        return jsonify({"error": "Джарвис временно недоступен"}), 503
    if upstream.status_code >= 500:
        return jsonify({"error": "Джарвис временно недоступен"}), 503
    return Response(
        upstream.content,
        status=upstream.status_code,
        content_type=upstream.headers.get("Content-Type", "application/json"),
    )


def prepare_server():
    """Синхронно занять порт до того, как отправка будет разрешена."""
    global _SERVER
    with _SERVER_LOCK:
        if _SERVER is None:
            _SERVER = make_server(
                "127.0.0.1",
                config.WHATSAPP_WEBHOOK_RELAY_PORT,
                app,
                threaded=True,
            )
            _READY.set()
        return _SERVER


def is_ready() -> bool:
    return _READY.is_set() and _SERVER is not None


def serve_forever(server=None) -> None:
    """Запустить только loopback-listener; внешний HTTPS завершает туннель."""
    global _SERVER
    current = server or prepare_server()
    try:
        current.serve_forever()
    finally:
        with _SERVER_LOCK:
            if _SERVER is current:
                _SERVER = None
                _READY.clear()


if __name__ == "__main__":
    serve_forever(prepare_server())
