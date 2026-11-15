"""Chats with local models: stored conversations and the streaming call to a llama-server.

A conversation is one JSON file in llm-chats/ on the PC whose agent served it:
  {id, title, created, updated, settings, messages: [...]}
A message: {id, role: user|assistant|system, author, content, reasoning?, model?, pc?, ts, stats?, stopped?}
`author` says who wrote it ("user", "local" = a local model, later also "claude"), so a conversation can hold
turns from several speakers; `role` is what the local model sees.

complete() is the model-calling layer (any llama-server on the LAN, OpenAI-style streaming); send() wraps it with
the history. Both yield small event dicts: {"t": "r"|"c", "d": text} for reasoning/content deltas, then "done".
"""
import asyncio
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

import httpx

from . import llm
from .config import CFG, ROOT, peer_by_name

CHAT_DIR = Path(os.environ.get("IKIZ_LLM_CHATS") or ROOT / "llm-chats")
_lock = threading.Lock()

# thinking level -> token budget for the reasoning block (None = unlimited)
BUDGETS = {"low": 1024, "medium": 4096, "high": None}


def _path(cid):
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", cid or ""):
        raise ValueError("Geçersiz sohbet kimliği")
    return CHAT_DIR / f"{cid}.json"


def _write(conv):
    CHAT_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        p = _path(conv["id"])
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(conv, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)


def get(cid):
    p = _path(cid)
    if not p.exists():
        raise FileNotFoundError("Sohbet bulunamadı")
    return json.loads(p.read_text(encoding="utf-8"))


def summary(c):
    last = next((m for m in reversed(c["messages"]) if m.get("model")), {})
    return {"id": c["id"], "title": c["title"], "created": c["created"], "updated": c["updated"],
            "n": len(c["messages"]), "model": last.get("model_name") or last.get("model"), "pc": CFG["name"]}


def list_chats():
    if not CHAT_DIR.is_dir():
        return []
    out = []
    for p in CHAT_DIR.glob("*.json"):
        try:
            out.append(summary(json.loads(p.read_text(encoding="utf-8"))))
        except (OSError, ValueError, KeyError):
            continue
    return sorted(out, key=lambda c: c["updated"], reverse=True)


def create(title="", settings=None):
    now = time.time()
    conv = {"id": secrets.token_urlsafe(9).replace("-", "x").replace("_", "y"), "title": title or "Yeni sohbet",
            "created": now, "updated": now, "settings": settings or {}, "messages": []}
    _write(conv)
    return conv


def update(cid, title=None, settings=None):
    c = get(cid)
    if title is not None:
        c["title"] = str(title)[:120] or c["title"]
    if settings is not None:
        c["settings"] = {**c.get("settings", {}), **settings}
    c["updated"] = time.time()
    _write(c)
    return summary(c)


def delete(cid):
    _path(cid).unlink(missing_ok=True)
    return {"ok": True}


def truncate(cid, msg_id):
    """Drops msg_id and everything after it (edit / regenerate)."""
    c = get(cid)
    idx = next((i for i, m in enumerate(c["messages"]) if m["id"] == msg_id), None)
    if idx is None:
        raise LookupError("Mesaj bulunamadı")
    c["messages"] = c["messages"][:idx]
    c["updated"] = time.time()
    _write(c)
    return c


# ---- calling a model ------------------------------------------------------

def server_url(pc, port=None):
    port = port or CFG["llm"]["server_port"]
    if not pc or pc.lower() == CFG["name"].lower():
        return f"http://127.0.0.1:{port}"
    host = peer_by_name(pc)["url"].split("//", 1)[1].rsplit(":", 1)[0]
    return f"http://{host}:{port}"


def _thinking_params(model, level, budget):
    """-> (request fields, reasoning token budget or None, text appended to the last user message)"""
    th = (model or {}).get("thinking") or {"type": "auto"}
    kind = th.get("type", "auto")
    if level in (None, "", "default") or kind in ("none",):
        return {}, None, ""
    if budget is None and level in BUDGETS:
        budget = BUDGETS[level]
    if kind == "toggle":  # Qwen3.x hybrid: chat_template_kwargs.enable_thinking
        if level == "off":
            return {"chat_template_kwargs": {th.get("kwarg", "enable_thinking"): False}}, None, ""
        return {"chat_template_kwargs": {th.get("kwarg", "enable_thinking"): True}}, budget, ""
    if kind == "effort":  # reasoning_effort in the template: gpt-oss low/medium/high, Qwen3.8 none/low/medium/xhigh
        eff = (th.get("map") or {"off": "low"}).get(level, level)
        return {"chat_template_kwargs": {th.get("kwarg", "reasoning_effort"): eff}, "reasoning_effort": eff}, None, ""
    if kind == "soft":  # /think and /no_think switches in the prompt
        return {}, (budget if level != "off" else None), (" /no_think" if level == "off" else " /think")
    # "always" / "auto": cannot be switched off in the template; end the reasoning block early instead
    return {}, (0 if level == "off" else budget), ""


async def complete(messages, pc=None, port=None, model=None, settings=None):
    """Streams one answer from the llama-server on `pc`. messages: OpenAI-style [{role, content}]."""
    settings = settings or {}
    url = server_url(pc, port)
    extra, budget, suffix = _thinking_params(model, settings.get("thinking"), settings.get("budget"))
    msgs = [dict(m) for m in messages]
    if suffix and msgs and msgs[-1]["role"] == "user":
        msgs[-1]["content"] += suffix
    body = {"messages": msgs, "stream": True, "stream_options": {"include_usage": True}, **extra}
    level = settings.get("thinking") or ((model or {}).get("thinking") or {}).get("default")
    thinking_on = ((model or {}).get("thinking") or {}).get("type", "none") != "none" and level not in (None, "", "off")
    base = (model or {}).get("sampling_think" if thinking_on else "sampling") or (model or {}).get("sampling") or {}
    samp = {**base, **(settings.get("sampling") or {})}
    for k in ("temperature", "top_p", "top_k", "min_p", "presence_penalty", "repeat_penalty"):
        if samp.get(k) is not None:
            body[k] = samp[k]
    if settings.get("max_tokens"):
        body["max_tokens"] = int(settings["max_tokens"])
    if budget is not None:
        body["reasoning_control"] = True
    t0 = time.time()
    rtoks = ctoks = 0
    ended = False
    stats = {}
    async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=900)) as c:
        try:
            async with c.stream("POST", f"{url}/v1/chat/completions", json=body) as r:
                if r.status_code != 200:
                    text = (await r.aread()).decode("utf-8", "replace")
                    try:
                        text = json.loads(text)["error"]["message"]
                    except (ValueError, KeyError, TypeError):
                        pass
                    raise RuntimeError(f"Model hatası ({r.status_code}): {text[:500]}")
                cid = None
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        ev = json.loads(data)
                    except ValueError:
                        continue
                    cid = ev.get("id") or cid
                    if ev.get("timings"):
                        stats["timings"] = ev["timings"]
                    if ev.get("usage"):
                        stats["usage"] = ev["usage"]
                    for ch in ev.get("choices") or []:
                        d = ch.get("delta") or {}
                        if d.get("reasoning_content"):
                            rtoks += 1
                            yield {"t": "r", "d": d["reasoning_content"]}
                            if budget is not None and not ended and rtoks >= budget and cid:
                                ended = True
                                asyncio.create_task(_end_reasoning(url, cid))
                        if d.get("content"):
                            ctoks += 1
                            yield {"t": "c", "d": d["content"]}
                        if ch.get("finish_reason"):
                            stats["finish"] = ch["finish_reason"]
        except httpx.ConnectError:
            raise ConnectionError(f"Model sunucusuna ulaşılamadı ({url}). Model çalışıyor mu?") from None
    t = stats.get("timings") or {}
    u = stats.get("usage") or {}
    yield {"t": "done", "stats": {
        "seconds": round(time.time() - t0, 1), "finish": stats.get("finish"),
        "prompt_tokens": u.get("prompt_tokens") or t.get("prompt_n"),
        "tokens": u.get("completion_tokens") or t.get("predicted_n") or rtoks + ctoks,
        "tps": round(t["predicted_per_second"], 1) if t.get("predicted_per_second") else None,
        "pp_tps": round(t["prompt_per_second"], 1) if t.get("prompt_per_second") else None,
        "reasoning_cut": ended,
    }}


async def _end_reasoning(url, cid):
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            await c.post(f"{url}/v1/chat/completions/control", json={"id": cid, "action": "reasoning_end"})
    except httpx.HTTPError:
        pass


def _new_id():
    return secrets.token_hex(6)


async def send(cid, content, target, settings=None):
    """Adds the user's message to conversation cid, streams the local model's answer and saves both.
    target: {"pc", "port"?, "model_id"}. Yields complete()'s events, first {"t": "start", ...}."""
    conv = get(cid)
    settings = {**conv.get("settings", {}), **(settings or {})}
    model = None
    with_ids = target.get("model_id")
    if with_ids:
        try:
            model = llm.find_model(with_ids)
        except LookupError:
            model = None
    if content:
        conv["messages"].append({"id": _new_id(), "role": "user", "author": "user", "content": content, "ts": time.time()})
        if conv["title"] == "Yeni sohbet":
            conv["title"] = re.sub(r"\s+", " ", content).strip()[:70]
    conv["settings"] = {k: v for k, v in settings.items() if k in ("thinking", "budget", "system", "sampling", "max_tokens")}
    conv["updated"] = time.time()
    _write(conv)
    msgs = []
    if settings.get("system"):
        msgs.append({"role": "system", "content": settings["system"]})
    msgs += [{"role": m["role"], "content": m["content"]} for m in conv["messages"] if m.get("content")]
    reply = {"id": _new_id(), "role": "assistant", "author": "local", "content": "", "reasoning": "",
             "model": with_ids, "model_name": (model or {}).get("name") or with_ids, "pc": target.get("pc"),
             "thinking": settings.get("thinking"), "ts": time.time()}
    yield {"t": "start", "id": reply["id"], "title": conv["title"]}
    try:
        async for ev in complete(msgs, target.get("pc"), target.get("port"), model, settings):
            if ev["t"] == "r":
                reply["reasoning"] += ev["d"]
            elif ev["t"] == "c":
                reply["content"] += ev["d"]
            elif ev["t"] == "done":
                reply["stats"] = ev["stats"]
            yield ev
    except (asyncio.CancelledError, GeneratorExit):
        reply["stopped"] = True
        raise
    except Exception as e:
        reply["error"] = str(e)
        yield {"t": "error", "error": str(e)}
    finally:
        if reply["content"] or reply["reasoning"] or reply.get("error"):
            if not reply["reasoning"]:
                reply.pop("reasoning")
            conv["messages"].append(reply)
            conv["updated"] = time.time()
            _write(conv)
