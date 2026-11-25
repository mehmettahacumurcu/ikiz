"""Portable, version-pinned tools in <ikiz>/tools/<id> (llama.cpp, chat harnesses and what they need).

Nothing is installed system-wide: no PATH, no user profile; the harnesses keep their settings and sessions under
tools/<id>/home too (harness.py points them there with environment variables). tools/ is git-ignored; the pinned
versions and URLs are in tools_manifest.json, the file hashes in tools_hashes.json, the npm / PyPI locks in locks/.

install(id) tries, in order:
  1. local: a copy already on a fixed drive of this PC (e.g. C:\\llm\\apps\\opencode-cli) whose files match the
     pinned hashes (nothing is run to find out);
  2. LAN: another ikiz PC that has tools/<id> - pulled as one uncompressed zip stream, then hash-checked;
  3. internet: the official download (zip with sha256 check; npm ci with the lockfile; PyPI through uv with
     --require-hashes).
A tool is swapped in only after the new copy passed; the old one is kept until then, and a tool whose program is
running is not replaced.
"""
import hashlib
import json
import os
import queue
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
from .system import NO_WINDOW, kill_tree

HERE = Path(__file__).parent
MANIFEST_PATH = HERE / "tools_manifest.json"
HASHES_PATH = HERE / "tools_hashes.json"
LOCKS = HERE / "locks"
VERSION_FILE = ".ikiz-version"
ROOT_FILE = ".ikiz-root"  # the tools folder the tool was installed in (venvs keep absolute paths)
SKIP_DIRS = ("home", "cache", "npm-cache")  # own settings/sessions and download caches: never copied
jobs = {}  # tool id -> {"state", "detail", "done", "total", "source", "error"}
_lock = threading.Lock()


def manifest():
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["tools"]


def hashes(tid):
    try:
        return json.loads(HASHES_PATH.read_text(encoding="utf-8"))["tools"].get(tid)
    except (OSError, ValueError, KeyError):
        return None


def tool(tid):
    t = manifest().get(tid)
    if not t:
        raise LookupError(f"Bilinmeyen araç: {tid}")
    return t


def tool_dir(tid):
    return TOOLS_DIR / tid


def home_dir(tid):
    """Where a harness keeps its own settings and sessions (inside tools/, not the user profile)."""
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


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 23):
            h.update(chunk)
    return h.hexdigest()


def verify_dir(tid, d):
    """Name of the pinned variant whose files all match inside folder d; raises when none does.
    Tools without file hashes (Hermes) were verified by their installer and pass here."""
    sets = hashes(tid)
    if not sets:
        return "-"
    bad = None
    for v in sets:
        for rel, want in v["files"].items():
            p = Path(d) / rel
            if not p.is_file() or sha256_file(p) != want:
                bad = rel
                break
        else:
            return v.get("variant") or "ok"
    raise RuntimeError(f"{tool(tid)['name']}: {bad} beklenen dosyayla aynı değil (bozuk ya da farklı sürüm)")


# ---- serving a tool to another PC -------------------------------------------

def files_of(tid):
    """For a peer pulling this tool: [{rel, size}] of tools/<id> (home and caches left out)."""
    t = tool(tid)
    if not path_of(tid):
        raise FileNotFoundError(f"{tid} bu PC'de kurulu değil")
    if t.get("lan") is False:
        raise FileNotFoundError(f"{tid} LAN üzerinden kopyalanmaz")
    base = tool_dir(tid)
    out = []
    for dirpath, dirs, names in os.walk(base):
        # uv links cpython-3.12-... to cpython-3.12.N-... with a junction: copy the real folder only
        dirs[:] = [d for d in dirs if not os.path.isjunction(os.path.join(dirpath, d))]
        rel_dir = Path(dirpath).relative_to(base)
        if rel_dir.parts[:1] and rel_dir.parts[0] in SKIP_DIRS:
            dirs[:] = []
            continue
        for n in names:
            p = Path(dirpath) / n
            out.append({"rel": str(rel_dir / n), "size": p.stat().st_size})
    return {"root": str(base), "files": out, "version": installed_version(tid)}


class _Pipe:
    """A write-only file object that hands zipfile's output to a generator (no seek: zipfile then streams)."""

    def __init__(self, q, stop):
        self.q, self.stop, self.pos, self.buf = q, stop, 0, bytearray()

    def write(self, b):
        self.buf += b
        self.pos += len(b)
        if len(self.buf) >= 1 << 20:  # zipfile writes in small pieces: hand them over in 1 MB chunks
            self.flush()
        return len(b)

    def tell(self):
        return self.pos

    def flush(self):
        if not self.buf:
            return
        data, self.buf = bytes(self.buf), bytearray()
        while True:  # never block forever: the reader may have gone away
            if self.stop.is_set():
                raise RuntimeError("alıcı bağlantıyı kapattı")
            try:
                self.q.put(data, timeout=1)
                return
            except queue.Full:
                continue


def archive(tid):
    """tools/<id> as one uncompressed zip stream: a peer copies thousands of small files (node_modules) in one
    request instead of one request per file. A client that disconnects stops the writer thread too."""
    info = files_of(tid)
    base = Path(info["root"])
    q, stop = queue.Queue(maxsize=32), threading.Event()

    def work():
        try:
            with zipfile.ZipFile(_Pipe(q, stop), "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                for f in info["files"]:
                    if stop.is_set():
                        return
                    z.write(base / f["rel"], f["rel"])
            q.put(None)
        except Exception as e:  # noqa: BLE001 - the reader gets a truncated zip and fails its checks
            if not stop.is_set():
                q.put(e)

    threading.Thread(target=work, daemon=True, name=f"archive-{tid}").start()
    try:
        while True:
            try:
                item = q.get(timeout=120)
            except queue.Empty:
                raise RuntimeError("arşiv oluşturulamadı (zaman aşımı)") from None
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        stop.set()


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


def _wait(tid):
    while jobs.get(tid, {}).get("state") == "running":
        time.sleep(1)
    j = jobs.get(tid) or {}
    if j.get("state") == "error":
        raise RuntimeError(f"{tool(tid)['name']} kurulamadı: {j.get('error')}")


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
            try:
                _wait(tid)
            except RuntimeError:
                pass  # shown on that tool's row; the others still get installed
    threading.Thread(target=run, daemon=True).start()
    return order


def _install(tid):
    j, t = jobs[tid], tool(tid)
    try:
        for dep in t.get("needs", []):  # through install(): one job (and one .part folder) per tool at a time
            if not path_of(dep):
                j["detail"] = f"önce {tool(dep)['name']} kuruluyor"
                install(dep)
                _wait(dep)
        _install_one(tid, j)
        j.update(state="done", detail=f"{t['name']} {t['version']} kuruldu ({j['source']})")
        bus.emit("llm", f"{t['name']} kuruldu", f"{t['version']} · kaynak: {j['source']}", "success")
    except Exception as e:  # noqa: BLE001 - shown in the panel
        j.update(state="error", error=str(e), detail=f"Kurulamadı: {e}")
        bus.emit("llm", f"{t['name']} kurulamadı", str(e), "error")


def _install_one(tid, j):
    t = tool(tid)
    dest = tool_dir(tid)
    _not_running(tid, dest)
    tmp = TOOLS_DIR / f".{tid}.part"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        j["source"] = None
        src = _local_copy(tid, t)
        if src:
            j.update(source=f"bu PC: {src}", detail=f"kopyalanıyor: {src}")
            shutil.copytree(src, tmp, dirs_exist_ok=True)
        elif t.get("lan") is False or not _from_lan(tid, t, tmp, j):
            _from_internet(tid, t, tmp, j)
        _finish(tid, t, tmp, dest, j)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _not_running(tid, dest):
    """A tool whose program runs (a harness window, llama-server...) is not replaced under it."""
    root = os.path.normcase(str(dest.resolve())) + os.sep
    for p in psutil.process_iter(["exe", "name"]):
        exe = p.info.get("exe")
        if exe and os.path.normcase(exe).startswith(root):
            raise RuntimeError(f"{tool(tid)['name']} şu an çalışıyor ({p.info.get('name')}); kapatıp tekrar dene")


def _finish(tid, t, tmp, dest, j):
    if not (tmp / t["check"]).exists():
        # an archive that wraps everything in one folder: use the folder that holds the check file
        # (the shallowest hit: Goose Desktop also carries resources\bin\goose.exe, and Windows matches names
        # case-insensitively)
        hit = min(tmp.rglob(Path(t["check"]).name), key=lambda p: len(p.parts), default=None)
        if not hit:
            raise RuntimeError(f"kurulumda {t['check']} bulunamadı")
        inner = hit.parent
        for _ in Path(t["check"]).parent.parts:
            inner = inner.parent
        tmp = inner
    j["detail"] = "doğrulanıyor"
    variant = verify_dir(tid, tmp)
    if variant not in ("-", "ok"):
        j["source"] = f"{j['source']} · {variant}"
    _not_running(tid, dest)
    # swap: the old copy is kept aside until the new one is in place
    dest.mkdir(parents=True, exist_ok=True)
    old = TOOLS_DIR / f".{tid}.old"
    shutil.rmtree(old, ignore_errors=True)
    old.mkdir()
    moved = []
    try:
        for p in list(dest.iterdir()):
            if p.name != "home":
                shutil.move(str(p), str(old / p.name))
                moved.append(p.name)
        for p in list(tmp.iterdir()):
            if p.name == "home":
                continue
            shutil.move(str(p), str(dest / p.name))
        if t.get("pypi") or t.get("requirements"):
            _relocate(tid, t, dest)
        (dest / VERSION_FILE).write_text(t["version"], encoding="utf-8")
        (dest / ROOT_FILE).write_text(str(TOOLS_DIR), encoding="utf-8")
    except BaseException:
        for p in list(dest.iterdir()):  # put the old copy back
            if p.name != "home":
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
        for name in moved:
            shutil.move(str(old / name), str(dest / name))
        raise
    finally:
        shutil.rmtree(old, ignore_errors=True)


def _relocate(tid, t, dest):
    """A Python venv built in another folder (the .part folder, or another PC) still points there: uv's Windows
    launchers embed the base interpreter's path. Recreate the launchers and pyvenv.cfg here; packages stay."""
    uv = path_of("uv")
    py = next((d / "python.exe" for d in sorted((dest / "python").glob("cpython-*"))
               if re.match(r"cpython-\d+\.\d+\.\d+", d.name) and (d / "python.exe").exists()), None)
    if not uv or not py:
        raise RuntimeError("Python ortamı bu klasöre uyarlanamadı (uv ya da Python bulunamadı)")
    env = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(dest / "python"), "UV_NO_CONFIG": "1"}
    r = subprocess.run([str(uv), "venv", str(dest / "venv"), "--python", str(py), "--relocatable", "--allow-existing"],
                       capture_output=True, env=env, timeout=300, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError("venv uyarlanamadı: " + r.stderr.decode("utf-8", "replace")[-300:])


def _fixed_drives():
    """Local fixed disks only: never USB sticks, network or optical drives."""
    return [p.mountpoint for p in psutil.disk_partitions(all=False)
            if p.fstype and "fixed" in (p.opts or "").split(",")]


def _local_copy(tid, t):
    for pattern in t.get("local", []):
        for d in _fixed_drives():
            src = Path(pattern.replace("{drive}", d.rstrip("\\")))
            if not (src / t["check"]).is_file():
                continue
            try:
                verify_dir(tid, src)  # only files are read and hashed, nothing is run
            except RuntimeError:
                continue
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
            if not isinstance(info.get("files"), list):
                continue
        except (httpx.HTTPError, ValueError):
            continue
        j.update(source=f"LAN: {p['name']}", total=sum(f["size"] for f in info["files"]), done=0)
        if not _pull_archive(p, tid, tmp, j):
            pull(p, info["root"], info["files"], tmp, j)  # older agent without /archive
        return True  # the copy is hash-checked in _finish like every other source
    return False


def _safe_path(dest, rel):
    """dest/rel, refusing names that would land outside dest ('..', absolute paths, drive letters)."""
    out = (Path(dest) / rel).resolve()
    if Path(dest).resolve() not in out.parents:
        raise RuntimeError(f"geçersiz dosya yolu: {rel}")
    return out


def _pull_archive(peer, tid, dest, j):
    z = TOOLS_DIR / f".{tid}.lan.zip"
    t0 = time.time()
    try:
        with httpx.Client(timeout=httpx.Timeout(30, read=300), headers=_headers(peer)) as c, \
                c.stream("GET", f"{peer['url']}/api/llm/tools/{tid}/archive") as r:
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
            for name in zf.namelist():
                _safe_path(dest, name)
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
            out = _safe_path(dest, f["rel"])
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
            if sha256_file(f) != z["sha256"]:
                f.unlink()
                raise RuntimeError(f"{name}: sha256 tutmadı (bozuk indirme), silindi")
            j["detail"] = f"açılıyor: {name}"
            with zipfile.ZipFile(f) as zf:
                zf.extractall(tmp)
            before += z["size"]
            j["done"] = before
        return
    if t.get("npm_lock"):
        node = path_of("node")
        if not node:
            raise RuntimeError("Node.js kurulu değil")
        npm = node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
        for f in (LOCKS / t["npm_lock"]).iterdir():  # npm ci installs exactly the lockfile, integrity-checked;
            if f.is_file():  # other files there (the WhatsApp bridge's own scripts) come along
                shutil.copy2(f, tmp / f.name)
        j.update(source="internet (npm, kilitli)", detail=f"npm ci ({t['version']})")
        env = {**os.environ, "npm_config_cache": str(tool_dir("node") / "npm-cache"), "npm_config_update_notifier": "false"}
        _run([str(node), str(npm), "ci", "--no-audit", "--no-fund", "--ignore-scripts", "--omit=dev"], env, j, cwd=tmp)
        return
    if t.get("requirements"):
        uv = path_of("uv")
        if not uv:
            raise RuntimeError("uv kurulu değil")
        j.update(source="internet (PyPI, hash'li)", detail=f"Python {t['python']} ve {t['name']} kuruluyor")
        env = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(tmp / "python"), "UV_CACHE_DIR": str(tool_dir("uv") / "cache"),
               "UV_NO_CONFIG": "1"}
        _run([str(uv), "venv", str(tmp / "venv"), "--python", t["python"], "--python-preference", "only-managed",
              "--relocatable", "--seed"], env, j)
        # every package pinned with its sha256 (locks/*.txt, from `uv pip compile --generate-hashes`)
        _run([str(uv), "pip", "install", "--python", str(tmp / "venv" / "Scripts" / "python.exe"), "--require-hashes",
              "-r", str(LOCKS / t["requirements"])], env, j)
        return
    raise RuntimeError("Bu araç için indirme kaynağı yok")


def _run(argv, env, j, timeout=1800, cwd=None):
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                         creationflags=NO_WINDOW, cwd=str(cwd or TOOLS_DIR))
    timer = threading.Timer(timeout, kill_tree, args=(p.pid,))  # also fires when the program prints nothing
    timer.start()
    tail = []
    try:
        for raw in iter(p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if line:
                tail = (tail + [line])[-15:]
                j["detail"] = line[-200:]
        code = p.wait()
    finally:
        timer.cancel()
    if code != 0:
        raise RuntimeError("komut başarısız: " + " | ".join(tail[-5:] or [f"çıkış kodu {code}"]))
