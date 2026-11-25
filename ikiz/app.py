"""HTTP API + panel + MCP endpoint for one PC."""
import asyncio
import contextlib
import os
import secrets
import threading
import time
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, api_claude, api_setup, api_tools, audio, claude, deskflow, discovery, files, llm, runs
from . import (api_friday, api_gateway, api_gui, api_hafiza, api_kariyer, api_llm, api_okuma, gateway, llm_proxy,
               yasam)
from . import restart as restarter
from .api_audio import router as audio_router
from .config import CFG, peer_by_name
from .events import bus
from .mcp_server import mcp
from .system import kill_tree, lan_ip, run_command, sampler

WEB = Path(__file__).parent / "web"
PUBLIC = {"/api/hello", "/api/local-token"}


@contextlib.asynccontextmanager
async def lifespan(_app):
    # DHCP may have given this PC an address a peer used to have; never talk to ourselves as a peer
    # (the discovery watcher keeps doing this while running, together with the /api/hello name check)
    discovery.drop_self()
    sampler.add_watcher(claude.watch)
    sampler.start()
    audio.start_listener()
    threading.Thread(target=runs.cli, daemon=True).start()  # warm the Claude CLI probe: list_pcs on peers needs it at once
    if os.environ.get("IKIZ_HOST", "0.0.0.0") != "127.0.0.1":
        discovery.start()
    else:
        # local-only test instance: no LAN beacons; a loopback listener only when a test port is given
        discovery.start(beacons=False, bind="127.0.0.1" if os.environ.get("IKIZ_DISCOVERY_PORT") else None)
    bus.emit("system", f"{CFG['name']} ajanı başladı", f"{lan_ip()}:{CFG['port']}")
    threading.Thread(target=gateway.autostart, daemon=True).start()  # the messaging gateway, when asked to
    # sleep / wake / shutdown notices in logs/yasam.log; on waking up the other PCs are checked again at once
    yasam.power_watch(on_resume=discovery.wake)
    yasam.clock_watch(on_resume=discovery.wake)
    from . import ekran
    ekran.start()  # the emergency stop for screen control (Ctrl+Alt+End) on this PC
    from . import whatsapp
    threading.Thread(target=whatsapp.autostart, daemon=True).start()  # a paired read-only WhatsApp keeps syncing
    day_logs = asyncio.create_task(_day_logs())
    from . import eposta
    mail_digest = asyncio.create_task(eposta.digest_loop())  # the daily e-mail digest, once mail is connected
    async with mcp.session_manager.run():
        yield
    day_logs.cancel()
    mail_digest.cancel()
    from .friday import friday
    friday.worker.stop()  # the speech process (and with it the microphone) never outlives the agent
    if whatsapp.running():
        whatsapp.stop()


async def _day_logs():
    """Every 10 minutes: day summaries of finished ikiz chats into the shared memory (hafiza, Gunluk/)."""
    from . import llm_chat
    while True:
        await asyncio.sleep(int(os.environ.get("IKIZ_HAFIZA_GUNLUK_SN") or 600))
        try:
            await llm_chat.summarize_idle()
        except Exception as e:  # noqa: BLE001 - a broken vault must not stop the agent
            print(f"hafıza günlüğü: {e!r}")


app = FastAPI(title="ikiz", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
for route in mcp.streamable_http_app().routes:
    app.router.routes.append(route)
app.include_router(api_claude.router)
app.include_router(api_tools.router)
app.include_router(api_setup.router)
app.include_router(audio_router)
app.include_router(api_llm.router)
app.include_router(api_kariyer.router)
app.include_router(api_friday.router)
app.include_router(api_gateway.router)
app.include_router(api_hafiza.router)
app.include_router(api_okuma.router)
app.include_router(api_gui.router)
app.include_router(llm_proxy.router)  # /llm/<client>/v1/...: checks the llama-server key itself


@app.middleware("http")
async def auth(request: Request, call_next):
    path = request.url.path
    # X-Ikiz-Target: the caller meant another PC; its address is stale and now belongs to us
    target = request.headers.get("x-ikiz-target", "")
    if target and target.lower() != CFG["name"].lower():
        return JSONResponse({"error": f"bu adres artık {target} değil, {CFG['name']} (adres değişmiş; keşif "
                                      "güncellenince tekrar dene)"}, status_code=409)
    public = path in PUBLIC or path == "/api/pair" or path.startswith("/api/pair/")
    if request.method != "OPTIONS" and (path.startswith("/api") or path.startswith("/mcp")) and not public:
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip() or request.query_params.get("token", "")
        if not secrets.compare_digest(token.encode(), CFG["token"].encode()):
            return JSONResponse({"error": "Yetkisiz: token yanlış"}, status_code=401)
    return await call_next(request)


app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def _error_status(exc):
    if isinstance(exc, PermissionError):
        return 403
    if isinstance(exc, (FileNotFoundError, LookupError)):
        return 404
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return 504
    if isinstance(exc, (ConnectionError, httpx.HTTPError)):
        return 502
    return 400


def _error_text(exc):
    if isinstance(exc, KeyError) and exc.args:  # str(KeyError) wraps the message in quotes
        return str(exc.args[0])
    return str(exc) or exc.__class__.__name__


async def expected_error(_request, exc):
    """Errors the API raises on purpose (bad input, missing file, PC off...): JSON, no traceback in the log."""
    return JSONResponse({"error": _error_text(exc)}, status_code=_error_status(exc))


for _cls in (ValueError, LookupError, OSError, RuntimeError, httpx.HTTPError):
    app.add_exception_handler(_cls, expected_error)


@app.exception_handler(StarletteHTTPException)
async def http_error(_request, exc):
    return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code, headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def validation_error(_request, exc):
    first = (exc.errors() or [{}])[0]
    where = ".".join(str(x) for x in first.get("loc", ()) if x != "body")
    return JSONResponse({"error": f"Geçersiz istek: {where} {first.get('msg', '')}".strip()}, status_code=422)


@app.exception_handler(Exception)
async def unexpected_error(_request, exc):
    # a real bug: Starlette still logs the traceback after this answer
    return JSONResponse({"error": _error_text(exc)}, status_code=500)


# ---- panel ----------------------------------------------------------------

app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/")
async def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/hello")
async def hello():
    return {"name": CFG["name"], "version": __version__, "ip": lan_ip(), "host": discovery.HOST,
            "models_allowed": bool(CFG.get("models_allowed", True))}


@app.get("/api/local-token")
async def local_token(request: Request):
    """The panel opened on this same PC gets the token without typing it."""
    if request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Sadece bu PC'den")
    return {"token": CFG["token"]}


@app.get("/api/peers")
async def peers():
    me = {"name": CFG["name"], "url": f"http://{lan_ip()}:{CFG['port']}", "self": True, "online": True}
    return [me] + [{"name": p["name"], "url": p.get("url") or "", "self": False, "online": discovery.online(p["name"])}
                   for p in CFG["peers"]]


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
    fn = {"start": deskflow.start, "stop": deskflow.stop, "restart": deskflow.restart}.get(action)
    if not fn:
        raise HTTPException(404, action)
    # start waits for the core to come up: keep it off the event loop
    return await asyncio.to_thread(fn)


# ---- audio ----------------------------------------------------------------

@app.get("/api/audio")
async def audio_status():
    return {**audio.state, "devices": await asyncio.to_thread(audio.devices)}


@app.post("/api/audio/send")
async def audio_send(body: dict):
    await asyncio.to_thread(audio.send_to, peer_by_name(body["peer"]))
    await asyncio.sleep(0.5)
    return audio.state


@app.post("/api/audio/stop")
async def audio_stop():
    await asyncio.to_thread(audio.stop_send)
    return audio.state


# ---- llm ------------------------------------------------------------------

# all /api/llm* routes live in api_llm.py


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
    keep = ("accept", "content-type", "authorization", "mcp-session-id", "mcp-protocol-version", "last-event-id")
    headers = {k: v for k, v in request.headers.items() if k.lower() in keep}
    body = await request.body()
    for attempt in range(2):
        peer = await verified_peer(name, fresh=attempt > 0)
        headers["X-Ikiz-Target"] = peer["name"]
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=None)) as c:
                r = await c.request(request.method, f"{peer['url']}/mcp", content=body, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if attempt:
                raise ConnectionError(f"{peer['name']} PC'sine ulaşılamadı (son bilinen adres {peer['url']})") from None
            continue  # nothing was delivered: re-verify the address and try once more
        if r.status_code == 409 and not attempt:
            continue  # that address now belongs to another PC (it refused before running anything)
        out = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "mcp-session-id")}
        return Response(r.content, status_code=r.status_code, headers=out)
    raise ConnectionError(f"{name}: adres doğrulanamadı")


async def verified_peer(name, fresh=False):
    """peer_by_name, but only once its URL answered /api/hello with that name recently (see discovery)."""
    peer = peer_by_name(name)
    if fresh or not discovery.trusted(peer):
        st = await asyncio.to_thread(discovery.check, peer["name"])
        if not st or not st["online"]:
            why = (st or {}).get("error") or "yanıt yok"
            raise ConnectionError(f"{peer['name']} PC'sine ulaşılamadı ({why}; son bilinen adres {peer.get('url') or '-'})")
        peer = peer_by_name(name)
    return peer


# ---- setup ----------------------------------------------------------------

# ---- restart ----------------------------------------------------------------

@app.post("/api/restart")
async def restart(request: Request):
    """Restarts this agent in place (e.g. after new code was copied in): a detached helper waits for this
    process to exit and the port to free up, then starts `pythonw -m ikiz` again with the same environment."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    force = bool(isinstance(body, dict) and body.get("force"))
    from . import runs, tools

    busy_runs = [r for r in runs.list_runs() if r["state"] == "running"]
    busy_jobs = [j for j in list(tools.jobs.values()) if j.state == "running"]
    from . import chat_queue
    queued = chat_queue.count()
    if (busy_runs or busy_jobs or queued) and not force:
        raise HTTPException(409, f"Çalışan {len(busy_runs)} Claude işi, kuyrukta bekleyen {queued} mesaj ve {len(busy_jobs)} arka plan işi var; "
                                 "yeniden başlatma çalışanları durdurur (kuyruktakiler dosyada saklanır, yeniden başlayınca beklemede kalır). "
                                 "Yine de yapmak için force: true gönder.")
    helper = await asyncio.to_thread(restarter.schedule, CFG["port"])
    bus.emit("system", f"{CFG['name']} ajanı yeniden başlatılıyor", f"yardımcı süreç {helper}", "warn")

    def bye():
        for r in busy_runs:
            with contextlib.suppress(Exception):
                runs.stop(r["id"])
        for j in busy_jobs:
            with contextlib.suppress(Exception):
                kill_tree(j.proc.pid)
        os._exit(0)

    threading.Timer(0.8, bye).start()  # after this answer has left
    return {"ok": True, "pid": os.getpid(), "helper_pid": helper,
            "message": f"{CFG['name']} ajanı birkaç saniye içinde yeniden başlayacak."}


# ---- setup ----------------------------------------------------------------

@app.get("/api/setup")
async def setup():
    me = f"http://{lan_ip()}:{CFG['port']}"
    return {"name": CFG["name"], "url": me, "token": CFG["token"], "peers": CFG["peers"],
            "mcp": claude.mcp_registered(), "shared_dir": CFG["shared_dir"]}
