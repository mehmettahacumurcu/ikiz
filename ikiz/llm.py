"""Local LLMs on llama.cpp.

- engine: the pinned llama.cpp in <ikiz>\\tools\\llama (installed by toolbox.py), else llm.llama_dir, else an
  existing <drive>:\\llm\\llama
- catalog: model definitions live in llm_catalog.json (data only); this module adds what is on this PC's disks
- downloads: into <home>\\models; copied from another ikiz PC over the LAN when one has the model, else from
  Hugging Face (several ranges in parallel, resumable)
- processes: one llama-server per PC (a catalog model + profile + context size) and ggml-rpc-server, which lends
  this PC's GPU/RAM to a model started on another PC

<home> is llm.home in config, else the first <drive>:\\llm that already exists, else <emptiest drive>:\\llm.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx
import psutil

from .config import CFG, LOG_DIR, TOOLS_DIR, peer_by_name, save
from .events import bus
from .system import NO_WINDOW, kill_tree, lan_ip

CATALOG_PATH = Path(__file__).with_name("llm_catalog.json")
STATE_PATH = LOG_DIR / "llm-procs.json"  # survives agent restarts: llama processes keep running
CTX_STEPS = [4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576]
GB = 1024**3

procs = {}  # "server" / "rpc" -> {"pid", "args", "log", "started", ...extra}
downloads = {}  # model id -> {"state", "done", "total", "speed", "error", "file"}
_lock = threading.Lock()


# ---- locations ------------------------------------------------------------

def _drives():
    out = []
    for p in psutil.disk_partitions(all=False):
        if "cdrom" in p.opts or not p.fstype:
            continue
        try:
            out.append((p.mountpoint, psutil.disk_usage(p.mountpoint).free))
        except OSError:
            continue
    return out


def home():
    h = CFG["llm"].get("home")
    if h:
        return Path(h)
    drives = _drives()
    for d, _ in drives:
        if (Path(d) / "llm" / "llama").is_dir():
            return Path(d) / "llm"
    for d, _ in drives:
        if (Path(d) / "llm").is_dir():
            return Path(d) / "llm"
    best = max(drives, key=lambda x: x[1])[0] if drives else str(Path.home())
    return Path(best) / "llm"


ENGINE = "llama"  # toolbox id of the llama.cpp every catalog model uses unless it names its own


def engine_of(m, p=None):
    """The llama.cpp build a model runs on: a profile's or model's "engine" (a toolbox id such as "llama-inkling",
    pinned separately for one new architecture), else the common one. Other models are not affected by it."""
    return (p or {}).get("engine") or (m or {}).get("engine") or ENGINE


def llama_dir(engine=ENGINE):
    """tools/llama (pinned, installed by toolbox) first; then an explicit llm.llama_dir; then <home>/llama.
    A separate engine is only ever its own pinned tools/<engine>."""
    from . import toolbox
    p = toolbox.path_of(engine)
    if p:
        return p.parent
    if engine != ENGINE:
        return toolbox.tool_dir(engine) / ".not-installed"
    if CFG["llm"].get("llama_dir"):
        return Path(CFG["llm"]["llama_dir"])
    for d in (home() / "llama", TOOLS_DIR / "llama"):
        if (d / "llama-server.exe").exists():
            return d
    return home() / "llama"


def _exe(*names, engine=ENGINE):
    for n in names:
        p = llama_dir(engine) / f"{n}.exe"
        if p.exists():
            return p
    return None


def server_exe(engine=ENGINE):
    return _exe("llama-server", engine=engine)


def rpc_exe():
    return _exe("ggml-rpc-server", "rpc-server")  # renamed upstream in 2026


_ver_cache = {}
SAC_EXIT = 0xC0E90002  # Windows Smart App Control refused an unsigned DLL
BLOCKED = "engellendi"
SAC_TEXT = ("Windows Akıllı Uygulama Denetimi (Smart App Control) llama.cpp'yi engelliyor: imzasız DLL'lerini "
            "yüklemiyor. Windows Güvenliği > Uygulama ve tarayıcı denetimi > Akıllı Uygulama Denetimi'ni kapatmadan "
            "bu PC'de llama.cpp çalışmaz (kapatınca Windows sıfırlanmadan geri açılamaz).")


def engine_version(engine=ENGINE):
    exe = server_exe(engine)
    if not exe:
        return None
    key = (str(exe), exe.stat().st_mtime)
    if _ver_cache.get(key) in (BLOCKED, "?") and time.time() - _ver_cache.get("ts", 0) > 30:
        _ver_cache.pop(key)  # the user may have switched Smart App Control off meanwhile: ask again
    if key not in _ver_cache:
        _ver_cache["ts"] = time.time()
        try:
            r = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=20,
                               cwd=exe.parent, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
            m = re.search(r"build (\d+)", r.stdout + r.stderr)
            _ver_cache[key] = f"b{m.group(1)}" if m else BLOCKED if r.returncode & 0xFFFFFFFF == SAC_EXIT else "?"
        except (OSError, subprocess.TimeoutExpired):
            _ver_cache[key] = "?"
    return _ver_cache[key]


def model_dirs():
    cands = list(CFG["llm"].get("model_dirs") or []) + [str(home() / "models")]
    for d, _ in _drives():
        cands.append(str(Path(d) / "llm" / "models"))
        # download folders next to it, e.g. B:\llm-models-dl on PC2
        try:
            cands += [str(p) for p in Path(d).glob("llm?*") if p.is_dir() and p.name.lower() != "llm"]
        except OSError:
            pass
    cands += [str(Path.home() / "models"), str(Path(CFG["shared_dir"]) / "models")]
    seen, out = set(), []
    for d in cands:
        k = os.path.normcase(os.path.abspath(d))
        if k not in seen:
            seen.add(k)
            out.append(Path(d))
    return out


def downloads_dir():
    return Path(CFG["llm"].get("download_dir") or home() / "models")


def disk_free(path):
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        u = psutil.disk_usage(str(p))
        return {"path": str(path), "free_gb": round(u.free / GB, 1), "total_gb": round(u.total / GB, 1)}
    except OSError:
        return {"path": str(path), "free_gb": None, "total_gb": None}


# ---- catalog --------------------------------------------------------------

_cat = {"mtime": None, "data": None}
_scan = {"ts": 0, "files": None}


def catalog_data():
    m = CATALOG_PATH.stat().st_mtime
    if _cat["mtime"] != m:
        _cat.update(mtime=m, data=json.loads(CATALOG_PATH.read_text(encoding="utf-8")))
    return _cat["data"]


def find_model(model_id):
    for m in catalog_data()["models"]:
        if m["id"] == model_id:
            return m
    if model_id.startswith("local:"):
        for f in _local_files().values():
            if _custom_id(f) == model_id:
                return _custom_entry(f)
    raise LookupError(f"Katalogda olmayan model: {model_id}")


def _local_files(max_age=5):
    """All *.gguf files under the model folders: lowercase name -> {"path", "size"} (first one wins)."""
    if _scan["files"] is not None and time.time() - _scan["ts"] < max_age:
        return _scan["files"]
    out = {}
    for d in model_dirs():
        if not d.is_dir():
            continue
        for p in d.rglob("*.gguf"):
            try:
                out.setdefault(p.name.lower(), {"path": str(p), "name": p.name, "size": p.stat().st_size})
            except OSError:
                pass
    _scan.update(ts=time.time(), files=out)
    return out


def _local_name(f):
    return f.get("local") or Path(f["path"]).name


def _size_ok(f, size):
    return not f.get("size") or size == f["size"] or size in (f.get("alt_sizes") or [])


def vision_file(m):
    """The model's vision projector (llama.cpp --mmproj) from the catalog, or None. Optional: a model is "ready"
    without it and simply cannot see images then."""
    v = m.get("vision")
    return {**v, "role": "mmproj"} if v else None


def all_files(m):
    v = vision_file(m)
    return list(m.get("files", [])) + ([v] if v else [])


def vision_path(m):
    v = vision_file(m)
    if not v:
        return None
    hit = _local_files().get(_local_name(v).lower())
    return hit["path"] if hit and _size_ok(v, hit["size"]) else None


def local_state(m):
    """Is every file of a catalog model on this PC? -> {"state": ready|partial|missing, "path", "have", "size",
    "vision": ready|missing|None, "vision_size"} (the vision file does not count for "state")"""
    files = _local_files()
    have, path, missing = 0, None, False
    for i, f in enumerate(m.get("files", [])):
        hit = files.get(_local_name(f).lower())
        if hit and _size_ok(f, hit["size"]):
            have += hit["size"]
            if i == 0:
                path = hit["path"]
        else:
            missing = True
    size = sum(f.get("size") or 0 for f in m.get("files", []))
    state = "missing" if not have else "partial" if missing else "ready"
    v = vision_file(m)
    return {"state": state, "path": path if state == "ready" else None, "have": have, "size": size,
            "vision": None if not v else "ready" if vision_path(m) else "missing",
            "vision_size": (v or {}).get("size")}


def _custom_id(f):
    return "local:" + re.sub(r"[^a-z0-9.]+", "-", f["name"].lower().removesuffix(".gguf")).strip("-")


def _custom_entry(f):
    return {
        "id": _custom_id(f), "name": f["name"].removesuffix(".gguf"), "custom": True,
        "files": [{"path": f["name"], "size": f["size"]}], "size_gb": round(f["size"] / GB, 1),
        "notes": "Katalogda yok; diskte bulundu. llama.cpp belleğe sığdırmayı kendisi ayarlar (--fit).",
        "thinking": {"type": "auto"}, "tags": [],
        "profiles": [{"id": "here", "host": CFG["name"], "rpc": [], "label": f"{CFG['name']} tek",
                      "ctx_default": 16384, "ctx_max": 131072, "tiers": [{"max": 131072, "args": {}}]}],
    }


def catalog():
    """The catalog plus this PC's view: which models are on disk here, running downloads, and stray .gguf files."""
    data = catalog_data()
    known = {_local_name(f).lower() for m in data["models"] for f in m.get("files", [])}
    models = [{**m, "local": local_state(m), "download": downloads.get(m["id"])} for m in data["models"]]
    for f in _local_files().values():
        if f["name"].lower() in known or re.search(r"-0000[2-9]-of-|mmproj", f["name"].lower()):
            continue
        e = _custom_entry(f)
        models.append({**e, "local": {"state": "ready", "path": f["path"], "have": f["size"], "size": f["size"]}})
    return {"pc": CFG["name"], "models": models, "thinking_levels": data.get("thinking_levels"),
            "download_dir": disk_free(downloads_dir())}


def profile_of(m, profile_id):
    for p in m["profiles"]:
        if p["id"] == profile_id:
            return p
    raise LookupError(f"{m['name']}: profil yok: {profile_id}")


def ctx_choices(m, p):
    top = min(p.get("ctx_max") or 0, m.get("ctx_train") or 10**9)
    out = [c for c in CTX_STEPS if c <= top]
    # a profile whose largest context is not a power of two (Inkling on PC2: 400k) offers that one too
    return out + [top] if top and top not in out and p.get("ctx_max") == top else out or [top]


# ---- processes ------------------------------------------------------------

def _save_state():
    try:
        STATE_PATH.write_text(json.dumps(procs, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _load_state():
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for key, e in data.items():
        try:
            p = psutil.Process(e["pid"])
            name = p.name().lower()
            if p.create_time() <= e["started"] + 5 and ("llama" in name or "rpc" in name):
                procs[key] = e
        except (psutil.Error, KeyError):
            pass


_load_state()


def _alive(key):
    e = procs.get(key)
    if not e:
        return False
    try:
        p = psutil.Process(e["pid"])
        return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def log_tail(key, n=40):
    e = procs.get(key)
    path = e["log"] if e else LOG_DIR / f"llama-{key}.log"
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 16000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
        return "\n".join(lines[-n:])
    except OSError:
        return ""


def _spawn(key, args, env=None, **extra):
    stop(key)
    log = LOG_DIR / f"llama-{key}.log"
    fh = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen(args, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(Path(args[0]).parent),
                            creationflags=NO_WINDOW, env={**os.environ, **(env or {})})
    procs[key] = {"pid": proc.pid, "args": args[1:], "log": str(log), "started": time.time(), **extra}
    _save_state()

    def wait():
        code = proc.wait()
        fh.close()
        e = procs.get(key)
        if e and e["pid"] == proc.pid and not e.get("stopping"):
            e["exit_code"] = code
            tail = SAC_TEXT if code & 0xFFFFFFFF == SAC_EXIT else log_tail(key, 6)
            bus.emit("llm", f"llama {'sunucusu' if key == 'server' else 'RPC'} kapandı (kod {code})", tail[-400:], "error")
            if key == "server" and e.get("rpc"):
                release_peers(e["rpc"])  # the GPUs it borrowed must not stay shared (and open) after a crash

    threading.Thread(target=wait, daemon=True).start()


def stop(key):
    e = procs.get(key)
    if not e:
        return
    if key == "server" and _alive(key):
        from . import kv_cache
        try:
            kv_cache.flush_sync()  # the conversation in the slot goes to disk before the server goes away
        except Exception:  # never block a stop
            pass
    e["stopping"] = True
    if _alive(key):
        kill_tree(e["pid"])
    procs.pop(key, None)
    _save_state()


def _probe(url, timeout=1.5, key=False):
    try:
        r = httpx.get(url, timeout=timeout, headers={"Authorization": f"Bearer {api_key()}"} if key else None)
        return r.status_code, (r.json() if "json" in r.headers.get("content-type", "") else None)
    except (httpx.HTTPError, ValueError):
        return None, None


def api_key():
    """Key of the llama-servers ikiz starts (they listen on the LAN). Derived from the shared ikiz token, so every
    PC's agent and the harnesses it opens know it; it never appears on a command line (--api-key-file)."""
    import hashlib
    return hashlib.sha256(("ikiz-llm:" + CFG["token"]).encode()).hexdigest()[:40]


def _api_key_file():
    f = LOG_DIR / "llm-api-key.txt"
    if not f.exists() or f.read_text(encoding="utf-8").strip() != api_key():
        f.write_text(api_key(), encoding="utf-8")
    return f


def threads():
    return max(2, psutil.cpu_count(logical=False) or 4)


def start_rpc():
    exe = rpc_exe()
    if not exe:
        raise FileNotFoundError("ggml-rpc-server.exe yok: önce bu PC'ye llama.cpp kur")
    if engine_version() == BLOCKED:
        raise PermissionError(SAC_TEXT)
    if _alive("rpc"):
        return rpc_info()
    if _alive("server"):
        raise RuntimeError(f"{CFG['name']} kendi modelini çalıştırıyor; GPU'sunu paylaşmak için önce o modeli durdur")
    cache = home() / "rpc-cache"
    cache.mkdir(parents=True, exist_ok=True)
    devices = CFG["llm"].get("rpc_devices", "CUDA0,CPU")
    host = lan_ip()  # reported back by rpc_info: the PC that borrows the GPU connects to exactly this address
    args = [str(exe), "-H", host, "-p", str(CFG["llm"]["rpc_port"]), "-t", str(threads()), "-c"]
    if devices:
        args += ["-d", devices]
    _spawn("rpc", args, env={"LLAMA_CACHE": str(cache)}, host=host)
    bus.emit("llm", "GPU paylaşımı açıldı (RPC)", f"port {CFG['llm']['rpc_port']} · {devices}")
    return rpc_info()


def release_peers(names):
    """Asks the PCs that lent their GPU to close their rpc-server (best effort)."""
    for name in names or []:
        try:
            p = peer_by_name(name)
            httpx.post(f"{p['url']}/api/llm/rpc/stop", timeout=10,
                       headers={"Authorization": f"Bearer {p.get('token') or CFG['token']}", "X-Ikiz-Target": p["name"]})
        except (KeyError, httpx.HTTPError):
            pass


def rpc_info():
    return {"running": _alive("rpc"), "port": CFG["llm"]["rpc_port"], "version": engine_version(),
            "host": procs.get("rpc", {}).get("host"),
            "devices": CFG["llm"].get("rpc_devices", "CUDA0,CPU"), "used_by": procs.get("rpc", {}).get("used_by")}


THINK_BUDGET = {"off": 0, "low": 1024, "medium": 4096, "high": -1}


def thinking_args(m, level):
    """Server-side default for the thinking level, so any client (a harness too) gets it; a request's own
    chat_template_kwargs still override it (the panel chat sends them)."""
    th = m.get("thinking") or {}
    kind = th.get("type", "none")
    if not level or kind in ("none", "system"):  # "system": a system-prompt line, set per request (llm_chat)
        return {}
    if kind == "effort":
        if level == "off" and th.get("off"):
            return {"chat-template-kwargs": json.dumps(th["off"])}
        eff = (th.get("map") or {}).get(level, level)
        return {"chat-template-kwargs": json.dumps({th.get("kwarg", "reasoning_effort"): eff})}
    if kind == "toggle" and level == "off":
        return {"reasoning": "off"}
    return {"reasoning-budget": THINK_BUDGET.get(level, -1)}


def _args_for(m, p, ctx, path, rpc_hosts, thinking=None):
    tiers = sorted(p.get("tiers") or [{"max": p.get("ctx_max") or ctx, "args": {}}], key=lambda t: t["max"])
    tier = next((t for t in tiers if t["max"] >= ctx), tiers[-1])
    opts = {"flash-attn": "on", "threads": threads(), "parallel": 1, "cache-reuse": 256,
            "batch-size": 2048, "ubatch-size": 2048}
    opts.update(catalog_data().get("server_defaults") or {})
    opts.update(m.get("server_args") or {})
    opts.update(tier.get("args") or {})
    opts.update(thinking_args(m, thinking))
    args = [str(server_exe(engine_of(m, p))), "-m", path, "--host", "0.0.0.0", "--port", str(CFG["llm"]["server_port"]),
            "-c", str(ctx), "--alias", m["id"], "--jinja", "--api-key-file", str(_api_key_file())]
    for f in m.get("files", []):  # an adapter applied on top of the base file (e.g. an uncensoring LoRA)
        if f.get("role") == "lora":
            hit = _local_files().get(_local_name(f).lower())
            if hit:
                args += ["--lora", hit["path"]]
    mmproj = vision_path(m)  # images: the vision projector, when it is downloaded
    if mmproj:
        args += ["--mmproj", mmproj]
        if p.get("vision_offload") is False:  # the GPU is full with the model there: encode images on the CPU
            args += ["--no-mmproj-offload"]
    if rpc_hosts:
        args += ["--rpc", ",".join(rpc_hosts)]
    for k, v in opts.items():
        if k in ("ctx-size", "rpc", "model", "host", "port", "alias", "slot-save-path") or v is None or v is False:
            continue
        args += [f"--{k}"] if v is True else [f"--{k}", str(v)]
    # conversations' KV caches on disk (kv_cache): one slot only, and not for models that cannot reuse a cache
    if str(opts.get("parallel", 1)) == "1" and m.get("kv_cache") is not False:
        from . import kv_cache
        args += kv_cache.server_args()
    return args


def check_start(model_id, profile_id, ctx):
    """Everything start_server checks before spawning: run it before asking other PCs to lend their GPU.
    Returns (model, profile, ctx, model path)."""
    m = find_model(model_id)
    p = profile_of(m, profile_id)
    engine = engine_of(m, p)
    exe = server_exe(engine)
    if not exe and engine != ENGINE:
        from . import toolbox
        t = toolbox.tool(engine)
        raise FileNotFoundError(f"{m['name']} kendi llama.cpp sürümüyle çalışır ({t['version']}): Kurulum sekmesinde "
                                f"'{t['name']}' aracını kur")
    if not exe:
        raise FileNotFoundError("llama-server.exe yok: önce bu PC'ye llama.cpp kur")
    if engine_version(engine) == BLOCKED:
        raise PermissionError(SAC_TEXT)
    if p["host"].lower() != CFG["name"].lower():
        raise ValueError(f"Bu profil {p['host']} üzerinde çalışır, {CFG['name']} değil")
    if _alive("rpc"):
        raise RuntimeError(f"{CFG['name']} şu an GPU'sunu başka bir PC'ye paylaştırıyor (RPC); önce onu kapat")
    loc = local_state(m) if not m.get("custom") else {"state": "ready", "path": _local_files()[m["files"][0]["path"].lower()]["path"]}
    if loc["state"] != "ready":
        raise FileNotFoundError(f"{m['name']} bu PC'de indirilmemiş")
    choices = ctx_choices(m, p)
    ctx = int(ctx or p.get("ctx_default") or choices[-1])
    if ctx > choices[-1]:
        raise ValueError(f"Bu profilde en fazla {choices[-1]} context")
    code, _ = _probe(f"http://127.0.0.1:{CFG['llm']['server_port']}/health")
    if code is not None and not _alive("server"):
        raise RuntimeError(f"{CFG['llm']['server_port']} portunda ikiz dışında bir llama-server çalışıyor "
                           "(ör. C:\\llm\\llm-baslat.ps1); önce onu kapat")
    return m, p, ctx, loc["path"]


def start_server(model_id, profile_id, ctx, rpc_hosts=(), rpc_peers=(), thinking=None, log_requests=False):
    m, p, ctx, path = check_start(model_id, profile_id, ctx)
    args = _args_for(m, p, ctx, path, rpc_hosts, thinking)
    # log_requests: llm_proxy keeps the full requests of this model (can be switched while it runs)
    _spawn("server", args, model_id=m["id"], model_name=m["name"], profile=p["id"], profile_label=p.get("label"),
           ctx=ctx, rpc=list(rpc_peers), thinking=thinking, log_requests=bool(log_requests), engine=engine_of(m, p))
    CFG["llm"]["last"] = {"model": m["id"], "profile": p["id"], "ctx": ctx, "thinking": thinking}
    save(CFG)
    bus.emit("llm", f"Model yükleniyor: {m['name']}", f"{p.get('label', p['id'])} · {ctx // 1024}k context")
    return server_info()


def server_info():
    e = procs.get("server") or {}
    running = _alive("server")
    code, _ = _probe(f"http://127.0.0.1:{CFG['llm']['server_port']}/health") if running else (None, None)
    info = {"running": running, "healthy": code == 200, "port": CFG["llm"]["server_port"],
            "vision": running and "--mmproj" in (e.get("args") or [])}
    for k in ("model_id", "model_name", "profile", "profile_label", "ctx", "rpc", "started", "exit_code", "thinking",
              "log_requests", "engine"):
        if k in e:
            info[k] = e[k]
    if not running and e.get("exit_code") is not None:
        info["error"] = SAC_TEXT if e["exit_code"] & 0xFFFFFFFF == SAC_EXIT else log_tail("server", 12)
    return info


def external_server():
    """A llama-server on our port that this agent did not start (the user's own scripts)."""
    if _alive("server"):
        return None
    # with ikiz's key: a server started by hand with --api-key-file (ikiz's key) answers /v1/models only then
    code, data = _probe(f"http://127.0.0.1:{CFG['llm']['server_port']}/v1/models", key=True)
    if code != 200:
        return None
    return {"port": CFG["llm"]["server_port"], "models": [x.get("id") for x in (data or {}).get("data", [])]}


def _tools():
    from . import toolbox
    try:
        return toolbox.status()["tools"]
    except (OSError, ValueError):
        return {}


def sac_state():
    """Windows Smart App Control: "on" (blocks unsigned DLLs such as llama.cpp's), "evaluation" (may turn itself
    on later), "off" or None when unknown. Read-only."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as k:
            v = winreg.QueryValueEx(k, "VerifiedAndReputablePolicyState")[0]
        return {0: "off", 1: "on", 2: "evaluation"}.get(v)
    except (OSError, ImportError):
        return None


SAC_HOWTO = ("Kapatmak için: Windows Güvenliği > Uygulama ve tarayıcı denetimi > Akıllı Uygulama Denetimi ayarları > "
             "Kapalı. Not: kapatılınca Windows sıfırlanmadan yeniden açılamaz.")


def status():
    sac = sac_state()
    blocked = engine_version() == BLOCKED
    warn = None
    if blocked:
        warn = SAC_TEXT
    elif sac == "on":
        warn = "Windows Akıllı Uygulama Denetimi açık: llama.cpp'nin imzasız DLL'lerini engelleyebilir. " + SAC_HOWTO
    elif sac == "evaluation":
        warn = ("Windows Akıllı Uygulama Denetimi değerlendirme modunda; ileride kendiliğinden açılıp llama.cpp'yi "
                "engelleyebilir. " + SAC_HOWTO)
    return {
        "pc": CFG["name"], "models_allowed": bool(CFG.get("models_allowed", True)),
        "engine": {"installed": bool(server_exe()), "dir": str(llama_dir()), "version": engine_version(),
                   "has_rpc": bool(rpc_exe()), "blocked": SAC_TEXT if blocked else None, "sac": sac,
                   "sac_warning": warn},
        "home": str(home()), "disk": disk_free(downloads_dir()),
        "server": server_info(), "rpc": rpc_info(), "external": external_server(),
        "downloads": downloads, "tools": _tools(),
        "server_log": log_tail("server", 30), "rpc_log": log_tail("rpc", 20),
        "last": CFG["llm"].get("last"),
    }


# engine install: toolbox.py (pinned llama.cpp in <ikiz>/tools/llama, copied from this PC / the LAN when possible)


# ---- model downloads from Hugging Face ------------------------------------

def download(model_id):
    m = find_model(model_id)
    if m.get("custom"):
        raise ValueError("Bu model katalogda değil, indirilemez")
    d = downloads.get(model_id)
    if d and d["state"] == "running":
        return d
    loc = local_state(m)
    vsize = loc["vision_size"] if loc["vision"] == "missing" else 0
    if loc["state"] == "ready" and not vsize:
        return {"state": "done", "done": loc["size"], "total": loc["size"], "speed": 0, "error": None}
    need = loc["size"] - loc["have"] + (vsize or 0)
    free = disk_free(downloads_dir())["free_gb"]
    if free is not None and need / GB > free - 5:
        raise RuntimeError(f"Yer yok: {need / GB:.1f} GB gerekiyor, {downloads_dir()} sürücüsünde {free} GB boş")
    downloads[model_id] = {"state": "running", "done": loc["have"], "total": loc["size"] + (vsize or 0), "speed": 0,
                           "error": None,
                           "file": None, "started": time.time(), "cancel": False}
    threading.Thread(target=_download, args=(m,), daemon=True).start()
    bus.emit("llm", f"Model indiriliyor: {m['name']}", f"{loc['size'] / GB:.1f} GB → {downloads_dir()}")
    return downloads[model_id]


def cancel_download(model_id):
    d = downloads.get(model_id)
    if d and d["state"] == "running":
        d["cancel"] = True
    return d


def _hf_url(m, f):
    # pinned to the catalog's commit: a re-upload on Hugging Face can never mix into a resumed download
    rev = f.get("rev") or m.get("rev") or "main"
    return f"https://huggingface.co/{f.get('repo') or m['repo']}/resolve/{rev}/{f['path']}"


def _verify(f, path, st=None):
    """sha256 of a finished file against the catalog (only for the catalog's own upload; alt_sizes are older ones)."""
    from .toolbox import sha256_file
    if not f.get("sha256") or path.stat().st_size != f.get("size"):
        return
    if st is not None:
        st["detail"] = f"doğrulanıyor: {path.name}"
    if sha256_file(path) != f["sha256"]:
        path.unlink()
        raise RuntimeError(f"{path.name}: sha256 tutmadı (bozuk ya da farklı dosya), silindi")


def model_files(model_id):
    """For a peer copying this model over the LAN: [{rel, size, src}] of its files on this PC."""
    m = find_model(model_id)
    files, out = _local_files(max_age=0), []
    for f in m.get("files", []):
        hit = files.get(_local_name(f).lower())
        if not hit or not _size_ok(f, hit["size"]):
            raise FileNotFoundError(f"{m['name']} bu PC'de tam değil")
        out.append({"rel": _local_name(f), "size": hit["size"], "src": hit["path"]})
    return {"model": m["id"], "files": out}


def _lan_source(m):
    """(peer, files) of another ikiz PC that has every file of model m, else None."""
    for p in CFG["peers"]:
        if not p.get("url"):
            continue
        try:
            with httpx.Client(timeout=8) as c:
                r = c.get(f"{p['url']}/api/llm/models/{m['id']}/files",
                          headers={"Authorization": f"Bearer {p.get('token') or CFG['token']}", "X-Ikiz-Target": p["name"]})
            if r.status_code == 200:
                return p, r.json()["files"]
        except (httpx.HTTPError, ValueError, KeyError):
            continue
    return None


def _download(m):
    from . import toolbox
    st = downloads[m["id"]]
    base = downloads_dir() / (m.get("folder") or "")
    base.mkdir(parents=True, exist_ok=True)
    try:
        lan = _lan_source(m)
        if lan:
            # another PC has it: copy at LAN speed instead of downloading from Hugging Face
            peer, files = lan
            want = {_local_name(f).lower(): f for f in m["files"]}
            if any(f["rel"].lower() not in want for f in files):  # only the catalog's own file names, no paths
                raise RuntimeError(f"{peer['name']} beklenmeyen dosya adları gönderdi")
            have = _local_files(max_age=0)
            todo = [f for f in files if not (have.get(f["rel"].lower()) and have[f["rel"].lower()]["size"] == f["size"])]
            st.update(source=f"LAN: {peer['name']}", total=sum(f["size"] for f in files),
                      done=sum(f["size"] for f in files) - sum(f["size"] for f in todo))
            tmp = base / ".ikiz-lan"
            tmp.mkdir(exist_ok=True)
            try:
                toolbox.pull(peer, "", todo, tmp, st, src_key="src")
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
            try:
                for f in todo:
                    _verify(want[f["rel"].lower()], tmp / f["rel"], st)
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
            for f in todo:
                os.replace(tmp / f["rel"], base / f["rel"])
            tmp.rmdir()
            _scan["files"] = None
            _fetch_vision(m, base, st)  # an older peer does not copy it: from Hugging Face
            st.update(state="done", done=st["total"], speed=0)
            bus.emit("llm", f"Model kopyalandı: {m['name']}", f"{peer['name']}'den LAN ile → {base}", "success")
            return
        st["source"] = "Hugging Face"
        have = _local_files(max_age=0)
        done_before = 0
        for f in all_files(m):
            name = _local_name(f)
            hit = have.get(name.lower())
            if hit and _size_ok(f, hit["size"]):
                done_before += hit["size"]
                continue
            st["file"] = name
            _fetch(_hf_url(m, f), base / name, f.get("size"), st, done_before)
            _verify(f, base / name, st)
            done_before += (base / name).stat().st_size
        _scan["files"] = None
        st.update(state="done", done=st["total"], speed=0)
        bus.emit("llm", f"Model indirildi: {m['name']}", str(base), "success")
    except Exception as e:  # noqa: BLE001
        st.update(state="cancelled" if st.get("cancel") else "error", error=str(e), speed=0)
        if not st.get("cancel"):
            bus.emit("llm", f"İndirme hatası: {m['name']}", str(e), "error")


def _fetch_vision(m, base, st):
    v = vision_file(m)
    if not v or vision_path(m):
        return
    name = _local_name(v)
    st.update(source="Hugging Face (görsel dosyası)", file=name)
    st["total"] = max(st.get("total") or 0, (st.get("done") or 0) + (v.get("size") or 0))
    _fetch(_hf_url(m, v), base / name, v.get("size"), st, st.get("done") or 0)
    _verify(v, base / name, st)
    _scan["files"] = None


def _fetch(url, dest, size, st, offset, parts=6):
    """Downloads url to dest with `parts` parallel ranges into a preallocated .part file; progress in a sidecar
    .json lets a later call resume where each range stopped."""
    part = dest.with_name(dest.name + ".part")
    meta = dest.with_name(dest.name + ".part.json")
    with httpx.Client(timeout=httpx.Timeout(30, read=120), follow_redirects=True) as c:
        if not size:
            r = c.head(url)
            r.raise_for_status()
            size = int(r.headers.get("x-linked-size") or r.headers.get("content-length") or 0)
        if not size:
            raise RuntimeError("Dosya boyutu alınamadı")
    try:
        ranges = json.loads(meta.read_text()) if part.exists() and meta.exists() else None
    except (OSError, ValueError):
        ranges = None
    if not ranges or ranges.get("size") != size:
        chunk = -(-size // parts)
        ranges = {"size": size, "r": [[i * chunk, min(size, (i + 1) * chunk), i * chunk] for i in range(parts)]}
        with open(part, "wb") as fh:
            fh.truncate(size)
    lock = threading.Lock()
    errors = []
    t0, base_done = time.time(), sum(p - a for a, _, p in ranges["r"])

    def worker(seg):
        start, end, _ = seg
        for attempt in range(8):
            if seg[2] >= end or st.get("cancel") or errors:
                return
            try:
                with httpx.Client(timeout=httpx.Timeout(30, read=120), follow_redirects=True) as c, \
                        c.stream("GET", url, headers={"Range": f"bytes={seg[2]}-{end - 1}"}) as r:
                    if r.status_code != 206:
                        raise RuntimeError(f"HTTP {r.status_code}")
                    with open(part, "r+b") as fh:
                        fh.seek(seg[2])
                        for data in r.iter_bytes(1 << 20):
                            if st.get("cancel"):
                                return
                            fh.write(data)
                            with lock:
                                seg[2] += len(data)
                return
            except (httpx.HTTPError, RuntimeError, OSError) as e:
                if attempt == 7:
                    errors.append(str(e))
                time.sleep(2 + attempt * 3)

    ths = [threading.Thread(target=worker, args=(seg,), daemon=True) for seg in ranges["r"]]
    for t in ths:
        t.start()
    last = 0
    while any(t.is_alive() for t in ths):
        time.sleep(1)
        got = sum(p - a for a, _, p in ranges["r"])
        st["done"] = offset + got
        st["speed"] = round((got - base_done) / max(0.1, time.time() - t0) / 1e6, 1)
        if time.time() - last > 5:
            meta.write_text(json.dumps(ranges))
            last = time.time()
    meta.write_text(json.dumps(ranges))
    if st.get("cancel"):
        raise RuntimeError("İptal edildi (kaldığı yerden devam edebilir)")
    if errors:
        raise RuntimeError(errors[0])
    os.replace(part, dest)
    meta.unlink(missing_ok=True)


def delete_model(model_id):
    m = find_model(model_id)
    if procs.get("server", {}).get("model_id") == m["id"] and _alive("server"):
        raise RuntimeError("Model çalışıyor; önce durdur")
    removed = []
    files = _local_files(max_age=0)
    # a file another catalog model also uses (a shared base under a LoRA) stays
    shared = {_local_name(f).lower() for x in catalog_data()["models"] if x["id"] != m["id"] for f in all_files(x)}
    for f in all_files(m):
        hit = files.get(_local_name(f).lower())
        if hit and _local_name(f).lower() in shared:
            continue
        if hit:
            Path(hit["path"]).unlink()
            removed.append(hit["path"])
        for extra in (".part", ".part.json"):
            p = downloads_dir() / (m.get("folder") or "") / (_local_name(f) + extra)
            p.unlink(missing_ok=True)
    _scan["files"] = None
    downloads.pop(model_id, None)
    return removed
