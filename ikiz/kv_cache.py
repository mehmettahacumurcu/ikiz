"""Conversations' KV caches on disk (llama-server slot save / restore), so a conversation is not read from the start
again after switching between conversations, after "Devam et" or after the model was restarted.

Every chat request that passes this PC's LLM proxy (llm_proxy) goes through before() / after():
- before(): which conversation is this? The panel names it (x-ikiz-conv header: "<chat PC>-<chat id>"); a harness
  does not, so its key is a hash of the conversation's start (system prompt, tools, first user message). If the slot
  holds another conversation and this one has a saved cache whose signature matches the running server, the cache is
  restored into the slot first (POST /slots/0?action=restore); llama-server then reuses the longest common token
  prefix and reads only what is new. A cache with another signature is deleted and the request is read normally
  ("mismatch": the caller shows a short note).
- after(): the slot is "primed" with the conversation as the next request will start: the chat template is applied
  to the messages + the reply + a placeholder next message, the common start of two such renders (cut back to the end
  of the reply's turn) is evaluated with n_predict 0. Then the slot holds exactly a prefix of the next request (no
  reasoning tokens, no template variation), which also lets models whose memory cannot be rolled back (hybrid /
  recurrent layers, sliding windows) reuse it. The slot is saved when nothing else came for a while
  (SAVE_DELAY), before another conversation's cache is restored when the copy on disk lags behind, and when the
  model is stopped.

The signature ties a cache file to what produced it: model id and file (name, size, catalog sha256), quant, LoRA
files, context size, KV cache types and other KV-shaping flags, and the llama.cpp build. Files live in kv-cache/
(next to logs/; KV_DIR / IKIZ_KV_DIR override): <key>.bin written by llama-server, <key>.json our sidecar. Space:
at most cap_gb in total (default 20 GB) and at least MIN_FREE_GB left on that drive; the least recently used go first.
llama-server keeps recently used prompts in RAM itself (--cache-ram): a conversation this server process already had
is left to that (faster than the disk); the disk copy is restored for conversations it has not seen, i.e. after the
model was restarted, or always when a profile turns the RAM cache off (cache-ram 0, e.g. PC2's Inkling profiles).
Conversations with images are not saved or restored (their slot holds image embeddings a text prime cannot rebuild,
and the file would carry the pixels); they run on llama-server's own in-memory cache.
Correctness never depends on the key: a restored cache that is not this conversation's only costs time, because
llama-server compares tokens and recomputes whatever differs.
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import httpx

from . import llm
from .config import CFG, ROOT, save as save_cfg

KV_DIR = Path(os.environ.get("IKIZ_KV_DIR") or ROOT / "kv-cache")  # env override: test instances
DEFAULT_CAP_GB = 20
MIN_FREE_GB = 10
# Writing a slot blocks the model (a 32k-token Qwen3.6 conversation with its context checkpoints: ~1.5 GB, ~7 s), so
# it is not done right after every answer, when the user may already be typing: the slot is written after SAVE_DELAY
# quiet seconds, before the model stops, and before another conversation is restored if the copy on disk lags behind
# by more than STALE_TOKENS. An older copy still helps: llama-server reuses it as a prefix and reads only the rest.
SAVE_DELAY = 30.0
# A cold 28k-token prefix takes ~24 minutes on PC2. Keep connection
# deadlines short but allow slow non-streaming prefill to finish.
MIN_PREFILL_SECONDS = 1800
MAX_PREFILL_SECONDS = 86400


class PrefillTimeout(RuntimeError):
    """A prefill may still be running; do not submit the same prompt again."""


class CacheBusy(RuntimeError):
    """The single slot is occupied."""


def prefill_timeout(prompt):
    seconds = max(MIN_PREFILL_SECONDS, min(MAX_PREFILL_SECONDS,
                  len(prompt.encode("utf-8")) / 15 + 120))
    return httpx.Timeout(30, read=seconds, write=60, pool=30)

STALE_TOKENS = 2048
NO_REUSE_MIN = 2000  # a prime this long that is read from the start means the server cannot reuse its cache
SLOT = 0  # ikiz starts llama-server with --parallel 1
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{3,80}$")
# server flags that change the layout or meaning of the saved KV state
KV_FLAGS = ("cache-type-k", "cache-type-v", "flash-attn", "swa-full", "kv-unified", "parallel", "rope-scaling",
            "rope-freq-base", "rope-freq-scale", "yarn-orig-ctx", "override-kv", "chat-template-kwargs")
PLACEHOLDER = ("Ayer", "Byer")  # differ in the first character: the common prefix ends where the message starts

_lock = None  # asyncio.Lock, made on first use (inside the agent's event loop)
_slot = {"pid": None, "key": None, "dirty": False, "save": None, "tokens": None, "seen": set(), "saving": False,
         "held": None}  # held: time a request took the lock (None while a prime / save holds it)
_sig = {"pid": None, "sig": None, "info": None}
_disk_lock = threading.RLock()  # clear() holds it while enforce_limits() takes it again


def kv_dir():
    return KV_DIR


def settings():
    s = CFG["llm"].get("kv_cache") or {}
    return {"on": s.get("on", True) is not False, "cap_gb": float(s.get("cap_gb") or DEFAULT_CAP_GB)}


def update_settings(body):
    s = settings()
    if "on" in body:
        s["on"] = bool(body["on"])
    if body.get("cap_gb") is not None:
        cap = float(body["cap_gb"])
        if not 1 <= cap <= 2000:
            raise ValueError("Sınır 1 ile 2000 GB arasında olmalı")
        s["cap_gb"] = cap
    CFG["llm"]["kv_cache"] = s
    save_cfg(CFG)
    threading.Thread(target=enforce_limits, daemon=True).start()
    return status()


def server_args():
    """Flags for a llama-server ikiz starts: where slots may be saved (only when the feature is on)."""
    if not settings()["on"]:
        return []
    KV_DIR.mkdir(parents=True, exist_ok=True)
    return ["--slot-save-path", str(KV_DIR)]


# ---- what the running server is -------------------------------------------------------

def _opts(args):
    out, i = {}, 0
    while i < len(args):
        a = args[i]
        if a.startswith("--") or a in ("-m", "-c"):
            nxt = args[i + 1] if i + 1 < len(args) else None
            if nxt is not None and not (nxt.startswith("--") and len(nxt) > 2):
                out.setdefault(a.lstrip("-"), []).append(nxt)
                i += 2
                continue
            out.setdefault(a.lstrip("-"), []).append(True)
        i += 1
    return out


def _server():
    e = llm.procs.get("server") or {}
    if not e or not llm._alive("server"):
        return None
    return e


def active():
    """The running server can save slots (started by ikiz with --slot-save-path, one slot) and the feature is on."""
    e = _server()
    if not e or not settings()["on"]:
        return False
    if _slot.get("no_reuse") == e["pid"]:
        return False  # this server re-reads whole prompts anyway (see _prime_then_release)
    o = _opts(e.get("args") or [])
    return bool(o.get("slot-save-path")) and str((o.get("parallel") or ["1"])[-1]) == "1"


def ram_cache():
    """llama-server keeps recent prompts' states in RAM itself (--cache-ram, on unless a profile sets 0): switching
    between conversations of this server process is then served from RAM, faster than from disk."""
    e = _server()
    v = (_opts(e.get("args") or []).get("cache-ram") or [None])[-1] if e else "0"
    return v is None or str(v) != "0"


def signature():
    """-> (hash, readable dict) of everything a saved cache must match; cached per server process."""
    e = _server()
    if not e:
        return None, None
    if _sig["pid"] == e["pid"]:
        return _sig["sig"], _sig["info"]
    o = _opts(e.get("args") or [])
    path = (o.get("m") or [""])[-1]
    try:
        m = llm.find_model(e.get("model_id") or "")
    except LookupError:
        m = {}
    files = []
    for p in [path] + [x for x in o.get("lora") or [] if isinstance(x, str)]:
        name = Path(p).name
        cat = next((f for f in m.get("files") or [] if llm._local_name(f).lower() == name.lower()), {})
        try:
            st = os.stat(p)
            size, mtime = st.st_size, int(st.st_mtime)
        except OSError:
            size, mtime = None, None
        # a catalog file is identified by its sha256; a custom file by name, size and time
        files.append({"name": name, "size": size, "sha256": cat.get("sha256"),
                      **({} if cat.get("sha256") else {"mtime": mtime})})
    info = {"model": e.get("model_id"), "quant": m.get("quant"), "files": files,
            "ctx": e.get("ctx") or (o.get("c") or [None])[-1],
            "engine": llm.engine_version(e.get("engine") or llm.ENGINE),
            "kv": {k: o[k][-1] for k in KV_FLAGS if k in o}}
    sig = hashlib.sha256(json.dumps(info, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
    _sig.update(pid=e["pid"], sig=sig, info=info)
    return sig, info


# ---- which conversation a request belongs to ------------------------------------------

def _clean(s):
    return re.sub(r"[^A-Za-z0-9_-]", "_", s or "")[:72]


def conv_key(req, header=None):
    if header:
        k = "c-" + _clean(header)
        return k if KEY_RE.match(k) else None
    msgs = req.get("messages") or []
    head = []
    for m in msgs:
        head.append({"role": m.get("role"), "content": m.get("content")})
        if m.get("role") == "user":
            break
    if not head:
        return None
    tools = sorted(((t.get("function") or t).get("name") or "") for t in req.get("tools") or [])
    h = hashlib.sha256(json.dumps([head, tools], sort_keys=True, ensure_ascii=False, default=str).encode())
    return "h-" + h.hexdigest()[:24]


PREFIX_PARAMS = ("tools", "tool_choice", "parallel_tool_calls", "chat_template_kwargs", "reasoning_effort",
                 "chat_template", "add_generation_prompt", "continue_final_message", "response_format")


def prefix_key(req):
    """A chat harness' system prompt and tool list (everything before the first user message): "p-<hash>". A new
    harness session starts with the same ~25-35k tokens (opencode, Goose, Hermes); a saved copy of just that prefix
    makes its first answer start in seconds instead of minutes on a slow-prefill model."""
    head = []
    for m in req.get("messages") or []:
        if m.get("role") == "user":
            break
        head.append({"role": m.get("role"), "content": m.get("content")})
    if not head:
        return None
    other = {k: req[k] for k in PREFIX_PARAMS if k in req}
    h = hashlib.sha256(json.dumps([head, other], sort_keys=True, ensure_ascii=False, default=str).encode())
    return "p-" + h.hexdigest()[:24]


def has_images(req):
    for m in req.get("messages") or []:
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(x, dict) and x.get("type") in ("image_url", "input_image", "image")
                                       for x in c):
            return True
    return False


def panel_conv(chat_pc, cid):
    """The x-ikiz-conv value for a panel chat."""
    return f"{chat_pc}-{cid}"


# ---- files ------------------------------------------------------------------------------

def _bin(key):
    return KV_DIR / f"{key}.bin"


def _meta_path(key):
    return KV_DIR / f"{key}.json"


def _meta(key):
    try:
        return json.loads(_meta_path(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_meta(key, data):
    KV_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _meta_path(key).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _meta_path(key))


def _remove(key):
    for p in (_bin(key), _meta_path(key)):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def entries():
    out = []
    if not KV_DIR.is_dir():
        return out
    for b in KV_DIR.glob("*.bin"):
        key = b.stem
        try:
            size = b.stat().st_size
        except OSError:
            continue
        meta = _meta(key) or {}
        out.append({"key": key, "bytes": size, "used": meta.get("used") or b.stat().st_mtime,
                    "tokens": meta.get("tokens"), "client": meta.get("client"), "sig": meta.get("sig"),
                    "model": (meta.get("info") or {}).get("model")})
    return out


def _free_bytes():
    try:
        return shutil.disk_usage(KV_DIR if KV_DIR.exists() else KV_DIR.parent).free
    except OSError:
        return None


def enforce_limits(keep=None):
    """Deletes the least recently used caches until the total is under the cap and MIN_FREE_GB stay free."""
    with _disk_lock:
        cap = settings()["cap_gb"] * 1024 ** 3
        items = sorted(entries(), key=lambda x: x["used"])
        total = sum(x["bytes"] for x in items)
        removed = 0
        for x in items:
            free = _free_bytes()
            low = free is not None and free < MIN_FREE_GB * 1024 ** 3
            if total <= cap and not low:
                break
            if x["key"] == keep and total - x["bytes"] <= cap and not low and len(items) > 1:
                continue
            _remove(x["key"])
            total -= x["bytes"]
            removed += 1
        # leftovers: a sidecar without its file, a half-written temp
        for p in KV_DIR.glob("*.json") if KV_DIR.is_dir() else []:
            if not _bin(p.stem).exists():
                p.unlink(missing_ok=True)
        return removed


def status():
    items = entries()
    sig, info = signature()
    e = _server()
    return {"pc": CFG["name"], **settings(), "dir": str(KV_DIR), "count": len(items),
            "bytes": sum(x["bytes"] for x in items), "free_bytes": _free_bytes(), "min_free_gb": MIN_FREE_GB,
            "active": active(), "running": bool(e),
            "matching": sum(1 for x in items if sig and x["sig"] == sig),
            "slot": {"key": _slot["key"], "dirty": _slot["dirty"]} if e else None,
            "items": sorted(items, key=lambda x: -x["used"])[:50]}


def clear():
    if _slot["save"]:
        _slot["save"].cancel()
    _slot.update(dirty=False, save=None)
    with _disk_lock:
        for x in entries():
            _remove(x["key"])
        enforce_limits()
    return status()


def forget(key):
    """A chat was deleted: its cache goes too."""
    if not key or not KEY_RE.match(key):
        raise ValueError("Geçersiz önbellek anahtarı")
    if _slot["key"] == key:
        if _slot["save"]:
            _slot["save"].cancel()
        _slot.update(key=None, dirty=False, save=None)
    _remove(key)
    return {"ok": True}


# ---- talking to llama-server ------------------------------------------------------------

def _url():
    return f"http://127.0.0.1:{CFG['llm']['server_port']}"


def _hdr():
    return {"authorization": f"Bearer {llm.api_key()}"}


async def _post(client, path, body, timeout=120):
    r = await client.post(f"{_url()}{path}", json=body, headers=_hdr(), timeout=timeout)
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != 200:
        msg = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data.get("error")
        raise RuntimeError(f"{path}: {r.status_code} {msg or r.text[:200]}")
    return data


def _lk():
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


def _sync_pid():
    e = _server()
    pid = e["pid"] if e else None
    if _slot["pid"] != pid:  # another server process: the slot is empty
        if _slot["save"]:
            _slot["save"].cancel()
        _slot.update(pid=pid, key=None, dirty=False, save=None, tokens=None, seen=set())


async def _save_now(client, client_name=None):
    """Writes the slot (holding _slot["key"]) to disk; caller holds the lock."""
    key = _slot["key"]
    if not key or not _slot["dirty"]:
        return None
    sig, info = signature()
    free = _free_bytes()
    if free is not None and free < (MIN_FREE_GB + 1) * 1024 ** 3:
        await asyncio.to_thread(enforce_limits)
        free = _free_bytes()
        if free is not None and free < (MIN_FREE_GB + 1) * 1024 ** 3:
            _slot["dirty"] = False
            return {"skipped": "disk"}
    t0 = time.time()
    _slot["saving"] = True
    try:
        data = await _post(client, f"/slots/{SLOT}?action=save", {"filename": _bin(key).name}, timeout=300)
    finally:
        _slot["saving"] = False
    _slot["dirty"] = False
    old = _meta(key) or {}
    meta = {"key": key, "sig": sig, "info": info, "tokens": data.get("n_saved"), "bytes": data.get("n_written"),
            "created": old.get("created") or time.time(), "used": time.time(),
            "client": client_name or old.get("client"), "save_ms": round((time.time() - t0) * 1000)}
    await asyncio.to_thread(_write_meta, key, meta)
    await asyncio.to_thread(enforce_limits, key)
    return meta


async def _delayed_save(client_name):
    try:
        await asyncio.sleep(SAVE_DELAY)
        async with _lk():
            _sync_pid()
            if not active():
                return
            async with httpx.AsyncClient() as c:
                await _save_now(c, client_name)
    except asyncio.CancelledError:
        pass
    except (httpx.HTTPError, RuntimeError, OSError) as e:
        _slot["dirty"] = False
        from .events import bus
        bus.emit("llm", "Sohbet önbelleği kaydedilemedi", str(e)[:300], "warn")


async def _save_prefix(client, wp, client_name):
    """Reads a harness' system prompt + tools into the slot (the start of the request about to run) and writes that as
    wp["key"]. Caller holds the lock."""
    req = wp["req"]
    head = []
    for m in req.get("messages") or []:
        if m.get("role") == "user":
            break
        head.append(m)
    base = {k: v for k, v in req.items() if k not in ("messages", "stream", "stream_options", "max_tokens", "n_predict",
                                                      "temperature", "top_p", "top_k", "min_p", "presence_penalty",
                                                      "repeat_penalty", "seed")}
    renders = []
    for ph in PLACEHOLDER:
        body = {**base, "messages": head + [{"role": "user", "content": ph}]}
        renders.append((await _post(client, "/apply-template", body, timeout=60)).get("prompt") or "")
    # A placeholder is not necessarily rendered like the actual user message.
    actual = (await _post(client, "/apply-template", {**base, "messages": req["messages"]},
                          timeout=60)).get("prompt") or ""
    prefix = cut_turn(common_prefix(common_prefix(*renders), actual))
    if len(prefix) < 2000:  # a short system prompt is read quickly anyway
        return None
    started = time.monotonic()
    try:
        r = await _post(client, "/completion",
                        {"prompt": prefix, "n_predict": 0, "cache_prompt": True, "id_slot": SLOT},
                        timeout=prefill_timeout(prefix))
    except httpx.TimeoutException as exc:
        raise PrefillTimeout("Sistem promptu hazırlanırken zaman aşımı; model durumunu kontrol edip yeniden dene") from exc
    tokens = r.get("tokens_evaluated") or (r.get("timings") or {}).get("prompt_n")
    _slot.update(key=wp["key"], dirty=True, tokens=tokens)
    elapsed = round((time.monotonic() - started) * 1000)
    try:
        meta = await _save_now(client, client_name)
    except (httpx.HTTPError, RuntimeError, OSError):
        meta = None  # prefill succeeded, even if disk write did not
    return {"tokens": tokens, "prefill_ms": elapsed,
            "saved": bool(meta and not meta.get("skipped"))}


def flush_sync(timeout=120):
    """Before the model is stopped: write a pending slot now (called from a worker thread or sync code)."""
    end = time.time() + timeout
    while _slot["saving"] and time.time() < end:  # the idle save is writing it right now: let it finish
        time.sleep(0.2)
    if not (_slot["dirty"] and _slot["key"] and active()):
        return None
    if _slot["save"]:
        _slot["save"].cancel()
    key = _slot["key"]
    sig, info = signature()
    try:
        r = httpx.post(f"{_url()}/slots/{SLOT}?action=save", json={"filename": _bin(key).name}, headers=_hdr(),
                       timeout=timeout)
        data = r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        data = None
    _slot["dirty"] = False
    if not data:
        return None
    old = _meta(key) or {}
    _write_meta(key, {"key": key, "sig": sig, "info": info, "tokens": data.get("n_saved"),
                      "bytes": data.get("n_written"), "created": old.get("created") or time.time(),
                      "used": time.time(), "client": old.get("client")})
    enforce_limits(key)
    return data


class Ticket:
    __slots__ = ("key", "state", "restore_ms", "tokens", "req", "client", "held", "prefill_ms")

    def __init__(self):
        self.key = self.state = self.req = self.client = None
        self.restore_ms = self.tokens = self.prefill_ms = None
        self.held = False

    def header(self):
        if not self.state:
            return {}
        h = {"x-ikiz-kv": self.state}
        if self.restore_ms is not None:
            h["x-ikiz-kv-ms"] = str(self.restore_ms)
        if self.tokens is not None:
            h["x-ikiz-kv-tokens"] = str(self.tokens)
        if self.prefill_ms is not None:
            h["x-ikiz-kv-prefill-ms"] = str(self.prefill_ms)
        return h


async def before(req, conv_header, client_name):
    """Called by the proxy before a chat request is passed on. Returns a Ticket; the caller must call after()."""
    t = await _before(req, conv_header, client_name)
    if t.held:
        _slot["held"] = time.time()  # from here on the request is llama-server's (see _acquire)
    return t


async def _before(req, conv_header, client_name):
    t = Ticket()
    t.req, t.client = req, client_name
    if not active():
        return t
    if not await _acquire():
        raise CacheBusy("Modelin tek inference slotu meşgul; yeniden dene")
    _slot["held"] = None
    t.held = True
    try:
        return await _prepare(t, req, conv_header, client_name)
    except BaseException:
        _slot.update(key=None, dirty=False, held=None)
        t.held = False
        _lk().release()
        raise


async def _prepare(t, req, conv_header, client_name):
    _sync_pid()
    if _slot["save"]:
        _slot["save"].cancel()
        _slot["save"] = None
    key = conv_key(req, conv_header) if req.get("messages") else None
    if key and has_images(req):
        # a slot holding image embeddings is not written to or read from disk (a prime with a text prompt cannot
        # rebuild it, and a file would carry the pixels): llama-server's own in-memory cache still serves it
        key = None
    t.key = key
    if not key:
        t.state = "none"
        return t
    if _slot["key"] == key:
        t.state = "memory"
        return t
    try:
        async with httpx.AsyncClient() as c:
            if _slot["dirty"] and _lags(_slot["key"]):
                # the conversation leaving the slot has no copy on disk yet, or one far behind: write it now (once),
                # or a model restart would make it be read from the start (llama-server's RAM cache is lost then)
                try:
                    await _save_now(c)
                except (httpx.HTTPError, RuntimeError, OSError):
                    pass  # only that copy is missing; this request goes on
            _slot["dirty"] = False
            if key in _slot["seen"] and ram_cache():
                # this server process had the conversation already: llama-server's RAM cache has it (faster than
                # the disk)
                _slot.update(key=key, dirty=False)
                t.state = "memory"
                return t
            meta = _meta(key)
            if _bin(key).exists() and (not meta or meta.get("sig") != signature()[0]):
                await asyncio.to_thread(_remove, key)
                meta = None
                t.state = "mismatch"
            if not _bin(key).exists():
                t.state = t.state or "none"
                pk = prefix_key(req) if key.startswith("h-") else None
                pmeta = _meta(pk) if pk else None
                if pk and _bin(pk).exists() and pmeta and pmeta.get("sig") == signature()[0]:
                    # a new session of a harness seen before: its system prompt + tools come from disk, llama-server
                    # reads only the new messages
                    t0 = time.time()
                    data = await _post(c, f"/slots/{SLOT}?action=restore", {"filename": _bin(pk).name}, timeout=300)
                    t.restore_ms = round((time.time() - t0) * 1000)
                    t.tokens = data.get("n_restored")
                    t.state = "prefix"
                    pmeta["used"] = time.time()
                    await asyncio.to_thread(_write_meta, pk, pmeta)
                elif pk:
                    # the first session of this harness (or model): read the prefix on its own and keep a copy; the
                    # request then goes on from it. These tokens are read for this request anyway; only the copy
                    # (a few seconds) is extra, and the slot is never cut back afterwards.
                    try:
                        result = await _save_prefix(c, {"key": pk, "req": req}, client_name)
                        if result:
                            t.state = "prefix_built" if result["saved"] else "prefix_warm"
                            t.tokens = result["tokens"]
                            t.prefill_ms = result["prefill_ms"]
                    except PrefillTimeout:
                        raise
                    except (httpx.HTTPError, RuntimeError, OSError, KeyError, TypeError):
                        pass  # no copy this time; the request is read normally
            else:
                t0 = time.time()
                data = await _post(c, f"/slots/{SLOT}?action=restore", {"filename": _bin(key).name}, timeout=300)
                t.restore_ms = round((time.time() - t0) * 1000)
                t.tokens = data.get("n_restored")
                t.state = "restored"
                meta["used"] = time.time()
                await asyncio.to_thread(_write_meta, key, meta)
    except PrefillTimeout:
        raise
    except (httpx.HTTPError, RuntimeError, OSError):
        await asyncio.to_thread(_remove, key)
        t.state = "mismatch"
    _slot.update(key=key, dirty=False)
    _slot["seen"].add(key)
    return t


async def _slot_idle():
    try:
        async with httpx.AsyncClient() as c:
            r = await c.get(f"{_url()}/slots", headers=_hdr(), timeout=3)
        return not any(x.get("is_processing") for x in r.json())
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return False


async def _acquire(limit=900):
    """Do not bypass or steal the single-slot lock on a queue timeout."""
    try:
        await asyncio.wait_for(_lk().acquire(), timeout=limit)
        return True
    except asyncio.TimeoutError:
        return False


def _lags(key):
    """Is the slot (holding `key`) far enough ahead of the copy on disk to be worth the time of writing it?"""
    meta = _meta(key)
    if not meta or not _bin(key).exists() or meta.get("sig") != signature()[0]:
        return True
    now, saved = _slot.get("tokens"), meta.get("tokens") or 0
    return now is None or now - saved > max(STALE_TOKENS, saved // 10)


def after(t, acc, status):
    """Called (synchronously, also on cancellation) when the answer has passed through. Primes and schedules the
    save in the background; releases the lock when that is done."""
    if not t.held:
        return
    _slot["held"] = None
    if status != 200 or not t.key:
        _slot.update(key=None, dirty=False)  # an error or a request without messages: slot contents unknown
        _lk().release()
        return
    if acc is None or acc.finish in (None, "error"):
        # stopped half way: the slot holds the prompt and part of a reply; keep that, no priming
        _slot.update(key=t.key, dirty=True)
        _slot["save"] = asyncio.get_running_loop().create_task(_delayed_save(t.client))
        _lk().release()
        return
    asyncio.get_running_loop().create_task(_prime_then_release(t, acc))


def _assistant_msg(acc):
    msg = {"role": "assistant", "content": "".join(acc.content)}
    if acc.calls:
        msg["tool_calls"] = [{"id": c.get("id") or f"call_{i}", "type": "function",
                              "function": {"name": c.get("name") or "", "arguments": c.get("arguments") or "{}"}}
                             for i, c in enumerate(acc.calls[k] for k in sorted(acc.calls))]
    return msg


def _next_msg(asst, text):
    if asst.get("tool_calls"):
        return {"role": "tool", "tool_call_id": asst["tool_calls"][0]["id"], "content": text}
    return {"role": "user", "content": text}


def common_prefix(a, b):
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return a[:i]


def cut_turn(prefix):
    """Ends the prefix where the reply's turn ends: the next message's role header (the last line) is dropped, so the
    token boundary is a special token / newline, never inside text the tokenizer could merge."""
    if not prefix.endswith("\n"):
        return prefix
    body = prefix.rstrip("\n")
    i = body.rfind("\n")
    if i < 0 or len(prefix) - (i + 1) > 64:
        return prefix
    return prefix[:i + 1]


async def _prime_then_release(t, acc):
    try:
        req = t.req
        asst = _assistant_msg(acc)
        # every parameter that can change the rendered prompt (a top-level reasoning_effort does on some builds)
        base = {k: v for k, v in req.items() if k not in ("messages", "stream", "stream_options", "max_tokens",
                                                          "n_predict", "temperature", "top_p", "top_k", "min_p",
                                                          "presence_penalty", "repeat_penalty", "seed")}
        async with httpx.AsyncClient() as c:
            renders = []
            for ph in PLACEHOLDER:
                body = {**base, "messages": list(req["messages"]) + [asst, _next_msg(asst, ph)]}
                renders.append((await _post(c, "/apply-template", body, timeout=60)).get("prompt") or "")
            prefix = cut_turn(common_prefix(*renders))
            if len(prefix) > 16:
                r = await _post(c, "/completion", {"prompt": prefix, "n_predict": 0, "cache_prompt": True,
                                                   "id_slot": SLOT}, timeout=prefill_timeout(prefix))
                _slot["tokens"] = r.get("tokens_evaluated") or (r.get("timings") or {}).get("prompt_n")
                done = (r.get("timings") or {}).get("prompt_n") or 0
                if (_slot["tokens"] or 0) >= NO_REUSE_MIN and done >= 0.9 * _slot["tokens"]:
                    # the slot held this very conversation, yet the server read it all again: its memory cannot be
                    # reused (llama-inkling's Inkling does this). Priming and saving would only double the work.
                    _slot.update(no_reuse=_slot["pid"], key=None, dirty=False)
                    from .events import bus
                    bus.emit("llm", "Sohbet önbelleği bu modelde kapalı",
                             "Model önceki konuşmayı yeniden kullanamıyor; her mesajda baştan okuyor.", "warn")
                    return
        _slot.update(key=t.key, dirty=True)
    except httpx.TimeoutException:
        _slot.update(key=None, dirty=False, tokens=None)
    except (httpx.HTTPError, RuntimeError, OSError, KeyError, TypeError):
        # the slot still holds this conversation (prompt + reply): save that
        _slot.update(key=t.key, dirty=True, tokens=None)
    finally:
        if _slot["dirty"]:
            _slot["save"] = asyncio.get_running_loop().create_task(_delayed_save(t.client))
        _lk().release()
