"""The user's WhatsApp for the local models, read only.

A linked device of its own (whatsapp_kopru.mjs, on Baileys - the copy ikiz installs for the messaging gateway,
tools/hermes-wa) receives the chat history and new messages and keeps them in <folder>/mesajlar.db on the PC that
holds the data (default PC2). This module runs that bridge (pairing by QR in the panel, restart, unlink + delete)
and answers the tools from the database, opened read only. Nothing here sends a message or a read receipt.

Folder: settings okuma.whatsapp.klasor, default D:\\ikiz-whatsapp (when D: is a fixed disk) or ~\\ikiz-whatsapp;
IKIZ_WHATSAPP_KLASOR overrides it (tests). Inside: oturum\\ (the device's login keys), mesajlar.db.

Unofficial WhatsApp clients are against WhatsApp's terms; the number can be banned. The panel and the docs say so.
"""
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

from .config import LOG_DIR
from .okuma import ReadError, mask, parse_range, settings

HERE = Path(__file__).parent
BRIDGE = HERE / "whatsapp_kopru.mjs"
SCHEMA = HERE / "whatsapp_sema.sql"
RISK = ("WhatsApp'ın resmi olmayan istemcileri (bu köprü de öyle) WhatsApp kullanım şartlarına aykırıdır; "
        "WhatsApp numaranı geçici ya da kalıcı olarak yasaklayabilir. Köprü yalnızca okur (mesaj göndermez, okundu "
        "bilgisi göndermez), ama risk tamamen ortadan kalkmaz. Bağlamadan önce bunu kabul et.")


def folder():
    p = os.environ.get("IKIZ_WHATSAPP_KLASOR") or settings()["whatsapp"].get("klasor")
    if p:
        return Path(os.path.expandvars(os.path.expanduser(p)))
    from .hafiza import _fixed_drive
    return Path("D:/ikiz-whatsapp") if _fixed_drive("D") else Path.home() / "ikiz-whatsapp"


def _fold(s):
    s = unicodedata.normalize("NFKD", str(s or "").lower().replace("ı", "i").replace("İ", "i"))
    return "".join(c for c in s if not unicodedata.combining(c))


# ---- reading (the tools) -------------------------------------------------------------------------------

@contextlib.contextmanager
def _db():
    """A read-only connection, closed after use (an open one keeps the file locked on Windows: "unlink and delete"
    could not remove the folder)."""
    p = folder() / "mesajlar.db"
    if not p.exists():
        raise ReadError("WhatsApp bağlı değil (panel: E-posta / WhatsApp → WhatsApp → Eşleştir).")
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        yield con
    finally:
        con.close()


def _when(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else None


def _chat_name(r):
    return r["ad"] or r["jid"].split("@")[0]


def chats(adet=30):
    adet = max(1, min(int(adet or 30), 100))
    with _db() as con:
        rows = con.execute("""SELECT s.jid, s.ad, s.grup, s.son_zaman, COUNT(m.id) AS adet FROM sohbetler s
                              LEFT JOIN mesajlar m ON m.sohbet = s.jid GROUP BY s.jid
                              ORDER BY s.son_zaman DESC LIMIT ?""", (adet,)).fetchall()
    return [{"sohbet": _chat_name(r), "jid": r["jid"], "grup": bool(r["grup"]), "son_mesaj": _when(r["son_zaman"]),
             "mesaj_adet": r["adet"]} for r in rows]


def _find(con, sohbet):
    """A chat by jid, name (folded, contains) or number -> row; ReadError when none."""
    s = str(sohbet or "").strip()
    if not s:
        raise ReadError("Sohbet adı gerekli (whatsapp_sohbetler ile bak)")
    rows = con.execute("SELECT jid, ad, grup, son_zaman FROM sohbetler ORDER BY son_zaman DESC").fetchall()
    exact = [r for r in rows if r["jid"] == s]
    if exact:
        return exact[0]
    digits = "".join(c for c in s if c.isdigit())
    want = _fold(s)
    hits = [r for r in rows if _fold(r["ad"]) == want] or [r for r in rows if want and want in _fold(r["ad"])]
    if not hits and len(digits) >= 6:
        hits = [r for r in rows if digits[-10:] in r["jid"]]
    if not hits:
        raise ReadError(f"Sohbet bulunamadı: {s}")
    return hits[0]


def _msg(r):
    t, _ = mask(r["metin"] or "")
    return {"zaman": _when(r["zaman"]), "kimden": "Ben" if r["benden"] else (r["gonderen_ad"] or r["gonderen"]),
            "metin": t[:2000]}


def read(sohbet, adet=30):
    adet = max(1, min(int(adet or 30), 200))
    with _db() as con:
        c = _find(con, sohbet)
        rows = con.execute("SELECT * FROM mesajlar WHERE sohbet = ? ORDER BY zaman DESC LIMIT ?",
                           (c["jid"], adet)).fetchall()
    return {"sohbet": _chat_name(c), "grup": bool(c["grup"]), "mesajlar": [_msg(r) for r in reversed(rows)]}


def search(sorgu, sohbet="", tarih="", adet=30):
    adet = max(1, min(int(adet or 30), 100))
    since, before = parse_range(tarih)
    words = [w for w in _fold(sorgu).split() if w]
    if not words:
        raise ReadError("Arama sözcüğü gerekli")
    q, args = "SELECT m.*, s.ad AS sohbet_ad, s.jid AS sohbet_jid FROM mesajlar m JOIN sohbetler s ON s.jid = m.sohbet", []
    cond = []
    with _db() as con:
        if sohbet:
            cond.append("m.sohbet = ?")
            args.append(_find(con, sohbet)["jid"])
        if since:
            cond.append("m.zaman >= ?")
            args.append(int(time.mktime(since.timetuple())))
        if before:
            cond.append("m.zaman < ?")
            args.append(int(time.mktime(before.timetuple())))
        if cond:
            q += " WHERE " + " AND ".join(cond)
        q += " ORDER BY m.zaman DESC LIMIT 20000"
        out = []
        for r in con.execute(q, args):  # Turkish-aware matching in Python (SQLite's LIKE folds ASCII only)
            text = _fold(r["metin"])
            if all(w in text for w in words):
                out.append({"sohbet": r["sohbet_ad"] or r["sohbet_jid"].split("@")[0], **_msg(r)})
                if len(out) >= adet:
                    break
    return out


# ---- the bridge -----------------------------------------------------------------------------------------

state = {"durum": "kapali", "qr": None, "kullanici": None, "hata": None, "son_kayit": None, "kaydedilen": 0}
_proc = {"p": None}
_lock = threading.Lock()


def paired():
    return (folder() / "oturum" / "creds.json").exists()


def _runtime():
    from . import toolbox
    node = toolbox.path_of("node")
    mods = toolbox.tool_dir("hermes-wa") / "node_modules"
    if not node or not (mods / "@whiskeysockets" / "baileys").is_dir():
        raise ReadError("WhatsApp köprüsü için Node.js ve Baileys gerekli: panelde 'Gerekenleri kur' "
                        "(LLM → Kurulum'daki node ve hermes-wa araçları).")
    return node, mods


def ready():
    """Node.js and Baileys are installed (pinned): only the QR is left for the user."""
    try:
        _runtime()
        return True
    except ReadError:
        return False


def qr_svg(data):
    """The pairing QR as SVG (segno, pure Python; no image library)."""
    import io

    import segno
    buf = io.BytesIO()
    segno.make(data, error="m").save(buf, kind="svg", scale=6, border=2, dark="#000", light="#fff")
    return buf.getvalue().decode("utf-8")


def install_needs():
    from . import toolbox
    return toolbox.install_many(["node", "hermes-wa"])


def running():
    p = _proc["p"]
    return p is not None and p.poll() is None


def start():
    """Starts the bridge: it shows a QR when not paired yet, else connects and keeps syncing."""
    from .system import NO_WINDOW
    with _lock:
        if running():
            return status()
        node, mods = _runtime()
        d = folder()
        d.mkdir(parents=True, exist_ok=True)
        log = open(LOG_DIR / "whatsapp-kopru.log", "ab")
        env = {**os.environ, "WA_MODULES": str(mods), "NODE_NO_WARNINGS": "1"}
        p = subprocess.Popen([str(node), str(BRIDGE), str(d), str(SCHEMA)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=log, env=env, cwd=str(d), creationflags=NO_WINDOW)
        _proc["p"] = p
        state.update(durum="baslatiliyor", qr=None, hata=None)
        threading.Thread(target=_read, args=(p,), daemon=True, name="whatsapp-kopru").start()
    return status()


def _read(p):
    for raw in p.stdout:
        try:
            ev = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        t = ev.get("t")
        if t == "qr":
            state.update(durum="qr", qr=ev.get("qr"))
        elif t == "bagli":
            state.update(durum="bagli", qr=None, kullanici=ev.get("kullanici"), hata=None)
        elif t == "kaydedildi":
            state["kaydedilen"] += int(ev.get("adet") or 0)
            state["son_kayit"] = time.time()
        elif t == "durum":
            state["durum"] = "baglaniyor"
        elif t == "cikis":
            state.update(durum="kapali", qr=None, hata=ev.get("neden"))
        elif t == "hata":
            state.update(durum="hata", hata=ev.get("hata"))
    if state["durum"] not in ("kapali", "hata"):
        state["durum"] = "kapali"


def _send(line):
    p = _proc["p"]
    if running():
        try:
            p.stdin.write((line + "\n").encode())
            p.stdin.flush()
        except OSError:
            pass


def stop():
    _send("dur")
    p = _proc["p"]
    if p is not None:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            from .system import kill_tree
            kill_tree(p.pid)
    _proc["p"] = None
    state.update(durum="kapali", qr=None)
    return status()


def unlink_and_delete():
    """The panel's "Bağlantıyı kopar ve veriyi sil": unlinks this device from WhatsApp, then deletes the folder."""
    if running():
        _send("logout")
        try:
            _proc["p"].wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
    stop()
    d = folder()
    if d.exists():
        shutil.rmtree(d)
    state.update(durum="kapali", kullanici=None, kaydedilen=0, son_kayit=None, hata=None)
    return status()


def autostart():
    """At agent start: a device paired before keeps syncing (only on the PC that holds the data)."""
    from .okuma import is_owner
    if is_owner() and paired() and not os.environ.get("IKIZ_WHATSAPP_KLASOR"):
        try:
            start()
        except Exception as e:  # noqa: BLE001
            state.update(durum="hata", hata=str(e))


def _size(d):
    total = 0
    for p in d.rglob("*"):
        try:
            total += p.stat().st_size if p.is_file() else 0
        except OSError:
            pass
    return total


def status():
    d = folder()
    info = {**state, "klasor": str(d), "var": d.exists(), "boyut": _size(d) if d.exists() else 0,
            "eslesmis": paired(), "calisiyor": running(), "risk": RISK, "kurulu": ready()}
    if (d / "mesajlar.db").exists():
        try:
            with _db() as con:
                info["sohbet_adet"] = con.execute("SELECT COUNT(*) FROM sohbetler").fetchone()[0]
                info["mesaj_adet"] = con.execute("SELECT COUNT(*) FROM mesajlar").fetchone()[0]
        except (sqlite3.Error, ReadError):
            pass
    return info
