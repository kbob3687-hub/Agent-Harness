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
from .feishu_bot import MESSAGE_EVENT, due_in as bot_due_in, enqueue_message, process_message
from .harness import encode


PATH = "/webhooks/feishu"
MAX_BODY = 256 * 1024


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
            while not stop.is_set():
                notify.clear()
                try:
                    while not stop.is_set() and process_next(db, client):
                        pass
                    while not stop.is_set() and process_message(db, client):
                        pass
                    delays = [delay for delay in (due_in(db), bot_due_in(db)) if delay is not None]
                    delay = min(delays) if delays else None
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

    builder = sdk.EventDispatcherHandler.builder("", "")
    for kind in (EDIT, COMMENT, MESSAGE_EVENT):
        builder.register_p2_customized_event(kind, receive)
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
