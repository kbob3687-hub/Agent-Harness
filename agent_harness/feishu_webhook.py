"""HTTP callback receiver and event-driven worker for the Feishu integration."""

from base64 import b64decode
from contextlib import closing, contextmanager
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import sqlite3
from threading import Event, Thread

from .feishu import COMMENT, EDIT, due_in, enqueue, process_next
from .feishu_bot import (
    MESSAGE_EVENT,
    due_in as bot_due_in,
    enqueue_message,
    process_message,
    select_clarify_project,
)
from .feishu_capture import decide_discussion_from_card
from .feishu_feedback import (
    decide_from_card,
    feedback_action,
    notify_decisions,
    process_feedback,
    send_owner_feedback_cards,
)
from .feishu_rules import approve_from_card, reject_from_card, send_due_cards, stage_changes
from .harness import Harness, encode


PATH = "/webhooks/feishu"
MAX_BODY = 256 * 1024
CARD_ACTION = "card.action.trigger"


def _card_response(db, notify, open_id, value, fields, chat_id):
    action = value.get("action") if isinstance(value, dict) else None
    if action in ("open_rule_feedback", "submit_rule_feedback"):
        response = feedback_action(db, open_id, value, fields or {}, chat_id)
        notify.set()
        return response
    if action == "decide_feishu_feedback":
        response = decide_from_card(db, open_id, value)
        if response.get("toast", {}).get("type") == "success":
            notify.set()
        return response
    if action == "select_clarify_project":
        response = select_clarify_project(db, open_id, value, chat_id)
        if response.get("toast", {}).get("type") == "success":
            notify.set()
        return response
    if action == "reject_feishu_rule":
        return reject_from_card(db, open_id, value)
    if action in ("approve_feishu_discussion", "reject_feishu_discussion"):
        return decide_discussion_from_card(db, open_id, value)
    return approve_from_card(db, open_id, value)


def _same(actual, expected):
    return isinstance(actual, str) and compare_digest(actual.encode(), expected.encode())


def verify_callback(raw, headers, token, encrypt_key=None, app_id=None):
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("回调必须是 JSON 对象")
    encrypted = "encrypt" in payload
    if encrypted:
        if not encrypt_key:
            raise PermissionError
        stamp = headers.get("X-Lark-Request-Timestamp", "")
        nonce = headers.get("X-Lark-Request-Nonce", "")
        signature = headers.get("X-Lark-Signature", "")
        if stamp and nonce and signature:
            digest = sha256((stamp + nonce + encrypt_key).encode() + raw).hexdigest()
            if not _same(signature, digest):
                raise PermissionError
        payload = _decrypt(payload["encrypt"], encrypt_key)
        if payload.get("type") != "url_verification" and not (stamp and nonce and signature):
            raise PermissionError
    elif encrypt_key:
        raise PermissionError
    if payload.get("type") == "url_verification":
        if not _same(payload.get("token"), token):
            raise PermissionError
        if not isinstance(payload.get("challenge"), str):
            raise ValueError("回调缺少 challenge")
        return payload, {"challenge": payload["challenge"]}
    if payload.get("schema") != "2.0":
        raise ValueError("需要飞书 2.0 回调")
    header = payload["header"]
    if not _same(header.get("token"), token) or (app_id and not _same(header.get("app_id"), app_id)):
        raise PermissionError
    return payload, None


def _decrypt(encrypted, key):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.padding import PKCS7

    data = b64decode(encrypted, validate=True)
    if len(data) < 32:
        raise ValueError("加密回调过短")
    decryptor = Cipher(algorithms.AES(sha256(key.encode()).digest()), modes.CBC(data[:16])).decryptor()
    plain = decryptor.update(data[16:]) + decryptor.finalize()
    unpad = PKCS7(128).unpadder()
    payload = json.loads(unpad.update(plain) + unpad.finalize())
    if not isinstance(payload, dict):
        raise ValueError("回调必须是 JSON 对象")
    return payload


def connection(database, *, timeout=10):
    db = sqlite3.connect(database, timeout=timeout)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _persist_event(database, notify, payload):
    with closing(connection(database, timeout=1.5)) as db:
        kind = payload["header"]["event_type"]
        saved = enqueue_message(db, payload) if kind == MESSAGE_EVENT else enqueue(db, payload)
        if saved:
            notify.set()


def create_server(address, database, notify, token, encrypt_key=None, app_id=None):
    if not token:
        raise ValueError("请配置 FEISHU_VERIFICATION_TOKEN")
    if encrypt_key:
        # Validate the optional dependency at startup.
        import cryptography.hazmat.primitives.ciphers  # noqa: F401

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != PATH:
                self._json(404, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY:
                    self._json(413, {"error": "invalid_body_size"})
                    return
                raw = self.rfile.read(length)
                payload, challenge = verify_callback(raw, self.headers, token, encrypt_key, app_id)
                if challenge is not None:
                    self._json(200, challenge)
                    return
                if payload["header"]["event_type"] == CARD_ACTION:
                    event = payload["event"]
                    with closing(connection(database, timeout=0.4)) as db:
                        response = _card_response(
                            db, notify, event["operator"].get("open_id"), event["action"].get("value"),
                            event["action"].get("form_value"), (event.get("context") or {}).get("open_chat_id"),
                        )
                    self._json(200, response)
                    return
                _persist_event(database, notify, payload)
            except PermissionError:
                self._json(403, {"error": "invalid_callback_credentials"})
                return
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
                self._json(400, {"error": "invalid_callback"})
                return
            except sqlite3.Error:
                logging.exception("飞书通知入队失败")
                self._json(503, {"error": "queue_unavailable"})
                return
            self._json(200, {})

        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def _json(self, status, payload):
            body = encode(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(address, Handler)


@contextmanager
def _event_worker(database, client):
    notify, stop = Event(), Event()

    def work():
        with closing(connection(database)) as db:
            h = Harness(db)
            while not stop.is_set():
                notify.clear()
                try:
                    while not stop.is_set() and process_next(db, client):
                        pass
                    stage_changes(h)
                    while not stop.is_set() and process_message(db, client):
                        pass
                    process_feedback(h)
                    owner_feedback_delay = send_owner_feedback_cards(h, client)
                    notify_decisions(h, client)
                    delays = [
                        delay
                        for delay in (
                            due_in(db),
                            bot_due_in(db),
                            send_due_cards(h, client),
                            owner_feedback_delay,
                        )
                        if delay is not None
                    ]
                    delay = min(5, *delays) if delays else 5
                except sqlite3.Error:
                    logging.exception("飞书事件处理失败，将自动重试")
                    delay = 5
                if not stop.is_set():
                    notify.wait(delay)

    worker = Thread(target=work, name="feishu-events", daemon=True)
    worker.start()
    try:
        yield notify
    finally:
        stop.set()
        notify.set()
        worker.join(timeout=2)


def serve(address, database, client, token, encrypt_key=None, app_id=None):
    with _event_worker(database, client) as notify:
        with create_server(address, database, notify, token, encrypt_key, app_id) as server:
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


def _socket_dispatcher(sdk, database, notify, app_id):
    def receive(event):
        header = event.header
        if header.app_id == app_id:
            _persist_event(database, notify, {
                "header": {
                    "event_id": header.event_id,
                    "event_type": header.event_type,
                    "create_time": header.create_time,
                },
                "event": event.event,
            })

    def card_action(payload):
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

        if payload.header.app_id != app_id:
            return P2CardActionTriggerResponse()
        with closing(connection(database, timeout=0.4)) as db:
            event = payload.event
            result = _card_response(db, notify, event.operator.open_id, event.action.value,
                                    event.action.form_value, getattr(event.context, "open_chat_id", None))
        return P2CardActionTriggerResponse(result)

    builder = sdk.EventDispatcherHandler.builder("", "")
    for kind in (EDIT, COMMENT, MESSAGE_EVENT):
        builder.register_p2_customized_event(kind, receive)
    builder.register_p2_card_action_trigger(card_action)
    return builder.build()


def listen(database, client):
    if not client.app_id or not client.app_secret:
        raise ValueError("长连接需要 FEISHU_APP_ID 和 FEISHU_APP_SECRET")
    try:
        import lark_oapi as sdk
    except ModuleNotFoundError as exc:
        if exc.name != "lark_oapi":
            raise
        raise ValueError("请先运行 python -m pip install -r requirements-feishu.txt") from exc
    with _event_worker(database, client) as notify:
        socket = sdk.ws.Client(
            client.app_id, client.app_secret,
            event_handler=_socket_dispatcher(sdk, database, notify, client.app_id),
            log_level=sdk.LogLevel.WARNING,
        )
        try:
            socket.start()
        except KeyboardInterrupt:
            pass
