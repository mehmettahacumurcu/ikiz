"""ikiz's shared, persistent memory: an Obsidian-compatible Markdown vault that every model in the house can read and
write (local models in the ikiz chat, the chat harnesses, Friday, the messaging gateway and Claude).

The vault lives on one PC (settings "hafiza" -> owner, default PC1; path default ~/Documents/ikiz-hafiza). Every
other PC reaches it through its own agent, which forwards to the owner (POST /api/hafiza/op/<op>). When the owner
is off, the tools answer "hafıza şu an erişilemez" instead of failing.

Layout: Kullanici/ (preferences, habits), Projeler/, Kararlar/, Bilgi/, Gunluk/ (dated chat summaries), Index.md
(its "ikiz" section is kept up to date automatically), .cop/ (deleted notes), .ikiz/yazimlar.jsonl (who wrote
what). A note: YAML frontmatter (tur, etiketler, kaynak, olusturma, guncelleme) + Markdown body with [[wikilinks]].

Every write is checked (size, path stays inside the vault, secrets masked), logged with its source (client, model,
PC) and committed to the vault's own git repository, so any change can be seen and undone. Writes are serialized by
a lock (in-process + a lock file for other processes on the same vault).

Search is keyword BM25 (Search class); an embedding search can be added later behind the same interface.
"""
import json
import math
import os
import re
import subprocess
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from .config import CFG, save

FOLDERS = {"kullanici": "Kullanici", "proje": "Projeler", "karar": "Kararlar", "bilgi": "Bilgi", "gunluk": "Gunluk"}
TYPES = list(FOLDERS)
CLIENTS = {  # who uses the memory; "oku" = a compact summary at the start of a chat, "yaz" = guidance + day summaries
    "sohbet": "ikiz sohbeti (LLM → Sohbet)",
    "harness": "Harness'ler (opencode, Goose, pi, Hermes)",
    "friday": "Friday",
    "gecit": "Mesajlaşma geçidi (Telegram / WhatsApp)",
    "claude": "Claude (ikiz'in başlattığı oturumlar ve MCP)",
}
DEFAULTS = {
    "enabled": True,
    # the PC whose disk holds the vault: PC2, where the local models run (PC1 is for games); a PC with another name
    # falls back to itself
    "owner": "PC2",
    "path": "",  # "" = D:\ikiz-hafiza on the owner when it has a fixed D: drive, else <home>\Documents\ikiz-hafiza
    "max_note_kb": 64,
    "max_append_kb": 16,
    "summary_tokens": 800,
    "clients": {c: {"oku": True, "yaz": True} for c in CLIENTS},
}
GUIDE = (
    "Kalıcı hafıza (ikiz hafızası, evdeki tüm modellerle ortak): kullanıcının kalıcı tercihlerini ve alışkanlıklarını "
    "(tur=kullanici), proje bilgilerini (proje) ve alınan kararları (karar) hafiza_yaz ile kaydet; önce hafiza_ara ile "
    "aynı konuda not var mı bak; varsa eski bilgiyi koruyarak güncelle (tamamını yaz) ya da hafiza_ekle ile ekle. "
    "Geçici şeyleri (o anki soru, hava durumu, bir seferlik iş) ve "
    "sırları (parola, token, API anahtarı, kart numarası) asla kaydetme. Kullanıcı 'hatırla' derse kaydet; "
    "'ne hatırlıyorsun' derse hafiza_ara ile bak. Kaydettiğini kısaca söyle.")
UNAVAILABLE = "hafıza şu an erişilemez"


class MemoryError_(RuntimeError):
    """An expected failure (bad path, too big, not found): shown to the model as text."""


class Unavailable(MemoryError_):
    pass


# ---- settings -------------------------------------------------------------------------

def settings():
    s = CFG.setdefault("hafiza", {})
    for k, v in DEFAULTS.items():
        if k == "clients":
            cl = s.setdefault("clients", {})
            for c, d in v.items():
                cl.setdefault(c, dict(d))
                for kk, vv in d.items():
                    cl[c].setdefault(kk, vv)
        else:
            s.setdefault(k, v)
    return s


def update_settings(body):
    s = settings()
    if "owner" in body:
        s["owner"] = str(body["owner"] or "").strip()
    if "path" in body:
        p = str(body["path"] or "").strip()
        if p and not Path(os.path.expandvars(os.path.expanduser(p))).is_absolute():
            raise ValueError("Hafıza klasörü tam yol olmalı (ör. C:\\Users\\...\\Documents\\ikiz-hafiza)")
        s["path"] = p
    for k in ("enabled",):
        if k in body:
            s[k] = bool(body[k])
    for k in ("max_note_kb", "max_append_kb", "summary_tokens"):
        if k in body:
            s[k] = max(1, int(body[k]))
    for c, d in (body.get("clients") or {}).items():
        if c in CLIENTS and isinstance(d, dict):
            for kk in ("oku", "yaz"):
                if kk in d:
                    s["clients"][c][kk] = bool(d[kk])
    save(CFG)
    return s


def client_on(client, what):
    """Is automatic behaviour `what` ("oku" / "yaz") on for `client`?"""
    s = settings()
    return bool(s["enabled"] and s["clients"].get(client, {}).get(what, False))


def owner():
    """Name of the PC holding the vault: the configured one when it is a known PC, else this PC."""
    want = (settings()["owner"] or "").strip()
    names = [CFG["name"]] + [p["name"] for p in CFG.get("peers", [])]
    hit = next((n for n in names if n.lower() == want.lower()), None)
    return hit or CFG["name"]


def is_owner():
    return owner().lower() == CFG["name"].lower()


def _fixed_drive(letter):
    """True for a local fixed disk (not a USB stick, network share or optical drive)."""
    try:
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(f"{letter}:\\") == 3  # DRIVE_FIXED
    except (AttributeError, OSError):
        return False


def default_path():
    if _fixed_drive("D"):
        return Path("D:/") / "ikiz-hafiza"
    return Path.home() / "Documents" / "ikiz-hafiza"


def vault():
    p = settings()["path"] or str(default_path())
    return Path(os.path.expandvars(os.path.expanduser(p)))


# ---- secrets ---------------------------------------------------------------------------------

SECRET_PATTERNS = [
    ("özel anahtar", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)),
    ("API anahtarı", re.compile(r"\b(sk-ant-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|"
                               r"github_pat_[A-Za-z0-9_]{30,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|"
                               r"xox[abpors]-[A-Za-z0-9-]{10,}|hf_[A-Za-z0-9]{30,}|glpat-[A-Za-z0-9_-]{20,})")),
    ("Telegram bot token'ı", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("Bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    ("parola", re.compile(r"(?i)\b(password|passwd|parola\w*|şifre\w*|sifre\w*|pwd|token\w*|api[_ -]?key|secret|"
                          r"gizli anahtar\w*)"
                          r"(\s*(?:[:=]|\bis\b|\bşu\b|\b:)\s*)(?!\[GİZLİ)(\S{4,})")),
    ("IBAN", re.compile(r"\bTR\d{2}(?:\s?\d{4}){5}\s?\d{2}\b")),
]
CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _luhn(digits):
    s, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        s, alt = s + d, not alt
    return s % 10 == 0


def mask_secrets(text):
    """-> (text with secrets replaced by [GİZLİ: kind], [kinds found])."""
    found = []

    def rep(kind):
        def f(m):
            found.append(kind)
            if kind == "parola":  # keep the word, hide the value
                return f"{m.group(1)}{m.group(2)}[GİZLİ: parola]"
            return f"[GİZLİ: {kind}]"
        return f
    for kind, pat in SECRET_PATTERNS:
        text = pat.sub(rep(kind), text)

    def card(m):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits) and len(set(digits)) > 1:
            found.append("kart numarası")
            return "[GİZLİ: kart numarası]"
        return m.group(0)
    text = CARD.sub(card, text)
    return text, sorted(set(found))


# ---- notes -----------------------------------------------------------------------------------

_TR = str.maketrans({"ı": "i", "İ": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g", "ç": "c", "Ç": "c", "ö": "o",
                     "Ö": "o", "ü": "u", "Ü": "u"})


def fold(s):
    s = unicodedata.normalize("NFKD", str(s).translate(_TR).lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def title_to_name(title):
    t = re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]', " ", str(title or "")).strip(" .")
    t = re.sub(r"\s+", " ", t)[:90].strip(" .")
    if not t:
        raise MemoryError_("Başlık boş")
    return t


def parse_note(text):
    """-> (frontmatter dict, body). Only the small YAML subset ikiz writes (and simple hand edits) is read."""
    meta, body = {}, text
    if text.startswith("---"):
        end = re.search(r"\n---\s*(\n|$)", text[3:])
        if end:
            head = text[3:3 + end.start()]
            body = text[3 + end.end():]
            key = None
            for line in head.splitlines():
                if re.match(r"^\s+-\s+", line) and key:
                    meta.setdefault(key, [])
                    if isinstance(meta[key], list):
                        meta[key].append(_scalar(line.strip()[1:].strip()))
                    continue
                m = re.match(r"^([A-Za-z_çğıöşüÇĞİÖŞÜ][\w-]*)\s*:\s*(.*)$", line)
                if not m:
                    continue
                key, val = m.group(1), m.group(2).strip()
                if val.startswith("[") and val.endswith("]"):
                    meta[key] = [_scalar(x.strip()) for x in _split_list(val[1:-1]) if x.strip()]
                elif val == "":
                    meta[key] = []
                else:
                    meta[key] = _scalar(val)
    return meta, body.lstrip("\n")


def _split_list(s):
    out, cur, q = [], "", None
    for ch in s:
        if q:
            cur += ch
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
            cur += ch
        elif ch == ",":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def _scalar(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        try:
            return json.loads(v) if v[0] == '"' else v[1:-1]
        except ValueError:
            return v[1:-1]
    return v


def _y(v):
    if isinstance(v, list):
        return "[" + ", ".join(_y(x) for x in v) + "]"
    v = str(v)
    if v == "" or re.search(r"[:#\[\]{},&*!|>'\"%@`]|^\s|\s$|^[-?]", v):
        return json.dumps(v, ensure_ascii=False)
    return v


def render_note(meta, body):
    order = ["tur", "etiketler", "kaynak", "olusturma", "guncelleme"]
    keys = order + [k for k in meta if k not in order]
    head = "\n".join(f"{k}: {_y(meta[k])}" for k in keys if k in meta)
    return f"---\n{head}\n---\n\n{body.strip()}\n"


def _tags(v):
    if isinstance(v, str):
        v = re.split(r"[,\s]+", v)
    out = []
    for t in v or []:
        t = re.sub(r"[^\w/-]", "", str(t).strip().lstrip("#"))[:40]
        if t and t not in out:
            out.append(t)
    return out[:12]


# ---- the vault (owner side) -------------------------------------------------------------------

_lock = threading.RLock()
_git_ok = {}


def _rel_ok(rel):
    """A user / model supplied note path -> absolute path inside the vault. Raises on anything else."""
    rel = str(rel or "").replace("\\", "/").strip().lstrip("/")
    if not rel:
        raise MemoryError_("Yol boş")
    if not rel.lower().endswith(".md"):
        rel += ".md"
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." or p.startswith(".") for p in parts):
        raise MemoryError_(f"Geçersiz yol: {rel} (kasa dışına ya da gizli klasörlere erişilemez)")
    root = vault().resolve()
    p = (root / "/".join(parts)).resolve()
    if root not in p.parents:
        raise MemoryError_(f"Geçersiz yol: {rel} (kasa dışı)")
    return p


def _rel(p):
    return p.resolve().relative_to(vault().resolve()).as_posix()


class _FileLock:
    """A lock file in the vault, so two agents (or a test instance) on the same vault never write at once."""

    def __init__(self, path, wait=15):
        self.path, self.wait = path, wait

    def __enter__(self):
        t0 = time.time()
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {time.time()}".encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 60:  # left over by a crashed writer
                        self.path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.time() - t0 > self.wait:
                    raise MemoryError_("Hafıza meşgul (başka bir yazım sürüyor); birazdan tekrar dene")
                time.sleep(0.05)

    def __exit__(self, *_):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def _git(args, timeout=30):
    from .system import NO_WINDOW
    return subprocess.run(["git", "-C", str(vault()), "-c", "user.name=ikiz hafıza", "-c", "user.email=hafiza@ikiz.local",
                           "-c", "core.autocrlf=false", "-c", "core.quotepath=false", *args], capture_output=True,
                          timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)


def ensure_vault():
    root = vault()
    if _git_ok.get(str(root)) is not None and root.is_dir():
        return root
    root.mkdir(parents=True, exist_ok=True)
    for name in list(FOLDERS.values()) + [".cop", ".ikiz"]:
        (root / name).mkdir(exist_ok=True)
    idx = root / "Index.md"
    if not idx.exists():
        idx.write_text("# ikiz hafızası\n\nEvdeki modellerin ortak hafızası. Bu sayfayı Obsidian'da açabilirsin; "
                       "aşağıdaki bölümü ikiz günceller, üstüne istediğini yazabilirsin.\n\n"
                       + _index_block(root), encoding="utf-8")
    gi = root / ".gitignore"
    if not gi.exists():
        gi.write_text(".ikiz/\n.obsidian/workspace*.json\n.trash/\n", encoding="utf-8")
    ok = False
    try:
        if not (root / ".git").exists():
            _git(["init", "-q"])
            _git(["add", "-A"])
            _git(["commit", "-q", "-m", "Hafıza kasası oluşturuldu"])
        ok = _git(["rev-parse", "--git-dir"]).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    _git_ok[str(root)] = ok
    return root


def _commit(message, paths):
    if not _git_ok.get(str(vault())):
        return None
    try:
        _git(["add", "-A", "--", *paths])
        r = _git(["commit", "-q", "-m", message[:300], "--", *paths])
        if r.returncode != 0:
            return None
        return _git(["rev-parse", "--short", "HEAD"]).stdout.decode().strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _source_text(src):
    src = src or {}
    parts = [src.get("istemci") or "?"]
    if src.get("model"):
        parts.append(str(src["model"]))
    if src.get("pc"):
        parts.append("@" + str(src["pc"]))
    return " ".join(parts)[:120]


def _log(op, rel, src, extra=None):
    entry = {"ts": time.time(), "zaman": _now(), "islem": op, "yol": rel, "kaynak": src or {}, **(extra or {})}
    try:
        with open(vault() / ".ikiz" / "yazimlar.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return entry


def _write(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _check_size(text, kb, what="Not"):
    n = len(text.encode("utf-8"))
    if n > kb * 1024:
        raise MemoryError_(f"{what} çok büyük ({n // 1024} KB; sınır {kb} KB). Kısalt ya da böl.")


def _folder_of(tur):
    t = fold(tur or "bilgi").strip()
    t = {"tercih": "kullanici", "aliskanlik": "kullanici", "user": "kullanici", "projeler": "proje",
         "kararlar": "karar", "not": "bilgi", "gunluk": "gunluk", "ozet": "gunluk"}.get(t, t)
    if t not in FOLDERS:
        raise MemoryError_(f"Geçersiz tür: {tur}. Türler: {', '.join(TYPES)}")
    return t, FOLDERS[t]


def _find(name_or_path):
    """A path ("Kullanici/Kahve.md") or a bare title ("Kahve") -> existing note path, or None."""
    s = str(name_or_path or "").strip()
    try:
        p = _rel_ok(s)
        if p.is_file():
            return p
    except MemoryError_:
        if "/" in s or "\\" in s:
            raise
    bare = s[:-3] if s.lower().endswith(".md") else s
    # the title as written (models pass back the title they gave hafiza_yaz, e.g. "test/x", saved as "test x.md")
    if not bare.strip(" ./\\"):
        return None
    wants = {fold(Path(bare).name), fold(title_to_name(bare))}
    for p in _notes():
        if fold(p.stem) in wants:
            return p
    return None


def _notes():
    root = vault()
    out = []
    for p in root.rglob("*.md"):
        rel = p.relative_to(root).parts
        if any(x.startswith(".") for x in rel):
            continue
        out.append(p)
    return out


def write(baslik, icerik, tur="bilgi", etiketler=None, baglantilar=None, kaynak=None):
    """Creates or updates note <folder of tur>/<baslik>.md. -> {yol, durum: olusturuldu|guncellendi, ...}"""
    s = settings()
    tur, folder = _folder_of(tur)
    name = title_to_name(baslik)
    body, found = mask_secrets(str(icerik or "").strip())
    if not body:
        raise MemoryError_("İçerik boş")
    links = [title_to_name(x) for x in (baglantilar or []) if str(x).strip()][:20]
    with _lock:
        root = ensure_vault()
        with _FileLock(root / ".ikiz" / "yazim.lock"):
            existing = _find(name)
            path = existing if existing and existing.parent.name in FOLDERS.values() else root / folder / f"{name}.md"
            meta = {}
            if path.exists():
                meta, _old = parse_note(path.read_text(encoding="utf-8"))
            now = _now()
            meta.update({"tur": tur if not path.exists() else meta.get("tur", tur), "etiketler": _tags(etiketler),
                         "kaynak": _source_text(kaynak), "olusturma": meta.get("olusturma", now), "guncelleme": now})
            text = body
            if links:
                text += "\n\n## Bağlantılar\n" + "\n".join(f"- [[{x}]]" for x in links)
            out = render_note(meta, text)
            _check_size(out, s["max_note_kb"])
            state = "guncellendi" if path.exists() else "olusturuldu"
            _write(path, out)
            rel = _rel(path)
            _update_index(root)
            sha = _commit(f"hafiza_yaz: {rel} ({_source_text(kaynak)})", [rel, "Index.md"])
            _log("yaz", rel, kaynak, {"durum": state, "commit": sha, "maskelenen": found})
    _cache.clear()
    r = {"yol": rel, "durum": state, "commit": sha}
    if found:
        r["uyari"] = f"Sırlar kaydedilmedi, maskelendi: {', '.join(found)}"
    return r


def append(yol, metin, kaynak=None, tur=None):
    """Appends text to a note (creates it when missing; under Gunluk/ when the path has no folder and no tur)."""
    s = settings()
    text, found = mask_secrets(str(metin or "").strip())
    if not text:
        raise MemoryError_("Eklenecek metin boş")
    _check_size(text, s["max_append_kb"], "Eklenecek metin")
    with _lock:
        root = ensure_vault()
        with _FileLock(root / ".ikiz" / "yazim.lock"):
            path = _find(yol)
            if path is None:
                rel_in = str(yol or "").replace("\\", "/")
                if "/" not in rel_in:
                    t, folder = _folder_of(tur or "gunluk")
                    path = _rel_ok(f"{folder}/{title_to_name(Path(rel_in).stem if rel_in.lower().endswith('.md') else rel_in)}")
                else:
                    path = _rel_ok(rel_in)
                    if path.parent.name not in FOLDERS.values():
                        raise MemoryError_(f"Not yalnızca şu klasörlere yazılır: {', '.join(FOLDERS.values())}")
                t = next((k for k, v in FOLDERS.items() if v == path.parent.name), "bilgi")
                meta, body = {"tur": t, "etiketler": [], "olusturma": _now()}, ""
            else:
                meta, body = parse_note(path.read_text(encoding="utf-8"))
            meta["guncelleme"] = _now()
            meta["kaynak"] = _source_text(kaynak)
            out = render_note(meta, (body.rstrip() + "\n\n" + text).strip())
            _check_size(out, s["max_note_kb"])
            state = "eklendi" if path.exists() else "olusturuldu"
            _write(path, out)
            rel = _rel(path)
            _update_index(root)
            sha = _commit(f"hafiza_ekle: {rel} ({_source_text(kaynak)})", [rel, "Index.md"])
            _log("ekle", rel, kaynak, {"durum": state, "commit": sha, "maskelenen": found})
    _cache.clear()
    r = {"yol": rel, "durum": state, "commit": sha}
    if found:
        r["uyari"] = f"Sırlar kaydedilmedi, maskelendi: {', '.join(found)}"
    return r


def read(yol, max_chars=20000):
    with _lock:
        ensure_vault()
        path = _find(yol)
    if path is None:
        raise MemoryError_(f"Not bulunamadı: {yol}. hafiza_ara ile ara.")
    text = path.read_text(encoding="utf-8")
    meta, body = parse_note(text)
    return {"yol": _rel(path), "baslik": path.stem, "meta": meta, "icerik": body[:max_chars],
            "kesildi": len(body) > max_chars}


def delete(yol, kaynak=None):
    """Moves a note to .cop/ (kept in git history too)."""
    with _lock:
        root = ensure_vault()
        with _FileLock(root / ".ikiz" / "yazim.lock"):
            path = _find(yol)
            if path is None:
                raise MemoryError_(f"Not bulunamadı: {yol}")
            rel = _rel(path)
            if rel == "Index.md":
                raise MemoryError_("Index.md silinemez")
            dest = root / ".cop" / f"{datetime.now().strftime('%Y%m%d-%H%M%S')} {path.parent.name}-{path.name}"
            os.replace(path, dest)
            _update_index(root)
            sha = _commit(f"hafiza_sil: {rel} → .cop ({_source_text(kaynak)})", [rel, _rel(dest), "Index.md"])
            _log("sil", rel, kaynak, {"cop": _rel(dest), "commit": sha})
    _cache.clear()
    return {"yol": rel, "cop": _rel(dest), "commit": sha}


def save_raw(yol, text, kaynak=None):
    """The panel's editor: the whole file as typed (frontmatter included), secrets masked, size checked."""
    s = settings()
    text, found = mask_secrets(str(text or ""))
    _check_size(text, s["max_note_kb"])
    with _lock:
        root = ensure_vault()
        with _FileLock(root / ".ikiz" / "yazim.lock"):
            path = _rel_ok(yol)
            if path.parent.resolve() != root.resolve() and path.parent.name not in FOLDERS.values():
                raise MemoryError_(f"Not yalnızca şu klasörlere yazılır: {', '.join(FOLDERS.values())}")
            meta, body = parse_note(text)
            if meta:
                meta["guncelleme"] = _now()
                meta.setdefault("olusturma", _now())
                text = render_note(meta, body)
            _write(path, text)
            rel = _rel(path)
            if rel != "Index.md":
                _update_index(root)
            sha = _commit(f"panel: {rel} ({_source_text(kaynak)})", [rel, "Index.md"])
            _log("panel", rel, kaynak, {"commit": sha, "maskelenen": found})
    _cache.clear()
    return {"yol": rel, "commit": sha, "uyari": f"Maskelendi: {', '.join(found)}" if found else None}


# ---- Index.md ----------------------------------------------------------------------------------

MARK_A, MARK_B = "<!-- ikiz:otomatik başlangıç -->", "<!-- ikiz:otomatik son -->"


def _index_block(root):
    lines = [MARK_A, "## Notlar (ikiz günceller)"]
    for t, folder in FOLDERS.items():
        notes = sorted((root / folder).glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not notes:
            continue
        lines.append(f"\n### {folder}")
        shown = notes[:30] if folder != "Gunluk" else notes[:7]
        lines += [f"- [[{p.stem}]]" for p in shown]
        if len(notes) > len(shown):
            lines.append(f"- … ve {len(notes) - len(shown)} not daha")
    lines.append(MARK_B)
    return "\n".join(lines) + "\n"


def _update_index(root):
    idx = root / "Index.md"
    text = idx.read_text(encoding="utf-8") if idx.exists() else "# ikiz hafızası\n\n"
    block = _index_block(root)
    if MARK_A in text and MARK_B in text:
        a, b = text.index(MARK_A), text.index(MARK_B) + len(MARK_B)
        text = text[:a] + block.rstrip("\n") + text[b:]
    else:
        text = text.rstrip() + "\n\n" + block
    _write(idx, text)


# ---- search -------------------------------------------------------------------------------------

_cache = {}


def _tokens(text):
    out = []
    for w in re.findall(r"[0-9a-z]+", fold(text)):
        if len(w) < 2:
            continue
        out.append(w)
        if len(w) > 5:  # Turkish suffixes: "kahveyi", "kahvesi" also match "kahve"
            out.append(w[:5] + "~")
    return out


class Search:
    """Keyword search (BM25 over title x3, tags x2, body). search() -> [(score, doc)]. An embedding searcher can
    take its place later: same documents in, same ranked list out."""
    k1, b = 1.4, 0.75

    def __init__(self, docs):
        self.docs = docs
        self.tf, self.len = [], []
        df = {}
        for d in docs:
            toks = _tokens(d["baslik"]) * 3 + _tokens(" ".join(d["etiketler"])) * 2 + _tokens(d["icerik"])
            c = {}
            for t in toks:
                c[t] = c.get(t, 0) + 1
            self.tf.append(c)
            self.len.append(len(toks) or 1)
            for t in c:
                df[t] = df.get(t, 0) + 1
        n = len(docs) or 1
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.avg = sum(self.len) / len(self.len) if self.len else 1

    def search(self, query, limit=8):
        q = _tokens(query)
        scored = []
        for i, c in enumerate(self.tf):
            s = 0.0
            for t in set(q):
                f = c.get(t)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.len[i] / self.avg))
            if s > 0:
                scored.append((s, self.docs[i]))
        scored.sort(key=lambda x: -x[0])
        return scored[:limit]


def _docs():
    root = vault()
    key = tuple(sorted((str(p), p.stat().st_mtime) for p in _notes()))
    if _cache.get("key") == key:
        return _cache["docs"]
    docs = []
    for p in _notes():
        try:
            meta, body = parse_note(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        docs.append({"yol": p.relative_to(root).as_posix(), "baslik": p.stem, "tur": meta.get("tur") or "",
                     "etiketler": meta.get("etiketler") if isinstance(meta.get("etiketler"), list) else [],
                     "guncelleme": meta.get("guncelleme") or "", "kaynak": meta.get("kaynak") or "",
                     "icerik": body, "mtime": p.stat().st_mtime})
    _cache.update(key=key, docs=docs)
    return docs


def _snippet(body, query, n=220):
    body = re.sub(r"\s+", " ", body).strip()
    q = [t for t in _tokens(query) if not t.endswith("~")]
    low = fold(body)
    pos = min((low.find(t) for t in q if low.find(t) >= 0), default=0)
    start = max(0, pos - 60)
    return ("…" if start else "") + body[start:start + n] + ("…" if start + n < len(body) else "")


def search(sorgu="", tur=None, etiket=None, limit=8):
    with _lock:
        ensure_vault()
    docs = _docs()
    if tur:
        t, _f = _folder_of(tur)
        docs = [d for d in docs if fold(d["tur"]) == t or d["yol"].startswith(FOLDERS[t] + "/")]
    if etiket:
        want = fold(str(etiket).lstrip("#"))
        docs = [d for d in docs if any(fold(x) == want for x in d["etiketler"])]
    limit = max(1, min(int(limit or 8), 30))
    if not (sorgu or "").strip():
        hits = [(0.0, d) for d in sorted(docs, key=lambda d: -d["mtime"])[:limit]]
    else:
        hits = Search(docs).search(sorgu, limit)
    return [{"yol": d["yol"], "baslik": d["baslik"], "tur": d["tur"], "etiketler": d["etiketler"],
             "guncelleme": d["guncelleme"], "skor": round(s, 2), "ozet": _snippet(d["icerik"], sorgu or "")}
            for s, d in hits]


# ---- summary for the start of a chat --------------------------------------------------------------

def summary(max_tokens=None):
    """Compact memory for a system prompt: the user's notes (short), then the titles of the newest others.
    Kept under ~max_tokens (Turkish ~3.5 characters per token): a slow PC reads ~20 tokens/s."""
    with _lock:
        ensure_vault()
    budget = int((max_tokens or settings()["summary_tokens"]) * 3.5)
    docs = _docs()
    user = sorted([d for d in docs if d["yol"].startswith("Kullanici/")], key=lambda d: -d["mtime"])
    rest = sorted([d for d in docs if not d["yol"].startswith(("Kullanici/", "Gunluk/")) and d["yol"] != "Index.md"],
                  key=lambda d: -d["mtime"])
    days = sorted([d for d in docs if d["yol"].startswith("Gunluk/")], key=lambda d: -d["mtime"])
    out = []
    if user:
        out.append("Kullanıcı hakkında:")
        for d in user:
            body = re.sub(r"\n## Bağlantılar.*", "", d["icerik"], flags=re.S)
            body = re.sub(r"\s+", " ", body).strip()
            out.append(f"- {d['baslik']}: {body[:240]}{'…' if len(body) > 240 else ''}")
    if rest:
        out.append("Diğer notlar (hafiza_oku ile açılır): " + "; ".join(
            f"{d['yol'].split('/')[0]}/{d['baslik']}" for d in rest[:25]))
    if days:
        out.append("Son günlükler: " + ", ".join(d["baslik"] for d in days[:3]))
    text = "\n".join(out)
    if len(text) > budget:
        text = text[:budget].rsplit("\n", 1)[0] + "\n- … (devamı için hafiza_ara)"
    return text


async def prompt_block(client, with_summary=True):
    """What a client's system prompt gets: the guidance (when writing is on) and the summary from the owner PC
    (when reading is on). "" when both are off. Never raises: an unreachable vault is said in one line."""
    parts = []
    if client_on(client, "yaz"):
        parts.append(GUIDE)
    if with_summary and client_on(client, "oku"):
        try:
            text = (await call("ozet", {}, {"istemci": client}))["ozet"]
            parts.append("Hafızadaki özet:\n" + (text or "(hafıza şu an boş)"))
        except Exception as e:  # noqa: BLE001 - a missing vault never blocks a chat
            parts.append(f"(Hafıza özeti alınamadı: {e})")
    return "\n\n".join(parts)


# ---- recent writes & history (panel) ---------------------------------------------------------------

def recent(limit=30):
    p = vault() / ".ikiz" / "yazimlar.jsonl"
    if not p.exists():
        return []
    lines = p.read_text(encoding="utf-8").splitlines()[-limit:]
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def history(yol, limit=20):
    if not _git_ok.get(str(vault())):
        return []
    path = _rel_ok(yol)
    r = _git(["log", f"-{int(limit)}", "--format=%h\x1f%ad\x1f%s", "--date=format:%Y-%m-%d %H:%M", "--", _rel(path)])
    out = []
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        h, d, s = (line.split("\x1f") + ["", ""])[:3]
        out.append({"commit": h, "tarih": d, "mesaj": s})
    return out


def info():
    s = settings()
    root = vault()
    exists = root.is_dir()
    n = len(_notes()) if exists else 0
    return {"owner": owner(), "here": CFG["name"], "is_owner": is_owner(), "path": str(root), "exists": exists,
            "notes": n, "git": bool(_git_ok.get(str(root))) if exists else None, "settings": s,
            "clients": CLIENTS, "types": FOLDERS}


# ---- the tools, wherever the caller is ------------------------------------------------------------

OPS = {
    "ara": lambda a, k: search(a.get("sorgu", ""), a.get("tur"), a.get("etiket"), a.get("limit", 8)),
    "oku": lambda a, k: read(a["yol"]),
    "yaz": lambda a, k: write(a.get("baslik"), a.get("icerik"), a.get("tur") or "bilgi", a.get("etiketler"),
                              a.get("baglantilar"), k),
    "ekle": lambda a, k: append(a.get("yol"), a.get("metin"), k, a.get("tur")),
    "sil": lambda a, k: delete(a["yol"], k),
    "ozet": lambda a, k: {"ozet": summary(a.get("max_tokens"))},
}


def run_local(op, args, kaynak=None):
    if op not in OPS:
        raise MemoryError_(f"Bilinmeyen hafıza işlemi: {op}")
    if not settings()["enabled"]:
        raise Unavailable(f"{UNAVAILABLE}: hafıza bu PC'de kapalı")
    if (kaynak or {}).get("arac") and not CFG.get("models_allowed", True):
        # a model's tool call; the user closed this PC to models (Claude → Ajan erişimi)
        raise Unavailable(f"{UNAVAILABLE}: {CFG['name']} modellere kapalı (Ajan erişimi)")
    return OPS[op](args or {}, kaynak)


async def call(op, args, kaynak=None, timeout=30):
    """Runs a memory operation on the owner PC (here or through its agent). Raises MemoryError_ / Unavailable."""
    import asyncio

    import httpx
    kaynak = {"pc": CFG["name"], **(kaynak or {})}
    if is_owner():
        return await asyncio.to_thread(run_local, op, args, kaynak)
    from .config import peer_by_name
    who = owner()
    try:
        p = peer_by_name(who)
    except KeyError:
        raise Unavailable(f"{UNAVAILABLE}: {who} ağda bulunamadı") from None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=4)) as c:
            r = await c.post(f"{p['url']}/api/hafiza/op/{op}", json={"args": args or {}, "kaynak": kaynak,
                                                                      "forwarded": True},
                             headers={"Authorization": f"Bearer {p.get('token') or CFG['token']}",
                                      "X-Ikiz-Target": p["name"]})
    except httpx.HTTPError as e:
        raise Unavailable(f"{UNAVAILABLE}: {who} kapalı ya da ulaşılamıyor ({e.__class__.__name__})") from None
    try:
        data = r.json()
    except ValueError:
        data = {"error": r.text[:200]}
    if r.status_code == 404 and data.get("error") in (None, "Not Found"):
        raise Unavailable(f"{UNAVAILABLE}: {who}'deki ikiz sürümünde hafıza yok (güncelle)")
    if r.status_code >= 500 or r.status_code == 503:
        raise Unavailable(data.get("error") or UNAVAILABLE)
    if r.status_code >= 400:
        raise MemoryError_(data.get("error") or f"hata {r.status_code}")
    return data.get("result")


async def tool(op, args, kaynak=None):
    """For model tools: the result as compact JSON text; failures as a sentence (never an exception)."""
    try:
        r = await call(op, args, {**(kaynak or {}), "arac": True})
        return json.dumps(r, ensure_ascii=False) if not isinstance(r, str) else r
    except MemoryError_ as e:
        return f"Hata: {e}"
    except Exception as e:  # noqa: BLE001
        return f"Hata: {UNAVAILABLE} ({e.__class__.__name__}: {e})"


def _fn(name, desc, props, required=()):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": list(required)}}}


TOOLS = [  # OpenAI-style, for the clients that call a model themselves (ikiz chat, Friday)
    _fn("hafiza_ara", "Kalıcı hafızada (evdeki tüm modellerin ortak notları) anahtar kelimeyle ara.",
        {"sorgu": {"type": "string"}, "tur": {"type": "string", "enum": TYPES},
         "etiket": {"type": "string"}}, ["sorgu"]),
    _fn("hafiza_oku", "Hafızadan bir notu oku (yol ya da başlık, ör. Kullanici/Kahve tercihi.md).",
        {"yol": {"type": "string"}}, ["yol"]),
    _fn("hafiza_yaz", "Hafızaya not yaz ya da aynı başlıklı notu güncelle. Kalıcı tercih, proje bilgisi, karar için. "
                      "Var olan notu günceller: içeriğin TAMAMINI yaz (eski içerik değişir); yalnızca bir şey eklemek "
                      "için hafiza_ekle kullan.",
        {"baslik": {"type": "string", "description": "Kısa, tekrar bulunabilir başlık"},
         "icerik": {"type": "string", "description": "Markdown; [[Başka not]] bağlantıları kullanılabilir"},
         "tur": {"type": "string", "enum": TYPES},
         "etiketler": {"type": "array", "items": {"type": "string"}},
         "baglantilar": {"type": "array", "items": {"type": "string"}, "description": "İlgili notların başlıkları"}},
        ["baslik", "icerik", "tur"]),
    _fn("hafiza_ekle", "Var olan bir nota (ya da Gunluk/ altındaki bir güne) metin ekle.",
        {"yol": {"type": "string"}, "metin": {"type": "string"}}, ["yol", "metin"]),
    _fn("hafiza_sil", "Bir notu sil (çöp klasörüne taşınır, geri alınabilir).", {"yol": {"type": "string"}}, ["yol"]),
]
TOOL_OPS = {"hafiza_ara": "ara", "hafiza_oku": "oku", "hafiza_yaz": "yaz", "hafiza_ekle": "ekle", "hafiza_sil": "sil"}


# ---- day summaries ---------------------------------------------------------------------------------

def day_note_name(ts=None):
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d")


async def log_day(text, kaynak, title=""):
    """Appends a short summary of a finished chat to Gunluk/<date>.md. Never raises."""
    head = f"## {datetime.now().strftime('%H:%M')} · {_source_text(kaynak)}" + (f" · {title}" if title else "")
    try:
        return await call("ekle", {"yol": f"Gunluk/{day_note_name()}", "metin": f"{head}\n{text.strip()}"}, kaynak)
    except Exception:  # noqa: BLE001
        return None


def prompt_block_sync(client, timeout=10):
    """prompt_block() for synchronous code (also from an event-loop thread): runs it on a helper thread."""
    import asyncio
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(1) as ex:
        try:
            return ex.submit(asyncio.run, prompt_block(client)).result(timeout=timeout)
        except Exception:  # noqa: BLE001
            return ""
