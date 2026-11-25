"""/api/okuma*: read-only e-mail and WhatsApp for the local models. Every PC answers; the data and the bridge are on
the PC set in okuma.pc (default PC2), the others forward the tools to it. The panel talks to that PC directly."""
import asyncio
import subprocess
import sys

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from . import eposta, okuma, whatsapp
from .config import CFG, ROOT

router = APIRouter(prefix="/api/okuma")


def _err(e):
    return JSONResponse({"error": str(e)}, status_code=503 if isinstance(e, okuma.Unavailable) else 400)


def _owner_only():
    if not okuma.is_owner():
        return JSONResponse({"error": f"E-posta/WhatsApp {okuma.owner()} PC'sinde; oradan yönet",
                             "owner": okuma.owner()}, status_code=409)
    return None


@router.get("")
async def info():
    out = {"owner": okuma.owner(), "here": CFG["name"], "is_owner": okuma.is_owner(), "settings": okuma.settings(),
           "clients": okuma.CLIENTS}
    if okuma.is_owner():
        out["eposta"] = await asyncio.to_thread(eposta.status)
        out["whatsapp"] = await asyncio.to_thread(whatsapp.status)
    return out


@router.post("/settings")
async def set_settings(body: dict):
    await asyncio.to_thread(okuma.update_settings, body)
    return await info()


@router.post("/op/{name}")
async def op(name: str, body: dict):
    """One reading tool. kaynak.panel: the client's switch to honour (harness / gecit, from mcp_local.py)."""
    if body.get("forwarded") and not okuma.is_owner():
        return JSONResponse({"error": f"{okuma.UNAVAILABLE}: {CFG['name']} verinin sahibi değil (sahip: "
                                      f"{okuma.owner()}); PC'lerin ayarları farklı"}, status_code=503)
    kaynak = body.get("kaynak") or {}
    panel = kaynak.get("panel")
    if panel and not okuma.client_on(panel):
        return JSONResponse({"error": f"Kapalı: e-posta/WhatsApp okuma {okuma.CLIENTS.get(panel, panel)} için "
                                      "panelde kapalı."}, status_code=403)
    try:
        return {"result": await okuma.call(name, body.get("args") or {}, kaynak)}
    except okuma.ReadError as e:
        return _err(e)


@router.get("/erisim")
async def access(limit: int = 60):
    return _owner_only() or await asyncio.to_thread(okuma.recent_access, min(limit, 300))


# ---- e-mail set-up: the panel's form (eposta/bagla) or a console window on this PC (eposta/kur) -------------

@router.post("/eposta/kur")
async def eposta_setup():
    blocked = _owner_only()
    if blocked:
        return blocked
    from pathlib import Path
    exe = Path(sys.executable)
    py = exe.with_name("python.exe") if exe.with_name("python.exe").is_file() else exe
    # a console window of its own on this PC's screen: getpass reads the password there, nothing passes through ikiz
    subprocess.Popen([str(py), "-m", "ikiz.eposta_kur"], cwd=str(ROOT),
                     creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    return {"ok": True, "mesaj": f"{CFG['name']} ekranında kurulum penceresi açıldı: adresi ve uygulama şifresini "
                                 "oraya yaz."}


@router.post("/eposta/bagla")
async def eposta_connect(body: dict):
    """The panel's set-up form: {adres, sifre} -> test login, the password into the shared Credential Manager entry,
    the newest 5 subjects back. The password is not logged or returned (FastAPI and uvicorn do not log bodies; errors
    are scrubbed in eposta.connect)."""
    blocked = _owner_only()
    if blocked:
        return blocked
    try:
        r = await asyncio.to_thread(eposta.connect, body.get("adres"), body.get("sifre") or "", body.get("sunucu"))
    except okuma.ReadError as e:
        return _err(e)
    except Exception as e:  # noqa: BLE001 - only the error's kind: nothing that could carry the password
        return JSONResponse({"error": f"Kurulamadı ({e.__class__.__name__})"}, status_code=400)
    finally:
        body.clear()
    return {**(await asyncio.to_thread(eposta.status)), **r}


@router.post("/eposta/test")
async def eposta_test():
    blocked = _owner_only()
    if blocked:
        return blocked
    try:
        return {"son": await asyncio.to_thread(eposta.latest, 5)}
    except okuma.ReadError as e:
        return _err(e)


@router.get("/eposta/ozet")
async def eposta_last_digest():
    return _owner_only() or {"ozet": await asyncio.to_thread(eposta.last_digest)}


@router.post("/eposta/ozet")
async def eposta_digest_now():
    blocked = _owner_only()
    if blocked:
        return blocked
    try:
        return {"ozet": await asyncio.to_thread(eposta.run_digest)}
    except okuma.ReadError as e:
        return _err(e)


@router.post("/eposta/kaldir")
async def eposta_remove():
    blocked = _owner_only()
    if blocked:
        return blocked
    # ikiz stops reading mail; the app password stays (it is shared with the career assistant): deleting it is the
    # user's `python -m ikiz.eposta_kur --kaldir --sifreyi-sil`
    eposta.CONF.unlink(missing_ok=True)
    st = await asyncio.to_thread(eposta.status)
    return {**st, "not": "ikiz'in e-posta bağlantısı kaldırıldı; ortak uygulama şifresi (kariyer asistanınınki) "
                          "yerinde. Şifreyi de silmek için: python -m ikiz.eposta_kur --kaldir --sifreyi-sil"}


# ---- WhatsApp bridge ---------------------------------------------------------------------------------------------

@router.get("/whatsapp")
async def wa_status(qr: bool = True):
    blocked = _owner_only()
    if blocked:
        return blocked
    st = await asyncio.to_thread(whatsapp.status)
    if qr and st.get("qr"):
        try:
            st["qr_svg"] = await asyncio.to_thread(whatsapp.qr_svg, st["qr"])
        except Exception as e:  # noqa: BLE001 - the raw code is still shown
            st["qr_hata"] = f"QR çizilemedi ({e}); ikiz klasöründe 'uv sync' çalıştır"
    return st


@router.post("/whatsapp/test")
async def wa_test():
    """After pairing: the 5 newest chats (names and times only)."""
    blocked = _owner_only()
    if blocked:
        return blocked
    try:
        return {"sohbetler": await asyncio.to_thread(whatsapp.chats, 5)}
    except okuma.ReadError as e:
        return _err(e)


@router.post("/whatsapp/kur")
async def wa_install():
    return _owner_only() or {"order": await asyncio.to_thread(whatsapp.install_needs)}


@router.post("/whatsapp/baslat")
async def wa_start():
    blocked = _owner_only()
    if blocked:
        return blocked
    try:
        return await asyncio.to_thread(whatsapp.start)
    except okuma.ReadError as e:
        return _err(e)


@router.post("/whatsapp/durdur")
async def wa_stop():
    return _owner_only() or await asyncio.to_thread(whatsapp.stop)


@router.post("/whatsapp/sil")
async def wa_delete(body: dict):
    blocked = _owner_only()
    if blocked:
        return blocked
    if body.get("onay") is not True:
        return JSONResponse({"error": "Onay gerekli: {onay: true}"}, status_code=400)
    return await asyncio.to_thread(whatsapp.unlink_and_delete)
