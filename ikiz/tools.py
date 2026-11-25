"""One tool layer for models: local implementations (LOCAL) plus forwarding to other PCs by name.

`call(pc, name, args)` runs a tool here or on a peer (POST <peer>/api/tool/<name>); the target PC decides
whether models may use it (config `models_allowed`). A call made by a headless Claude run of this PC (`run`,
identified by its MCP connection, see runs.py) is also held to the PCs the user allowed for that chat
(chat_pcs). That is a guard for well-behaved models, not a security boundary.
"""
import asyncio
import base64
import codecs
import fnmatch
import inspect
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

import httpx

from . import chat_pcs, ekran, files
from .config import CFG, peer_by_name
from .events import bus
from .system import NO_WINDOW, _shell_argv, kill_tree, lan_ip, run_command as _run, sampler

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache"}
SEARCH_MAX_FILE = 2 * 1024 * 1024
SEARCH_SECONDS = 60


def _path(p):
    """Expands ~ and %VARS%; relative paths are taken from the user's home folder."""
    p = Path(os.path.expandvars(os.path.expanduser(str(p))))
    return p if p.is_absolute() else Path.home() / p


# ---- commands & status ------------------------------------------------------

async def run_command(command, cwd=None, timeout_sec=120, shell="powershell"):
    return await _run(command, cwd=cwd, timeout=int(timeout_sec), shell=shell)


def pc_status():
    st = dict(sampler.status or sampler._static)
    st.pop("per_cpu", None)
    st["ip"] = lan_ip()
    return st


# ---- files ------------------------------------------------------------------

def read_file(path, offset=0, max_bytes=200_000):
    p = _path(path)
    size = p.stat().st_size
    with open(p, "rb") as f:
        f.seek(offset)
        data = f.read(max_bytes)
    out = {"path": str(p), "size": size, "offset": offset, "truncated": offset + len(data) < size}
    try:
        out["text"] = data.decode("utf-8")
    except UnicodeDecodeError:
        out["base64"] = base64.b64encode(data).decode()
    return out


def write_file(path, content, append=False):
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a" if append else "w", encoding="utf-8", newline="") as f:
        f.write(content)
    return {"path": str(p), "size": p.stat().st_size}


_BOMS = [(codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")]


def _crlf(s):
    return s.replace("\r\n", "\n").replace("\n", "\r\n")


def edit_file(path, old, new, replace_all=False):
    """Exact string replace that keeps the file's BOM/encoding and its newline style."""
    if not old:
        raise ValueError("old boş olamaz")
    p = _path(path)
    raw = p.read_bytes()
    bom, enc = b"", "utf-8"
    for b, e in _BOMS:
        if raw.startswith(b):
            bom, enc = b, e
            break
    try:
        text = raw[len(bom):].decode(enc)
    except UnicodeDecodeError:
        raise ValueError(f"{p} metin dosyası değil (UTF-8/UTF-16 okunamadı); edit_file kullanılamaz") from None
    crlf = text.count("\r\n") * 2 > text.count("\n")
    # models usually send LF; match and write in the file's own style
    if crlf:
        cands = [(old, _crlf(new)), (_crlf(old), _crlf(new))]
    else:
        cands = [(old, new.replace("\r\n", "\n")), (old.replace("\r\n", "\n"), new.replace("\r\n", "\n"))]
    for o, n in cands:
        count = text.count(o)
        if count:
            break
    else:
        raise ValueError(f"old metni {p} içinde bulunamadı (boşluklar ve girintiler birebir eşleşmeli)")
    if count > 1 and not replace_all:
        raise ValueError(f"old metni {count} kez geçiyor; daha fazla bağlam ekle ya da replace_all=true kullan")
    text = text.replace(o, n) if replace_all else text.replace(o, n, 1)
    p.write_bytes(bom + text.encode(enc))
    return {"path": str(p), "replacements": count if replace_all else 1, "size": p.stat().st_size,
            "newline": "CRLF" if crlf else "LF", "bom": bool(bom)}


def _walk_files(root):
    root = _path(root)
    if root.is_file():
        yield root, root.name
        return
    if not root.is_dir():
        raise FileNotFoundError(f"Klasör yok: {root}")
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for n in names:
            full = Path(dirpath) / n
            yield full, full.relative_to(root).as_posix()


def _glob_match(rel, glob):
    if not glob:
        return True
    name = rel.rsplit("/", 1)[-1]
    globs = {glob, glob.replace("/**/", "/")}  # "**/" may also match zero folders
    globs |= {g[3:] for g in globs if g.startswith("**/")}
    return any(fnmatch.fnmatch(rel, g) or ("/" not in g and fnmatch.fnmatch(name, g)) for g in globs)


def search_files(pattern, path, glob="", max_results=200):
    rx = re.compile(pattern)
    out = []
    deadline = time.time() + SEARCH_SECONDS
    for full, rel in _walk_files(path):
        if len(out) >= max_results or time.time() > deadline:
            break
        if not _glob_match(rel, glob):
            continue
        try:
            if full.stat().st_size > SEARCH_MAX_FILE:
                continue
            data = full.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue
        for i, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            if rx.search(line):
                out.append({"file": str(full), "line": i, "text": line.strip()[:300]})
                if len(out) >= max_results:
                    break
    return out


def find_files(glob, path, max_results=500):
    out = []
    deadline = time.time() + SEARCH_SECONDS
    for full, rel in _walk_files(path):
        if len(out) >= max_results or time.time() > deadline:
            break
        if _glob_match(rel, glob):
            out.append(str(full))
    return out


def list_dir(path=""):
    return files.listdir(path)


def send_file(path, to_pc, dest_dir=None):
    return files.send(path, _peer(to_pc), dest_dir)


def transfer_status(transfer_id=""):
    if not transfer_id:
        return list(files.transfers.values())
    t = files.transfers.get(transfer_id)
    if not t:
        raise LookupError(f"Aktarım bulunamadı: {transfer_id}")
    return t


# ---- background jobs ----------------------------------------------------------
# Jobs live in this agent's memory: they are killed and forgotten when the agent stops or restarts.

JOB_BUFFER = 1_000_000
JOB_KEEP = 30
jobs = {}
_jobs_lock = threading.Lock()


class Job:
    def __init__(self, command, cwd, shell):
        self.id = uuid.uuid4().hex[:10]
        self.command, self.cwd, self.shell = command, cwd, shell
        self.buf = bytearray()
        self.dropped = 0
        self.lock = threading.Lock()
        self.state, self.exit_code = "running", None
        self.started, self.ended = time.time(), None
        self.proc = subprocess.Popen(
            _shell_argv(command, shell), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
        )
        threading.Thread(target=self._read, daemon=True, name=f"job-{self.id}").start()

    def _read(self):
        while chunk := self.proc.stdout.read1(65536):
            with self.lock:
                self.buf += chunk
                if len(self.buf) > JOB_BUFFER:
                    cut = len(self.buf) - JOB_BUFFER
                    del self.buf[:cut]
                    self.dropped += cut
        self.exit_code = self.proc.wait()
        self.ended = time.time()
        if self.state == "running":
            self.state = "done"
            ok = self.exit_code == 0
            bus.emit("job", f"İş bitti: {self.command[:60]}", f"çıkış kodu {self.exit_code}", "success" if ok else "error")

    def info(self, tail=None):
        d = {"job_id": self.id, "command": self.command, "cwd": self.cwd, "state": self.state,
             "exit_code": self.exit_code, "pid": self.proc.pid,
             "seconds": round((self.ended or time.time()) - self.started, 1)}
        if tail is not None:
            with self.lock:
                text = self.buf.decode("utf-8", errors="replace")
            d["output"] = text[-int(tail):] if tail else ""
            d["output_chars"] = len(text)
            d["dropped_bytes"] = self.dropped
        return d


def _job(job_id):
    j = jobs.get(job_id)
    if not j:
        raise LookupError(f"İş bulunamadı: {job_id} (ajan yeniden başladıysa işler silinmiştir)")
    return j


def start_job(command, cwd=None, shell="powershell"):
    cwd = str(_path(cwd)) if cwd else str(Path.home())
    if not os.path.isdir(cwd):
        raise FileNotFoundError(f"Klasör yok: {cwd}")
    j = Job(command, cwd, shell)
    with _jobs_lock:
        done = [x for x in jobs.values() if x.state != "running"]
        for x in sorted(done, key=lambda x: x.started)[:max(0, len(jobs) + 1 - JOB_KEEP)]:
            jobs.pop(x.id, None)
        jobs[j.id] = j
    return j.info()


def job_status(job_id="", tail=4000):
    if not job_id:
        with _jobs_lock:
            current = list(jobs.values())
        return [j.info() for j in sorted(current, key=lambda j: j.started, reverse=True)]
    return _job(job_id).info(tail)


def stop_job(job_id):
    j = _job(job_id)
    if j.state == "running":
        j.state = "stopped"
        kill_tree(j.proc.pid)
        try:
            j.proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
    return j.info(4000)


# ---- Claude Code ----------------------------------------------------------------

def claude_sessions():
    from . import claude
    return {"live": claude.live_sessions(), "recent": claude.recent_sessions(10)}


def claude_projects():
    from . import claude
    out = []
    for p in claude.projects():
        p = dict(p)
        p["sessions"] = [{k: v for k, v in s.items() if k != "last_reply"} for s in p.get("sessions", [])]
        out.append(p)
    return out


async def _maybe(v):
    return await v if inspect.isawaitable(v) else v


def _trim(run, keep=60):
    items = run.get("items") or []
    if len(items) > keep:
        run = dict(run, items=items[-keep:], items_skipped=len(items) - keep)
    return run


async def claude_run(cwd, prompt, session_id=None, mode=None, model=None, fork=False, wait_sec=0, pcs=None,
                     pcs_limit=None, effort=None, max_turns=None, max_budget_usd=None, parent=None):
    """pcs: PCs the new run may use besides its own: None/"" = that chat's saved selection, [] = none, "all" or
    a list of names. model/effort/mode empty = the chat's saved value, else its project's, else the default. [] must reach runs.start as [] (not None). pcs_limit is set by
    the hub when a run starts another run: the child can only get a subset of the parent's PCs.
    max_turns / max_budget_usd > 0 cap this run only (not saved); empty = the chat's saved limits.
    parent: set by the hub (the chat of the run that calls this); never given by a model."""
    from . import runs
    if not str(cwd or "").strip():
        raise ValueError("cwd gerekli: Claude'un çalışacağı proje klasörü (claude_projects listesinden)")
    limits = {}
    if max_turns and int(max_turns) > 0:
        limits["max_turns"] = str(int(max_turns))
    if max_budget_usd and float(max_budget_usd) > 0:
        limits["budget"] = str(float(max_budget_usd))
    sent = await _maybe(runs.send(str(_path(cwd)), prompt, session_id=session_id or None, queue_only=True, mode=mode or None,
                                  model=model or None, effort=effort or None, fork=bool(fork), origin="model",
                                  pcs=None if pcs is None or (isinstance(pcs, str) and not pcs.strip()) else pcs, pcs_limit=pcs_limit,
                                  settings=limits, parent=str(parent) if parent else None))
    if sent["outcome"] == "queued":  # the chat is busy: the message waits on that PC and starts when its run ends
        return {"queued": True, "queue_id": sent["queue_id"], "position": sent["position"], "session_id": sent["session_id"],
                "held": sent["held"], "note": "Bu sohbette bir iş çalışıyor; mesaj kuyruğa alındı ve o iş bitince başlayacak."
                + (" Önceki iş hata ile bittiği ya da durdurulduğu için kuyruk şu an beklemede; kullanıcı panelden başlatana kadar çalışmaz."
                   if sent["held"] else "")}
    run = sent["run"]
    wait = min(float(wait_sec or 0), 1800)
    if wait <= 0:
        return run
    deadline = time.time() + wait
    while True:
        cur = await _maybe(runs.get(run["id"]))
        if cur.get("state") != "running" or time.time() >= deadline:
            return _trim(cur)
        await asyncio.sleep(1)


async def claude_run_status(run_id, since=0):
    from . import runs
    return await _maybe(runs.get(run_id, since=int(since)))


async def claude_run_stop(run_id):
    from . import runs
    return await _maybe(runs.stop(run_id))


def notify(title, message=""):
    bus.emit("agent", title, message, "info")
    return "ok"


LOCAL = {f.__name__: f for f in (
    run_command, pc_status, read_file, write_file, edit_file, search_files, find_files, list_dir,
    send_file, transfer_status, start_job, job_status, stop_job, claude_sessions, claude_projects,
    claude_run, claude_run_status, claude_run_stop, notify,
)}
LOCAL.update({f.__name__: f for f in ekran.TOOLS})  # computer use (screenshots, mouse, keyboard) with its guards


# ---- dispatch -------------------------------------------------------------------

def is_self(pc):
    return not pc or str(pc).strip().lower() == CFG["name"].lower()


def _peer(pc):
    try:
        return peer_by_name(pc)
    except KeyError as e:  # KeyError's str() adds quotes
        raise LookupError(e.args[0]) from None


def closed_message():
    return f"{CFG['name']} modellere kapalı: kullanıcı bu PC'yi panelden (Claude → Ajan erişimi) kapatmış."


async def run_local(name, args):
    """Runs LOCAL[name] on this PC; raises PermissionError when models may not use this PC."""
    if not CFG.get("models_allowed", True):
        raise PermissionError(closed_message())
    fn = LOCAL.get(name)
    if not fn:
        raise LookupError(f"Bilinmeyen araç: {name}")
    args = {k: v for k, v in (args or {}).items() if k != "pc"}
    try:
        if inspect.iscoroutinefunction(fn):
            return await fn(**args)
        return await asyncio.to_thread(fn, **args)
    except KeyError as e:  # KeyError's str() adds quotes; models should see the plain message
        raise LookupError(str(e.args[0]) if e.args else "bulunamadı") from None


def _timeout(name, args):
    if name == "run_command":
        return float(args.get("timeout_sec") or 120) + 15
    if name == "claude_run":
        return min(float(args.get("wait_sec") or 0), 1800) + 60
    if name in ("search_files", "find_files"):
        return SEARCH_SECONDS + 30
    if name == "ekran_yaz":
        return 150
    return 60


def _headers(peer):
    # X-Ikiz-Target: the receiving agent refuses the call if a stale address now belongs to another PC
    return {"Authorization": f"Bearer {peer.get('token') or CFG['token']}", "X-Ikiz-Target": peer["name"]}


async def _post(peer, name, args, t):
    async with httpx.AsyncClient(timeout=httpx.Timeout(t, connect=4)) as c:
        return await c.post(f"{peer['url']}/api/tool/{name}", json=args, headers=_headers(peer))


def denied_message(pc, run):
    return (f"Bu sohbetin {pc} PC'sini kullanma izni yok (izin verilenler: "
            f"{chat_pcs.label(run['pcs'], CFG['name'])}). Kullanıcı bunu panelde Projeler → sohbet → PC seçiminden "
            "değiştirebilir.")


def guard(run, pc, name, args):
    """Holds a call made from inside a headless run to that chat's PC list; returns the args to send."""
    if not run:
        return args
    if run.get("okuma"):  # this run read the user's mail/messages: no commands, files, sending without the user
        from . import okuma
        if name in okuma.GUARDED:
            raise PermissionError(okuma.guard_message(name))
    home = CFG["name"]
    for target in (pc, args.get("to_pc") if name == "send_file" else None):
        if target and not chat_pcs.allows(run["pcs"], target, home):
            raise PermissionError(denied_message(target, run))
    if name == "claude_run":  # a run started by this run may narrow its PC list, never widen it
        args = dict(args, pcs_limit=chat_pcs.with_home(run["pcs"], home))
    return args


async def call(pc, name, args, run=None):
    """Runs tool `name` on PC `pc` (empty or this PC's name = here) and returns its result.

    `run`: the headless Claude run of this PC that made the call (None for any other caller); its chat's PC
    selection is enforced here, before anything is forwarded.
    The peer's address is looked up by name on every call (DHCP moves PCs around; discovery keeps
    CFG["peers"] current). If the connection fails, the address is looked up once more and retried when it
    changed; only connect failures are retried, so a tool never runs twice."""
    args = {k: v for k, v in (args or {}).items() if k != "pc"}
    args = guard(run, pc, name, args)
    if name == "claude_run" and run and run.get("session_id") and is_self(pc):
        # the chat that starts the new one is remembered as its parent (shown in the panel). Not sent to other PCs:
        # an older agent there would not know the argument.
        args = dict(args, parent=run["session_id"])
    if is_self(pc):
        return await run_local(name, args)
    t = _timeout(name, args)
    peer = dict(_peer(pc))  # a copy: discovery updates the CFG entry in place
    try:
        try:
            r = await _post(peer, name, args, t)
            stale = r.status_code == 409  # refused before running: that address now belongs to another PC
        except (httpx.ConnectError, httpx.ConnectTimeout):
            stale = True
        if stale:
            # re-verify now (hello name check, hostname fallback) and retry once if the address changed
            from . import discovery
            await asyncio.to_thread(discovery.check, peer["name"])
            again = dict(_peer(pc))
            if again["url"] == peer["url"]:
                raise httpx.ConnectError("adres değişmedi")
            peer = again
            r = await _post(peer, name, args, t)
    except httpx.TimeoutException:
        raise TimeoutError(f"{peer['name']} {t:.0f} sn içinde yanıt vermedi") from None
    except httpx.HTTPError as e:
        raise ConnectionError(f"{peer['name']} PC'sine ulaşılamadı: ajan kapalı ya da PC çevrimdışı "
                              f"(son bilinen adres {peer['url']}). [{e.__class__.__name__}]") from None
    if r.status_code < 400:
        return r.json()
    try:
        j = r.json()
        msg = j.get("error") or j.get("detail") or r.text
    except ValueError:
        j, msg = {}, r.text[:500]
    if r.status_code == 404 and (j.get("detail") or j.get("error")) == "Not Found":
        msg = "bu araç o PC'de yok (ikiz ajanı eski sürüm olabilir; o PC'yi güncelle)"
    elif r.status_code == 401:
        msg = f"token kabul edilmedi ({msg})"
    err = PermissionError if r.status_code == 403 else RuntimeError
    raise err(msg if str(msg).startswith(peer["name"]) else f"{peer['name']}: {msg}")


# ---- PCs ------------------------------------------------------------------------

async def _claude_info():
    try:
        from . import runs
        c = await asyncio.wait_for(asyncio.to_thread(runs.cli), 2.0)  # a cold first probe is shared with the startup warm-up (cli lock)
        return {"found": c.get("found"), "logged_in": c.get("logged_in")}
    except Exception:  # runs missing, slow first probe, or CLI error: unknown for now
        return {"found": None, "logged_in": None}


async def self_info():
    """Summary of this PC for list_pcs (answered even when models may not use this PC)."""
    st = sampler.status or sampler._static
    gpus = st.get("gpus")
    if gpus is None:  # before the sampler's first round
        from .system import gpus as read_gpus
        gpus = await asyncio.to_thread(read_gpus)
    return {
        "name": CFG["name"], "self": True, "online": True, "models_allowed": bool(CFG.get("models_allowed", True)),
        "ip": lan_ip(), "os": st.get("os"), "cpu": st.get("cpu"),
        "ram_gb": round((st.get("ram_total") or 0) / 1024**3, 1),
        "gpus": [g.get("name") for g in gpus or []], "claude": await _claude_info(),
    }


async def _probe(c, peer):
    base = {"name": peer["name"], "self": False, "online": False, "models_allowed": None, "ip": None,
            "os": None, "cpu": None, "ram_gb": None, "gpus": [], "claude": {"found": None, "logged_in": None}}
    if not peer.get("url"):
        return dict(base, error="adresi henüz bulunamadı")
    try:
        r = await c.get(f"{peer['url']}/api/pc", headers=_headers(peer))
        if r.status_code == 404:  # older agent without /api/pc
            r = await c.get(f"{peer['url']}/api/status", headers=_headers(peer))
            r.raise_for_status()
            st = r.json()
            return dict(base, online=True, ip=st.get("ip"), os=st.get("os"), cpu=st.get("cpu"),
                        ram_gb=round((st.get("ram_total") or 0) / 1024**3, 1),
                        gpus=[g.get("name") for g in st.get("gpus") or []], error="eski sürüm ajan")
        r.raise_for_status()
        if str(r.json().get("name", "")).lower() != peer["name"].lower():
            return dict(base, error=f"eski adres artık başka bir PC'ye ait ({r.json().get('name')})")
        out = dict(base)
        out.update({k: v for k, v in r.json().items() if k in base and k not in ("name", "self", "online")})
        return dict(out, online=True)
    except (httpx.HTTPError, ValueError) as e:
        return dict(base, error=f"ulaşılamadı ({e.__class__.__name__})")


async def list_pcs(run=None):
    """Every PC; for a call from inside a headless run also whether this chat may use each one."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(2.5)) as c:
        out = list(await asyncio.gather(self_info(), *(_probe(c, p) for p in CFG["peers"])))
    if run:
        for pc in out:
            ok = chat_pcs.allows(run["pcs"], pc["name"], CFG["name"])
            pc["this_chat"] = ok
            pc["usable"] = bool(ok and pc.get("online") and pc.get("models_allowed"))
            if not ok:
                pc["note"] = "bu sohbete kapalı (kullanıcı panelden açabilir)"
            elif not pc.get("models_allowed"):
                pc["note"] = "kullanıcı bu PC'yi modellere kapatmış"
            elif not pc.get("online"):
                pc["note"] = "çevrimdışı"
    return out
