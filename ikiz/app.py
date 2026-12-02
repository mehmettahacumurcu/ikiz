"""HTTP API + panel + MCP endpoint for one PC."""
import asyncio
import contextlib
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, audio, claude, deskflow, discovery, files, llm
from .config import CFG, peer_by_name
from .events import bus
from .mcp_server import mcp
from .system import lan_ip, run_command, sampler

WEB = Path(__file__).parent / "web"
PUBLIC = {"/api/hello", "/api/local-token"}


class PeerWatch:
    """Notices when the other PC's agent goes away or comes back."""

    def __init__(self):
        self.up = {}
        self.tick = 0

    def __call__(self):
        self.tick += 1
        if self.tick % 5:
            return
        for p in CFG["peers"]:
            if not p.get("url"):
                continue
            try:
                ok = httpx.get(f"{p['url']}/api/hello", timeout=2).status_code == 200
            except httpx.HTTPError:
                ok = False
            was = self.up.get(p["name"])
            if was is not None and was != ok:
                bus.emit("peer", f"{p['name']} {'bağlandı' if ok else 'bağlantısı koptu'}", p["url"],
                         "success" if ok else "error")
            self.up[p["name"]] = ok


peer_watch = PeerWatch()
peer_watch.__name__ = "peers"


@contextlib.asynccontextmanager
async def lifespan(_app):
    # DHCP may have given this PC an address a peer used to have; never talk to ourselves as a peer
    for p in CFG["peers"]:
        if p.get("url") and urlsplit(p["url"]).hostname in (lan_ip(), "127.0.0.1", "localhost"):
            p["url"] = ""
    sampler.add_watcher(claude.watch)
    sampler.add_watcher(peer_watch)
    sampler.start()
    audio.start_listener()
    if os.environ.get("IKIZ_HOST", "0.0.0.0") != "127.0.0.1":
        discovery.start()
    bus.emit("system", f"{CFG['name']} ajanı başladı", f"{lan_ip()}:{CFG['port']}")
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="ikiz", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
for route in mcp.streamable_http_app().routes:
    app.router.routes.append(route)


@app.middleware("http")
async def auth(request: Request, call_next):
    path = request.url.path
    public = path in PUBLIC or path == "/api/pair" or path.startswith("/api/pair/")
    if request.method != "OPTIONS" and (path.startswith("/api") or path.startswith("/mcp")) and not public:
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip() or request.query_params.get("token", "")
        if token != CFG["token"]:
            return JSONResponse({"error": "Yetkisiz: token yanlış"}, status_code=401)
    return await call_next(request)


app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(Exception)
async def errors(_request, exc):
    status = 404 if isinstance(exc, (FileNotFoundError, KeyError)) else 400
    if isinstance(exc, HTTPException):
        status = exc.status_code
    return JSONResponse({"error": str(exc) or exc.__class__.__name__}, status_code=status)


# ---- panel ----------------------------------------------------------------

app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/")
async def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/hello")
async def hello():
    return {"name": CFG["name"], "version": __version__, "ip": lan_ip()}


@app.get("/api/local-token")
async def local_token(request: Request):
    """The panel opened on this same PC gets the token without typing it."""
    loopback_hosts = ("localhost", "127.0.0.1", "::1")
    if not request.client or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Sadece bu PC'den")
    if request.url.hostname not in loopback_hosts:
        raise HTTPException(403, "Geçersiz yerel adres")

    # The rest of the API permits cross-origin requests between peer panels.
    # Automatic token lookup is only available to the panel's own origin.
    fetch_site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if fetch_site not in (None, "same-origin"):
        raise HTTPException(403, "Sadece yerel panelden")
    if origin is not None and origin != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Sadece yerel panelden")

    return JSONResponse({"token": CFG["token"]}, headers={"Cache-Control": "no-store"})


@app.get("/api/peers")
async def peers():
    me = {"name": CFG["name"], "url": f"http://{lan_ip()}:{CFG['port']}", "self": True}
    return [me] + [{"name": p["name"], "url": p["url"], "self": False} for p in CFG["peers"]]


@app.get("/api/status")
async def status():
    return sampler.status


@app.get("/api/events")
async def events(since: int = 0):
    return {"seq": bus.seq, "events": bus.since(since)}


@app.post("/api/notify")
async def notify(body: dict):
    return bus.emit("agent", body.get("title", "Bildirim"), body.get("body", ""), body.get("level", "info"))


# ---- claude ---------------------------------------------------------------

@app.get("/api/claude")
async def claude_sessions(recent: int = 12):
    live = await asyncio.to_thread(claude.live_sessions)
    old = await asyncio.to_thread(claude.recent_sessions, recent) if recent else []
    return {"live": live, "recent": old, "mcp": claude.mcp_registered()}


# ---- terminal -------------------------------------------------------------

@app.post("/api/run")
async def run(body: dict):
    return await run_command(body["command"], cwd=body.get("cwd"), timeout=int(body.get("timeout", 120)),
                             shell=body.get("shell", "powershell"))


# ---- files ----------------------------------------------------------------

@app.get("/api/files/roots")
async def file_roots():
    return files.roots()


@app.get("/api/files/list")
async def file_list(path: str = ""):
    return await asyncio.to_thread(files.listdir, path)


@app.get("/api/files/download")
async def file_download(path: str):
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(path)
    return FileResponse(p, filename=p.name)


@app.put("/api/files/upload")
async def file_upload(request: Request, path: str):
    size = await files.receive(path, request.stream())
    bus.emit("file", f"Dosya yüklendi: {Path(path).name}", f"{size / 1e6:.1f} MB → {Path(path).parent}")
    return {"path": path, "size": size}


@app.put("/api/files/incoming")
async def file_incoming(request: Request, rel: str, dir: str = "", sender: str = ""):
    base = Path(dir or CFG["shared_dir"])
    dest = (base / rel).resolve()
    if base.resolve() not in dest.parents:
        raise HTTPException(400, "Geçersiz yol")
    size = await files.receive(dest, request.stream())
    return {"path": str(dest), "size": size, "dir": str(base)}


@app.post("/api/files/send")
async def file_send(body: dict):
    return files.send(body["path"], peer_by_name(body["peer"]), body.get("dest_dir"))


@app.get("/api/files/transfers")
async def file_transfers():
    return sorted(files.transfers.values(), key=lambda t: t["started"], reverse=True)[:20]


@app.post("/api/files/open")
async def file_open(body: dict):
    os.startfile(body["path"])
    return {"ok": True}


# ---- deskflow -------------------------------------------------------------

@app.get("/api/deskflow")
async def deskflow_status():
    return await asyncio.to_thread(deskflow.status)


@app.post("/api/deskflow/{action}")
async def deskflow_action(action: str):
    if action == "start":
        return deskflow.start()
    if action == "stop":
        return deskflow.stop()
    if action == "restart":
        deskflow.stop()
        await asyncio.sleep(1)
        return deskflow.start()
    raise HTTPException(404, action)


# ---- audio ----------------------------------------------------------------

@app.get("/api/audio")
async def audio_status():
    return {**audio.state, "devices": await asyncio.to_thread(audio.devices)}


@app.post("/api/audio/send")
async def audio_send(body: dict):
    audio.send_to(peer_by_name(body["peer"]))
    await asyncio.sleep(0.5)
    return audio.state


@app.post("/api/audio/stop")
async def audio_stop():
    await asyncio.to_thread(audio.stop_send)
    return audio.state


# ---- llm ------------------------------------------------------------------

@app.get("/api/llm")
async def llm_status():
    return await asyncio.to_thread(llm.status)


@app.get("/api/llm/models")
async def llm_models():
    return await asyncio.to_thread(llm.models)


@app.post("/api/llm/install")
async def llm_install():
    llm.install()
    return llm.install_state


@app.post("/api/llm/rpc/{action}")
async def llm_rpc(action: str):
    llm.start_rpc() if action == "start" else llm.stop("rpc")
    await asyncio.sleep(0.3)
    return await asyncio.to_thread(llm.status)


@app.post("/api/llm/server/start")
async def llm_server_start(body: dict):
    hosts = []
    for name in body.get("rpc_peers", []):
        p = peer_by_name(name)
        hosts.append(f"{p['url'].split('//')[1].split(':')[0]}:{CFG['llm']['rpc_port']}")
    llm.start_server(body.get("model"), body.get("ctx"), body.get("ngl"), hosts)
    return await asyncio.to_thread(llm.status)


@app.post("/api/llm/server/stop")
async def llm_server_stop():
    llm.stop("server")
    return await asyncio.to_thread(llm.status)


@app.post("/api/llm/chat")
async def llm_chat(body: dict):
    started = time.time()
    r = await llm.chat(body["messages"], body.get("max_tokens", 512))
    r["seconds"] = round(time.time() - started, 2)
    return r


# ---- pairing --------------------------------------------------------------
# A new PC asks to join (public), someone approves it in this panel (authenticated), and only then
# does the new PC receive the token, once.

pairs = {}


@app.post("/api/pair")
async def pair_request(body: dict, request: Request):
    if sum(p["state"] == "pending" for p in pairs.values()) >= 3:
        raise HTTPException(429, "Bekleyen çok fazla istek var")
    pid = secrets.token_urlsafe(9)
    pairs[pid] = {"id": pid, "name": str(body.get("name", "?"))[:32], "ip": request.client.host,
                  "port": int(body.get("port", 7777)), "state": "pending", "ts": time.time()}
    bus.emit("pair", f"{pairs[pid]['name']} eşleşmek istiyor", f"{request.client.host} · panelden onayla", "warn")
    return {"id": pid}


@app.get("/api/pair/{pid}")
async def pair_poll(pid: str):
    p = pairs.get(pid)
    if not p:
        raise HTTPException(404, "İstek yok ya da süresi doldu")
    if p["state"] != "approved":
        return {"state": p["state"]}
    del pairs[pid]
    return {"state": "approved", "token": CFG["token"], "name": CFG["name"], "port": CFG["port"]}


@app.get("/api/pairs")
async def pair_list():
    now = time.time()
    for pid in [k for k, v in pairs.items() if now - v["ts"] > 600]:
        del pairs[pid]
    return [p for p in pairs.values() if p["state"] == "pending"]


@app.post("/api/pairs/{pid}/{decision}")
async def pair_decide(pid: str, decision: str):
    p = pairs[pid]
    p["state"] = "approved" if decision == "approve" else "rejected"
    if p["state"] == "approved":
        discovery.remember(p["name"], f"http://{p['ip']}:{p['port']}")
    return p


# ---- MCP relay ------------------------------------------------------------
# Claude registers peers as http://127.0.0.1:7777/peer/<name>/mcp, so their MCP address never goes
# stale; this forwards to wherever discovery last saw that PC.

@app.api_route("/peer/{name}/mcp", methods=["GET", "POST", "DELETE"])
async def mcp_relay(name: str, request: Request):
    header = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if header != CFG["token"]:
        return JSONResponse({"error": "Yetkisiz: token yanlış"}, status_code=401)
    peer = peer_by_name(name)
    keep = ("accept", "content-type", "authorization", "mcp-session-id", "mcp-protocol-version", "last-event-id")
    headers = {k: v for k, v in request.headers.items() if k.lower() in keep}
    async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=None)) as c:
        r = await c.request(request.method, f"{peer['url']}/mcp", content=await request.body(), headers=headers)
    out = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "mcp-session-id")}
    return Response(r.content, status_code=r.status_code, headers=out)


# ---- setup ----------------------------------------------------------------

@app.get("/api/setup")
async def setup():
    me = f"http://{lan_ip()}:{CFG['port']}"
    return {"name": CFG["name"], "url": me, "token": CFG["token"], "peers": CFG["peers"],
            "mcp": claude.mcp_registered(), "shared_dir": CFG["shared_dir"]}
