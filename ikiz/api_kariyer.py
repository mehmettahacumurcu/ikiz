"""/api/kariyer*: the career assistant's tab (see kariyer.py). Career data lives on one PC only (PC1); the panel
opened on any PC asks that PC's agent. No route here submits an application."""
import asyncio
import re

from fastapi import APIRouter
from fastapi.responses import FileResponse

from . import kariyer
from .events import bus

router = APIRouter(prefix="/api/kariyer")


def _need():
    if not kariyer.available():
        raise FileNotFoundError("Kariyer asistanı bu PC'de yok")


@router.get("/durum")
async def status():
    st = await asyncio.to_thread(kariyer.status)
    if st.get("var") and st["servis"]["calisiyor"]:
        try:  # the visible browser's state: lets the tab ask "did you send it?" after a thank-you page
            st["tarayici"] = await asyncio.to_thread(kariyer.service, "GET", "tarayici", None, None, 3)
        except (OSError, ValueError, PermissionError):
            st["tarayici"] = None
    return st


@router.get("/ilanlar")
async def listings():
    _need()
    return {"ilanlar": await asyncio.to_thread(kariyer.listings)}


@router.get("/ilan")
async def listing(slug: str):
    _need()
    return await asyncio.to_thread(kariyer.listing, slug)


@router.get("/basvurular")
async def applications():
    _need()
    return await asyncio.to_thread(kariyer.applications)


@router.get("/ciktilar")
async def outputs():
    _need()
    return {"ciktilar": await asyncio.to_thread(kariyer.outputs)}


@router.get("/dosya")
async def output_file(ilan: str, ad: str, indir: bool = False):
    _need()
    f = await asyncio.to_thread(kariyer.output_file, ilan, ad)
    media = {".pdf": "application/pdf", ".md": "text/plain; charset=utf-8", ".json": "application/json",
             ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}.get(f.suffix.lower())
    return FileResponse(f, filename=f.name, media_type=media, content_disposition_type="attachment" if indir else "inline",
                        headers={"Cache-Control": "no-store"})


@router.get("/kb")
async def knowledge():
    _need()
    return await asyncio.to_thread(kariyer.knowledge)


@router.get("/firsatlar")
async def opportunities():
    _need()
    st = await asyncio.to_thread(kariyer.status)
    return {"firsatlar": await asyncio.to_thread(kariyer.opportunities), "klasor": st.get("firsat_klasoru", False)}


@router.get("/sirketler")
async def companies():
    """Company network (Sirketler/ notes in the vault)."""
    _need()
    return {"sirketler": await asyncio.to_thread(kariyer.companies)}


@router.get("/kisiler")
async def people():
    """People one could reach (Kisiler/ notes): public professional info, read-only drafts; nothing is sent."""
    _need()
    return {"kisiler": await asyncio.to_thread(kariyer.people)}


@router.post("/baslat")
async def start(body: dict):
    _need()
    r = await asyncio.to_thread(kariyer.start, str(body.get("hangi", "")))
    if r.get("pid"):
        bus.emit("system", "Kariyer: " + ("başvuru servisi" if body.get("hangi") == "servis" else "MCP/REST sunucusu")
                 + " başlatılıyor", f"pid {r['pid']}")
    return r


@router.post("/klasor")
async def open_folder(body: dict):
    _need()
    return await asyncio.to_thread(kariyer.open_folder, str(body.get("ilan", "")))


# ---- actions: forwarded to the assistant's application service (127.0.0.1:8790) ------------------

def _slug(body: dict, key: str = "ilan") -> str:
    v = str(body.get(key) or "").strip()
    if not v:
        raise ValueError(f"{key} gerekli")
    return v


@router.post("/ilan_ekle")
async def add_listing(body: dict):
    url, text = str(body.get("url") or "").strip(), str(body.get("metin") or "").strip()
    if not url and not text:
        raise ValueError("Adres ya da ilan metni gerekli")
    # parsing may ask the assistant's LLM: give it time
    return await asyncio.to_thread(kariyer.service, "POST", "ilan_ekle", {"url": url, "metin": text}, None, 600)


@router.post("/hazirla")
async def prepare(body: dict):
    """'Sadece hazırla': CV, cover letter and form answers into Ciktilar/<listing>/. Returns a job id."""
    return await asyncio.to_thread(kariyer.service, "POST", "hazirla", {"ilan": _slug(body), "mod": "sadece-hazirla"})


@router.post("/doldur")
async def fill(body: dict):
    """'Formu doldur': the service opens the application page in its own browser window, fills it and stops.
    It never presses submit; the user does, in that window. Returns a job id."""
    return await asyncio.to_thread(kariyer.service, "POST", "doldur", {"ilan": _slug(body)})


@router.post("/bu_sayfa")
async def fill_this_page(body: dict):
    """Multi-step forms: fill the page now open in the service's window (after the user pressed Next). Never submits."""
    return await asyncio.to_thread(kariyer.service, "POST", "bu_sayfa", {"ilan": body.get("ilan") or None})


@router.get("/is/{job}")
async def job(job: str):
    if not job.isalnum():
        raise ValueError("iş kimliği")
    return await asyncio.to_thread(kariyer.service, "GET", f"is/{job}")


@router.get("/kopyalanacaklar")
async def answers(ilan: str):
    return await asyncio.to_thread(kariyer.service, "GET", "kopyalanacaklar", None, {"ilan": ilan}, 60)


@router.post("/gonderdim")
async def sent(body: dict):
    """Only the user's own statement, from their click: records that THEY submitted the application."""
    return await asyncio.to_thread(kariyer.service, "POST", "gonderdim", {"basvuru": _slug(body, "basvuru")})


@router.post("/durum")
async def set_state(body: dict):
    state = str(body.get("durum") or "")
    if state not in kariyer.USER_STATES:
        raise ValueError(f"durum: {', '.join(sorted(kariyer.USER_STATES))} (gönderim için 'Gönderdim')")
    return await asyncio.to_thread(kariyer.service, "POST", "durum",
                                   {"basvuru": _slug(body, "basvuru"), "durum": state,
                                    "notlar": str(body.get("notlar") or body.get("not") or "")[:500] or None})


def _date_arg(v) -> str | None:
    v = str(v or "").strip()
    if not v:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        raise ValueError("tarih YYYY-AA-GG olmalı")
    return v


@router.post("/basvurdum")
async def applied(body: dict):
    """"Başvurdum": the user says THEY applied to a listing or an opportunity (on the company's site, by e-mail...).
    Opens or updates the Basvurular note: sent, date, which CV / cover letter. Nothing is sent from here."""
    return await asyncio.to_thread(kariyer.service, "POST", "basvurdum",
                                   {"hedef": _slug(body, "hedef"), "tarih": _date_arg(body.get("tarih")),
                                    "not": str(body.get("not") or "")[:500] or None})


@router.post("/onay")
async def confirm(body: dict):
    """A note opened from an e-mail asks "did you send this?": the user's answer."""
    return await asyncio.to_thread(kariyer.service, "POST", "onay",
                                   {"basvuru": _slug(body, "basvuru"), "ben_gonderdim": bool(body.get("ben_gonderdim"))})


@router.post("/olay")
async def add_note(body: dict):
    text = str(body.get("not") or "").strip()[:500]
    if not text:
        raise ValueError("not boş")
    return await asyncio.to_thread(kariyer.service, "POST", "olay", {"basvuru": _slug(body, "basvuru"), "not": text})
