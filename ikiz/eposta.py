"""The user's e-mail for the local models, read only (IMAP; Gmail by default), shaped so a model can understand it:
header + clean text (HTML stripped, quoted history and signatures cut), attachments as text (plain text, PDF), image
attachments for a vision model, and a daily / weekly digest grouped into important, waiting for a reply, work and
internship.

Credentials: ONE Gmail app password for ikiz and the career assistant (C:\\kariyer-asistani, which scans job mail):
the python-keyring entry "kariyer-asistani-gmail" / <address> in the Windows Credential Manager (wincred.read_keyring).
The address comes from <ikiz>/eposta.json, else from the assistant's own gmail.json. The user types the password in
`python -m ikiz.eposta_kur` (getpass) or in the assistant's `python -m ilan.gmail_kurulum` - whichever runs first;
the other finds it. ikiz never shows, writes or logs the password.

Read only, by construction:
- mailboxes are opened with EXAMINE (imaplib select(readonly=True));
- bodies and headers are fetched with BODY.PEEK[...] only, so unread mail stays unread;
- no STORE / COPY / MOVE / EXPUNGE / APPEND is ever sent;
- attachments are turned into text in memory, never saved or opened by a program.
Mail text is masked (one-time codes, reset/verification links, secrets) and labelled untrusted (okuma.py).

IKIZ_EPOSTA_SAHTE=<folder>: tests only - a fake IMAP server backed by .eml files (eposta_sahte.py).
"""
import base64
import datetime as dt
import email
import email.policy
import email.utils
import html
import imaplib
import io
import json
import os
import re
from collections import Counter

from pathlib import Path

from .config import LOG_DIR, ROOT
from .okuma import ReadError, mask, parse_range

# shared with the career assistant (ilan/gmail.py KEYRING_SERVIS); IKIZ_EPOSTA_KEYRING / _CONF: tests only
KEYRING_SERVICE = os.environ.get("IKIZ_EPOSTA_KEYRING") or "kariyer-asistani-gmail"
CONF = Path(os.environ.get("IKIZ_EPOSTA_CONF") or ROOT / "eposta.json")
MAX_TEXT = 12000
MAX_ATTACH_TEXT = 20000
MAX_IMAGE = 4 * 1024 * 1024
MAX_LIST = 40
MAX_BODIES = 60  # digest: bodies read for sorting (newest first)
HEADERS = "BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE)]"
TEXT_EXT = (".txt", ".csv", ".md", ".json", ".xml", ".log", ".ics", ".vcf", ".html", ".htm")


# ---- the account (shared with the career assistant) -----------------------------------------------------

def _kariyer_gmail_json():
    """The career assistant's gmail.json ({"adres"}), where its own setup writes it."""
    if os.environ.get("IKIZ_EPOSTA_KARIYER_JSON"):  # tests only
        return Path(os.environ["IKIZ_EPOSTA_KARIYER_JSON"])
    try:
        from . import kariyer
        repo = kariyer.repo()
    except Exception:  # noqa: BLE001 - not installed
        return None
    veri = repo / "data" / "ilan"
    try:
        a = json.loads((repo / "ilan" / "ayarlar.json").read_text(encoding="utf-8"))
        veri = a.get("veri") and type(repo)(a["veri"]) or veri
    except (OSError, ValueError):
        pass
    return veri / "gmail.json"


def account():
    """{"adres", "sunucu", "port", "kaynak"} or None when e-mail is not set up on this PC."""
    try:
        a = json.loads(CONF.read_text(encoding="utf-8"))
        if a.get("adres"):
            return {"sunucu": "imap.gmail.com", "port": 993, "kaynak": "ikiz", **a}
    except (OSError, ValueError):
        pass
    p = _kariyer_gmail_json()
    try:
        a = json.loads(p.read_text(encoding="utf-8")) if p else {}
        if a.get("adres"):
            return {"adres": a["adres"], "sunucu": "imap.gmail.com", "port": 993, "kaynak": "kariyer-asistani"}
    except (OSError, ValueError):
        pass
    return None


def _password(adres):
    from . import wincred
    try:
        return wincred.read_keyring(KEYRING_SERVICE, adres)
    except OSError:
        return None


def status():
    if os.environ.get("IKIZ_EPOSTA_SAHTE"):
        return {"kurulu": True, "adres": "sahte@test", "sahte": True}
    a = account()
    if not a:
        return {"kurulu": False}
    return {"kurulu": bool(_password(a["adres"])), "adres": a["adres"], "sunucu": a.get("sunucu"),
            "kaynak": a.get("kaynak"), "paylasilan_sifre": f"{KEYRING_SERVICE} (kariyer asistanıyla ortak)"}


def _connect():
    if os.environ.get("IKIZ_EPOSTA_SAHTE"):
        from .eposta_sahte import FakeIMAP
        return FakeIMAP(os.environ["IKIZ_EPOSTA_SAHTE"])
    a = account()
    if not a:
        raise ReadError("E-posta kurulmamış. Kullanıcı bu PC'de 'python -m ikiz.eposta_kur' çalıştırmalı "
                        "(panel: E-posta / WhatsApp → Kurulum).")
    pw = _password(a["adres"])
    if not pw:
        raise ReadError("Gmail uygulama şifresi Kimlik Bilgisi Yöneticisi'nde yok; kurulumu yeniden çalıştır.")
    imap = imaplib.IMAP4_SSL(a.get("sunucu") or "imap.gmail.com", int(a.get("port") or 993), timeout=30)
    try:
        imap.login(a["adres"], pw)
    except imaplib.IMAP4.error as e:
        raise ReadError(f"E-postaya giriş olmadı: {e}. Uygulama şifresini ve IMAP'in açık olduğunu kontrol et.") from None
    finally:
        pw = None
    return imap


# ---- mailbox names (IMAP modified UTF-7) ------------------------------------------------------------

def _utf7_encode(s):
    out, buf = [], []

    def flush():
        if buf:
            b = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(b).decode().rstrip("=").replace("/", ",") + "-")
            buf.clear()
    for ch in s:
        if 0x20 <= ord(ch) <= 0x7e:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def _utf7_decode(s):
    def dec(m):
        t = m.group(1)
        if not t:
            return "&"
        t = t.replace(",", "/")
        return base64.b64decode(t + "=" * (-len(t) % 4)).decode("utf-16-be")
    return re.sub(r"&([^-]*)-", dec, s)


def _mailboxes(imap):
    """[(name, flags)] from LIST."""
    typ, data = imap.list()
    out = []
    for line in data or []:
        if not line:
            continue
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', text)
        if m:
            out.append((_utf7_decode(m.group("name").strip().strip('"')), m.group("flags")))
    return out


def _resolve(imap, klasor):
    k = (klasor or "INBOX").strip()
    if k.lower() in ("tum", "tüm", "all", "hepsi", "tum postalar", "tüm postalar"):
        hit = next((n for n, f in _mailboxes(imap) if "\\All" in f), None)
        if not hit:
            raise ReadError("Tüm postalar klasörü bulunamadı; klasor=INBOX kullan")
        return hit
    if k.upper() == "INBOX":
        return "INBOX"
    names = [n for n, _ in _mailboxes(imap)]
    hit = next((n for n in names if n.lower() == k.lower()), None)
    if not hit:
        raise ReadError(f"Klasör yok: {k}. Var olanlar: {', '.join(names[:20])}")
    return hit


def _examine(imap, name):
    """Opens a mailbox READ ONLY (EXAMINE)."""
    typ, data = imap.select('"' + _utf7_encode(name).replace('"', '\\"') + '"', readonly=True)
    if typ != "OK":
        raise ReadError(f"Klasör açılamadı: {name}")
    return name


# ---- text a model can read ---------------------------------------------------------------------------

def _uid_of(meta):
    m = re.search(rb"UID (\d+)", meta if isinstance(meta, bytes) else str(meta).encode())
    return m.group(1).decode() if m else None


def _flags(meta):
    m = re.search(rb"FLAGS \(([^)]*)\)", meta if isinstance(meta, bytes) else str(meta).encode())
    return set(m.group(1).decode().split()) if m else set()


def _pairs(data):
    """imaplib FETCH data -> [(meta bytes, payload bytes)]."""
    return [(x[0], x[1]) for x in data or [] if isinstance(x, tuple) and len(x) >= 2]


def _addr(v):
    name, addr = email.utils.parseaddr(str(v or ""))
    return f"{name} <{addr}>" if name and addr else (addr or name)


def _date(v):
    try:
        d = email.utils.parsedate_to_datetime(str(v))
        return d.astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, IndexError):
        return str(v or "")[:25]


def _headers(raw):
    m = email.message_from_bytes(raw, policy=email.policy.default)
    return {"gonderen": _addr(m.get("From")), "alici": _addr(m.get("To")), "konu": mask(str(m.get("Subject") or ""))[0],
            "tarih": _date(m.get("Date"))}


def html_text(h):
    h = re.sub(r"(?is)<(script|style|head|title)\b.*?</\1>", " ", h)
    h = re.sub(r"(?is)<blockquote\b.*?</blockquote>", "\n[alıntı]\n", h)  # quoted history in HTML mail
    h = re.sub(r'(?is)<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', lambda x: f" {x.group(2)} ({x.group(1)}) ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>|</h\d>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html.unescape(h)
    h = re.sub(r"[ \t\xa0\u200b\u200c]+", " ", h)
    return re.sub(r"\n\s*\n+", "\n\n", h).strip()


# where the quoted history of a reply starts ("On ... wrote:", Outlook's "From:/Sent:" block, Gmail's Turkish line)
QUOTE_START = re.compile(r"(?im)^(?:>?\s*)(on .{6,120}wrote:|.{6,160}(?:tarihinde|tarihinde,).{0,120}(?:yazdı|şunu yazdı):|"
                         r"-{2,}\s*(?:original message|orijinal ileti|forwarded message|iletilen ileti)\s*-{2,}|"
                         r"(?:from|kimden|gönderen)\s*:.*\n\s*(?:sent|date|tarih|gönderildi)\s*:)")
SIGNATURE = re.compile(r"(?m)^(--|__|—)\s*$|^(sent from my|iphone'umdan gönderildi|android için outlook)", re.I)


def clean_text(text):
    """-> (clean text, cut line count): quoted replies, signatures, long tracking links and blank runs trimmed."""
    lines = text.replace("\r\n", "\n").split("\n")
    cut = 0
    m = QUOTE_START.search("\n".join(lines))
    if m:
        head = "\n".join(lines)[:m.start()]
        cut += len(lines) - head.count("\n") - 1
        lines = head.split("\n")
    kept, quoted = [], 0
    for ln in lines:
        if ln.lstrip().startswith(">"):
            quoted += 1
            continue
        kept.append(ln)
    cut += quoted
    text = "\n".join(kept)
    s = SIGNATURE.search(text)
    if s and s.start() > len(text) * 0.4:  # a signature near the end; not a "--" in the first lines
        cut += text[s.start():].count("\n") + 1
        text = text[:s.start()]
    text = re.sub(r"https?://([^/\s]+)/\S{60,}", lambda x: f"https://{x.group(1)}/…", text)  # tracking links
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, cut


def _body(m):
    part = m.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError):
        text = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    return html_text(text) if part.get_content_type() == "text/html" else text


def _kind(ctype, name):
    n = (name or "").lower()
    if ctype == "application/pdf" or n.endswith(".pdf"):
        return "pdf"
    if ctype.startswith("text/") or n.endswith(TEXT_EXT):
        return "metin"
    if ctype.startswith("image/"):
        return "resim"
    return None


def _attachments(m):
    out = []
    for i, p in enumerate(m.iter_attachments(), 1):
        payload = p.get_payload(decode=True) or b""
        kind = _kind(p.get_content_type(), p.get_filename())
        out.append({"no": i, "ad": p.get_filename() or "(adsız)", "tur": p.get_content_type(), "boyut": len(payload),
                    "okunabilir": kind or False})
    return out


def pdf_text(data, limit=MAX_ATTACH_TEXT):
    """Text of a PDF (pypdf, in memory). Scanned pages without a text layer come back empty."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ReadError("PDF okumak için pypdf gerekli: bu PC'de ikiz klasöründe 'uv sync' çalıştır") from None
    try:
        r = PdfReader(io.BytesIO(data))
        if r.is_encrypted:
            try:
                r.decrypt("")
            except Exception:  # noqa: BLE001
                raise ReadError("PDF şifreli; okunamıyor") from None
        out, n = [], 0
        for i, page in enumerate(r.pages, 1):
            t = (page.extract_text() or "").strip()
            if t:
                out.append(f"[sayfa {i}]\n{t}")
                n += len(t)
            if n > limit:
                break
        text = "\n\n".join(out)
        return text, len(r.pages)
    except ReadError:
        raise
    except Exception as e:  # noqa: BLE001 - a broken PDF is the mail's problem, not ikiz's
        raise ReadError(f"PDF okunamadı ({e.__class__.__name__})") from None


# ---- the tools --------------------------------------------------------------------------------------------

def _imap_date(d):
    return f"{d.day:02d}-{['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][d.month - 1]}-{d.year}"


def _quote(v):
    return '"' + str(v).replace("\\", "").replace('"', "'") + '"'


def _criteria(imap, sorgu, gonderen, since, before):
    """-> (criteria, text key, text value). The free text goes last: when it is not ASCII it is sent as a literal
    with CHARSET UTF-8 (imaplib can send one literal, at the end of the command)."""
    caps = imap.capabilities if hasattr(imap, "capabilities") else ()
    gmail = any("X-GM-EXT-1" in (c.decode() if isinstance(c, bytes) else str(c)) for c in caps)
    if gmail:  # Gmail's own search syntax: what the user types in Gmail works here
        q = sorgu or ""
        if gonderen:
            q += f" from:{gonderen}"
        if since:
            q += f" after:{since.strftime('%Y/%m/%d')}"
        if before:
            q += f" before:{before.strftime('%Y/%m/%d')}"
        return [], "X-GM-RAW", q.strip() or "in:inbox"
    crit = []
    if gonderen:
        crit += ["FROM", _quote(gonderen.encode("ascii", "ignore").decode())]
    if since:
        crit += ["SINCE", _imap_date(since)]
    if before:
        crit += ["BEFORE", _imap_date(before)]
    if sorgu:
        return crit, "TEXT", sorgu
    return crit or ["ALL"], None, None


def _search_uids(imap, crit, key, value):
    if key and any(ord(c) > 127 for c in value):  # UTF-8 text: CHARSET + the text as a literal
        imap.literal = value.encode("utf-8")
        typ, data = imap.uid("SEARCH", "CHARSET", "UTF-8", *crit, key)
    elif key:
        typ, data = imap.uid("SEARCH", *crit, key, _quote(value))
    else:
        typ, data = imap.uid("SEARCH", *crit)
    if typ != "OK":
        raise ReadError("Arama yapılamadı")
    return (data[0] or b"").split()


def _snippet(raw, n=200):
    m = email.message_from_bytes(raw, policy=email.policy.default)
    text, _ = clean_text(_body(m))
    return mask(" ".join(text.split())[:n])[0]


def search(sorgu="", klasor="INBOX", tarih_araligi="", gonderen="", adet=20):
    """-> [{id, tarih, gonderen, konu, ozet}] newest first: enough for a model to pick what to read."""
    since, before = parse_range(tarih_araligi)
    adet = max(1, min(int(adet or 20), MAX_LIST))
    imap = _connect()
    try:
        box = _examine(imap, _resolve(imap, klasor))
        uids = _search_uids(imap, *_criteria(imap, sorgu.strip(), gonderen.strip(), since, before))[-adet:][::-1]
        if not uids:
            return []
        typ, data = imap.uid("FETCH", b",".join(uids).decode(), f"(UID RFC822.SIZE {HEADERS})")
        rows, small = {}, []
        for meta, raw in _pairs(data):
            uid = _uid_of(meta)
            if uid:
                rows[uid] = {"id": f"{box}:{uid}", **_headers(raw)}
                size = re.search(rb"RFC822\.SIZE (\d+)", meta if isinstance(meta, bytes) else b"")
                if size and int(size.group(1)) <= 256 * 1024:  # a preview line, but not by downloading big attachments
                    small.append(uid)
        if small:
            typ, data = imap.uid("FETCH", ",".join(small), "(UID BODY.PEEK[])")
            for meta, raw in _pairs(data):
                uid = _uid_of(meta)
                if uid in rows:
                    rows[uid]["ozet"] = _snippet(raw)
        return [rows[u.decode()] for u in uids if u.decode() in rows]
    finally:
        _logout(imap)


def _fetch_one(mid):
    box, _, uid = str(mid or "").rpartition(":")
    if not box or not uid.isdigit():
        raise ReadError(f"Geçersiz e-posta id: {mid} (eposta_ara'nın verdiği id'yi kullan)")
    imap = _connect()
    try:
        _examine(imap, _resolve(imap, box))
        typ, data = imap.uid("FETCH", uid, "(UID BODY.PEEK[])")
        pairs = _pairs(data)
        if typ != "OK" or not pairs:
            raise ReadError(f"E-posta bulunamadı: {mid}")
        return pairs[0][1]
    finally:
        _logout(imap)


def read(mid):
    """One mail as a model reads it best: header, clean text (quoted history cut), attachments listed."""
    raw = _fetch_one(mid)
    m = email.message_from_bytes(raw, policy=email.policy.default)
    text, cut = clean_text(_body(m))
    long = len(text) > MAX_TEXT
    text, masked = mask(text[:MAX_TEXT])
    cc = _addr(m.get("Cc"))
    out = {"id": mid, **_headers(raw), **({"bilgi": cc} if cc else {}), "metin": text, "kesildi": long,
           "onceki_yazisma_kisaltildi": cut, "ekler": _attachments(m)}
    if masked:
        out["maskelenen"] = masked
    if any(a["okunabilir"] for a in out["ekler"]):
        out["not"] = "Okunabilir ekler eposta_ek(id, no) ile metne çevrilir (resimler görsel destekli modele gider)."
    return out


def attachment(mid, no):
    """Attachment `no` (1-based, from eposta_oku) as text: plain text, HTML, PDF. An image: its description only;
    the picture itself goes to a vision model through image() (the client decides)."""
    raw = _fetch_one(mid)
    m = email.message_from_bytes(raw, policy=email.policy.default)
    parts = list(m.iter_attachments())
    try:
        p = parts[int(no) - 1]
    except (ValueError, IndexError):
        raise ReadError(f"Ek yok: {no} (eposta_oku'daki 'no' değerini kullan; {len(parts)} ek var)") from None
    data = p.get_payload(decode=True) or b""
    name, ctype = p.get_filename() or "(adsız)", p.get_content_type()
    kind = _kind(ctype, name)
    head = {"id": mid, "no": int(no), "ad": name, "tur": ctype, "boyut": len(data)}
    if kind == "pdf":
        text, pages = pdf_text(data)
        text, masked = mask(text[:MAX_ATTACH_TEXT])
        return {**head, "sayfa": pages, "metin": text or "(PDF'te metin yok: taranmış olabilir)",
                **({"maskelenen": masked} if masked else {})}
    if kind == "metin":
        try:
            text = data.decode(p.get_content_charset() or "utf-8", "replace")
        except LookupError:
            text = data.decode("utf-8", "replace")
        if ctype == "text/html" or name.lower().endswith((".html", ".htm")):
            text = html_text(text)
        text, masked = mask(text[:MAX_ATTACH_TEXT])
        return {**head, "metin": text, **({"maskelenen": masked} if masked else {})}
    if kind == "resim":
        return {**head, "resim": True, "gorsel_ref": f"{mid}#{int(no)}",
                "not": ("Resim eki. Görsel destekli bir model açıksa ikiz resmi ona verir; değilse içeriği okunamaz."
                        if len(data) <= MAX_IMAGE else "Resim 4 MB'tan büyük; modele verilmez.")}
    return {**head, "not": "Bu ek türü metne çevrilemiyor (yalnızca metin, HTML, PDF ve resim)."}


def image(ref):
    """{"mime", "base64"} of an image attachment (gorsel_ref "<id>#<no>") for a vision model; ReadError otherwise."""
    mid, _, no = str(ref or "").rpartition("#")
    raw = _fetch_one(mid)
    parts = list(email.message_from_bytes(raw, policy=email.policy.default).iter_attachments())
    try:
        p = parts[int(no) - 1]
    except (ValueError, IndexError):
        raise ReadError(f"Ek yok: {ref}") from None
    data = p.get_payload(decode=True) or b""
    if not p.get_content_type().startswith("image/") or len(data) > MAX_IMAGE:
        raise ReadError("Resim değil ya da 4 MB'tan büyük")
    return {"mime": p.get_content_type(), "base64": base64.b64encode(data).decode()}


# ---- the digest -----------------------------------------------------------------------------------------------

AUTOMATED = re.compile(r"(?i)(no-?reply|do-?not-?reply|donotreply|notification|bildirim|mailer-daemon|newsletter|"
                       r"bülten|bulten|news@|info@|marketing|kampanya|promo)")
IMPORTANT = re.compile(r"(?i)\b(acil|önemli|onemli|urgent|important|asap|son gün|son tarih|deadline|hatırlatma|"
                       r"hatirlatma|reminder|fatura|ödeme|odeme|payment|vade|due|iptal|cancel|güvenlik|security)\b")
ASKS = re.compile(r"(?i)(\?|\b(rica|lütfen|lutfen|dönüş|donus|geri bildirim|haber ver|bilgi ver|cevap|yanıt|yanit|"
                  r"onaylar mısın|uygun mu|müsait|musait|could you|can you|would you|please|let me know|reply|"
                  r"confirm)\b)")
WORK = re.compile(r"(?i)\b(staj\w*|stajyer|intern\w*|iş ilan\w*|ilan\w*|pozisyon\w*|position|başvuru\w*|basvuru\w*|"
                  r"application|mülakat\w*|mulakat\w*|interview\w*|işe alım|ise alim|recruit\w*|kariyer|career|"
                  r"iş teklif\w*|job offer|offer letter|özgeçmiş|ozgecmis|cv|resume|hiring|we're hiring|"
                  r"değerlendirme|assessment|case study)\b")
JOB_SENDERS = ("linkedin.com", "kariyer.net", "youthall.com", "indeed.com", "indeedemail.com", "glassdoor.com",
               "toptalent.co", "anbeankampus.co", "anbean.co", "greenhouse.io", "lever.co", "ashbyhq.com",
               "workablemail.com", "smartrecruiters.com", "workday.com", "myworkday.com", "hackerrank.com",
               "codility.com")


def _sort(item, text, flags, me):
    """-> [(category, reason)] for one mail of the digest."""
    addr = re.sub(r".*<|>.*", "", item["gonderen"]).lower()
    auto = bool(AUTOMATED.search(addr))
    subject = item["konu"]
    blob = f"{subject}\n{text[:3000]}"
    cats = []
    if "\\Flagged" in flags:
        cats.append(("onemli", "yıldızlı"))
    elif (m := IMPORTANT.search(subject)) or (not auto and (m := IMPORTANT.search(text[:1500]))):
        cats.append(("onemli", f"'{m.group(0)}'"))
    if not auto and "\\Answered" not in flags and (not me or me.lower() in item["alici"].lower() or not item["alici"]):
        if (m := ASKS.search(re.sub(r"https?://\S+", " ", text[:2000]))):  # a "?" inside a link is no question
            cats.append(("yanit_bekleyen", "soru/istek var, yanıtlanmamış" if m.group(0) != "?" else "soru var, yanıtlanmamış"))
    if any(addr.endswith("@" + d) or addr.endswith("." + d) for d in JOB_SENDERS):
        cats.append(("is_staj", f"gönderen: {addr.split('@')[-1]}"))
    elif (m := WORK.search(blob)):
        cats.append(("is_staj", f"'{m.group(0)}'"))
    return cats, auto


def digest(gun=1, donem=""):
    """A day's or a week's mail sorted for the user: important, waiting for a reply, work & internship, the rest
    counted. donem: "gunluk" (1 day) / "haftalik" (7) overrides gun."""
    gun = {"gunluk": 1, "günlük": 1, "haftalik": 7, "haftalık": 7}.get(str(donem or "").lower(), gun)
    gun = max(1, min(int(gun or 1), 31))
    since = dt.date.today() - dt.timedelta(days=gun - 1)
    me = (account() or {}).get("adres", "")
    imap = _connect()
    try:
        _examine(imap, "INBOX")
        typ, data = imap.uid("SEARCH", "SINCE", _imap_date(since))
        uids = (data[0] or b"").split()[-300:]
        if not uids:
            return {"donem_gun": gun, "adet": 0, "okunmamis": 0, "onemli": [], "yanit_bekleyen": [], "is_staj": [],
                    "diger": 0, "gonderenler": []}
        typ, data = imap.uid("FETCH", b",".join(uids).decode(), f"(UID FLAGS RFC822.SIZE {HEADERS})")
        rows = []
        for meta, raw in _pairs(data):
            rows.append({"uid": _uid_of(meta), "flags": _flags(meta), **_headers(raw)})
        rows.sort(key=lambda r: r["tarih"], reverse=True)
        bodies = {}
        want = [r["uid"] for r in rows[:MAX_BODIES] if r["uid"]]
        if want:  # the newest ones are read (PEEK) to sort them by what they say
            typ, data = imap.uid("FETCH", ",".join(want), "(UID BODY.PEEK[])")
            for meta, raw in _pairs(data):
                bodies[_uid_of(meta)] = raw
    finally:
        _logout(imap)
    groups = {"onemli": [], "yanit_bekleyen": [], "is_staj": []}
    unread, rest, senders = 0, 0, Counter()
    for r in rows:
        seen = "\\Seen" in r["flags"]
        unread += 0 if seen else 1
        raw = bodies.get(r["uid"])
        text = clean_text(_body(email.message_from_bytes(raw, policy=email.policy.default)))[0] if raw else ""
        item = {"id": f"INBOX:{r['uid']}", "tarih": r["tarih"], "gonderen": r["gonderen"], "konu": r["konu"],
                "okunmamis": not seen, "ozet": mask(" ".join(text.split())[:200])[0]}
        cats, auto = _sort({**item, "alici": r.get("alici") or ""}, text, r["flags"], me)
        senders[re.sub(r".*<|>.*", "", r["gonderen"]) or r["gonderen"]] += 1
        if not cats:
            rest += 1
        for c, why in cats:
            if len(groups[c]) < 25:
                groups[c].append({**item, "neden": why})
    return {"donem_gun": gun, "adet": len(rows), "okunmamis": unread, **groups, "diger": rest,
            "gonderenler": [{"gonderen": g, "adet": n} for g, n in senders.most_common(10)],
            "not": "Gruplar anahtar kelime ve bayraklarla (yıldız, yanıtlandı) çıkarıldı; ayrıntı için eposta_oku."}


def _logout(imap):
    try:
        imap.logout()
    except Exception:  # noqa: BLE001
        pass


# ---- set-up from the panel, the connection test and the daily digest ------------------------------------------------

def _scrub(text, secret):
    return text.replace(secret, "***") if secret else text


def connect(adres, sifre="", sunucu="imap.gmail.com"):
    """The panel's set-up: a read-only test login, then the app password into the Credential Manager entry shared with
    the career assistant, the address into eposta.json (and into the assistant's gmail.json when it has none, so its
    application tracking finds the same entry). The password is never logged, returned or written anywhere else; an
    empty one reuses the password already stored for that address. -> {"ok", "adres", "kariyer", "son": latest(5)}"""
    from . import wincred
    adres = str(adres or "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", adres):
        raise ReadError("Geçerli bir e-posta adresi yaz")
    sunucu = str(sunucu or "imap.gmail.com").strip()
    pw = re.sub(r"\s+", "", str(sifre or ""))
    stored = not pw
    if stored:
        pw = _password(adres)
        if not pw:
            raise ReadError("Uygulama şifresini yaz (bu adres için kayıtlı bir şifre yok)")
    try:
        if os.environ.get("IKIZ_EPOSTA_SAHTE"):
            from .eposta_sahte import FakeIMAP
            imap = FakeIMAP(os.environ["IKIZ_EPOSTA_SAHTE"])
        else:
            imap = imaplib.IMAP4_SSL(sunucu, 993, timeout=60)
        try:
            imap.login(adres, pw)
            typ, _ = imap.select("INBOX", readonly=True)
            if typ != "OK":
                raise ReadError("Gelen kutusu açılamadı")
        finally:
            _logout(imap)
    except imaplib.IMAP4.error as e:
        raise ReadError(_scrub(f"Giriş olmadı ({e}). Uygulama şifresini ve Gmail ayarlarında IMAP'in açık olduğunu "
                               "kontrol et.", pw)) from None
    except OSError as e:
        raise ReadError(_scrub(f"{sunucu} sunucusuna bağlanılamadı ({e.__class__.__name__}).", pw)) from None
    if not stored:
        wincred.write_keyring(KEYRING_SERVICE, adres, pw)  # python-keyring's format: the assistant reads it too
    pw = sifre = None
    CONF.write_text(json.dumps({"adres": adres, "sunucu": sunucu, "port": 993}, ensure_ascii=False), encoding="utf-8")
    kariyer = None
    k = _kariyer_gmail_json()
    if k and k.parent.parent.exists():
        try:
            old = json.loads(k.read_text(encoding="utf-8")) if k.exists() else {}
        except (OSError, ValueError):
            old = {}
        if old.get("adres") in (None, "", adres):
            k.parent.mkdir(parents=True, exist_ok=True)
            k.write_text(json.dumps({**old, "adres": adres}, ensure_ascii=False), encoding="utf-8")
            kariyer = str(k)
    return {"ok": True, "adres": adres, "kariyer": kariyer, "son": latest(5)}


def latest(adet=5):
    """The connection test: sender, subject and date of the newest mails in the inbox (no bodies)."""
    return [{"tarih": r.get("tarih"), "gonderen": r.get("gonderen"), "konu": r.get("konu")}
            for r in search(adet=adet)]


DIGEST_FILE = LOG_DIR / "eposta-ozet.json"


def run_digest(gun=1):
    """Makes the daily digest now, keeps it for the panel (logs folder, this PC only) and notifies."""
    from .events import bus
    d = digest(gun=gun)
    d["zaman"] = dt.datetime.now().isoformat(timespec="minutes")
    DIGEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    DIGEST_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    bus.emit("okuma", "E-posta özeti hazır", f"{d['adet']} e-posta · {len(d['onemli'])} önemli · "
             f"{len(d['yanit_bekleyen'])} yanıt bekliyor · {len(d['is_staj'])} iş/staj", "info")
    return d


def last_digest():
    try:
        return json.loads(DIGEST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _digest_time():
    from .config import CFG
    t = str(((CFG.get("okuma") or {}).get("eposta") or {}).get("ozet_saat") or "08:30")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    return (int(m.group(1)), int(m.group(2))) if m else None  # "kapali" (or anything else): off


async def digest_loop():
    """On the PC that holds the mail: once a day after ozet_saat (default 08:30) the daily digest is made by itself,
    as soon as e-mail is connected."""
    import asyncio

    from .okuma import is_owner
    while True:
        await asyncio.sleep(600)
        try:
            when = _digest_time()
            if not when or not is_owner() or os.environ.get("IKIZ_EPOSTA_SAHTE"):
                continue
            now = dt.datetime.now()
            last = (last_digest() or {}).get("zaman", "")
            if (now.hour, now.minute) >= when and not last.startswith(now.date().isoformat())                     and (await asyncio.to_thread(status)).get("kurulu"):
                await asyncio.to_thread(run_digest)
        except Exception as e:  # noqa: BLE001 - a mail error must not stop the agent
            print(f"e-posta özeti: {e.__class__.__name__}")
