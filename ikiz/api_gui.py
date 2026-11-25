"""Panel side of the GUI agent (Goose Desktop, gui_ajan.py) and of screen control (ekran.py) on this PC."""
import asyncio

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter()


@router.get("/api/gui")
async def gui_status():
    """Installed / running, the last Claude Code sync report (MCP servers, skills) and screen control's status."""
    from . import gui_ajan
    return await asyncio.to_thread(gui_ajan.status)


@router.post("/api/gui/esitle")
async def gui_resync():
    from . import gui_ajan
    try:
        return await asyncio.to_thread(gui_ajan.resync)
    except Exception as e:  # noqa: BLE001 - shown in the panel
        return JSONResponse({"error": str(e)}, status_code=400)


@router.post("/api/gui/kapat")
async def gui_close():
    from . import gui_ajan
    return {"kapatilan": await asyncio.to_thread(gui_ajan.close)}


@router.get("/api/ekran")
async def ekran_status():
    from . import ekran
    return await asyncio.to_thread(ekran.status)


@router.post("/api/ekran/durdur")
async def ekran_stop():
    from . import ekran
    return ekran.stop("panelden durduruldu")


@router.post("/api/ekran/devam")
async def ekran_resume():
    from . import ekran
    return ekran.resume()


@router.post("/api/ekran/ayar")
async def ekran_settings(body: dict):
    from . import ekran
    if not isinstance(body.get("acik"), bool):
        return JSONResponse({"error": "acik gerekli (true ya da false)"}, status_code=400)
    return await asyncio.to_thread(ekran.set_on, body["acik"])
