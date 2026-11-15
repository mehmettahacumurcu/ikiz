"""Messages waiting for a chat that is busy: kept on the PC that hosts the chat (queue.json next to chat_pcs.json),
so they survive closing the panel and restarting the agent. runs.py starts them one by one when the running run ends.

Per chat (session id): {held, reason, items}. `held` means "do not start by itself": it is set when the run before
ended in an error or was stopped by the user, and after an agent restart (nothing runs then). The user releases it
with "Başlat" (runs.queue_release). Each item keeps the settings chosen when it was queued."""
import json
import os
import threading
import time
import uuid

from . import chat_pcs

PATH = chat_pcs.PATH.with_name(chat_pcs.PATH.name.replace("chat_pcs", "queue"))
MAX_PER_CHAT = 20
MAX_CHARS = 200_000
lock = threading.RLock()
_q = {}  # session id -> {"held": bool, "reason": code | None, "detail": str, "items": [item], "starting": bool}


def _save():
    data = {sid: {"held": q["held"], "reason": q["reason"], "detail": q["detail"], "items": q["items"]} for sid, q in _q.items() if q["items"]}
    tmp = PATH.with_name(PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PATH)


def load():
    """Reads the file at start-up. Nothing runs after a restart, so every chat with waiting messages is held."""
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    with lock:
        for sid, q in data.items():
            items = [i for i in (q.get("items") or []) if isinstance(i, dict) and i.get("id") and i.get("prompt")]
            if items:
                _q[sid] = {"held": True, "reason": "restart", "detail": "", "items": items, "starting": False}


def _entry(sid):
    return _q.setdefault(sid, {"held": False, "reason": None, "detail": "", "items": [], "starting": False})


def add(sid, item):
    """Appends an item; returns its 1-based position. Raises ValueError when the chat's queue is full."""
    with lock:
        q = _entry(sid)
        if len(q["items"]) >= MAX_PER_CHAT:
            raise ValueError(f"Bu sohbetin kuyruğu dolu ({MAX_PER_CHAT} mesaj); birini silin ya da bitmesini bekleyin.")
        item = dict(item, id="q" + uuid.uuid4().hex[:8], queued=time.time())
        q["items"].append(item)
        _save()
        return item, len(q["items"])


def get(sid):
    with lock:
        return _q.get(sid)


def has_items(sid):
    with lock:
        return bool(_q.get(sid, {}).get("items"))


def take_head(sid):
    """Pops the first item for starting (None if none, held, or another start is under way)."""
    with lock:
        q = _q.get(sid)
        if not q or not q["items"] or q["held"] or q["starting"]:
            return None
        q["starting"] = True
        item = q["items"].pop(0)
        _save()
        return item


def start_done(sid, item=None, failed=""):
    """The start of a popped item is over: on failure it goes back to the front and the chat is held."""
    with lock:
        q = _entry(sid)
        q["starting"] = False
        if item is not None:
            q["items"].insert(0, item)
            q["held"], q["reason"], q["detail"] = True, "start_failed", failed
        _save()


def hold(sid, reason, detail=""):
    with lock:
        q = _q.get(sid)
        if q and q["items"]:
            q["held"], q["reason"], q["detail"] = True, reason, detail
            _save()


def release(sid):
    with lock:
        q = _q.get(sid)
        if q:
            q["held"], q["reason"], q["detail"] = False, None, ""
            _save()


def _find(qid):
    for sid, q in _q.items():
        for i, it in enumerate(q["items"]):
            if it["id"] == qid:
                return sid, q, i
    raise KeyError(f"Böyle bir kuyruk mesajı yok (başlamış ya da silinmiş olabilir): {qid}")


def edit(qid, prompt):
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("Boş mesaj kuyruğa konamaz; silmek için Sil'i kullanın.")
    if len(prompt) > MAX_CHARS:
        raise ValueError("Mesaj çok uzun.")
    with lock:
        sid, q, i = _find(qid)
        q["items"][i] = dict(q["items"][i], prompt=prompt)
        _save()
        return sid


def remove(qid):
    with lock:
        sid, q, i = _find(qid)
        q["items"].pop(i)
        _save()
        return sid


def snapshot(sid=None):
    """{session id: {held, reason, items: [...]}} for every chat with waiting messages (or just `sid`)."""
    with lock:
        out = {}
        for k, q in _q.items():
            if q["items"] and (sid is None or k == sid):
                out[k] = {"held": q["held"], "reason": q["reason"], "detail": q["detail"], "starting": q["starting"],
                          "items": [{"id": i["id"], "prompt": i["prompt"], "queued": i["queued"], "origin": i.get("origin"),
                                     "model": i.get("model"), "effort": i.get("effort"), "mode": i.get("mode")}
                                    for i in q["items"]]}
        return out


def count():
    with lock:
        return sum(len(q["items"]) for q in _q.values()) + sum(1 for q in _q.values() if q["starting"])
