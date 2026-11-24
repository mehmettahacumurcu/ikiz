"""The user's e-mail for the local models, read only (IMAP; Gmail by default).

Set-up: the user runs `python -m ikiz.eposta_kur` on the PC that holds the data (default PC2) and types the address
and an app password there. The password goes straight into the Windows Credential Manager (wincred, target
"ikiz/eposta"); ikiz never shows, logs or returns it. The address is kept in <ikiz>/eposta.json.

Read only, by construction:
- mailboxes are opened with EXAMINE (imaplib select(readonly=True));
- bodies and headers are fetched with BODY.PEEK[...] only, so unread mail stays unread;
- no STORE / COPY / MOVE / EXPUNGE / APPEND is ever sent;
- attachments are listed (name, type, size), never saved or opened.
Mail text is masked (one-time codes, reset/verification links, secrets) and labelled untrusted (okuma.py).

IKIZ_EPOSTA_SAHTE=<folder>: tests only - a fake IMAP server backed by .eml files (eposta_sahte.py).
"""
import datetime as dt
import email
import email.policy
import email.utils
import html
import imaplib
import json
import os
import re
from collections import Counter

from .config import ROOT
from .okuma import ReadError, mask, parse_range

CRED = "ikiz/eposta"
CONF = ROOT / "eposta.json"
MAX_TEXT = 12000
MAX_LIST = 40
HEADERS = "BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)]"


def account():
    """{"adres", "sunucu", "port"} or None when e-mail is not set up on this PC."""
    try:
        a = json.loads(CONF.read_text(encoding="utf-8"))
        return a if a.get("adres") else None
    except (OSError, ValueError):
        return None


def status():
    a = account()
    if os.environ.get("IKIZ_EPOSTA_SAHTE"):
        return {"kurulu": True, "adres": "sahte@test", "sahte": True}
    if not a:
        return {"kurulu": False}
    from . import wincred
    return {"kurulu": wincred.exists(CRED), "adres": a["adres"], "sunucu": a.get("sunucu")}


def _connect():
    if os.environ.get("IKIZ_EPOSTA_SAHTE"):
        from .eposta_sahte import FakeIMAP
        return FakeIMAP(os.environ["IKIZ_EPOSTA_SAHTE"])
    a = account()
    if not a:
        raise ReadError("E-posta kurulmamış. Kullanıcı bu PC'de 'python -m ikiz.eposta_kur' çalıştırmalı "
                        "(panel: E-posta / WhatsApp → Kurulum).")
    from . import wincred
    pw = wincred.read(CRED)
    if not pw:
        raise ReadError("E-posta uygulama şifresi Kimlik Bilgisi Yöneticisi'nde yok; kurulumu yeniden çalıştır.")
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
            import base64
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
    import base64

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


# ---- parsing ---------------------------------------------------------------------------------------

def _uid_of(meta):
    m = re.search(rb"UID (\d+)", meta if isinstance(meta, bytes) else str(meta).encode())
    return m.group(1).decode() if m else None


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
    return {"gonderen": _addr(m.get("From")), "alici": _addr(m.get("To")), "konu": str(m.get("Subject") or ""),
            "tarih": _date(m.get("Date"))}


def html_text(h):
    h = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", h)
    h = re.sub(r'(?is)<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', lambda x: f" {x.group(2)} ({x.group(1)}) ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>|</h\d>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html.unescape(h)
    h = re.sub(r"[ \t\xa0]+", " ", h)
    return re.sub(r"\n\s*\n+", "\n\n", h).strip()


def _body(m):
    part = m.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError):
        text = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    return html_text(text) if part.get_content_type() == "text/html" else text


def _attachments(m):
    out = []
    for p in m.iter_attachments():
        payload = p.get_payload(decode=True) or b""
        out.append({"ad": p.get_filename() or "(adsız)", "tur": p.get_content_type(), "boyut": len(payload)})
    return out


# ---- the tools --------------------------------------------------------------------------------------------

def _imap_date(d):
    return d.strftime("%d-%b-%Y").replace(d.strftime("%b"), ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug",
                                                            "Sep", "Oct", "Nov", "Dec"][d.month - 1])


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


def search(sorgu="", klasor="INBOX", tarih_araligi="", gonderen="", adet=20):
    since, before = parse_range(tarih_araligi)
    adet = max(1, min(int(adet or 20), MAX_LIST))
    imap = _connect()
    try:
        box = _examine(imap, _resolve(imap, klasor))
        crit, key, value = _criteria(imap, sorgu.strip(), gonderen.strip(), since, before)
        if key and any(ord(c) > 127 for c in value):  # UTF-8 text: CHARSET + the text as a literal
            imap.literal = value.encode("utf-8")
            typ, data = imap.uid("SEARCH", "CHARSET", "UTF-8", *crit, key)
        elif key:
            typ, data = imap.uid("SEARCH", *crit, key, _quote(value))
        else:
            typ, data = imap.uid("SEARCH", *crit)
        if typ != "OK":
            raise ReadError("Arama yapılamadı")
        uids = (data[0] or b"").split()[-adet:][::-1]  # newest first
        if not uids:
            return []
        typ, data = imap.uid("FETCH", b",".join(uids).decode(), f"(UID RFC822.SIZE {HEADERS})")
        rows = {}
        for meta, raw in _pairs(data):
            uid = _uid_of(meta)
            if uid:
                rows[uid] = {"id": f"{box}:{uid}", **_headers(raw)}
        out = [rows[u.decode()] for u in uids if u.decode() in rows]
        for r in out:
            r["konu"] = mask(r["konu"])[0]
        return out
    finally:
        _logout(imap)


def read(mid):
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
        m = email.message_from_bytes(pairs[0][1], policy=email.policy.default)
        text = _body(m)
        cut = len(text) > MAX_TEXT
        text, masked = mask(text[:MAX_TEXT])
        h = _headers(pairs[0][1])
        h["konu"] = mask(h["konu"])[0]
        return {"id": mid, **h, "metin": text, "kesildi": cut, "ekler": _attachments(m),
                **({"maskelenen": masked} if masked else {})}
    finally:
        _logout(imap)


def digest(gun=1):
    gun = max(1, min(int(gun or 1), 31))
    since = dt.date.today() - dt.timedelta(days=gun - 1)
    imap = _connect()
    try:
        _examine(imap, "INBOX")
        typ, data = imap.uid("SEARCH", "SINCE", _imap_date(since))
        uids = (data[0] or b"").split()[-200:]
        if not uids:
            return {"gun": gun, "adet": 0, "okunmamis": 0, "gonderenler": [], "liste": []}
        typ, data = imap.uid("FETCH", b",".join(uids).decode(), f"(UID FLAGS {HEADERS})")
        rows, unread = [], 0
        for meta, raw in _pairs(data):
            h = _headers(raw)
            seen = b"\\Seen" in (meta if isinstance(meta, bytes) else b"")
            unread += 0 if seen else 1
            rows.append({"id": f"INBOX:{_uid_of(meta)}", "tarih": h["tarih"], "gonderen": h["gonderen"],
                         "konu": mask(h["konu"])[0], "okunmamis": not seen})
        rows.sort(key=lambda r: r["tarih"], reverse=True)
        senders = Counter(re.sub(r".*<|>.*", "", r["gonderen"]) or r["gonderen"] for r in rows)
        return {"gun": gun, "adet": len(rows), "okunmamis": unread,
                "gonderenler": [{"gonderen": g, "adet": n} for g, n in senders.most_common(10)],
                "liste": rows[:MAX_LIST]}
    finally:
        _logout(imap)


def _logout(imap):
    try:
        imap.logout()
    except Exception:  # noqa: BLE001
        pass
