"""/api/hafiza*: the shared memory vault. Every PC answers; the vault itself is on the owner PC (hafiza.owner()),
the others forward to it. The panel talks to the owner directly."""
import asyncio

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from . import hafiza
from .config import CFG

router = APIRouter(prefix="/api/hafiza")


def _err(e):
    if isinstance(e, hafiza.Unavailable):
        return JSONResponse({"error": str(e)}, status_code=503)
    return JSONResponse({"error": str(e)}, status_code=400)


async def _owner_only(fn, *a):
    if not hafiza.is_owner():
        return JSONResponse({"error": f"Hafıza {hafiza.owner()} PC'sinde; paneli oradan aç ya da isteği oraya gönder",
                             "owner": hafiza.owner()}, status_code=409)
    try:
        return await asyncio.to_thread(fn, *a)
    except hafiza.MemoryError_ as e:
        return _err(e)


@router.get("")
async def info():
    return await asyncio.to_thread(hafiza.info)


@router.post("/settings")
async def set_settings(body: dict):
    await asyncio.to_thread(hafiza.update_settings, body)
    return await asyncio.to_thread(hafiza.info)


@router.post("/op/{op}")
async def op(op: str, body: dict):
    """One memory operation (ara, oku, yaz, ekle, sil, ozet). From another PC (forwarded) it must land on the owner."""
    if body.get("forwarded") and not hafiza.is_owner():
        return JSONResponse({"error": f"{hafiza.UNAVAILABLE}: {CFG['name']} hafızanın sahibi değil "
                                      f"(sahip: {hafiza.owner()}); PC'lerin hafıza ayarları farklı"}, status_code=503)
    kaynak = body.get("kaynak") or {}
    try:
        return {"result": await hafiza.call(op, body.get("args") or {}, kaynak)}
    except hafiza.MemoryError_ as e:
        return _err(e)


@router.get("/ozet")
async def ozet(istemci: str = "harness"):
    """The block a client puts in its system prompt (guidance + summary, per the panel's switches)."""
    return {"metin": await hafiza.prompt_block(istemci), "oku": hafiza.client_on(istemci, "oku"),
            "yaz": hafiza.client_on(istemci, "yaz")}


@router.get("/notes")
async def notes(q: str = "", tur: str = "", etiket: str = "", limit: int = 300):
    return await _owner_only(hafiza.search, q, tur or None, etiket or None, min(limit, 500) if q else 500)


@router.get("/note")
async def note(yol: str):
    async def both():
        r = await asyncio.to_thread(hafiza.read, yol, 200000)
        r["gecmis"] = await asyncio.to_thread(hafiza.history, r["yol"])
        r["tam_yol"] = str(hafiza.vault() / r["yol"])
        r["ham"] = await asyncio.to_thread((hafiza.vault() / r["yol"]).read_text, encoding="utf-8")
        return r
    if not hafiza.is_owner():
        return await _owner_only(lambda: None)
    try:
        return await both()
    except hafiza.MemoryError_ as e:
        return _err(e)


@router.post("/note")
async def note_save(body: dict):
    return await _owner_only(hafiza.save_raw, body.get("yol"), body.get("text"),
                             {"istemci": "panel", "pc": body.get("pc") or CFG["name"]})


@router.post("/delete")
async def note_delete(body: dict):
    return await _owner_only(hafiza.delete, body.get("yol"), {"istemci": "panel", "pc": body.get("pc") or CFG["name"]})


@router.get("/recent")
async def recent(limit: int = 40):
    return await _owner_only(hafiza.recent, min(limit, 200))
