"""A local stand-in for the Telegram Bot API (https://api.telegram.org/bot<token>/<method>), for offline tests.
Tokens used with it are obviously fake and never valid on Telegram."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def fake_token(i: int, slug: str) -> str:
    return f"{7000000000 + i}:FAKE-test-token-{slug}".ljust(46, "x")


class FakeTelegram:
    def __init__(self):
        self.calls: list[dict] = []
        self.webhooks: dict[str, dict] = {}            # token -> webhook state
        self.usernames: dict[str, str] = {}            # token -> bot username
        self.fail: dict[str, list[tuple[int, str, int | None]]] = {}   # method -> queued failures
        self._msg_id = 1000
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("content-length", 0)))
                params = json.loads(raw or b"{}")
                parts = self.path.strip("/").split("/")
                if len(parts) != 2 or not parts[0].startswith("bot"):
                    return self._send(404, {"ok": False, "error_code": 404, "description": "Not Found"})
                token, method = parts[0][3:], parts[1]
                outer.calls.append({"token": token, "method": method, "params": params, "t": time.time()})
                queued = outer.fail.get(method)
                if queued:
                    code, desc, retry_after = queued.pop(0)
                    body = {"ok": False, "error_code": code, "description": desc}
                    if retry_after is not None:
                        body["parameters"] = {"retry_after": retry_after}
                    return self._send(code, body)
                return self._send(200, {"ok": True, "result": outer._result(token, method, params)})

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def _result(self, token, method, params):
        bot_id = int(token.split(":")[0])
        if method == "getMe":
            return {"id": bot_id, "is_bot": True, "first_name": "Fake",
                    "username": self.usernames.get(token, f"fake_{bot_id}_bot")}
        if method == "getWebhookInfo":
            wh = self.webhooks.get(token, {})
            return {"url": wh.get("url", ""), "has_custom_certificate": False, "pending_update_count": 0,
                    "allowed_updates": wh.get("allowed_updates", []), "max_connections": wh.get("max_connections", 40)}
        if method == "setWebhook":
            self.webhooks[token] = params
            return True
        if method == "deleteWebhook":
            self.webhooks.pop(token, None)
            return True
        if method == "sendMessage":
            self._msg_id += 1
            return {"message_id": self._msg_id, "date": int(time.time()), "chat": {"id": params["chat_id"], "type": "private"},
                    "text": params["text"]}
        return True

    def sent(self, token: str | None = None) -> list[dict]:
        return [c["params"] for c in self.calls if c["method"] == "sendMessage" and (token is None or c["token"] == token)]

    def wait_for_sent(self, n: int, timeout: float = 10.0) -> list[dict]:
        end = time.time() + timeout
        while time.time() < end:
            if len(self.sent()) >= n:
                return self.sent()
            time.sleep(0.05)
        return self.sent()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
