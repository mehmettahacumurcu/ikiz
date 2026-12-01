"""/api/llm*: local models (engine, catalog, downloads, running a model, possibly across PCs) and their chats."""
import asyncio
import json
import socket

import httpx
from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from . import llm, llm_chat
from .config import CFG, peer_by_name
from .events import bus

router = APIRouter(prefix="/api/llm")


@router.get("")
async def status():
    return await asyncio.to_thread(llm.status)


@router.get("/catalog")
async def catalog():
    return await asyncio.to_thread(llm.catalog)


@router.post("/setup")
async def setup(body: dict | None = None):
    """One click: pick the folder (<drive>:\\llm), create it, install llama.cpp if it is missing."""
    body = body or {}
    if body.get("home"):
        CFG["llm"]["home"] = body["home"]
    home = llm.home()
    for sub in ("models", "rpc-cache"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    if not CFG["llm"].get("home"):
        CFG["llm"]["home"] = str(home)
    from .config import save
    save(CFG)
    # every pinned tool in <ikiz>/tools (llama.cpp and the chat harnesses), copied from this PC or another ikiz PC
    # when possible, else downloaded
    from . import toolbox
    ids = body.get("tools") or ["llama", "opencode", "goose", "pi", "hermes"]
    order = toolbox.install_many(ids)
    return {**(await asyncio.to_thread(llm.status)), "installing": order}


# ---- pinned tools in <ikiz>/tools (toolbox.py) ------------------------------

@router.get("/tools")
async def tools_status():
    from . import toolbox
    return await asyncio.to_thread(toolbox.status)


@router.post("/tools/install")
async def tools_install(body: dict):
    from . import toolbox
    return {"order": toolbox.install_many(body.get("ids") or [body["id"]])}


@router.get("/tools/{tid}/files")
async def tools_files(tid: str):
    """For another ikiz PC copying this tool over the LAN."""
    from . import toolbox
    return await asyncio.to_thread(toolbox.files_of, tid)


@router.get("/tools/{tid}/archive")
async def tools_archive(tid: str):
    """The tool folder as one uncompressed zip stream (fast LAN copy of many small files)."""
    from . import toolbox
    await asyncio.to_thread(toolbox.files_of, tid)  # 404 before the stream starts
    return StreamingResponse(toolbox.archive(tid), media_type="application/zip")


@router.get("/models/{model_id}/files")
async def model_files(model_id: str):
    """For another ikiz PC copying this model over the LAN."""
    return await asyncio.to_thread(llm.model_files, model_id)


@router.post("/models/restore")
async def models_restore():
    """Copies over the LAN every catalog model that has a profile on this PC, is missing here and is on another
    PC (e.g. after this PC was reinstalled)."""
    started = []
    for m in llm.catalog_data()["models"]:
        if not any(p["host"].lower() == CFG["name"].lower() for p in m["profiles"]):
            continue
        if llm.local_state(m)["state"] == "ready":
            continue
        if await asyncio.to_thread(llm._lan_source, m):
            llm.download(m["id"])
            started.append(m["id"])
    return {"started": started}


@router.post("/download")
async def download(body: dict):
    return llm.download(body["model_id"])


@router.post("/download/cancel")
async def download_cancel(body: dict):
    return llm.cancel_download(body["model_id"])


@router.post("/models/delete")
async def model_delete(body: dict):
    return {"removed": await asyncio.to_thread(llm.delete_model, body["model_id"])}


@router.post("/rpc/start")
async def rpc_start(body: dict | None = None):
    info = await asyncio.to_thread(llm.start_rpc)
    if body and body.get("used_by"):
        llm.procs["rpc"]["used_by"] = body["used_by"]
        llm._save_state()
    return {**info, "used_by": (body or {}).get("used_by")}


@router.post("/rpc/stop")
async def rpc_stop():
    llm.stop("rpc")
    return llm.rpc_info()


def _peer_headers(p):
    return {"Authorization": f"Bearer {p.get('token') or CFG['token']}", "X-Ikiz-Target": p["name"]}


def _host_of(p):
    return p["url"].split("//", 1)[1].rsplit(":", 1)[0]


async def _peer_post(name, path, body=None, timeout=30):
    p = peer_by_name(name)
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(f"{p['url']}{path}", json=body or {}, headers=_peer_headers(p))
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400:
        raise RuntimeError(f"{name}: {data.get('error') or r.text[:200]}")
    return p, data


def _port_open(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@router.post("/start")
async def start(body: dict):
    """Starts a catalog model with one of its profiles on this PC; peers named in the profile lend their GPU first."""
    m = llm.find_model(body["model_id"])
    prof = llm.profile_of(m, body["profile_id"])
    # every local check first: no other PC is asked to share its GPU for a start that cannot work
    await asyncio.to_thread(llm.check_start, m["id"], prof["id"], body.get("ctx"))
    hosts, peers = [], []
    mine = llm.engine_version()
    try:
        for name in prof.get("rpc") or []:
            p, info = await _peer_post(name, "/api/llm/rpc/start", {"used_by": CFG["name"]})
            peers.append(name)
            if info.get("version") and mine and info["version"] != mine:
                bus.emit("llm", "llama.cpp sürümleri farklı", f"{CFG['name']} {mine}, {name} {info['version']}: RPC "
                         "çalışmayabilir; iki PC'de aynı sürümü kur", "warn")
            # the address the rpc-server bound to (a PC with several adapters may differ from its panel URL)
            host, port = info.get("host") or _host_of(p), info.get("port") or CFG["llm"]["rpc_port"]
            for _ in range(20):
                if await asyncio.to_thread(_port_open, host, port):
                    break
                await asyncio.sleep(0.5)
            else:
                raise ConnectionError(f"{name} GPU paylaşımı ({host}:{port}) açılmadı")
            hosts.append(f"{host}:{port}")
        return await asyncio.to_thread(llm.start_server, m["id"], prof["id"], body.get("ctx"), hosts, peers,
                                       body.get("thinking"), bool(body.get("log_requests")))
    except BaseException:
        await asyncio.to_thread(llm.release_peers, peers)  # nothing may stay shared after a failed start
        raise


@router.get("/live")
async def live():
    """What this PC's model is doing right now (state, tokens/s, context); the panel asks ~once a second."""
    from . import llm_proxy
    return await llm_proxy.live()


@router.get("/requests")
async def requests_list(limit: int = 100):
    """The request log of this PC's model (newest first): summaries only."""
    from . import llm_proxy
    return await asyncio.to_thread(llm_proxy.requests_list, min(max(limit, 1), 500))


@router.get("/requests/{rid}")
async def request_get(rid: str):
    from . import llm_proxy
    return await asyncio.to_thread(llm_proxy.request_get, rid)


@router.post("/requests/log")
async def requests_log(body: dict):
    """body: on (bool): keep full requests of the running model on this PC."""
    from . import llm_proxy
    r = llm_proxy.set_log(body.get("on"))
    bus.emit("llm", "İstek kaydı " + ("açıldı" if r["log"] else "kapandı"), f"{CFG['name']} · model istekleri")
    return r


@router.delete("/requests")
async def requests_clear():
    from . import llm_proxy
    return await asyncio.to_thread(llm_proxy.requests_clear)


@router.get("/kv")
async def kv_status():
    """Saved KV caches of conversations on this PC (kv_cache): size, limit, whether the running model uses them."""
    from . import kv_cache
    return await asyncio.to_thread(kv_cache.status)


@router.post("/kv/clear")
async def kv_clear():
    from . import kv_cache
    r = await asyncio.to_thread(kv_cache.clear)
    bus.emit("llm", "Sohbet önbelleği temizlendi", f"{CFG['name']}")
    return r


@router.post("/kv/settings")
async def kv_settings(body: dict):
    """body: on (bool, from the next model start), cap_gb."""
    from . import kv_cache
    return await asyncio.to_thread(kv_cache.update_settings, body)


@router.post("/stop")
async def stop():
    peers = (llm.procs.get("server") or {}).get("rpc") or []
    await asyncio.to_thread(llm.stop, "server")  # in a thread: it first writes a pending KV cache to disk
    errors = []
    for name in peers:
        try:
            await _peer_post(name, "/api/llm/rpc/stop", timeout=10)
        except (RuntimeError, LookupError, httpx.HTTPError) as e:
            errors.append(str(e))
    return {**llm.server_info(), "rpc_stop_errors": errors}


# ---- chats ----------------------------------------------------------------

@router.get("/chats")
async def chats():
    return await asyncio.to_thread(llm_chat.list_chats)


@router.post("/chats")
async def chat_new(body: dict | None = None):
    body = body or {}
    return llm_chat.create(body.get("title", ""), body.get("settings"))


@router.get("/chats/{cid}")
async def chat_get(cid: str):
    return llm_chat.get(cid)


@router.patch("/chats/{cid}")
async def chat_update(cid: str, body: dict):
    return llm_chat.update(cid, body.get("title"), body.get("settings"))


@router.delete("/chats/{cid}")
async def chat_delete(cid: str):
    return llm_chat.delete(cid)


@router.post("/chats/{cid}/truncate")
async def chat_truncate(cid: str, body: dict):
    return llm_chat.truncate(cid, body["msg_id"])


def _ndjson(agen):
    async def gen():
        try:
            async for ev in agen:
                yield json.dumps(ev, ensure_ascii=False) + "\n"
        except (ValueError, LookupError, OSError, RuntimeError) as e:  # after the 200 went out: report in-band
            yield json.dumps({"t": "error", "error": str(e)}, ensure_ascii=False) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache",
                                                                              "X-Accel-Buffering": "no"})


@router.post("/chats/{cid}/send")
async def chat_send(cid: str, body: dict):
    """Streams NDJSON events: start, r (reasoning delta), c (content delta), consult / claude (the model asked
    Claude), done / error."""
    llm_chat.get(cid)  # 404 before the stream starts
    images = body.get("images") or None
    if images:  # bad images are refused before the stream starts
        if len(images) > llm_chat.MAX_IMAGES:
            raise ValueError(f"Bir mesajda en çok {llm_chat.MAX_IMAGES} resim olabilir")
    return _ndjson(llm_chat.send(cid, body.get("content", ""), body.get("target") or {}, body.get("settings"), images))


@router.get("/chats/{cid}/files/{name}")
async def chat_file(cid: str, name: str):
    """An image attached to a chat message (the panel shows it in the conversation)."""
    from fastapi.responses import FileResponse
    p = llm_chat.image_file(cid, name)
    return FileResponse(p, headers={"Cache-Control": "private, max-age=86400"})


@router.post("/chats/{cid}/claude")
async def chat_claude(cid: str, body: dict):
    """The user asks Claude inside a local-model chat (Claude sees the conversation)."""
    llm_chat.get(cid)
    return _ndjson(llm_chat.ask_claude_in_chat(cid, (body.get("question") or "").strip(), body.get("claude_model"),
                                               body.get("who") or "claude"))


@router.post("/chats/{cid}/debate")
async def chat_debate(cid: str, body: dict):
    """Claude and a local model talk in turns; events: turn {who, round}, r / c deltas, done, end. Stop = abort."""
    llm_chat.get(cid)
    if not (body.get("topic") or "").strip():
        raise ValueError("Tartışma konusu boş")
    return _ndjson(llm_chat.debate(cid, body["topic"], body.get("target") or {}, body.get("rounds", 3),
                                   body.get("first", "local"), body.get("claude_model") or "sonnet",
                                   body.get("local_role", ""), body.get("claude_role", ""), body.get("settings"),
                                   body.get("who") or "claude"))


@router.get("/codex")
async def codex_info():
    """Is Codex usable on this PC (pinned CLI installed, the user signed in)? The login itself is never read."""
    from . import llm_codex
    ok, why = await asyncio.to_thread(llm_codex.available)
    return {"available": ok, "reason": why}


@router.get("/claude")
async def claude_info():
    from . import llm_claude
    ok, why = await asyncio.to_thread(llm_claude.available)
    return {"available": ok, "reason": why, "models": await asyncio.to_thread(llm_claude.models) if ok else []}


# ---- harnesses: outside chat apps opened on this PC for a running model -----

@router.get("/harness")
async def harness_list():
    from . import harness
    return await asyncio.to_thread(harness.available)


@router.post("/harness/launch")
async def harness_launch(body: dict):
    """body: harness, pc (where the model runs), port, model_id, ctx, session (resume a harness session), dir (working
    folder on this PC; empty = the chat folder, or the session's own folder), profile (logged for "continue")."""
    from . import harness
    r = await asyncio.to_thread(harness.launch, body["harness"], body.get("pc"), body.get("port"), body["model_id"],
                                body.get("ctx"), body.get("session"), body.get("dir"), body.get("profile"))
    where = f"{r['pc']} PC'sinde" + (f" '{r['window']}' penceresi" if r.get("window") else " yeni pencere")
    if not r.get("ok"):  # quit right after starting: the window stays open with the error
        bus.emit("llm", f"{r['harness']} açılamadı", f"{r['pc']} PC'sinde {r['error']}: "
                 + " / ".join((r.get("tail") or [])[-3:]), "error")
    elif r.get("front"):
        bus.emit("llm", f"{r['harness']} açıldı", f"{where} · {r['model']} · {r['dir']}")
    else:
        bus.emit("llm", f"{r['harness']} açıldı — görev çubuğuna bak", f"{where} öne gelemedi · {r['model']} · {r['dir']}",
                 "warn")
    return r


@router.get("/harness/dirs")
async def harness_dirs():
    """The default working folder and the recently used ones on this PC."""
    from . import harness
    return await asyncio.to_thread(harness.dirs)


@router.get("/harness/folder")
async def harness_folder(path: str = ""):
    """Does this folder exist here, is it in a git repository (the panel warns before a model edits files)."""
    from . import harness
    return await asyncio.to_thread(harness.folder_info, path)


@router.post("/harness/default")
async def harness_default(body: dict):
    from . import harness
    return harness.set_default(body["harness"])


@router.get("/harness/sessions")
async def harness_sessions():
    from . import harness
    return await asyncio.to_thread(harness.sessions)


@router.delete("/harness/sessions/{hid}/{sid}")
async def harness_session_delete(hid: str, sid: str):
    from . import harness
    return await asyncio.to_thread(harness.delete_session, hid, sid)


@router.post("/ask-claude")
async def ask_claude(body: dict):
    """For a harness' ask_claude tool (mcp_local.py): a question to Claude. Its CLI session is kept, so a follow-up
    with the returned conversation_id continues the same conversation (Claude sees the earlier turns itself)."""
    from . import llm_claude
    q = (body.get("question") or "").strip()
    if not q:
        raise ValueError("Soru boş")
    ctx = (body.get("context") or "").strip()
    conv = (body.get("conversation_id") or "").strip() or None
    prompt = ((f"Ek bağlam:\n{ctx}\n\n---\n" if ctx else "")
              + (f"Yerel modelin takip sorusu:\n{q}" if conv else f"Yerel modelin sana sorusu:\n{q}"))
    r = await llm_claude.ask(prompt, model=body.get("claude_model") or CFG["llm"].get("claude_model") or "sonnet",
                             keep=True, session=conv)
    r["conversation_id"] = r.pop("session_id", None)
    bus.emit("llm", "Yerel model Claude'a danıştı" + (" (takip)" if conv else ""), q[:200])
    return r


@router.post("/ask-codex")
async def ask_codex(body: dict):
    """For a harness' ask_codex tool (mcp_local.py): one question to Codex (read-only, nothing saved)."""
    from . import llm_codex
    q = (body.get("question") or "").strip()
    if not q:
        raise ValueError("Soru boş")
    ctx = (body.get("context") or "").strip()
    prompt = (f"Ek bağlam:\n{ctx}\n\n---\n" if ctx else "") + f"Yerel modelin sana sorusu:\n{q}"
    r = await llm_codex.ask(prompt)
    bus.emit("llm", "Yerel model Codex'e danıştı", q[:200])
    return r
