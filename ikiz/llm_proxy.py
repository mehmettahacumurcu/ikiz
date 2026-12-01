"""A thin pass-through in front of this PC's llama-server, plus live speed figures.

Chat apps (harnesses), the panel chat and the MCP tools reach the model through this agent:
    http://<agent>/llm/<client>/v1/...   ->   http://127.0.0.1:<server_port>/v1/...
<client> names the caller ("goose@PC1", "panel@PC2"...). The path is outside /api, so the ikiz token is not asked for;
the caller sends the llama-server API key instead (the same one llama-server checks), and it is passed on unchanged.
Streams are passed through as they come.

What the proxy adds:
- timings of each answer (prompt/generation speed, token counts) kept in memory for the live view, always;
- the full request and answer (system prompt, tools, messages, reply) written to logs/llm-requests/ when the request
  log is switched on (per running model, off by default). Secrets (ikiz token, API key) are masked; the newest
  MAX_FILES requests / MAX_BYTES are kept.

live() samples llama-server's /slots only when asked (the panel asks about once a second while it is open).
"""
import asyncio
import json
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import kv_cache, llm
from .config import CFG, LOG_DIR

router = APIRouter()
REQ_DIR = LOG_DIR / "llm-requests"
MAX_FILES = 200
MAX_BYTES = 60 * 1024 * 1024
CLIENT_RE = re.compile(r"^[\w.@-]{1,48}$")
LOGGED_PATHS = ("chat/completions", "completions")

_client = None
recent = deque(maxlen=60)  # timings of the latest answers (all clients)
inflight = {}  # request id -> {"client", "t", "path"}
_index = None  # summaries of the logged requests, oldest first
_index_lock = threading.Lock()


def _http():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(15, read=None, write=60))
    return _client


def _upstream():
    return f"http://127.0.0.1:{CFG['llm']['server_port']}"


def log_on():
    return bool((llm.procs.get("server") or {}).get("log_requests")) and llm._alive("server")


def set_log(on):
    e = llm.procs.get("server")
    if not e or not llm._alive("server"):
        raise RuntimeError("Bu PC'de çalışan model yok")
    e["log_requests"] = bool(on)
    llm._save_state()
    return {"log": bool(on)}


# ---- where callers send their requests ------------------------------------------

_probe_cache = {}


def _agent_url(pc):
    if not pc or pc.lower() == CFG["name"].lower():
        return f"http://127.0.0.1:{CFG['port']}"
    from .config import peer_by_name
    return peer_by_name(pc)["url"].rstrip("/")


def base_url(pc, port, client):
    """Base URL (append /v1/...) for talking to the model on `pc`: through that PC's agent when it has this proxy,
    else llama-server directly (an older agent)."""
    from .llm_chat import server_url
    client = re.sub(r"[^\w.@-]", "_", client)[:48]
    try:
        agent = _agent_url(pc)
    except KeyError:
        return server_url(pc, port)
    hit = _probe_cache.get(agent)
    # a "no" is kept briefly: a harness opened during a slow moment would otherwise bypass the proxy for good
    if not hit or time.time() - hit[1] > (60 if hit[0] else 10):
        ok = False
        for wait in (4, 8):
            try:
                r = httpx.get(f"{agent}/llm/probe/health", timeout=wait)
                ok = r.headers.get("x-ikiz-proxy") == "1"
                break  # an answer without the header: an older agent, no point asking again
            except httpx.HTTPError:
                continue
        hit = _probe_cache[agent] = (ok, time.time())
    return f"{agent}/llm/{client}" if hit[0] else server_url(pc, port)


async def abase_url(pc, port, client):
    return await asyncio.to_thread(base_url, pc, port, client)


# ---- the proxy -------------------------------------------------------------------

def _authorized(request):
    got = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    return bool(got) and secrets.compare_digest(got.encode(), llm.api_key().encode())


@router.get("/llm/{client}/health")
async def health(client: str):
    """llama-server's public /health; the header tells callers this agent has the proxy."""
    try:
        r = await _http().get(f"{_upstream()}/health", timeout=3)
        return Response(r.content, r.status_code, media_type="application/json", headers={"x-ikiz-proxy": "1"})
    except httpx.HTTPError:
        return JSONResponse({"error": "model sunucusu çalışmıyor"}, 503, headers={"x-ikiz-proxy": "1"})


@router.post("/llm/{client}/kv/forget")
async def kv_forget(client: str, request: Request):
    """A chat on another PC was deleted: drop its KV cache here (key = kv_cache.conv_key of its x-ikiz-conv)."""
    if not _authorized(request):
        return JSONResponse({"error": "Yetkisiz"}, 401)
    try:
        body = await request.json()
        return kv_cache.forget(kv_cache.conv_key({}, body.get("conv")))
    except (ValueError, AttributeError) as e:
        return JSONResponse({"error": str(e)}, 400)


@router.api_route("/llm/{client}/v1/{path:path}", methods=["GET", "POST"])
async def proxy(client: str, path: str, request: Request):
    if not CLIENT_RE.match(client):
        return JSONResponse({"error": "geçersiz istemci adı"}, 400)
    if not _authorized(request):
        return JSONResponse({"error": {"message": "Yetkisiz: API anahtarı yanlış", "type": "authentication_error"}}, 401)
    url = f"{_upstream()}/v1/{path}"
    if request.url.query:
        url += "?" + request.url.query
    headers = {"authorization": f"Bearer {llm.api_key()}"}
    if request.headers.get("content-type"):
        headers["content-type"] = request.headers["content-type"]
    body = await request.body()
    req = None
    if request.method == "POST" and path.rstrip("/").endswith(LOGGED_PATHS):
        try:
            req = json.loads(body)
        except ValueError:
            req = None
    rid = secrets.token_hex(5)
    meta = {"id": rid, "client": client, "path": path, "t": time.time()}
    ticket = None
    if isinstance(req, dict):
        inflight[rid] = {"client": client, "t": meta["t"], "path": path, "phase": "cache_prepare"}
        try:
            ticket = await kv_cache.before(req, request.headers.get("x-ikiz-conv"), client)
        except (kv_cache.CacheBusy, kv_cache.PrefillTimeout) as e:
            inflight.pop(rid, None)
            status = 503 if isinstance(e, kv_cache.CacheBusy) else 504
            return JSONResponse({"error": {"message": str(e), "type": "server_error"}}, status)
        except BaseException:
            inflight.pop(rid, None)
            raise
        meta["kv"] = ticket.header()
        inflight[rid]["phase"] = "upstream"
    try:
        up = await _http().send(_http().build_request(request.method, url, headers=headers, content=body), stream=True)
    except BaseException as e:
        inflight.pop(rid, None)
        if ticket:
            kv_cache.after(ticket, None, 502)
        if isinstance(e, httpx.HTTPError):
            return JSONResponse({"error": {"message": f"Model sunucusuna ulaşılamadı: {e}", "type": "server_error"}}, 502)
        raise
    passthru = {k: v for k, v in up.headers.items() if k.lower() in ("content-type", "cache-control")}
    if ticket:
        passthru.update(ticket.header())
    if not isinstance(req, dict):  # models list, control calls...: pass through untouched
        async def plain():
            try:
                async for chunk in up.aiter_raw():
                    yield chunk
            finally:
                await up.aclose()
        return StreamingResponse(plain(), up.status_code, headers=passthru)

    inflight[rid]["phase"] = "stream"
    acc = _Acc(bool(req.get("stream")))

    async def relay():
        try:
            async for chunk in up.aiter_raw():
                acc.feed(chunk)
                yield chunk
        finally:
            # record first: when the caller hangs up (some close right after [DONE]) this generator is cancelled, and
            # an await here would be cancelled too, skipping everything after it
            inflight.pop(rid, None)
            try:
                _finish(meta, req, acc, up.status_code)
            finally:
                try:
                    kv_cache.after(ticket, acc, up.status_code)
                finally:
                    await up.aclose()

    return StreamingResponse(relay(), up.status_code, headers=passthru)


class _Acc:
    """Collects the answer from the bytes passed through (SSE stream or one JSON body)."""

    def __init__(self, stream):
        self.stream, self.buf, self.raw = stream, b"", bytearray()
        self.content, self.reasoning, self.calls, self.finish = [], [], {}, None
        self.timings, self.usage, self.first = None, None, None

    def feed(self, chunk):
        if self.first is None:
            self.first = time.time()
        if not self.stream:
            if len(self.raw) < 8 * 1024 * 1024:
                self.raw += chunk
            return
        self.buf += chunk
        *lines, self.buf = self.buf.split(b"\n")
        for line in lines:
            line = line.strip()
            if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                try:
                    self._event(json.loads(line[5:]))
                except ValueError:
                    pass

    def _event(self, ev):
        self.timings = ev.get("timings") or self.timings
        self.usage = ev.get("usage") or self.usage
        for ch in ev.get("choices") or []:
            d = ch.get("delta") or ch.get("message") or {}
            if d.get("content"):
                self.content.append(d["content"])
            if d.get("reasoning_content"):
                self.reasoning.append(d["reasoning_content"])
            for i, tc in enumerate(d.get("tool_calls") or []):
                slot = self.calls.setdefault(tc.get("index", i), {"id": None, "name": "", "arguments": ""})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["name"] += fn.get("name") or ""
                args = fn.get("arguments") or ""
                slot["arguments"] += args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
            self.finish = ch.get("finish_reason") or self.finish

    def close(self):
        if not self.stream and self.raw:
            try:
                self._event(json.loads(bytes(self.raw)))
            except ValueError:
                pass


def _num(v, nd=1):
    return round(v, nd) if isinstance(v, (int, float)) else None


def _finish(meta, req, acc, status):
    acc.close()
    t = acc.timings or {}
    u = acc.usage or {}
    end = time.time()
    stats = {
        "kv_state": (meta.get("kv") or {}).get("x-ikiz-kv"),
        "kv_tokens": (meta.get("kv") or {}).get("x-ikiz-kv-tokens"),
        "kv_prefill_ms": (meta.get("kv") or {}).get("x-ikiz-kv-prefill-ms"),
        "kv_restore_ms": (meta.get("kv") or {}).get("x-ikiz-kv-ms"),
        "prompt_n": t.get("prompt_n") if t.get("prompt_n") is not None else u.get("prompt_tokens"),
        "cache_n": t.get("cache_n"),
        "predicted_n": t.get("predicted_n") if t.get("predicted_n") is not None else u.get("completion_tokens"),
        "pp_tps": _num(t.get("prompt_per_second")), "tg_tps": _num(t.get("predicted_per_second")),
        "prompt_ms": _num(t.get("prompt_ms"), 0), "predicted_ms": _num(t.get("predicted_ms"), 0),
        "ms": round((end - meta["t"]) * 1000), "status": status,
    }
    recent.append({"client": meta["client"], "t": end, "src": "proxy", **stats})
    if not log_on():
        return
    msgs = req.get("messages") or []
    system = "\n\n".join(_text(m.get("content")) for m in msgs if m.get("role") in ("system", "developer"))
    tools = [{"name": (x.get("function") or x).get("name"), "description": (x.get("function") or x).get("description"),
              "parameters": (x.get("function") or x).get("parameters")} for x in req.get("tools") or []]
    entry = {
        "id": f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(meta['t']))}-{meta['id']}", "t": meta["t"],
        "client": meta["client"], "path": meta["path"], "model": req.get("model"), "stream": bool(req.get("stream")),
        "system": system, "tools": tools,
        "messages": [m for m in msgs if m.get("role") not in ("system", "developer")],
        "params": {k: v for k, v in req.items() if k not in ("messages", "tools")},
        "response": {"content": "".join(acc.content), "reasoning": "".join(acc.reasoning),
                     "tool_calls": [acc.calls[k] for k in sorted(acc.calls)], "finish": acc.finish},
        "stats": stats,
    }
    try:
        _store(entry)
    except OSError:
        pass


def _text(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in c)
    return "" if c is None else str(c)


# ---- the request log on disk -------------------------------------------------------

def _secrets():
    out = {CFG.get("token"), llm.api_key()}
    out |= {p.get("token") for p in CFG.get("peers") or [] if isinstance(p, dict)}
    return [s for s in out if isinstance(s, str) and len(s) >= 8]


def _mask(text):
    for s in _secrets():
        text = text.replace(s, "***")
    return text


def _summary(e, size):
    st = e.get("stats") or {}
    return {"id": e["id"], "t": e["t"], "client": e["client"], "model": e.get("model"), "path": e.get("path"),
            "messages": len(e.get("messages") or []), "tools": len(e.get("tools") or []),
            "system_chars": len(e.get("system") or ""), "size": size,
            "reply": ((e.get("response") or {}).get("content") or "")[:120],
            "tool_calls": [c.get("name") for c in (e.get("response") or {}).get("tool_calls") or []],
            **{k: st.get(k) for k in ("prompt_n", "cache_n", "predicted_n", "pp_tps", "tg_tps", "ms", "status")}}


def _load_index():
    global _index
    if _index is None:
        _index = []
        for f in sorted(REQ_DIR.glob("*.json")) if REQ_DIR.is_dir() else []:
            try:
                _index.append(_summary(json.loads(f.read_text(encoding="utf-8")), f.stat().st_size))
            except (OSError, ValueError, KeyError):
                continue
    return _index


def _store(entry):
    text = _mask(json.dumps(entry, ensure_ascii=False))
    with _index_lock:
        idx = _load_index()  # before writing: a first load would read the new file too
        REQ_DIR.mkdir(parents=True, exist_ok=True)
        (REQ_DIR / f"{entry['id']}.json").write_text(text, encoding="utf-8")
        idx.append(_summary(json.loads(text), len(text.encode("utf-8"))))
        while len(idx) > MAX_FILES or (len(idx) > 1 and sum(x["size"] for x in idx) > MAX_BYTES):
            old = idx.pop(0)
            (REQ_DIR / f"{old['id']}.json").unlink(missing_ok=True)


def requests_list(limit=100):
    with _index_lock:
        idx = list(_load_index())
    return {"pc": CFG["name"], "log": log_on(), "count": len(idx), "bytes": sum(x["size"] for x in idx),
            "max_files": MAX_FILES, "max_mb": MAX_BYTES // (1024 * 1024), "items": idx[::-1][:limit]}


def request_get(rid):
    if not re.fullmatch(r"[\w-]{6,40}", rid or ""):
        raise ValueError("Geçersiz kayıt kimliği")
    f = REQ_DIR / f"{rid}.json"
    if not f.is_file():
        raise LookupError("Kayıt bulunamadı (silinmiş olabilir)")
    return json.loads(f.read_text(encoding="utf-8"))


def requests_clear():
    global _index
    with _index_lock:
        for f in REQ_DIR.glob("*.json") if REQ_DIR.is_dir() else []:
            f.unlink(missing_ok=True)
        _index = []
    return {"ok": True}


# ---- answers that did not pass through the proxy ---------------------------------------
# A harness may talk to llama-server directly (opened before its agent had this proxy, or pointed at the port by
# hand). llama-server still writes each answer's timings to its log; live() adds those it has not seen through the
# proxy, so "last answer" is right whoever asked.

_TIMING = re.compile(r"task (\d+) \|\s+(prompt eval|eval) time =\s*([\d.]+) ms /\s*(\d+) tokens"
                     r"[^\n]*?([\d.]+) tokens per second")
_log_seen = set()  # task ids already accounted for
_log_state = {"path": None}


def _log_answers():
    e = llm.procs.get("server") or {}
    path = e.get("log")
    if not path:
        return
    try:
        p = Path(path)
        size, mtime = p.stat().st_size, p.stat().st_mtime
        with open(p, "rb") as f:
            f.seek(max(0, size - 96 * 1024))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return
    tasks = {}
    for m in _TIMING.finditer(text):
        tasks.setdefault(int(m[1]), {})["p" if m[2] == "prompt eval" else "g"] = (float(m[3]), int(m[4]), float(m[5]))
    done = sorted(t for t, d in tasks.items() if "p" in d and "g" in d)
    if _log_state["path"] != path:  # first look at this server's log (agent start, new model): only its newest answer
        _log_state["path"] = path
        _log_seen.clear()
        _log_seen.update(done[:-1] if not recent else done)
    if inflight or time.time() - mtime < 3:
        return  # a proxied answer may be finishing: its log lines come just before its last chunk
    for t in done:
        if t in _log_seen:
            continue
        _log_seen.add(t)
        (pms, pn, pps), (gms, gn, gps) = tasks[t]["p"], tasks[t]["g"]
        if any(r.get("prompt_n") == pn and r.get("predicted_n") == gn for r in recent):
            continue  # came through the proxy
        recent.append({"client": None, "t": mtime, "src": "log", "prompt_n": pn, "cache_n": None,
                       "predicted_n": gn, "pp_tps": _num(pps), "tg_tps": _num(gps), "prompt_ms": _num(pms, 0),
                       "predicted_ms": _num(gms, 0), "ms": round(pms + gms), "status": 200})
    if len(_log_seen) > 5000:
        _log_seen.intersection_update(done)


# ---- live figures ----------------------------------------------------------------

_prev = {}  # slot id -> recent samples (time, task id, decoded, tokens in context)
RATE_WINDOW = 5.0


def _slot_fields(s):
    """llama-server b12032 /slots, busy slot: id_task, n_prompt_tokens (tokens in the context so far: grows while the
    prompt is processed, then with the reply), n_prompt_tokens_processed, n_prompt_tokens_cache,
    next_token[0].n_decoded. An idle slot has only id, n_ctx, is_processing."""
    nt = s.get("next_token")
    nt = nt[0] if isinstance(nt, list) and nt else nt if isinstance(nt, dict) else {}
    decoded = nt.get("n_decoded", s.get("n_decoded")) or 0
    return {"id": s.get("id", 0), "task": s.get("id_task", s.get("task_id")), "busy": bool(s.get("is_processing")),
            "decoded": decoded, "n_ctx": s.get("n_ctx"), "cached": s.get("n_prompt_tokens_cache"),
            "past": s.get("n_prompt_tokens", s.get("n_past"))}


async def live():
    """What the model on this PC is doing now: state, prompt/generation speed, tokens, context, recent answers."""
    info = await asyncio.to_thread(llm.server_info)
    if info.get("running"):
        await asyncio.to_thread(_log_answers)
    out = {"pc": CFG["name"], "t": time.time(), "log": log_on(), **{k: info.get(k) for k in (
        "running", "healthy", "model_id", "model_name", "profile", "profile_label", "ctx", "rpc", "thinking")}}
    now = time.time()
    out["inflight"] = [{"client": v["client"], "secs": round(now - v["t"], 1), "phase": v.get("phase")} for v in list(inflight.values())]
    out["last"] = recent[-1] if recent else None
    out["recent"] = list(recent)[-8:]
    if not info.get("running") or not info.get("healthy"):
        out["state"] = "loading" if info.get("running") else "off"
        return out
    try:
        r = await _http().get(f"{_upstream()}/slots", headers={"authorization": f"Bearer {llm.api_key()}"}, timeout=3)
        slots = [_slot_fields(s) for s in r.json()] if r.status_code == 200 else []
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        slots = []
    state, tg, pp, decoded, past, cached = "idle", None, None, None, None, None
    for s in slots:
        # rates over the samples of this task in the last RATE_WINDOW seconds: llama-server moves the prompt in
        # batch-size steps and MTP drafts come in bursts, so two neighbouring samples would jump between 0 and peaks
        h = _prev.setdefault(s["id"], deque(maxlen=16))
        h.append((now, s["task"], s["decoded"], s["past"] or 0))
        win = [x for x in h if x[1] == s["task"] and now - x[0] <= RATE_WINDOW]
        if not s["busy"]:
            continue
        decoded, past, cached = s["decoded"], s["past"], s["cached"]
        first = win[0] if len(win) > 1 and now - win[0][0] >= 0.8 else None
        if s["decoded"] == 0:
            state = "prompt"
            if first and (s["past"] or 0) >= first[3]:
                pp = round(((s["past"] or 0) - first[3]) / (now - first[0]), 1)
            continue
        state = "gen"
        gen = [x for x in win if x[2] > 0]  # from the first generated token: prompt time must not count
        if len(gen) > 1 and now - gen[0][0] >= 0.8 and s["decoded"] >= gen[0][2]:
            tg = round((s["decoded"] - gen[0][2]) / (now - gen[0][0]), 1)
    if state == "idle" and out["inflight"]:
        state = "prompt"  # a request reached us but the slot has not taken it yet
    out.update(state=state, tg_tps=tg, pp_tps=pp, decoded=decoded, prompt_done=past if state == "prompt" else None,
               cached=cached, slots=len(slots))
    last = out["last"] or {}
    if past is None and last:  # idle: the last answer's prompt + reply
        past = (last.get("prompt_n") or 0) + (last.get("cache_n") or 0) + (last.get("predicted_n") or 0)
    out["ctx_used"] = past
    return out
