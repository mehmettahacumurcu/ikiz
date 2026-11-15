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


@router.post("/install")
async def install(body: dict | None = None):
    return llm.install((body or {}).get("tag"))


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
    if not llm.server_exe() or body.get("update"):
        llm.install(body.get("tag"))
    return await asyncio.to_thread(llm.status)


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
    hosts, peers = [], []
    mine = llm.engine_version()
    for name in prof.get("rpc") or []:
        p, info = await _peer_post(name, "/api/llm/rpc/start", {"used_by": CFG["name"]})
        if info.get("version") and mine and info["version"] != mine:
            bus.emit("llm", "llama.cpp sürümleri farklı", f"{CFG['name']} {mine}, {name} {info['version']}: RPC "
                     "çalışmayabilir; iki PC'de aynı sürümü kur", "warn")
        host, port = _host_of(p), info.get("port") or CFG["llm"]["rpc_port"]
        for _ in range(20):
            if await asyncio.to_thread(_port_open, host, port):
                break
            await asyncio.sleep(0.5)
        else:
            raise ConnectionError(f"{name} GPU paylaşımı ({host}:{port}) açılmadı")
        hosts.append(f"{host}:{port}")
        peers.append(name)
    return await asyncio.to_thread(llm.start_server, m["id"], prof["id"], body.get("ctx"), hosts, peers)


@router.post("/stop")
async def stop():
    peers = (llm.procs.get("server") or {}).get("rpc") or []
    llm.stop("server")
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


@router.post("/chats/{cid}/send")
async def chat_send(cid: str, body: dict):
    """Streams NDJSON events: start, r (reasoning delta), c (content delta), done / error."""
    llm_chat.get(cid)  # 404 before the stream starts

    async def gen():
        async for ev in llm_chat.send(cid, body.get("content", ""), body.get("target") or {}, body.get("settings")):
            yield json.dumps(ev, ensure_ascii=False) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache",
                                                                              "X-Accel-Buffering": "no"})
