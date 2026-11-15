"""HTTP side of the model tool layer: other PCs forward tool calls here, the panel flips model access."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import tools
from .config import CFG, save
from .events import bus

router = APIRouter()


def _status(exc):
    if isinstance(exc, PermissionError):
        return 403
    if isinstance(exc, (FileNotFoundError, LookupError)):
        return 404
    return 400


@router.post("/api/tool/{name}")
async def tool(name: str, request: Request):
    """Runs one tool on THIS PC (never forwards further). 403 when models may not use this PC."""
    body = await request.body()
    target = request.headers.get("x-ikiz-target", "")
    if target and target.lower() != CFG["name"].lower():
        return JSONResponse({"error": f"bu adres artık {target} değil, {CFG['name']} (adres değişmiş; "
                                      "keşif güncellenince tekrar dene)"}, status_code=409)
    try:
        args = (await request.json()) if body.strip() else {}
        if not isinstance(args, dict):
            raise ValueError("Gövde bir JSON nesnesi olmalı")
        return await tools.run_local(name, args)
    except Exception as e:
        return JSONResponse({"error": str(e) or e.__class__.__name__}, status_code=_status(e))


@router.get("/api/pc")
async def pc_info():
    """This PC's summary for list_pcs on other PCs (answers even when models may not use this PC)."""
    return await tools.self_info()


def _access():
    return {"name": CFG["name"], "models_allowed": bool(CFG.get("models_allowed", True))}


@router.get("/api/access")
async def access():
    return _access()


@router.post("/api/access")
async def set_access(body: dict):
    on = body.get("models_allowed")
    if not isinstance(on, bool):
        return JSONResponse({"error": "models_allowed gerekli (true ya da false)"}, status_code=400)
    if on != CFG.get("models_allowed", True):
        CFG["models_allowed"] = on
        save(CFG)
        bus.emit("access", f"Modeller {CFG['name']} PC'sini {'kullanabilir' if on else 'artık kullanamaz'}",
                 "Ajan erişimi değişti", "success" if on else "warn")
    return _access()
