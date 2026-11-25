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
import base64
import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

import httpx

from . import llm
from .config import CFG, ROOT, peer_by_name

CHAT_DIR = Path(os.environ.get("IKIZ_LLM_CHATS") or ROOT / "llm-chats")
_lock = threading.Lock()
_conv_locks = {}  # conversation id -> lock: every change re-reads the file under it (no lost updates)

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


def _conv_lock(cid):
    with _lock:
        return _conv_locks.setdefault(cid, threading.Lock())


def _mutate(cid, fn):
    """Applies fn(conv) to the conversation as it is on disk now and saves it, all under that conversation's lock:
    a stream that runs for minutes never overwrites a rename or another message saved meanwhile."""
    with _conv_lock(cid):
        conv = get(cid)
        fn(conv)
        conv["updated"] = time.time()
        _write(conv)
        return conv


def _append(cid, msg):
    """Saves one finished message (skipped when it has nothing worth keeping)."""
    if msg.get("reasoning") == "":
        msg.pop("reasoning")
    if not (msg.get("content") or msg.get("error") or msg.get("reasoning") or msg.get("consults") or msg.get("memory")
            or msg.get("reading")):
        return None
    try:
        return _mutate(cid, lambda c: c["messages"].append(msg))
    except FileNotFoundError:  # deleted while the answer was streaming
        return None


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
    def fn(c):
        if title is not None:
            c["title"] = str(title)[:120] or c["title"]
        if settings is not None:
            c["settings"] = {**c.get("settings", {}), **settings}
    return summary(_mutate(cid, fn))


def delete(cid):
    try:
        pcs = {m.get("pc") for m in get(cid).get("messages") or [] if m.get("pc")}
    except (FileNotFoundError, ValueError):
        pcs = set()
    _path(cid).unlink(missing_ok=True)
    shutil.rmtree(_files_dir(cid), ignore_errors=True)  # its images
    if pcs:  # its saved KV caches (on the PCs whose models answered) go too
        threading.Thread(target=_forget_kv, args=(cid, pcs), daemon=True).start()
    return {"ok": True}


def _forget_kv(cid, pcs):
    from .llm_proxy import base_url
    for pc in pcs:
        for conv in (_conv(cid), _conv(cid, "tartisma")):
            try:
                url = base_url(pc, None, f"panel@{CFG['name']}")
                if "/llm/" in url:  # an agent with the proxy (an older one has no KV caches)
                    httpx.post(f"{url}/kv/forget", json={"conv": conv}, headers=_auth(), timeout=10)
            except (httpx.HTTPError, KeyError, OSError):
                pass


def _conv(cid, kind=""):
    """x-ikiz-conv of a panel chat: the PC that keeps the chat + its id (kv_cache keys its saved KV by this)."""
    return f"{CFG['name']}-{cid}" + (f"-{kind}" if kind else "")


def truncate(cid, msg_id):
    """Drops msg_id and everything after it (edit / regenerate)."""
    dropped = []

    def fn(c):
        idx = next((i for i, m in enumerate(c["messages"]) if m["id"] == msg_id), None)
        if idx is None:
            raise LookupError("Mesaj bulunamadı")
        dropped.extend(c["messages"][idx:])
        c["messages"] = c["messages"][:idx]
    conv = _mutate(cid, fn)
    for m in dropped:
        for img in m.get("images") or []:
            (_files_dir(cid) / img["file"]).unlink(missing_ok=True)
    return conv


# ---- images in chats ---------------------------------------------------------------------------
# An image is kept as a file beside the chat (llm-chats/<chat id>/<message id>-<n>.<ext>); the message only names it:
#   "images": [{"file", "name", "type"}]
# The panel sends images as data URLs (it shrinks them first); other callers (Friday, e-mail attachments) use
# save_images() / send(images=...) the same way.

IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
MAX_IMAGES = 6
MAX_IMAGE_BYTES = 8 * 1024 * 1024
_DATA_URL = re.compile(r"^data:(image/[a-z+.-]+);base64,(.+)$", re.S)


def _files_dir(cid):
    _path(cid)  # validates the id
    return CHAT_DIR / cid


def save_images(cid, msg_id, images):
    """images: [{"name"?, "data": "data:image/...;base64,..."}] -> [{"file", "name", "type"}] (written to disk)."""
    images = list(images or [])
    if len(images) > MAX_IMAGES:
        raise ValueError(f"Bir mesajda en çok {MAX_IMAGES} resim olabilir")
    out = []
    for n, img in enumerate(images):
        m = _DATA_URL.match((img or {}).get("data") or "")
        if not m or m.group(1) not in IMAGE_TYPES:
            raise ValueError("Resim PNG, JPEG, WebP ya da GIF olmalı")
        try:
            raw = base64.b64decode(m.group(2))
        except ValueError:
            raise ValueError("Resim okunamadı") from None
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError(f"Resim çok büyük (en çok {MAX_IMAGE_BYTES // (1024 * 1024)} MB)")
        d = _files_dir(cid)
        d.mkdir(parents=True, exist_ok=True)
        name = f"{msg_id}-{n}.{IMAGE_TYPES[m.group(1)]}"
        (d / name).write_bytes(raw)
        label = re.sub(r'[\\/:*?"<>|\r\n]', "_", str(img.get("name") or name))[:80]
        out.append({"file": name, "name": label, "type": m.group(1)})
    return out


def image_file(cid, name):
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,40}-\d{1,2}\.(png|jpg|webp|gif)", name or ""):
        raise ValueError("Geçersiz dosya adı")
    p = _files_dir(cid) / name
    if not p.is_file():
        raise FileNotFoundError("Resim bulunamadı")
    return p


def _image_part(cid, img):
    raw = (_files_dir(cid) / img["file"]).read_bytes()
    return {"type": "image_url", "image_url": {"url": f"data:{img['type']};base64,{base64.b64encode(raw).decode()}"}}


def has_images(messages):
    return any(isinstance(m.get("content"), list) and any(isinstance(x, dict) and x.get("type") == "image_url"
                                                            for x in m["content"]) for m in messages or [])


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
    if level in (None, "", "default") or kind in ("none", "system"):  # "system" is handled in complete()
        return {}, None, ""
    if budget is None and level in BUDGETS:
        budget = BUDGETS[level]
    if kind == "toggle":  # Qwen3.x hybrid: chat_template_kwargs.enable_thinking
        if level == "off":
            return {"chat_template_kwargs": {th.get("kwarg", "enable_thinking"): False}}, None, ""
        return {"chat_template_kwargs": {th.get("kwarg", "enable_thinking"): True}}, budget, ""
    if kind == "effort":  # reasoning_effort in the template: gpt-oss low/medium/high, Qwen3.8 low/medium/xhigh
        if level == "off" and th.get("off"):  # Qwen3.8: no "none" effort, thinking is switched off separately
            return {"chat_template_kwargs": dict(th["off"])}, None, ""
        eff = (th.get("map") or {"off": "low"}).get(level, level)
        out = {"chat_template_kwargs": {th.get("kwarg", "reasoning_effort"): eff}}
        if th.get("top_level", True):  # llama-inkling reads a top-level reasoning_effort its own way (none -> 0.9)
            out["reasoning_effort"] = eff
        return out, None, ""
    if kind == "soft":  # /think and /no_think switches in the prompt
        return {}, (budget if level != "off" else None), (" /no_think" if level == "off" else " /think")
    # "always" / "auto": cannot be switched off in the template; end the reasoning block early instead
    return {}, (0 if level == "off" else budget), ""


async def complete(messages, pc=None, port=None, model=None, settings=None, tools=None, client="panel", conv=None):
    """Streams one answer from the llama-server on `pc`. messages: OpenAI-style [{role, content, ...}].
    tools: OpenAI function tools; a call the model makes comes back as {"t": "tool_calls", "calls": [...]}.
    client: how the request shows up in that PC's request log ("panel", "mcp"...).
    conv: names the conversation for that PC's saved KV caches (kv_cache); the done stats then say what happened
    ("kv": memory | restored | mismatch | none)."""
    from .llm_proxy import abase_url
    settings = settings or {}
    url = await abase_url(pc, port, f"{client}@{CFG['name']}")
    extra, budget, suffix = _thinking_params(model, settings.get("thinking"), settings.get("budget"))
    msgs = [dict(m) for m in messages]
    if suffix and msgs and msgs[-1]["role"] == "user":
        msgs[-1]["content"] += suffix
    th = (model or {}).get("thinking") or {}
    lvl = settings.get("thinking") or th.get("default")
    if th.get("type") == "system" and lvl and lvl != "off":  # e.g. Muse Glimmer: "Reasoning strength: high"
        line = th.get("template", "{level}").format(level=(th.get("map") or {}).get(lvl, lvl))
        if msgs and msgs[0]["role"] == "system":
            msgs[0]["content"] += "\n\n" + line
        else:
            msgs.insert(0, {"role": "system", "content": line})
    body = {"messages": msgs, "stream": True, "stream_options": {"include_usage": True}, **extra}
    if tools:
        body["tools"] = tools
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
    calls = {}  # tool call index -> {"id", "name", "arguments"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=900)) as c:
        try:
            hdr = {**_auth(), **({"x-ikiz-conv": conv} if conv else {})}
            async with c.stream("POST", f"{url}/v1/chat/completions", json=body, headers=hdr) as r:
                for k in ("x-ikiz-kv", "x-ikiz-kv-ms", "x-ikiz-kv-tokens"):
                    if r.headers.get(k):
                        stats[k[7:].replace("-", "_")] = r.headers[k]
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
                        for tc in d.get("tool_calls") or []:
                            slot = calls.setdefault(tc.get("index", 0), {"id": None, "name": "", "arguments": ""})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] += fn.get("name") or ""
                            slot["arguments"] += fn.get("arguments") or ""
                        if ch.get("finish_reason"):
                            stats["finish"] = ch["finish_reason"]
        except httpx.ConnectError:
            raise ConnectionError(f"Model sunucusuna ulaşılamadı ({url}). Model çalışıyor mu?") from None
    if calls:
        yield {"t": "tool_calls", "calls": [calls[k] for k in sorted(calls)]}
    t = stats.get("timings") or {}
    u = stats.get("usage") or {}
    yield {"t": "done", "stats": {
        "seconds": round(time.time() - t0, 1), "finish": stats.get("finish"),
        "prompt_tokens": u.get("prompt_tokens") or t.get("prompt_n"),
        "tokens": u.get("completion_tokens") or t.get("predicted_n") or rtoks + ctoks,
        "tps": round(t["predicted_per_second"], 1) if t.get("predicted_per_second") else None,
        "pp_tps": round(t["prompt_per_second"], 1) if t.get("prompt_per_second") else None,
        "reasoning_cut": ended,
        **({"kv": stats["kv"]} if stats.get("kv") else {}),
        **({"kv_ms": int(stats["kv_ms"])} if str(stats.get("kv_ms") or "").isdigit() else {}),
        **({"kv_tokens": int(stats["kv_tokens"])} if str(stats.get("kv_tokens") or "").isdigit() else {}),
    }}


def _auth():
    return {"Authorization": f"Bearer {llm.api_key()}"}


async def _end_reasoning(url, cid):
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            await c.post(f"{url}/v1/chat/completions/control", json={"id": cid, "action": "reasoning_end"},
                         headers=_auth())
    except httpx.HTTPError:
        pass


def _new_id():
    return secrets.token_hex(6)


def _model_of(model_id):
    try:
        return llm.find_model(model_id) if model_id else None
    except LookupError:
        return None


def _vision(model):
    """Can this catalog model see images? (llama-server with a multimodal projector; the catalog marks it)"""
    m = model or {}
    return bool(m.get("vision") or m.get("gorsel") or m.get("mmproj") or m.get("multimodal"))


def _merge(a, b):
    """Joins two message contents (plain text or OpenAI content parts)."""
    if isinstance(a, str) and isinstance(b, str):
        return a + "\n\n" + b

    def parts(c):
        return c if isinstance(c, list) else [{"type": "text", "text": c}]
    return parts(a) + [{"type": "text", "text": "\n\n"}] + parts(b)


def local_view(messages, system="", cid=None, vision=True):
    """The conversation as the local model sees it: its own turns are `assistant`, everything else (the user and
    Claude, labelled) is `user`; neighbours with the same role are merged (some templates need alternation).
    Images (cid given): OpenAI image parts when the model can see (vision), else a short note in the text."""
    out = [{"role": "system", "content": system}] if system else []
    for m in messages:
        if not m.get("content") and not m.get("images"):
            continue
        author = m.get("author") or ("local" if m["role"] == "assistant" else "user")
        if author == "local":
            role, text = "assistant", m["content"]
        elif author in ("claude", "codex"):
            role, text = "user", f"[{'Codex' if author == 'codex' else 'Claude'}]: {m['content']}"
        else:
            role, text = "user", m["content"]
        imgs = m.get("images") if cid and role == "user" else None
        if imgs and vision:
            text = ([{"type": "text", "text": text}] if text else []) + [_image_part(cid, i) for i in imgs]
        elif imgs:
            names = ", ".join(i.get("name") or i["file"] for i in imgs)
            text = (text + "\n\n" if text else "") + f"[Kullanıcı resim ekledi ({names}); bu model resim göremiyor]"
        if out and out[-1]["role"] == role and role != "system":
            out[-1]["content"] = _merge(out[-1]["content"], text)
        else:
            out.append({"role": role, "content": text})
    return out


CONSULT_TOOL = [{
    "type": "function",
    "function": {
        "name": "ask_claude",
        "description": ("Claude'a (daha güçlü bir bulut modeli) soru sor. Yalnızca gerçekten emin olmadığında, "
                        "güncel ya da uzmanlık gerektiren bilgi lazım olduğunda veya kullanıcı Claude'a sormanı "
                        "istediğinde kullan. Soruyu bağlamıyla birlikte tek başına anlaşılır yaz."),
        "parameters": {"type": "object",
                       "properties": {"question": {"type": "string", "description": "Claude'a sorulacak soru"}},
                       "required": ["question"]},
    },
}]
CONSULTANTS = {"claude": ("Claude", "Claude'a", "ask_claude"), "codex": ("Codex", "Codex'e", "ask_codex")}


def consult_tool(who="claude"):
    """The consult tool for a chat's consultant (settings.consultant: claude | codex)."""
    name, dative, tool = CONSULTANTS.get(who) or CONSULTANTS["claude"]
    strong = "daha güçlü bir bulut modeli" if who != "codex" else "OpenAI'ın güçlü bir bulut modeli"
    return [{"type": "function", "function": {
        "name": tool,
        "description": (f"{dative} ({strong}) soru sor. Yalnızca gerçekten emin olmadığında, güncel ya da uzmanlık "
                        f"gerektiren bilgi lazım olduğunda veya kullanıcı {dative} sormanı istediğinde kullan. Soruyu "
                        "bağlamıyla birlikte tek başına anlaşılır yaz."),
        "parameters": {"type": "object",
                       "properties": {"question": {"type": "string", "description": f"{dative} sorulacak soru"}},
                       "required": ["question"]}}}]


def _consultant_of(tool_name):
    return next((k for k, v in CONSULTANTS.items() if v[2] == tool_name), "claude")


async def _ask_consultant(who, prompt, settings=None, system=None):
    from . import llm_codex
    mod, _label = llm_codex.consultant(who)
    kw = {} if system is None else {"system": system}
    if who == "codex":
        return await mod.ask(prompt, **kw)
    return await mod.ask(prompt, model=(settings or {}).get("claude_model") or "sonnet", **kw)


MAX_CONSULTS = 2  # rounds in which the model may call ask_claude / ask_codex
MAX_MEMORY_ROUNDS = 3  # extra tool rounds when the shared memory's tools are on (search, then write...)
MAX_CLAUDE_CALLS = 3  # Claude questions per answer at most (quota)


def _save_settings(conv, settings):
    keep = ("thinking", "budget", "system", "sampling", "max_tokens", "consult", "claude_model", "consultant")
    conv["settings"] = {k: v for k, v in settings.items() if k in keep}


def _pin_memory(conv, block, key):
    """The memory block (guidance + summary) a chat's system prompt gets is fixed when the chat starts: it is the
    very start of the prompt, so a summary that changed meanwhile would make the model read the whole conversation
    again (also from the saved KV cache, kv_cache). It is taken again when the memory switches change or when the
    vault could not be reached at that time. Newer memory stays reachable through the memory tools."""
    old = conv.get("hafiza_blok") or {}
    if not block:
        conv.pop("hafiza_blok", None)
        return ""
    if old.get("k") == key and old.get("text") and "Hafıza özeti alınamadı" not in old["text"]:
        return old["text"]
    conv["hafiza_blok"] = {"k": key, "text": block, "t": time.time()}
    return block


def _title_from(text):
    return re.sub(r"\s+", " ", text).strip()[:70]


async def send(cid, content, target, settings=None, images=None):
    """Adds the user's message to conversation cid, streams the local model's answer and saves both.
    target: {"pc", "port"?, "model_id"}. Yields complete()'s events, first {"t": "start", ...}.
    settings.consult == "auto": the model gets an ask_claude tool; its questions go to Claude (llm_claude) and the
    answers back to the model, shown as {"t": "consult", "q"} / {"t": "claude", ...} events."""
    from . import hafiza, llm_claude, okuma
    settings = {**get(cid).get("settings", {}), **(settings or {})}
    model_id = target.get("model_id")
    model = _model_of(model_id)
    memory = hafiza.client_on("sohbet", "yaz")  # the shared memory's tools (the panel's switch for this chat)
    reading = okuma.client_on("sohbet")  # the user's e-mail / WhatsApp, read only (the panel's switch)
    mem_block = await hafiza.prompt_block("sohbet")  # guidance + compact summary, "" when both switches are off

    mem_key = f"{int(memory)}{int(hafiza.client_on('sohbet', 'oku'))}"
    pinned = {}

    uid = _new_id()
    saved = save_images(cid, uid, images) if images else []

    def add_user(conv):
        if content or saved:
            msg = {"id": uid, "role": "user", "author": "user", "content": content or "", "ts": time.time()}
            if saved:
                msg["images"] = saved
            conv["messages"].append(msg)
            if conv["title"] == "Yeni sohbet":
                conv["title"] = _title_from(content) if content else "Resim"
        _save_settings(conv, settings)
        pinned["text"] = _pin_memory(conv, mem_block, mem_key)
    conv = _mutate(cid, add_user)
    system = "\n\n".join(x for x in (settings.get("system") or "", pinned["text"]) if x)
    # images go to the model as pixels when its server has the vision projector (the panel says; default: try)
    msgs = local_view(conv["messages"], system, cid=cid, vision=target.get("vision") is not False)
    reply = {"id": _new_id(), "role": "assistant", "author": "local", "content": "", "reasoning": "",
             "model": model_id, "model_name": (model or {}).get("name") or model_id, "pc": target.get("pc"),
             "thinking": settings.get("thinking"), "ts": time.time()}
    yield {"t": "start", "id": reply["id"], "title": conv["title"]}
    consult = settings.get("consult") == "auto"
    asked = 0  # Claude questions in this answer (each one costs the user's Claude quota)
    rounds = MAX_CONSULTS + (MAX_MEMORY_ROUNDS if memory or reading else 0)
    src = {"istemci": "sohbet", "model": model_id, "pc": target.get("pc"), "sohbet": cid}
    # a chat that read mail or messages stays "tainted": an instruction inside them must not make the model ask Claude
    # (the chat would leave the house) or write to the memory unless the user's own message asks for it
    tainted = bool(conv.get("okuma_lekeli"))
    try:
        for rnd in range(rounds + 1):
            calls, part = None, ""
            tools = []
            if rnd < rounds:
                tools = ((consult_tool(settings.get("consultant") or "claude") if consult else [])
                         + (hafiza.TOOLS if memory else [])
                         + (okuma.TOOLS if reading else []))
            async for ev in complete(msgs, target.get("pc"), target.get("port"), model, settings,
                                     tools=tools or None, conv=_conv(cid)):
                if ev["t"] == "r":
                    reply["reasoning"] += ev["d"]
                elif ev["t"] == "c":
                    reply["content"] += ev["d"]
                    part += ev["d"]
                elif ev["t"] == "tool_calls":
                    calls = [x for x in ev["calls"] if x["name"] in ("ask_claude", "ask_codex")
                             or x["name"] in hafiza.TOOL_OPS
                             or x["name"] in okuma.TOOL_NAMES]
                    continue
                elif ev["t"] == "done":
                    reply["stats"] = ev["stats"]
                yield ev
            if not calls:
                break
            # the model asked Claude: answer each question, then let the model go on with the answers
            msgs.append({"role": "assistant", "content": part, "tool_calls": [
                {"id": x["id"] or f"call{i}", "type": "function",
                 "function": {"name": x["name"], "arguments": x["arguments"]}} for i, x in enumerate(calls)]})
            images = []  # image attachments a vision model gets after this round's tool answers
            for i, x in enumerate(calls):
                if x["name"] in okuma.TOOL_NAMES:  # mail / WhatsApp, read only: the result is untrusted data
                    try:
                        rargs = json.loads(x["arguments"] or "{}")
                    except ValueError:
                        rargs = {}
                    out = await okuma.tool(x["name"], rargs, src, client="sohbet")
                    if not tainted:
                        tainted = True
                        _mutate(cid, lambda c: c.update(okuma_lekeli=True))
                    entry = {"op": x["name"], "args": rargs, "ok": not out.startswith(("Hata:", "Kapalı:"))}
                    reply.setdefault("reading", []).append(entry)
                    yield {"t": "reading", **entry}
                    msgs.append({"role": "tool", "tool_call_id": x["id"] or f"call{i}", "content": out[:12000]})
                    # an image attachment goes to the model as pixels when it can see (catalog) and its server was
                    # started with the vision projector (the panel says so in target.vision)
                    if x["name"] == "eposta_ek" and _vision(model) and target.get("vision") is not False:
                        try:
                            ref = (json.loads(out).get("veri") or {}).get("gorsel_ref")
                        except ValueError:
                            ref = None
                        if ref:
                            images.append(ref)
                    continue
                if tainted and not okuma.allowed_in_tainted(x["name"], content):
                    out = okuma.guard_message(x["name"])
                    reply.setdefault("blocked", []).append(x["name"])
                    yield {"t": "blocked", "op": x["name"], "reason": out}
                    msgs.append({"role": "tool", "tool_call_id": x["id"] or f"call{i}", "content": out})
                    continue
                if x["name"] in hafiza.TOOL_OPS:  # the shared memory: answered at once, shown in the chat
                    try:
                        margs = json.loads(x["arguments"] or "{}")
                    except ValueError:
                        margs = {}
                    out = await hafiza.tool(hafiza.TOOL_OPS[x["name"]], margs, src)
                    entry = {"op": x["name"], "args": margs, "result": out[:600], "ok": not out.startswith("Hata:")}
                    reply.setdefault("memory", []).append(entry)
                    yield {"t": "memory", **entry}
                    msgs.append({"role": "tool", "tool_call_id": x["id"] or f"call{i}", "content": out[:4000]})
                    continue
                try:
                    q = json.loads(x["arguments"] or "{}").get("question") or x["arguments"]
                except ValueError:
                    q = x["arguments"]
                who = _consultant_of(x["name"])
                label, dative, _ = CONSULTANTS[who]
                entry = {"question": q, "by": who}
                if asked >= MAX_CLAUDE_CALLS:
                    entry["error"] = f"bu cevapta en çok {MAX_CLAUDE_CALLS} kez {dative} sorulabilir"
                    reply.setdefault("consults", []).append(entry)
                    msgs.append({"role": "tool", "tool_call_id": x["id"] or f"call{i}", "content": entry["error"]})
                    continue
                asked += 1
                yield {"t": "consult", "q": q, "by": who}
                try:
                    ctx = llm_claude.transcript(conv["messages"][-8:], reply["model_name"])
                    ans = await _ask_consultant(who, f"Sohbetin son kısmı:\n\n{ctx}\n\n---\nYerel modelin sana "
                                                     f"sorusu:\n{q}", settings)
                    entry.update(answer=ans["text"], model=ans["model"], cost_usd=ans["cost_usd"], seconds=ans["seconds"])
                except (OSError, RuntimeError, asyncio.TimeoutError) as e:
                    entry["error"] = str(e)
                yield {"t": "claude", **entry}
                reply.setdefault("consults", []).append(entry)
                msgs.append({"role": "tool", "tool_call_id": x["id"] or f"call{i}",
                             "content": entry.get("answer") or f"{dative} ulaşılamadı: {entry.get('error')}"})
            for ref in images:  # OpenAI-style image part (llama-server with an mmproj reads it)
                try:
                    img = await okuma.call("eposta_ek_gorsel", {"ref": ref}, src)
                    msgs.append({"role": "user", "content": [
                        {"type": "text", "text": f"[E-posta ekindeki resim ({ref}). {okuma.UNTRUSTED_NOTE}]"},
                        {"type": "image_url", "image_url": {"url": f"data:{img['mime']};base64,{img['base64']}"}}]})
                except okuma.ReadError as e:
                    msgs.append({"role": "user", "content": f"[E-posta ekindeki resim verilemedi: {e}]"})
            if reply["content"]:
                reply["content"] += "\n\n"
                yield {"t": "c", "d": "\n\n"}
    except (asyncio.CancelledError, GeneratorExit):
        reply["stopped"] = True
        raise
    except Exception as e:
        err = str(e)
        if has_images(msgs) and re.search(r"image|mmproj|multimodal|vision", err, re.I):
            err = ("Bu model şu an resim göremiyor: görsel dosyası indirilmemiş ya da model onsuz başlatılmış "
                   f"(Modeller'de 'Görsel dosyasını indir', sonra modeli yeniden başlat). Ayrıntı: {err[:200]}")
        reply["error"] = err
        yield {"t": "error", "error": err}
    finally:
        _append(cid, reply)


async def ask_claude_in_chat(cid, question, claude_model="sonnet", who="claude"):
    """The user asks Claude (or Codex: who="codex") inside a local-model chat: it sees the conversation and answers.
    The answer is saved as a message by "claude"/"codex" (the local model then sees it as "[Claude]: ...")."""
    who = who if who in CONSULTANTS else "claude"
    from . import llm_claude
    before = []

    def add_question(conv):
        before.extend(conv["messages"])
        if question:
            conv["messages"].append({"id": _new_id(), "role": "user", "author": "user", "content": question,
                                     "to": who, "ts": time.time()})
            if conv["title"] == "Yeni sohbet":
                conv["title"] = _title_from(question)
    conv = _mutate(cid, add_question)
    msg = {"id": _new_id(), "role": "assistant", "author": who, "content": "", "ts": time.time()}
    yield {"t": "start", "id": msg["id"], "title": conv["title"], "author": who}
    try:
        ctx = llm_claude.transcript(before)
        ask = question or "Bu sohbet hakkında ne düşünüyorsun? Yerel modelin cevaplarında hata ya da eksik var mı?"
        prompt = (f"Kullanıcının yerel bir dil modeliyle sohbeti:\n\n{ctx or '(henüz mesaj yok)'}\n\n---\n"
                  f"Kullanıcı şimdi sana soruyor:\n{ask}")
        ans = await _ask_consultant(who, prompt, {"claude_model": claude_model})
        msg.update(content=ans["text"], claude_model=ans["model"], cost_usd=ans["cost_usd"], seconds=ans["seconds"])
        yield {"t": "c", "d": ans["text"]}
        yield {"t": "done", "stats": {"seconds": ans["seconds"], "cost_usd": ans["cost_usd"], "model": ans["model"]}}
    except (asyncio.CancelledError, GeneratorExit):
        msg["stopped"] = True
        raise
    except Exception as e:
        msg["error"] = str(e)
        yield {"t": "error", "error": str(e)}
    finally:
        _append(cid, msg)


DEBATE_LOCAL = ("Sen {name} adlı yerel bir dil modelisin ve Claude ile bir tartışma/sohbet yapıyorsun; kullanıcı "
                "izliyor. Konu: {topic}\n{role}Kısa yaz (en fazla ~150 kelime), karşı tarafın son mesajına doğrudan "
                "cevap ver, kendi görüşünü savun ama haklı noktaları kabul et. Konu hangi dildeyse o dilde yaz.")
DEBATE_CODEX = ("Sen OpenAI'ın Codex'isin. Kullanıcının bilgisayarında çalışan yerel bir dil modeliyle ({name}) bir "
                "tartışma/sohbet yapıyorsun; kullanıcı izliyor. Konu: {topic}\n{role}Kısa yaz (en fazla ~150 "
                "kelime), karşı tarafın son mesajına doğrudan cevap ver; yanlışları kibarca düzelt, haklı noktaları "
                "kabul et. Araç kullanma. Konu hangi dildeyse o dilde yaz. Yalnızca kendi mesajını yaz.")
DEBATE_CLAUDE = ("Sen Claude'sun. Kullanıcının bilgisayarında çalışan yerel bir dil modeliyle ({name}) bir "
                 "tartışma/sohbet yapıyorsun; kullanıcı izliyor. Konu: {topic}\n{role}Kısa yaz (en fazla ~150 "
                 "kelime), karşı tarafın son mesajına doğrudan cevap ver; yanlışları kibarca düzelt, haklı noktaları "
                 "kabul et. Araç kullanamazsın. Konu hangi dildeyse o dilde yaz. Yalnızca kendi mesajını yaz.")


async def debate(cid, topic, target, rounds=3, first="local", claude_model="sonnet", local_role="", claude_role="",
                 settings=None, who="claude"):
    """Claude and a local model talk in turns about `topic` while the user watches. One round = one message from
    each. Every message is saved as soon as it is complete; stopping (client disconnect) keeps what was said."""
    from . import llm_claude
    topic = (topic or "").strip()
    if not topic:
        raise ValueError("Tartışma konusu boş")
    settings = {**get(cid).get("settings", {}), **(settings or {})}
    model_id = target.get("model_id")
    model = _model_of(model_id)
    name = (model or {}).get("name") or model_id or "yerel model"
    rounds = max(1, min(int(rounds or 3), 10))
    who = who if who in CONSULTANTS else "claude"
    other = CONSULTANTS[who][0]
    starter = "yerel model" if first == "local" else other

    def add_topic(conv):
        conv["messages"].append({"id": _new_id(), "role": "user", "author": "user", "ts": time.time(), "debate": True,
                                 "content": f"Tartışma konusu: {topic}\n({rounds} tur, {starter} başlıyor)"})
        if conv["title"] == "Yeni sohbet":
            conv["title"] = ("Tartışma: " + re.sub(r"\s+", " ", topic).strip())[:70]
        conv["debate"] = {"topic": topic, "rounds": rounds, "first": first, "claude_model": claude_model, "who": who,
                          "local_role": local_role, "claude_role": claude_role}
    conv = _mutate(cid, add_topic)
    yield {"t": "start", "title": conv["title"]}
    order = ["local", "claude"] if first == "local" else ["claude", "local"]
    local_sys = DEBATE_LOCAL.format(name=name, topic=topic, role=f"Rolün: {local_role}\n" if local_role else "")
    if who == "codex":
        local_sys = local_sys.replace("Claude ile", "Codex ile")
    claude_sys = (DEBATE_CODEX if who == "codex" else DEBATE_CLAUDE).format(
        name=name, topic=topic, role=f"Rolün: {claude_role}\n" if claude_role else "")
    said = []  # this debate's messages so far (the file may also get other changes meanwhile)

    def keep(m):
        if _append(cid, m):
            said.append(m)
    total_cost = 0.0
    for rnd in range(rounds):
        for side in order:  # "local" or "claude" (the consultant's side; `who` names the consultant)
            if side == "local":
                msg = {"id": _new_id(), "role": "assistant", "author": "local", "content": "", "reasoning": "",
                       "model": model_id, "model_name": name, "pc": target.get("pc"), "ts": time.time(),
                       "thinking": settings.get("thinking"), "round": rnd + 1}
                yield {"t": "turn", "who": "local", "round": rnd + 1, "id": msg["id"], "name": name}
                msgs = local_view(said, local_sys)
                if not said:
                    msgs.append({"role": "user", "content": f"Tartışmayı sen başlat. Konu: {topic}"})
                elif msgs[-1]["role"] != "user":
                    msgs.append({"role": "user", "content": "Devam et."})
                try:
                    async for ev in complete(msgs, target.get("pc"), target.get("port"), model, settings,
                                             client="debate", conv=_conv(cid, "tartisma")):
                        if ev["t"] == "r":
                            msg["reasoning"] += ev["d"]
                        elif ev["t"] == "c":
                            msg["content"] += ev["d"]
                        elif ev["t"] == "done":
                            msg["stats"] = ev["stats"]
                        yield ev
                except (asyncio.CancelledError, GeneratorExit):
                    msg["stopped"] = True
                    keep(msg)
                    raise
                except Exception as e:
                    msg["error"] = str(e)
                    keep(msg)
                    yield {"t": "error", "error": str(e)}
                    return
                keep(msg)
            else:
                msg = {"id": _new_id(), "role": "assistant", "author": who, "content": "", "ts": time.time(),
                       "round": rnd + 1}
                yield {"t": "turn", "who": "claude", "by": who, "round": rnd + 1, "id": msg["id"], "name": other}
                text = llm_claude.transcript(said, name)
                prompt = (f"Konuşma şu ana kadar:\n\n{text}\n\n---\nŞimdi sıra sende (tur {rnd + 1}/{rounds})."
                          if said else f"Tartışmayı sen başlat. Konu: {topic}")
                try:
                    ans = await _ask_consultant(who, prompt, {"claude_model": claude_model}, system=claude_sys)
                except (asyncio.CancelledError, GeneratorExit):
                    raise
                except Exception as e:
                    msg["error"] = str(e)
                    keep(msg)
                    yield {"t": "error", "error": str(e)}
                    return
                total_cost += ans.get("cost_usd") or 0
                msg.update(content=ans["text"], claude_model=ans["model"], cost_usd=ans["cost_usd"], seconds=ans["seconds"])
                keep(msg)
                yield {"t": "c", "d": ans["text"]}
                yield {"t": "done", "stats": {"seconds": ans["seconds"], "cost_usd": ans["cost_usd"], "model": ans["model"]}}
    yield {"t": "end", "cost_usd": round(total_cost, 4)}


async def ask_once(prompt, target, system="", settings=None, chat_id=None):
    """A question from Claude (the MCP tool) to a local model, saved like any other chat (the prompt's author is
    "claude"). chat_id continues an earlier one. Returns {"chat_id", "answer", "reasoning", "model", "pc", "stats"}."""
    cid = chat_id or create("Claude → " + re.sub(r"\s+", " ", prompt).strip()[:60],
                            {"system": system} if system else None)["id"]

    def add_prompt(conv):
        if system:
            conv["settings"]["system"] = system
        conv["messages"].append({"id": _new_id(), "role": "user", "author": "claude", "content": prompt,
                                 "ts": time.time(), "via": "mcp"})
    conv = _mutate(cid, add_prompt)
    model = _model_of(target.get("model_id"))
    # here Claude is the one asking: the local model sees its messages as plain user turns
    view = [{**m, "author": "user"} if m.get("author") == "claude" else m for m in conv["messages"]]
    msgs = local_view(view, conv["settings"].get("system") or "")
    reply = {"id": _new_id(), "role": "assistant", "author": "local", "content": "", "reasoning": "",
             "model": target.get("model_id"), "model_name": (model or {}).get("name") or target.get("model_id"),
             "pc": target.get("pc"), "thinking": (settings or {}).get("thinking"), "ts": time.time()}
    try:
        async for ev in complete(msgs, target.get("pc"), target.get("port"), model, settings or {}, client="mcp",
                                 conv=_conv(conv["id"])):
            if ev["t"] == "r":
                reply["reasoning"] += ev["d"]
            elif ev["t"] == "c":
                reply["content"] += ev["d"]
            elif ev["t"] == "done":
                reply["stats"] = ev["stats"]
    except Exception as e:
        reply["error"] = str(e)
        raise
    finally:
        _append(cid, reply)
    return {"chat_id": conv["id"], "answer": reply["content"], "reasoning": reply.get("reasoning", ""),
            "model": reply["model_name"], "pc": reply["pc"], "stats": reply.get("stats")}


# ---- day summaries for the shared memory -----------------------------------------------------------

_STARTED = time.time()
DAY_IDLE = int(os.environ.get("IKIZ_HAFIZA_BOSTA_SN") or 30 * 60)  # a chat idle this long counts as finished


def _day_summary(conv, since):
    """A short, model-free summary of a chat's new part: its title, what the user asked, how it ended."""
    new = [m for m in conv["messages"] if m.get("ts", 0) > since]
    asks = [m["content"] for m in new if m["role"] == "user" and m.get("content")]
    if not asks:
        return ""
    last = next((m["content"] for m in reversed(new) if m.get("author") in ("local", "claude") and m.get("content")), "")
    first = re.sub(r"\s+", " ", asks[0]).strip()
    end = re.split(r"(?<=[.!?])\s", re.sub(r"\s+", " ", last).strip())[0] if last else ""
    model = next((m.get("model_name") for m in reversed(new) if m.get("model_name")), "")
    out = f"Sohbet: {conv['title'].rstrip(' .?!')}" + (f" ({model})" if model else "") + f". {len(asks)} mesaj."
    out += f"\n- İlk istek: {first[:200]}{'…' if len(first) > 200 else ''}"
    if end and not conv.get("okuma_lekeli"):  # an answer built from mail/messages stays out of the memory
        out += f"\n- Son cevap: {end[:200]}{'…' if len(end) > 200 else ''}"
    return out


async def summarize_idle():
    """Writes a day-log line (Gunluk/<date>) for every chat of this PC that went quiet with something new in it.
    Runs from the agent every few minutes; the panel's switch (sohbet → yaz) turns it off."""
    from . import hafiza
    if not hafiza.client_on("sohbet", "yaz"):
        return 0
    # what was summarized up to when, kept beside the chats (writing it into a chat would move it up the list)
    marks_path = CHAT_DIR / "hafiza-gunluk.json"
    try:
        marks = json.loads(marks_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marks = None
    chats = await asyncio.to_thread(list_chats)
    if marks is None:  # first run: chats last touched before this agent started are not summarized
        marks = {c["id"]: c["updated"] for c in chats if c["updated"] < _STARTED}
    n = 0
    for c in chats:
        done = marks.get(c["id"], 0)
        if time.time() - c["updated"] < DAY_IDLE or c["updated"] <= done:
            continue
        try:
            conv = await asyncio.to_thread(get, c["id"])
        except (OSError, ValueError):
            continue
        msgs = conv["messages"]
        if msgs and msgs[-1]["role"] == "user" and time.time() - c["updated"] < 6 * DAY_IDLE:
            continue  # an answer is still on its way (a slow model): summarize the whole exchange later
        text = _day_summary(conv, done)
        if text:
            r = await hafiza.log_day(text, {"istemci": "sohbet", "pc": CFG["name"], "sohbet": conv["id"]})
            if r is None:  # vault unreachable: try again next round
                continue
            n += 1
        marks[c["id"]] = conv["updated"]
    CHAT_DIR.mkdir(parents=True, exist_ok=True)
    marks_path.write_text(json.dumps(marks), encoding="utf-8")
    return n
