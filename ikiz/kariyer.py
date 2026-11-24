"""Career assistant (C:\\kariyer-asistani) seen from the ikiz panel.

Reads are done here, read-only, straight from the Obsidian vault and data/kb.json, so the tab works even when the
assistant's services are down. Every action (prepare, fill a form, mark as sent, add a listing...) is forwarded to
the assistant's own local application service (127.0.0.1:8790), which owns the visible browser and the
"never submit" lock. Its token and port are read from its info file on each call and never leave this process.

Nothing here submits an application, and no path forwards to anything that could.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx

from .config import CFG, LOG_DIR

try:  # the assistant writes its frontmatter with PyYAML; ikiz does not depend on it
    import yaml as _yaml
except ImportError:  # pragma: no cover - depends on the venv
    _yaml = None

DEFAULT_DIR = r"C:\kariyer-asistani"
OLD_DAYS = 183  # the scanner's board marks listings published more than ~6 months ago as old / evergreen
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---- paths -----------------------------------------------------------------------------------

def _cfg() -> dict:
    return CFG.get("kariyer") or {}


def repo() -> Path:
    return Path(os.environ.get("IKIZ_KARIYER_DIR") or _cfg().get("dir") or DEFAULT_DIR)


def kb_path() -> Path:
    return Path(os.environ.get("KARIYER_KB_JSON") or repo() / "data" / "kb.json")


def vault() -> Path:
    """Same order as the assistant: KARIYER_KASA > mcp/ayarlar.json "kasa" > kb.json "kasa" > ~/Documents/Kariyer."""
    if os.environ.get("KARIYER_KASA"):
        return Path(os.environ["KARIYER_KASA"])
    if _cfg().get("kasa"):
        return Path(_cfg()["kasa"])
    try:
        a = json.loads((repo() / "mcp" / "ayarlar.json").read_text(encoding="utf-8-sig"))
        if a.get("kasa"):
            return Path(a["kasa"])
    except (OSError, ValueError):
        pass
    return Path.home() / "Documents" / "Kariyer"


def available() -> bool:
    return repo().is_dir() and vault().is_dir()


def _service_info_file() -> Path:
    # basvuru/ayarlar.py + servis.py: <browser profile>/../basvuru-servis.json
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "kariyer-asistani" / "tarayici-profili"
    return Path(os.environ.get("KARIYER_PROFIL", str(base))).parent / "basvuru-servis.json"


def _python() -> Path:
    for p in (repo() / ".venv" / "Scripts" / "python.exe", repo() / ".venv" / "bin" / "python"):
        if p.exists():
            return p
    raise FileNotFoundError(f"Kariyer asistanının sanal ortamı yok: {repo() / '.venv'}")


def mcp_port() -> int:
    if os.environ.get("KARIYER_MCP_PORT"):
        return int(os.environ["KARIYER_MCP_PORT"])
    try:
        a = json.loads((repo() / "mcp" / "ayarlar.json").read_text(encoding="utf-8-sig"))
        if (a.get("http") or {}).get("port"):
            return int(a["http"]["port"])
    except (OSError, ValueError):
        pass
    return int(_cfg().get("mcp_port") or 8765)


# ---- frontmatter -----------------------------------------------------------------------------

_FM = re.compile(r"\A\ufeff?---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.S)
_KEY = re.compile(r"^([A-Za-z_][\w\-]*):(?:\s+(.*))?$")


def _scalar(s: str):
    s = s.strip()
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if s == "[]":
        return []
    if s == "{}":
        return {}
    if s.startswith("'") and s.endswith("'") and len(s) >= 2:
        return s[1:-1].replace("''", "'")
    if s.startswith('"') and s.endswith('"') and len(s) >= 2:
        try:
            return json.loads(s)
        except ValueError:
            return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        parts, cur, q = [], "", None
        for ch in s[1:-1]:
            if q:
                cur += ch
                if ch == q:
                    q = None
            elif ch in "'\"":
                q = ch
                cur += ch
            elif ch == ",":
                parts.append(cur)
                cur = ""
            else:
                cur += ch
        if cur.strip():
            parts.append(cur)
        return [_scalar(p) for p in parts]
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return re.sub(r"\s+#.*$", "", s)


def _ind(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _skip_blank(lines: list[str], i: int) -> int:
    while i < len(lines) and not lines[i].strip():
        i += 1
    return i


def _block(lines: list[str], i: int, ind: int):
    i = _skip_blank(lines, i)
    if i >= len(lines) or _ind(lines[i]) < ind:
        return None, i
    ind = _ind(lines[i])
    if not lines[i].strip().startswith("-"):
        return _mapping(lines, i, ind)
    items = []
    while i < len(lines) and _ind(lines[i]) == ind and lines[i].strip().startswith("-"):
        st = lines[i].strip()
        content = st[1:].lstrip()
        if not st.startswith("- ") and st != "-":
            break
        if content and _KEY.match(content) and not content.startswith(("'", '"')):
            lines[i] = " " * (ind + len(st) - len(content)) + content  # the item is a mapping starting here
            v, i = _mapping(lines, i, _ind(lines[i]))
        elif not content:
            v, i = _block(lines, i + 1, ind + 1)
        else:
            v, i = _scalar(content), i + 1
        items.append(v)
        i = _skip_blank(lines, i)
    return items, i


def _mapping(lines: list[str], i: int, ind: int):
    d: dict = {}
    while True:
        i = _skip_blank(lines, i)
        if i >= len(lines) or _ind(lines[i]) < ind:
            break
        st = lines[i].strip()
        if _ind(lines[i]) > ind:  # a wrapped plain scalar: not written by the assistant, skip it
            i += 1
            continue
        if st.startswith("- ") or st == "-":
            break
        m = _KEY.match(st)
        i += 1
        if not m:
            continue
        key, val = m.group(1), (m.group(2) or "").strip()
        if val in ("|", "|-", ">", ">-"):
            block = []
            while i < len(lines) and (_ind(lines[i]) > ind or not lines[i].strip()):
                block.append(lines[i].strip())
                i += 1
            d[key] = ("\n" if val.startswith("|") else " ").join(block).strip()
        elif val:
            d[key] = _scalar(val)
        else:
            j = _skip_blank(lines, i)
            nested = j < len(lines) and (_ind(lines[j]) > ind or (_ind(lines[j]) == ind and lines[j].strip().startswith("- ")))
            d[key], i = _block(lines, j, _ind(lines[j])) if nested else (None, i)
    return d, i


def _subset_yaml(text: str) -> dict:
    """The block-style subset yaml.safe_dump writes (scalars, flow lists, nested block lists and mappings).
    Used only when PyYAML is not installed in ikiz's venv."""
    v, _ = _block(text.splitlines(), 0, 0)
    return v if isinstance(v, dict) else {}


def read_note(path: Path) -> tuple[dict, str]:
    text = Path(path).read_text(encoding="utf-8")
    m = _FM.match(text)
    if not m:
        return {}, text
    fm = None
    if _yaml is not None:
        try:
            fm = _yaml.safe_load(m.group(1))
        except Exception:
            fm = None
    if fm is None:
        fm = _subset_yaml(m.group(1))
    return (fm if isinstance(fm, dict) else {}), m.group(2)


def _jsonable(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def _date(v) -> dt.date | None:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v).strip()[:10])
    except (TypeError, ValueError):
        return None


def _notes(folder: str) -> list[tuple[Path, dict, str]]:
    d = vault() / folder
    out = []
    for p in sorted(d.glob("*.md")) if d.is_dir() else []:
        try:
            fm, body = read_note(p)
        except (OSError, UnicodeDecodeError):
            continue
        out.append((p, fm, body))
    return out


def _section(body: str, title: str) -> str:
    m = re.search(rf"^##\s+{re.escape(title)}\s*$(.*?)(?=^##\s|\Z)", body, re.S | re.M)
    return m.group(1).strip() if m else ""


def _wikilink_stem(v) -> str | None:
    s = str(v or "")
    m = re.search(r"\[\[(?:[^\]|#]*/)?([^\]|#/]+)", s)
    s = m.group(1) if m else s.split("/")[-1]
    return s.removesuffix(".md").strip() or None


# ---- application address rules (basvuru/adres.py; the service has the final say) --------------

_LINKEDIN = re.compile(r"(^|\.|//)linkedin\.com|lnkd\.in", re.I)


def _linkedin(u) -> bool:
    return bool(u) and bool(_LINKEDIN.search(str(u)))


def _apply_url(fm: dict) -> str | None:
    for k in ("basvuru_url", "url"):
        v = str(fm.get(k) or "").strip()
        if re.match(r"^https?://", v) and not _linkedin(v):
            return v
    return None


# ---- listings ------------------------------------------------------------------------------

LIST_KEYS = ("sirket", "baslik", "konum", "konum_sinifi", "calisma", "tur_staj", "alanlar", "durum", "uygunluk",
             "uygunluk_gerekce", "yayin", "bulundu", "son_basvuru", "kaynak", "url", "basvuru_url", "linkedin_url",
             "not", "on_eleme", "tr_uygun", "kisit", "ulke", "konum_ayari", "uygunluk_ham")


def _outputs_dir(stem: str, fm: dict | None = None) -> Path:
    d = vault() / "Ciktilar"
    for c in [stem, str((fm or {}).get("slug") or "")]:
        if c and (d / c).is_dir():
            return d / c
    return d / stem


def _applications_by_listing() -> dict[str, dict]:
    out = {}
    for p, fm, _ in _notes("Basvurular"):
        if fm.get("tur") not in (None, "basvuru"):
            continue
        st = _wikilink_stem(fm.get("ilan"))
        if st:
            out[st] = {"slug": p.stem, "durum": fm.get("durum"), "mod": fm.get("mod"),
                       "tarih_gonderim": _jsonable(fm.get("tarih_gonderim"))}
    return out


def listings() -> list[dict]:
    today = dt.date.today()
    apps = _applications_by_listing()
    out = []
    for p, fm, _ in _notes("Ilanlar"):
        if fm.get("tur") not in (None, "ilan"):
            continue
        d = {k: _jsonable(fm.get(k)) for k in LIST_KEYS}
        d["slug"] = p.stem
        if isinstance(d.get("alanlar"), str):
            d["alanlar"] = [d["alanlar"]]
        pub = _date(fm.get("yayin"))
        d["yas_gun"] = (today - pub).days if pub else None
        d["eski"] = bool(pub and (today - pub).days > OLD_DAYS)
        addr = _apply_url(fm)
        d["doldurulabilir"] = bool(addr)
        d["yalniz_linkedin"] = not addr and (_linkedin(fm.get("url")) or _linkedin(fm.get("linkedin_url"))
                                             or str(fm.get("kaynak") or "").startswith("linkedin"))
        out_dir = _outputs_dir(p.stem, fm)
        d["cikti"] = out_dir.is_dir() and any(out_dir.iterdir())
        d["basvuru"] = apps.get(p.stem)
        out.append(d)
    out.sort(key=lambda x: (x["uygunluk"] is None, -(x["uygunluk"] or 0), x["eski"], x["slug"]))
    return out


_ROW = re.compile(r"^\|\s*(\S+)\s*\|(.*)\|\s*$")
_MARK = {"✅": "karsilaniyor", "🟡": "kismen", "❌": "yok", "❔": "belirsiz"}


def _cells(row: str) -> list[str]:
    # split on unescaped pipes; \| inside wikilinks stays
    return [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", row)]


def _fit_section(text: str) -> dict:
    res: dict = {"satirlar": [], "guclu_yanlar": [], "eksikler": [], "oneriler": [], "teyit_gerekli": [],
                 "onerilen_projeler": []}
    if not text:
        return res
    first = text.splitlines()[0]
    m = re.match(r"\*\*(\d+)/100\*\*\s*—?\s*(.*)", first)
    if m:
        res["puan"], res["ozet"] = int(m.group(1)), m.group(2).strip()
    heads = {"Güçlü yanlar": "guclu_yanlar", "Eksikler": "eksikler", "Öneriler": "oneriler",
             "Teyit gerekli": "teyit_gerekli"}
    cur = None
    for ln in text.splitlines():
        st = ln.strip()
        hm = re.fullmatch(r"\*\*(.+?)\*\*", st)
        if hm and hm.group(1) in heads:
            cur = heads[hm.group(1)]
            continue
        if st.startswith("|"):
            cur = None
            c = _cells(st.strip("|"))
            if len(c) >= 5 and c[0] in _MARK:
                res["satirlar"].append({"durum": _MARK[c[0]], "gereksinim": c[1], "tur": c[2],
                                        "kanit": re.findall(r"\[\[Projeler/([^\]|\\]+)", c[3]), "aciklama": c[4]})
            continue
        if cur and st.startswith("- "):
            res[cur].append(st[2:])
        elif st and cur:
            cur = None
    # projects cited as evidence, most cited first: what to put forward for this listing
    count: dict[str, int] = {}
    for r in res["satirlar"]:
        for s in r["kanit"]:
            count[s] = count.get(s, 0) + 1
    res["onerilen_projeler"] = sorted(count, key=lambda s: -count[s])
    return res


def _files(stem: str, fm: dict | None = None) -> list[dict]:
    d = _outputs_dir(stem, fm)
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.iterdir()):
        if f.is_file() and not f.name.startswith("."):
            st = f.stat()
            out.append({"ad": f.name, "boyut": st.st_size, "degisti": st.st_mtime})
    return out


def _listing_path(slug: str) -> Path:
    slug = Path(str(slug)).name.removesuffix(".md")
    p = vault() / "Ilanlar" / f"{slug}.md"
    if not slug or not p.is_file():
        raise FileNotFoundError(f"İlan bulunamadı: {slug}")
    return p


def listing(slug: str) -> dict:
    p = _listing_path(slug)
    fm, body = read_note(p)
    d = {k: _jsonable(v) for k, v in fm.items()}
    d["slug"] = p.stem
    d["uygunluk_ayrinti"] = _fit_section(_section(body, "Uygunluk"))
    d["metin"] = _section(body, "İlan metni")[:20000]
    m = re.search(r"\*\*Ön eleme \(([^)]*)\):\*\*\s*(.+)", body)
    d["on_eleme_notu"] = m.group(2).strip() if m else None
    d["dosyalar"] = _files(p.stem, fm)
    d["basvuru"] = _applications_by_listing().get(p.stem)
    addr = _apply_url(fm)
    d["doldurulabilir"] = bool(addr)
    d["basvuru_adresi"] = addr
    kb = _kb_raw()
    titles = {x.get("slug"): x.get("baslik") for x in kb.get("projeler", [])}
    d["uygunluk_ayrinti"]["onerilen_projeler"] = [
        {"slug": s, "baslik": titles.get(s) or s} for s in d["uygunluk_ayrinti"]["onerilen_projeler"]]
    # the projects the generated CV actually used (cv-<lang>.kaynak.json written next to each CV)
    used = []
    for f in sorted(_outputs_dir(p.stem, fm).glob("cv-*.kaynak.json")):
        try:
            src = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for x in _project_slugs(src):
            if x not in used:
                used.append(x)
    d["cv_projeleri"] = [{"slug": s, "baslik": titles.get(s) or s} for s in used]
    return d


def _project_slugs(src) -> list[str]:
    """cv-*.kaynak.json: collect every value under a 'proje'/'slug' key that names a kb project."""
    found: list[str] = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("proje", "slug", "proje_slug") and isinstance(v, str):
                    found.append(v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(src)
    return found


# ---- applications ----------------------------------------------------------------------------

WAITING = {"kullanici-gonderdi", "yanit-bekleniyor"}
OPEN = {"hazirlaniyor", "form-dolduruldu"}
IN_PROCESS = {"odev", "mulakat", "teklif"}


def email_status() -> dict:
    """Last read-only Gmail scan for application emails (basvuru/eposta.py writes data/basvuru-eposta.json)."""
    try:
        d = json.loads((repo() / "data" / "basvuru-eposta.json").read_text(encoding="utf-8"))
        return {k: d.get(k) for k in ("son", "not", "gmail", "llm")}
    except (OSError, ValueError):
        return {"son": None, "not": "Gmail kurulmadı", "gmail": False}
FOLLOW_UP_DAYS = 7


def applications() -> dict:
    today = dt.date.today()
    lst, rem = [], []
    for p, fm, body in _notes("Basvurular"):
        if fm.get("tur") not in (None, "basvuru"):
            continue
        stem = _wikilink_stem(fm.get("ilan"))
        ifm: dict = {}
        if stem and (vault() / "Ilanlar" / f"{stem}.md").is_file():
            try:
                ifm = read_note(vault() / "Ilanlar" / f"{stem}.md")[0]
            except (OSError, UnicodeDecodeError):
                ifm = {}
        hist = [ln[2:].strip() for ln in _section(body, "Geçmiş").splitlines() if ln.startswith("- ")]
        d = {k: _jsonable(fm.get(k)) for k in ("sirket", "baslik", "mod", "durum", "tarih_hazirlik", "tarih_gonderim",
                                                "sonraki_adim", "hatirlatma", "uygunluk", "url", "notlar", "kaynak")}
        events = [{k: _jsonable(e.get(k)) for k in ("tarih", "tur", "ozet", "kaynak")}
                  for e in (fm.get("olaylar") or []) if isinstance(e, dict)]
        d.update(slug=p.stem, ilan=stem, gecmis=hist[-12:], olaylar=events[-30:],
                 onay_bekliyor=bool(fm.get("onay_bekliyor")), on_yazi=fm.get("on_yazi") and str(fm.get("on_yazi")),
                 ilan_klasor="Firsatlar" if "Firsatlar/" in str(fm.get("ilan") or "") else "Ilanlar",
                 sirket=d["sirket"] or ifm.get("sirket"), baslik=d["baslik"] or ifm.get("baslik"),
                 son_basvuru=_jsonable(fm.get("son_basvuru") or ifm.get("son_basvuru")),
                 cv=_wikilink_stem(fm.get("cv")) and str(fm.get("cv")))
        lst.append(d)
        label = f"{d['sirket'] or ''} — {d['baslik'] or p.stem}"
        st = d["durum"]
        if st in WAITING:
            due = _date(fm.get("hatirlatma"))
            if due is None and _date(fm.get("tarih_gonderim")):
                due = _date(fm.get("tarih_gonderim")) + dt.timedelta(days=FOLLOW_UP_DAYS)
            if due and due <= today:
                draft = _outputs_dir(stem or p.stem) / "takip-epostasi.md"
                rem.append({"basvuru": p.stem, "etiket": label, "tur": "takip",
                            "mesaj": f"{due.isoformat()} itibarıyla takip zamanı; yanıt yoksa takip e-postası yaz"
                                     + (" (taslak hazır)" if draft.exists() else ""),
                            "taslak": draft.name if draft.exists() else None})
        elif st in OPEN:
            last = _date(d["son_basvuru"])
            if last and 0 <= (last - today).days <= 3:
                rem.append({"basvuru": p.stem, "etiket": label, "tur": "son-tarih",
                            "mesaj": f"Son başvuru {last.isoformat()} ({(last - today).days} gün kaldı)"})
            if st == "form-dolduruldu":
                rem.append({"basvuru": p.stem, "etiket": label, "tur": "gonderilmedi",
                            "mesaj": "Form dolduruldu ama 'Gönderdim' işaretlenmedi. Gönderdiysen işaretle."})
        elif st in IN_PROCESS:
            rem.append({"basvuru": p.stem, "etiket": label, "tur": st,
                        "mesaj": {"mulakat": "Görüşme aşaması", "odev": "Ödev/test bekliyor",
                                  "teklif": "Teklif geldi: değerlendir ve yanıtla"}[st]})
        if d["onay_bekliyor"]:
            rem.append({"basvuru": p.stem, "etiket": label, "tur": "onay",
                        "mesaj": "E-postadan bulundu: bu başvuruyu sen mi gönderdin?"})
    lst.sort(key=lambda x: str(x.get("tarih_gonderim") or x.get("tarih_hazirlik") or ""), reverse=True)
    return {"basvurular": lst, "hatirlatmalar": rem, "eposta": email_status()}


# ---- outputs (CV files) ----------------------------------------------------------------------

def output_file(slug: str, name: str) -> Path:
    """A file in Ciktilar/<listing>/: a bare file name, never a path out of that folder."""
    if not name or name != Path(name).name or name.startswith("."):
        raise PermissionError("Geçersiz dosya adı")
    stem = Path(str(slug)).name.removesuffix(".md")
    base = (vault() / "Ciktilar").resolve()
    d = _outputs_dir(stem).resolve()
    f = (d / name).resolve()
    if base not in d.parents or f.parent != d or not f.is_file():
        raise FileNotFoundError(f"Dosya yok: {name}")
    return f


def outputs() -> list[dict]:
    """Every Ciktilar/<listing> folder that has files, newest first."""
    d = vault() / "Ciktilar"
    out = []
    names = {p.stem: fm for p, fm, _ in _notes("Ilanlar")}
    for sub in sorted(d.iterdir()) if d.is_dir() else []:
        if not sub.is_dir():
            continue
        fl = _files(sub.name)
        if not fl:
            continue
        fm = names.get(sub.name, {})
        out.append({"ilan": sub.name, "sirket": fm.get("sirket"), "baslik": fm.get("baslik"),
                    "ilan_var": sub.name in names, "dosyalar": fl, "degisti": max(f["degisti"] for f in fl)})
    out.sort(key=lambda x: -x["degisti"])
    return out


def open_folder(slug: str) -> dict:
    stem = Path(str(slug)).name.removesuffix(".md")
    d = _outputs_dir(stem)
    if not d.is_dir():
        raise FileNotFoundError("Bu ilan için henüz çıktı klasörü yok; önce 'Sadece hazırla'.")
    if not hasattr(os, "startfile"):
        raise RuntimeError("Klasör açma yalnız Windows'ta")
    os.startfile(str(d))  # noqa: S606 (a folder in the vault, on the user's click)
    return {"klasor": str(d)}


# ---- knowledge base ----------------------------------------------------------------------------

_kb_cache: dict = {"mtime": None, "data": {}}


def _kb_raw() -> dict:
    p = kb_path()
    try:
        mt = p.stat().st_mtime
    except OSError:
        return {}
    if _kb_cache["mtime"] != mt:
        try:
            _kb_cache["data"] = json.loads(p.read_text(encoding="utf-8"))
            _kb_cache["mtime"] = mt
        except (OSError, ValueError):
            return {}
    return _kb_cache["data"]


PROJECT_KEYS = ("slug", "baslik", "ozet", "donem", "tahmini", "stack", "alanlar", "rol", "one_cikanlar", "metrikler",
                "gorunurluk", "guven", "tip", "onem", "taslak")


def knowledge() -> dict:
    kb = _kb_raw()
    if not kb:
        raise FileNotFoundError(f"Bilgi bankası özeti yok: {kb_path()}")
    prof = kb.get("profil") or {}
    # contact details stay out of the panel (it can be opened from another device)
    profile = {k: prof.get(k) for k in ("ad", "unvan", "konum", "github", "egitim", "diller", "sertifikalar",
                                         "ilgi_alanlari", "alanlar_ozet", "deneyim")}
    return {"uretim": kb.get("uretim"), "profil": _jsonable(profile), "alanlar": _jsonable(kb.get("alanlar") or []),
            "beceriler": _jsonable(kb.get("beceriler") or []), "proje_sayisi": kb.get("proje_sayisi"),
            "projeler": [_jsonable({k: x.get(k) for k in PROJECT_KEYS}) for x in kb.get("projeler") or []]}


# ---- opportunities (hackathons, competitions, scholarships...; Firsatlar/ is being added) -------------

def opportunities() -> list[dict]:
    out = []
    today = dt.date.today()
    apps = _applications_by_listing()
    for p, fm, body in _notes("Firsatlar"):
        if fm.get("tur") not in (None, "firsat"):
            continue
        d = {k: _jsonable(v) for k, v in fm.items() if not isinstance(v, (dict,)) or k == "alanlar"}
        d["slug"] = p.stem
        d["basvuru"] = apps.get(p.stem)
        last = _date(fm.get("son_basvuru"))
        d["kalan_gun"] = (last - today).days if last else None
        if not d.get("ozet"):
            para = next((x.strip() for x in body.split("\n\n") if x.strip() and not x.lstrip().startswith(("#", "[", "|", ">"))), "")
            d["ozet"] = para[:400] or None
        out.append(d)
    # open ones with a deadline first (soonest), then those without a date, closed / past ones last; ties by fit
    def group(x):
        if x["kalan_gun"] is not None and x["kalan_gun"] < 0 or x.get("acik") == "kapali":
            return 2
        return 1 if x["kalan_gun"] is None else 0
    out.sort(key=lambda x: (group(x), x["kalan_gun"] if group(x) == 0 else 0, -(x.get("uygunluk") or 0)))
    return out


# ---- company network and people (Sirketler/, Kisiler/; written by ilan.sirket, ilan.kisi, ilan.ice_aktar) --------

_COMPANY_KEYS = ("ad", "tur_sirket", "sektor", "ulke", "merkez", "web", "uzaktan", "uzaktan_notu", "turkiye_baglantisi",
                 "kariyer_sayfasi", "ats", "taramaya_ekle", "kaynaklar", "arastirma", "taslak", "dogrulanmadi",
                 "arastirma_notu", "guncelleme")
_WIKI_SIRKET = re.compile(r"\[\[(?:Sirketler/)?([^\]|#]+)(?:\|([^\]]*))?\]\]")
_NOT_A_CHANNEL = re.compile(r"(?i)^(mailto:|tel:|sms:)|@[\w-]+\.[a-z]{2,}$")


def companies() -> list[dict]:
    """Sirketler/ notes: Turkey-connected ones first, drafts (stubs) last."""
    out = []
    for p, fm, _body in _notes("Sirketler"):
        if fm.get("tur") not in (None, "sirket"):
            continue
        d = {k: _jsonable(fm.get(k)) for k in _COMPANY_KEYS if fm.get(k) not in (None, "", [])}
        d["slug"] = p.stem
        rel = []
        for x in fm.get("iliskili") or []:
            m = _WIKI_SIRKET.search(str(x))
            if m:
                rel.append({"slug": m.group(1).strip(), "ad": (m.group(2) or m.group(1)).strip()})
        d["iliskili"] = rel
        d["iliskili_ayrinti"] = _jsonable([x for x in fm.get("iliskili_ayrinti") or [] if isinstance(x, dict)])
        out.append(d)
    out.sort(key=lambda x: (not x.get("turkiye_baglantisi"), bool(x.get("taslak")), str(x.get("ad", "")).lower()))
    return out


def people() -> list[dict]:
    """Kisiler/ notes: public professional information only (the notes hold no personal e-mail/phone; channels that look
    like one are dropped here too). Outreach drafts are shown read-only; nothing is ever sent from the panel."""
    out = []
    for p, fm, body in _notes("Kisiler"):
        if fm.get("tur") not in (None, "kisi"):
            continue
        sirket = _WIKI_SIRKET.search(str(fm.get("sirket", "")))
        kanal = [str(k) for k in (fm.get("kanal") or []) if str(k).startswith("http") and not _NOT_A_CHANNEL.search(str(k))]
        out.append({"slug": p.stem, "ad": fm.get("ad"), "rol": fm.get("rol"), "neden": fm.get("neden"),
                    "sirket": (sirket.group(2) or sirket.group(1)).strip() if sirket else str(fm.get("sirket") or ""),
                    "sirket_slug": sirket.group(1).strip() if sirket else None, "kanal": kanal,
                    "kanal_notu": fm.get("kanal_notu"), "kaynak": fm.get("kaynak"), "guncellik": fm.get("guncellik"),
                    "turkiye_baglantisi": fm.get("turkiye_baglantisi"), "durum": fm.get("durum"),
                    "arastirma": bool(fm.get("arastirma")), "taslaklar": _section(body, "Mesaj taslakları") or None})
    out.sort(key=lambda x: (str(x.get("sirket") or "").lower(), str(x.get("ad") or "").lower()))
    return out


# ---- status --------------------------------------------------------------------------------

def _service_info() -> dict | None:
    try:
        d = json.loads(_service_info_file().read_text(encoding="utf-8"))
        return d if d.get("port") and d.get("token") else None
    except (OSError, ValueError):
        return None


def _probe(port: int, path: str) -> dict | None:
    # a closed loopback port takes Windows ~2 s to refuse; a local server that is up accepts at once
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.4).close()
    except OSError:
        return None
    try:
        r = httpx.get(f"http://127.0.0.1:{port}{path}", timeout=2)
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def last_scan() -> dict:
    meta = vault() / "Panolar" / ".ilan-pano.json"
    board = vault() / "Panolar" / "Ilanlar.md"
    out: dict = {"zaman": None}
    try:
        d = json.loads(meta.read_text(encoding="utf-8"))
        oz = d.get("ozet") or {}
        out.update(zaman=oz.get("tarama"), yeni=oz.get("yeni"), llm=oz.get("llm"),
                   kaynak_sayisi=len(oz.get("kaynaklar") or {}),
                   hatali_kaynak=sum(1 for v in (oz.get("kaynaklar") or {}).values() if not str(v).startswith("ok")),
                   gmail_notu=d.get("gmail_notu") or None, elle=len(d.get("elle") or []))
    except (OSError, ValueError):
        pass
    for f in (meta, board):
        if f.exists():
            out["dosya_zamani"] = f.stat().st_mtime
            break
    return out


_starting: dict[str, float] = {}


def status() -> dict:
    if not available():
        return {"var": False, "dizin": str(repo()), "kasa": str(vault())}
    info = _service_info()
    svc = None
    if info:
        h = _probe(int(info["port"]), "/api/saglik")
        if h:
            svc = {"port": info["port"], "surum": h.get("surum")}
    port = mcp_port()
    mcp = _probe(port, "/saglik")
    now = time.time()
    return {"var": True, "dizin": str(repo()), "kasa": str(vault()),
            "servis": {"calisiyor": bool(svc), **(svc or {}),
                       "basliyor": not svc and now - _starting.get("servis", 0) < 40},
            "mcp": {"calisiyor": mcp is not None, "port": port,
                    "basliyor": mcp is None and now - _starting.get("mcp", 0) < 40},
            "tarama": last_scan(), "kb_uretim": _kb_raw().get("uretim"),
            "firsat_klasoru": (vault() / "Firsatlar").is_dir(), "sirket_klasoru": (vault() / "Sirketler").is_dir(),
            "kisi_klasoru": (vault() / "Kisiler").is_dir()}


_start_lock = threading.Lock()


def start(which: str) -> dict:
    """Starts the assistant's application service or its MCP/REST server, detached, without a console window.
    The service opens its browser window only when a form is filled."""
    if which not in ("servis", "mcp"):
        raise ValueError("servis ya da mcp")
    with _start_lock:
        st = status()
        if st.get(which, {}).get("calisiyor"):
            return {"zaten": True}
        if time.time() - _starting.get(which, 0) < 40:
            return {"basliyor": True}
        py = _python()
        if which == "servis":
            args = [str(py), "-m", "basvuru", "servis", "--arayuzu-acma"]
            args += [a for a in os.environ.get("IKIZ_KARIYER_SERVIS_ARGS", "").split() if a == "--gizli-tarayici"]
        else:
            args = [str(py), str(repo() / "mcp" / "sunucu.py"), "--http", "--port", str(mcp_port())]
        log = LOG_DIR / f"kariyer-{which}.log"
        flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        with open(log, "ab") as fh:
            try:
                proc = subprocess.Popen(args, cwd=str(repo()), env=env, stdout=fh, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, creationflags=flags)
            except OSError:  # breakaway refused by the job ikiz runs in: start inside it instead
                proc = subprocess.Popen(args, cwd=str(repo()), env=env, stdout=fh, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, creationflags=flags & ~getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
        _starting[which] = time.time()
        return {"pid": proc.pid, "log": str(log)}


# ---- the application service (actions) -------------------------------------------------------

# the only service endpoints the panel can reach; none of them submits anything (servis.py)
GET_PATHS = {"tarayici", "kopyalanacaklar", "is", "gunluk", "gecmis"}
POST_PATHS = {"ilan_ekle", "hazirla", "doldur", "bu_sayfa", "gonderdim", "durum", "basvurdum", "onay", "olay"}
# "kullanici-gonderdi" only via gonderdim / basvurdum (the user's own statement)
USER_STATES = {"yanit-bekleniyor", "odev", "mulakat", "teklif", "olumsuz", "olumlu", "vazgecildi"}


def service(method: str, path: str, body: dict | None = None, params: dict | None = None, timeout: float = 30):
    head = path.split("/", 1)[0]
    if (method == "GET" and head not in GET_PATHS) or (method == "POST" and head not in POST_PATHS):
        raise PermissionError(f"İzin verilmeyen işlem: {path}")
    info = _service_info()
    if not info:
        raise ConnectionError("Başvuru servisi çalışmıyor; durum çubuğundan başlat.")
    url = f"http://127.0.0.1:{info['port']}/api/{path}"
    try:
        r = httpx.request(method, url, json=body if method == "POST" else None, params=params,
                          headers={"X-Kariyer-Token": info["token"]}, timeout=httpx.Timeout(timeout, connect=3))
    except httpx.ConnectError:
        raise ConnectionError("Başvuru servisi çalışmıyor; durum çubuğundan başlat.") from None
    try:
        data = r.json()
    except ValueError:
        data = {"hata": r.text[:300]}
    if r.status_code >= 400:
        msg = data.get("hata") if isinstance(data, dict) else str(data)
        if r.status_code == 401:
            msg = "Başvuru servisi token'ı tutmadı (servis yeniden başlamış olabilir); tekrar dene."
        exc = FileNotFoundError if r.status_code == 404 else ValueError
        raise exc(msg or f"servis {r.status_code}")
    return data
