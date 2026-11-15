"""Portable, version-pinned tools in <ikiz>\\tools\\<id> (llama.cpp, chat harnesses and what they need).

Nothing is installed system-wide: no PATH, no user profile; the harnesses keep their settings and sessions under
tools\\<id>\\home too (harness.py points them there with environment variables). tools\\ is git-ignored; the
pinned versions, URLs and hashes are in tools_manifest.json.

install(id) tries, in order:
  1. local: a copy of the same version already on this PC (e.g. C:\\llm\\apps\\opencode-cli) is copied in;
  2. LAN: another ikiz PC that has tools\\<id> at the same version - this PC pulls it file by file over HTTP
     (GET <peer>/api/files/download), so a PC that was just formatted gets everything back at LAN speed;
  3. internet: the official download (zip with sha256 check, npm registry, PyPI through uv).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import quote

import httpx
import psutil

from .config import CFG, TOOLS_DIR
from .events import bus
from .system import NO_WINDOW

MANIFEST_PATH = Path(__file__).with_name("tools_manifest.json")
VERSION_FILE = ".ikiz-version"
ROOT_FILE = ".ikiz-root"  # the tools folder the tool was installed in (venvs keep absolute paths)
jobs = {}  # tool id -> {"state", "detail", "done", "total", "source", "error"}
_lock = threading.Lock()


def manifest():
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["tools"]


def tool(tid):
    t = manifest().get(tid)
    if not t:
        raise LookupError(f"Bilinmeyen araç: {tid}")
    return t


def tool_dir(tid):
    return TOOLS_DIR / tid


def home_dir(tid):
    """Where a harness keeps its own settings and sessions (inside tools\\, not the user profile)."""
    d = tool_dir(tid) / "home"
    d.mkdir(parents=True, exist_ok=True)
    return d


def installed_version(tid):
    t = tool(tid)
    d = tool_dir(tid)
    if not (d / t["check"]).exists():
        return None
    try:
        return (d / VERSION_FILE).read_text(encoding="utf-8").strip() or "?"
    except OSError:
        return "?"


def path_of(tid):
    """The tool's main file when installed at the pinned version, else None."""
    t = tool(tid)
    p = tool_dir(tid) / t["check"]
    return p if p.exists() and installed_version(tid) == t["version"] else None


def status():
    out = {}
    for tid, t in manifest().items():
        v = installed_version(tid)
        out[tid] = {"id": tid, "name": t["name"], "kind": t.get("kind"), "version": t["version"], "installed": v,
                    "ok": v == t["version"], "needs": t.get("needs", []), "note": t.get("note"),
                    "size": sum(z.get("size", 0) for z in t.get("zip", [])) or None, "job": jobs.get(tid)}
    return {"pc": CFG["name"], "tools_dir": str(TOOLS_DIR), "tools": out}


def files_of(tid):
    """For a peer pulling this tool: [{rel, size}] of tools\\<id> (the harness' own home folder is left out)."""
    if not path_of(tid):
        raise FileNotFoundError(f"{tid} bu PC'de kurulu değil")
    base = tool_dir(tid)
    out = []
    for dirpath, dirs, names in os.walk(base):
        # uv links cpython-3.12-... to cpython-3.12.N-... with a junction: copy the real folder only
        dirs[:] = [d for d in dirs if not os.path.isjunction(os.path.join(dirpath, d))]
        rel_dir = Path(dirpath).relative_to(base)
        if rel_dir.parts[:1] in (("home",), ("cache",), ("npm-cache",)):  # own settings/sessions, download caches
            continue
        for n in names:
            p = Path(dirpath) / n
            out.append({"rel": str(rel_dir / n), "size": p.stat().st_size})
    return {"root": str(base), "files": out, "version": installed_version(tid)}


class _Pipe:
    """A write-only file object that hands zipfile's output to a generator (no seek: zipfile then streams)."""

    def __init__(self, q):
        self.q, self.pos, self.buf = q, 0, bytearray()

    def write(self, b):
        self.buf += b
        self.pos += len(b)
        if len(self.buf) >= 1 << 20:  # zipfile writes in small pieces: hand them over in 1 MB chunks
            self.flush()
        return len(b)

    def tell(self):
        return self.pos

    def flush(self):
        if self.buf:
            self.q.put(bytes(self.buf))
            self.buf = bytearray()


def archive(tid):
    """tools/<id> as one uncompressed zip stream: a peer copies thousands of small files (node_modules) in one
    request instead of one request per file."""
    import queue
    info = files_of(tid)
    base = Path(info["root"])
    q = queue.Queue(maxsize=32)

    def work():
        try:
            with zipfile.ZipFile(_Pipe(q), "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                for f in info["files"]:
                    z.write(base / f["rel"], f["rel"])
        except Exception as e:  # noqa: BLE001 - the reader gets a truncated zip and fails
            q.put(e)
        q.put(None)

    threading.Thread(target=work, daemon=True).start()
    while True:
        item = q.get()
        if item is None:
            return
        if isinstance(item, Exception):
            raise item
        yield item


# ---- install --------------------------------------------------------------

def install(tid, force=False):
    tool(tid)
    with _lock:
        j = jobs.get(tid)
        if j and j["state"] == "running":
            return j
        if path_of(tid) and not force:
            return {"state": "done", "detail": "zaten kurulu", "source": "-"}
        jobs[tid] = {"state": "running", "detail": "başlıyor", "done": 0, "total": 0, "source": None, "error": None,
                     "started": time.time()}
    threading.Thread(target=_install, args=(tid,), daemon=True, name=f"install-{tid}").start()
    return jobs[tid]


def install_many(ids):
    """Installs several tools one after another (dependencies first) in one background thread."""
    order = []
    for tid in ids:
        for dep in tool(tid).get("needs", []) + [tid]:
            if dep not in order:
                order.append(dep)

    def run():
        for tid in order:
            if path_of(tid):
                continue
            install(tid)
            while jobs.get(tid, {}).get("state") == "running":
                time.sleep(1)
    threading.Thread(target=run, daemon=True).start()
    return order


def _install(tid):
    j, t = jobs[tid], tool(tid)
    try:
        for dep in t.get("needs", []):
            if not path_of(dep):
                j["detail"] = f"önce {tool(dep)['name']} kuruluyor"
                _install_one(dep, jobs.setdefault(dep, {"state": "running", "detail": "", "done": 0, "total": 0,
                                                         "source": None, "error": None}))
                jobs[dep]["state"] = "done"
        _install_one(tid, j)
        j.update(state="done", detail=f"{t['name']} {t['version']} kuruldu ({j['source']})")
        bus.emit("llm", f"{t['name']} kuruldu", f"{t['version']} · kaynak: {j['source']}", "success")
    except Exception as e:  # noqa: BLE001 - shown in the panel
        j.update(state="error", error=str(e), detail=f"Kurulamadı: {e}")
        bus.emit("llm", f"{t['name']} kurulamadı", str(e), "error")


def _install_one(tid, j):
    t = tool(tid)
    dest = tool_dir(tid)
    tmp = TOOLS_DIR / f".{tid}.part"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        j["source"] = None
        src = _local_copy(t)
        if src:
            j.update(source=f"bu PC: {src}", detail=f"kopyalanıyor: {src}")
            shutil.copytree(src, tmp, dirs_exist_ok=True)
        elif _from_lan(tid, t, tmp, j):
            pass
        else:
            _from_internet(tid, t, tmp, j)
        _finish(tid, t, tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _finish(tid, t, tmp, dest):
    if not (tmp / t["check"]).exists():
        # an archive that wraps everything in one folder: use the folder that holds the check file
        hit = next(tmp.rglob(Path(t["check"]).name), None)
        if not hit:
            raise RuntimeError(f"kurulumda {t['check']} bulunamadı")
        inner = hit.parent
        for _ in Path(t["check"]).parent.parts:
            inner = inner.parent
        tmp = inner
    old_root = (tmp / ROOT_FILE).read_text(encoding="utf-8").strip() if (tmp / ROOT_FILE).exists() else None
    keep_home = dest / "home"
    if dest.exists():
        for p in dest.iterdir():  # replace the tool but keep its settings and sessions
            if p.name != "home":
                shutil.rmtree(p) if p.is_dir() else p.unlink()
    dest.mkdir(parents=True, exist_ok=True)
    for p in list(tmp.iterdir()):
        if p.name == "home" and keep_home.exists():
            continue
        shutil.move(str(p), str(dest / p.name))
    if old_root and os.path.normcase(old_root) != os.path.normcase(str(TOOLS_DIR)):
        _relocate(tid, t, dest)
    (dest / VERSION_FILE).write_text(t["version"], encoding="utf-8")
    (dest / ROOT_FILE).write_text(str(TOOLS_DIR), encoding="utf-8")


def _relocate(tid, t, dest):
    """A Python venv copied from another PC still points at that PC's folders (uv's Windows launchers embed the base
    interpreter's path): recreate the launchers and pyvenv.cfg here, the installed packages stay as they are."""
    if not t.get("pypi"):
        return
    uv = path_of("uv")
    py = next((d / "python.exe" for d in sorted((dest / "python").glob("cpython-*")) if re.match(r"cpython-\d+\.\d+\.\d+", d.name)
               and (d / "python.exe").exists()), None)
    if not uv or not py:
        raise RuntimeError("kopyalanan Python ortamı bu PC'ye uyarlanamadı (uv ya da Python bulunamadı)")
    env = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(dest / "python"), "UV_NO_CONFIG": "1"}
    r = subprocess.run([str(uv), "venv", str(dest / "venv"), "--python", str(py), "--relocatable", "--allow-existing"],
                       capture_output=True, env=env, timeout=300, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError("venv uyarlanamadı: " + r.stderr.decode("utf-8", "replace")[-300:])


def _drives():
    return [p.mountpoint for p in psutil.disk_partitions(all=False) if p.fstype and "cdrom" not in p.opts]


def _version_ok(t, exe):
    if not t.get("version_re"):
        return False
    try:
        r = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=30, cwd=exe.parent,
                           stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        return bool(re.search(t["version_re"], (r.stdout or "") + (r.stderr or ""), re.M))
    except (OSError, subprocess.SubprocessError):
        return False


def _local_copy(t):
    for pattern in t.get("local", []):
        for d in _drives():
            src = Path(pattern.replace("{drive}", d.rstrip("\\")))
            exe = src / t["check"]
            if exe.is_file() and _version_ok(t, exe):
                return src
    return None


def _peers():
    return [p for p in CFG["peers"] if p.get("url")]


def _headers(p):
    return {"Authorization": f"Bearer {p.get('token') or CFG['token']}", "X-Ikiz-Target": p["name"]}


def _from_lan(tid, t, tmp, j):
    for p in _peers():
        try:
            with httpx.Client(timeout=8) as c:
                st = c.get(f"{p['url']}/api/llm/tools", headers=_headers(p)).json()
            if (st.get("tools", {}).get(tid) or {}).get("installed") != t["version"]:
                continue
            with httpx.Client(timeout=30) as c:
                info = c.get(f"{p['url']}/api/llm/tools/{tid}/files", headers=_headers(p)).json()
        except (httpx.HTTPError, ValueError):
            continue
        j.update(source=f"LAN: {p['name']}", total=sum(f["size"] for f in info["files"]), done=0)
        if not _pull_archive(p, tid, tmp, j):
            pull(p, info["root"], info["files"], tmp, j)  # older agent without /archive
        return True
    return False


def _pull_archive(peer, tid, dest, j):
    z = TOOLS_DIR / f".{tid}.lan.zip"
    t0 = time.time()
    try:
        with httpx.Client(timeout=httpx.Timeout(30, read=300), headers=_headers(peer)) as c,                 c.stream("GET", f"{peer['url']}/api/llm/tools/{tid}/archive") as r:
            if r.status_code == 404:
                return False
            r.raise_for_status()
            j["detail"] = f"{peer['name']}'den kopyalanıyor (tek parça)"
            with open(z, "wb") as fh:
                for chunk in r.iter_bytes(1 << 20):
                    if j.get("cancel"):
                        raise RuntimeError("İptal edildi")
                    fh.write(chunk)
                    j["done"] = min(j["total"], j["done"] + len(chunk))
                    j["speed"] = round(j["done"] / max(0.1, time.time() - t0) / 1e6, 1)
        j["detail"] = "açılıyor"
        with zipfile.ZipFile(z) as zf:
            zf.extractall(dest)
        return True
    finally:
        z.unlink(missing_ok=True)


def pull(peer, root, files, dest, j, src_key=None):
    """Copies files ({rel, size}) under `root` on `peer` into `dest` (GET /api/files/download, streamed).
    With src_key, each file's own full path on the peer is f[src_key] instead of root/rel."""
    t0, base = time.time(), j.get("done", 0)
    with httpx.Client(timeout=httpx.Timeout(30, read=300), headers=_headers(peer)) as c:
        for f in files:
            if j.get("cancel"):
                raise RuntimeError("İptal edildi")
            out = dest / f["rel"]
            out.parent.mkdir(parents=True, exist_ok=True)
            src = f[src_key] if src_key else str(Path(root) / f["rel"])
            j["detail"] = f"{peer['name']}'den kopyalanıyor: {f['rel']}"
            with c.stream("GET", f"{peer['url']}/api/files/download?path={quote(src)}") as r:
                r.raise_for_status()
                with open(out, "wb") as fh:
                    for chunk in r.iter_bytes(1 << 20):
                        if j.get("cancel"):
                            raise RuntimeError("İptal edildi")
                        fh.write(chunk)
                        j["done"] += len(chunk)
                        j["speed"] = round((j["done"] - base) / max(0.1, time.time() - t0) / 1e6, 1)
            if out.stat().st_size != f["size"]:
                raise RuntimeError(f"{f['rel']} eksik geldi")


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _from_internet(tid, t, tmp, j):
    from . import llm
    if t.get("zip"):
        j.update(source="internet", total=sum(z["size"] for z in t["zip"]), done=0)
        dl = TOOLS_DIR / ".downloads"
        dl.mkdir(parents=True, exist_ok=True)
        before = 0
        for z in t["zip"]:
            name = z["url"].rsplit("/", 1)[1]
            f = dl / name
            if not (f.exists() and f.stat().st_size == z["size"]):
                j["detail"] = f"indiriliyor: {name}"
                st = {"done": before}
                th = threading.Thread(target=llm._fetch, args=(z["url"], f, z["size"], st, before), daemon=True)
                th.start()
                while th.is_alive():
                    j["done"], j["speed"] = st.get("done", before), st.get("speed")
                    th.join(1)
                if not f.exists():
                    raise RuntimeError(f"{name} indirilemedi")
            j["detail"] = f"doğrulanıyor: {name}"
            if z.get("sha256") and _sha256(f) != z["sha256"]:
                f.unlink()
                raise RuntimeError(f"{name}: sha256 tutmadı (bozuk indirme), silindi")
            j["detail"] = f"açılıyor: {name}"
            zipfile.ZipFile(f).extractall(tmp)
            before += z["size"]
            j["done"] = before
        return
    if t.get("npm"):
        node = path_of("node")
        if not node:
            raise RuntimeError("Node.js kurulu değil")
        npm = node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
        j.update(source="internet (npm)", detail=f"npm install {t['npm']}")
        env = {**os.environ, "npm_config_cache": str(tool_dir("node") / "npm-cache"), "npm_config_update_notifier": "false"}
        _run([str(node), str(npm), "install", "--prefix", str(tmp), "--no-audit", "--no-fund", "--ignore-scripts",
              "--omit=dev", t["npm"]], env, j)
        return
    if t.get("pypi"):
        uv = path_of("uv")
        if not uv:
            raise RuntimeError("uv kurulu değil")
        j.update(source="internet (PyPI)", detail=f"Python {t['python']} ve {t['pypi']} kuruluyor")
        env = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(tmp / "python"), "UV_CACHE_DIR": str(tool_dir("uv") / "cache"),
               "UV_NO_CONFIG": "1"}
        # build it right where it will live, so the venv's paths are final (a LAN copy fixes pyvenv.cfg instead)
        final = tool_dir(tid)
        if final.exists():
            for p in final.iterdir():
                if p.name != "home":
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
        env["UV_PYTHON_INSTALL_DIR"] = str(final / "python")
        _run([str(uv), "venv", str(final / "venv"), "--python", t["python"], "--python-preference", "only-managed",
              "--relocatable", "--seed"], env, j)
        _run([str(uv), "pip", "install", "--python", str(final / "venv" / "Scripts" / "python.exe"), t["pypi"]], env, j)
        for p in final.iterdir():  # _finish moves tmp -> final: hand it over
            if p.name != "home":
                shutil.move(str(p), str(tmp / p.name))
        return
    raise RuntimeError("Bu araç için indirme kaynağı yok")


def _run(argv, env, j, timeout=1800):
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                         creationflags=NO_WINDOW, cwd=str(TOOLS_DIR))
    tail = []
    t0 = time.time()
    for raw in iter(p.stdout.readline, b""):
        line = raw.decode("utf-8", "replace").strip()
        if line:
            tail = (tail + [line])[-15:]
            j["detail"] = line[-200:]
        if time.time() - t0 > timeout:
            p.kill()
            raise TimeoutError("kurulum zaman aşımına uğradı")
    if p.wait() != 0:
        raise RuntimeError("komut başarısız: " + " | ".join(tail[-5:]))
