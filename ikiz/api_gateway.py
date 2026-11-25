"""/api/gateway: the Hermes messaging gateway on this PC (gateway.py)."""
import asyncio

from fastapi import APIRouter

from . import gateway

router = APIRouter(prefix="/api/gateway")


@router.get("")
async def status():
    return await asyncio.to_thread(gateway.status)


@router.post("/settings")
async def settings(body: dict):
    return await asyncio.to_thread(gateway.update_settings, body)


@router.post("/telegram-token")
async def telegram_token(body: dict):
    # the token is stored in the Windows Credential Manager; the answer only says whether one is stored
    return await asyncio.to_thread(gateway.set_telegram_token, body.get("token") or "")


@router.post("/telegram/connect")
async def telegram_connect(body: dict | None = None):
    """Bağla: optional new token (stored, never returned), getMe check, gateway (re)start when everything is set."""
    return await asyncio.to_thread(gateway.telegram_connect, (body or {}).get("token") or None)


@router.post("/telegram/test")
async def telegram_test():
    return await asyncio.to_thread(gateway.telegram_test)


@router.post("/telegram/whoami")
async def telegram_whoami():
    return await asyncio.to_thread(gateway.telegram_whoami)


@router.post("/start")
async def start():
    return await asyncio.to_thread(gateway.start)


@router.post("/stop")
async def stop():
    return await asyncio.to_thread(gateway.stop)


@router.get("/log")
async def log(n: int = 200):
    return {"lines": await asyncio.to_thread(gateway.log_tail, max(10, min(n, 1000)))}


@router.post("/whatsapp/pair")
async def pair():
    return await asyncio.to_thread(gateway.pair_start)


@router.get("/whatsapp/pair")
async def pair_status():
    return await asyncio.to_thread(gateway.pair_status)


@router.post("/whatsapp/pair/cancel")
async def pair_cancel():
    return await asyncio.to_thread(gateway.pair_cancel)


@router.post("/whatsapp/unlink")
async def unlink():
    return await asyncio.to_thread(gateway.unlink)
