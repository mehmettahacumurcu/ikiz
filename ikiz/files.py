"""File browsing, upload/download and PC-to-PC transfers."""
import os
import string
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx

from .config import CFG
from .events import bus

CHUNK = 1024 * 1024


def roots():
    out = [{"label": "Paylaşım", "path": CFG["shared_dir"]},
           {"label": "Masaüstü", "path": str(Path.home() / "Desktop")},
           {"label": "Kullanıcı", "path": str(Path.home())}]
    out += [{"label": Path(r).name or r, "path": r} for r in CFG["file_roots"]]
    if os.name == "nt":
        out += [{"label": f"{d}:", "path": f"{d}:\\"} for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    return out


def listdir(path):
    p = Path(os.path.expandvars(os.path.expanduser(path or CFG["shared_dir"]))).resolve()
    entries = []
    with os.scandir(p) as it:
        for e in it:
            try:
                st = e.stat()
                is_dir = e.is_dir()
            except OSError:
                continue
            entries.append({"name": e.name, "dir": is_dir, "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime})
    entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    parent = str(p.parent) if p.parent != p else None
    return {"path": str(p), "parent": parent, "entries": entries}


async def receive(path, stream):
    """Writes an upload body to disk chunk by chunk (no temp copy, so multi-GB files are fine)."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".ikiz-part")
    size = 0
    with open(tmp, "wb") as f:
        async for chunk in stream:
            f.write(chunk)
            size += len(chunk)
    os.replace(tmp, dest)
    return size


# ---- PC-to-PC transfers -------------------------------------------------

transfers = {}


def _walk(src):
    src = Path(src)
    if src.is_file():
        yield src, src.name
        return
    for dirpath, _, names in os.walk(src):
        for n in names:
            full = Path(dirpath) / n
            yield full, str(Path(src.name) / full.relative_to(src))


def send(src, peer, dest_dir=None):
    """Starts a background push of a file or folder to a peer's shared folder (or dest_dir)."""
    src = Path(os.path.expanduser(src)).resolve()
    if not src.exists():
        raise FileNotFoundError(str(src))
    files = list(_walk(src))
    t = {"id": uuid.uuid4().hex[:10], "name": src.name, "to": peer["name"], "dest_dir": dest_dir,
         "files": len(files), "done_files": 0, "total": sum(f.stat().st_size for f, _ in files),
         "sent": 0, "state": "running", "error": None, "started": time.time(), "dest": None}
    transfers[t["id"]] = t
    threading.Thread(target=_push, args=(t, files, peer), daemon=True).start()
    return t


def _push(t, files, peer):
    # X-Ikiz-Target: a stale address that now belongs to another PC refuses the upload (409)
    headers = {"Authorization": f"Bearer {peer.get('token') or CFG['token']}", "X-Ikiz-Target": peer["name"]}

    def body(path):
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                t["sent"] += len(chunk)
                yield chunk

    try:
        with httpx.Client(timeout=httpx.Timeout(30, read=None, write=None)) as c:
            for full, rel in files:
                q = f"rel={quote(rel)}" + (f"&dir={quote(t['dest_dir'])}" if t["dest_dir"] else "")
                r = c.put(f"{peer['url']}/api/files/incoming?{q}&sender={quote(CFG['name'])}",
                          content=body(full), headers=headers)
                r.raise_for_status()
                t["dest"] = r.json().get("dir")
                t["done_files"] += 1
        t["state"] = "done"
        bus.emit("file", f"{t['name']} → {peer['name']} gönderildi", f"{t['files']} dosya, {t['total'] / 1e6:.1f} MB", "success")
    except Exception as e:
        t["state"], t["error"] = "error", str(e)
        bus.emit("file", f"{t['name']} gönderilemedi", str(e), "error")
