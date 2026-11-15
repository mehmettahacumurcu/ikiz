"""/api/friday*: the Friday voice assistant mode on this PC, and the speech services other PCs' Friday uses."""
import asyncio

from fastapi import APIRouter

from . import friday as fr
from .config import CFG, save

router = APIRouter(prefix="/api/friday")


@router.get("")
async def status(since: int = 0):
    return fr.friday.status(since)


@router.get("/models")
async def models():
    return {**(await fr.models()), **fr.install_state()}


@router.post("/settings")
async def set_settings(body: dict):
    s = fr.settings()
    for k, v in body.items():
        if k in fr.DEFAULTS:
            want = type(fr.DEFAULTS[k])
            if want is bool:
                v = bool(v)
            elif want in (int, float):
                v = want(v)
            elif want is list:
                v = [str(x).strip() for x in (v if isinstance(v, list) else str(v).split(",")) if str(x).strip()]
            else:
                v = str(v)
            s[k] = v
    save(CFG)
    return fr.friday.status()


@router.post("/start")
async def start(body: dict | None = None):
    return await fr.friday.start(inject=bool((body or {}).get("inject")))


@router.post("/stop")
async def stop():
    return await fr.friday.stop()


@router.post("/ask")
async def ask(body: dict):
    return await fr.friday.ask(body.get("text") or "")


@router.post("/confirm")
async def confirm(body: dict):
    return await fr.friday.confirm(bool(body.get("yes")))


@router.post("/clear")
async def clear():
    return fr.friday.clear()


@router.post("/quiet")
async def quiet():
    """Stops the answer being spoken now."""
    if fr.friday.worker.alive():
        await fr.friday.worker.call("play_stop", timeout=5)
    return {"ok": True}


@router.post("/inject")
async def inject(body: dict):
    """Tests: a WAV (base64) fed to the listener as if the microphone heard it."""
    return await fr.friday.inject(body["wav"], bool(body.get("realtime")))


@router.post("/stt")
async def stt(body: dict):
    return await fr.service_stt(body)


@router.post("/tts")
async def tts(body: dict):
    return await fr.service_tts(body)


@router.post("/install")
async def install():
    return await asyncio.to_thread(fr.install)


@router.post("/download")
async def download(body: dict):
    return fr.download(body["kind"], body["name"])
