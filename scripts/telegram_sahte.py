"""A fake Telegram Bot API server for testing the messaging gateway end to end without Telegram or a real bot.

    python scripts/telegram_sahte.py <port> <log.jsonl> [<user id>] [<message>]

Serves /bot<token>/<method> like api.telegram.org (any token):
- getMe: a test bot;
- getUpdates: one message from <user id> (default 111222333) until an offset > 1 confirms it, then nothing;
- sendMessage: recorded in <log.jsonl> (one JSON line per message: chat_id, text) and answered like Telegram;
- everything else (setMyCommands, deleteWebhook, sendChatAction...): {"ok": true, "result": true}.
Point ikiz at it with IKIZ_TELEGRAM_API=http://127.0.0.1:<port> (the gateway then gets it as Hermes'
platforms.telegram.extra.base_url).
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1])
LOG = sys.argv[2]
USER = int(sys.argv[3]) if len(sys.argv) > 3 else 111222333
TEXT = sys.argv[4] if len(sys.argv) > 4 else "Merhaba! 2 artı 2 kaç eder? Tek kelimeyle cevap ver."
BOT = {"id": 999000111, "is_bot": True, "first_name": "ikiz test", "username": "ikiz_test_bot",
       "can_join_groups": False, "can_read_all_group_messages": False, "supports_inline_queries": False}
_lock = threading.Lock()
_state = {"msg_id": 100}


def _user_update():
    return {"update_id": 1, "message": {
        "message_id": 1, "date": int(time.time()), "text": TEXT,
        "chat": {"id": USER, "type": "private", "first_name": "Test"},
        "from": {"id": USER, "is_bot": False, "first_name": "Test", "username": "test_kullanici"}}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, result):
        body = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _args(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        ctype = self.headers.get("Content-Type") or ""
        if "json" in ctype and raw:
            return json.loads(raw)
        if raw:
            from urllib.parse import parse_qs
            return {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        return {}

    def do_GET(self):
        self.do_POST()

    def do_POST(self):
        method = self.path.rsplit("/", 1)[-1].split("?")[0]
        args = self._args()
        if method == "getMe":
            return self._send(BOT)
        if method == "getUpdates":
            # like Telegram: an update is handed out until a later offset confirms it
            if int(args.get("offset") or 0) <= 1:
                return self._send([_user_update()])
            time.sleep(min(float(args.get("timeout") or 0), 2))
            return self._send([])
        if method == "sendMessage":
            with _lock:
                _state["msg_id"] += 1
                mid = _state["msg_id"]
                with open(LOG, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"chat_id": args.get("chat_id"), "text": args.get("text")},
                                       ensure_ascii=False) + "\n")
            return self._send({"message_id": mid, "date": int(time.time()), "text": args.get("text"),
                               "chat": {"id": int(args.get("chat_id") or USER), "type": "private"}, "from": BOT})
        return self._send(True)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
