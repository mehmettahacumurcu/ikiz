"""llama.cpp management: rpc-server (lends this GPU to the other PC) and llama-server (runs a model,
optionally splitting it across the other PC's GPU over RPC). Also detects Ollama / LM Studio."""
import io
import re
import subprocess
import threading
import zipfile
from pathlib import Path

import httpx

from .config import CFG, LOG_DIR, TOOLS_DIR, save
from .events import bus
from .system import NO_WINDOW, kill_tree

procs = {}  # "rpc" / "server" -> {"proc", "args", "log"}
install_state = {"state": None, "detail": ""}


def llama_dir():
    d = CFG["llm"]["llama_dir"] or str(TOOLS_DIR / "llama")
    return Path(d)


def _exe(name):
    p = llama_dir() / f"{name}.exe"
    return p if p.exists() else None


def models():
    dirs = list(CFG["llm"]["model_dirs"]) + [str(Path.home() / "models"), str(Path(CFG["shared_dir"]) / "models")]
    seen, out = set(), []
    for d in dirs:
        for p in Path(d).glob("**/*.gguf") if Path(d).exists() else []:
            if p in seen or re.search(r"-0000[2-9]-of-", p.name):
                continue
            seen.add(p)
            out.append({"path": str(p), "name": p.name, "gb": round(p.stat().st_size / 1024**3, 2)})
    return sorted(out, key=lambda m: m["name"].lower())


def _alive(key):
    e = procs.get(key)
    return bool(e and e["proc"].poll() is None)


def _log_tail(key, n=40):
    e = procs.get(key)
    if not e:
        return ""
    try:
        return "".join(Path(e["log"]).read_text(encoding="utf-8", errors="replace").splitlines(True)[-n:])
    except OSError:
        return ""


def _probe(url):
    try:
        r = httpx.get(url, timeout=1.5)
        return r.status_code, r.json() if "json" in r.headers.get("content-type", "") else None
    except (httpx.HTTPError, ValueError):
        return None, None


def status():
    llm = CFG["llm"]
    code, _ = _probe(f"http://127.0.0.1:{llm['server_port']}/health")
    _, ollama = _probe("http://127.0.0.1:11434/api/tags")
    _, lms = _probe("http://127.0.0.1:1234/v1/models")
    return {
        "llama_dir": str(llama_dir()),
        "installed": bool(_exe("llama-server")), "has_rpc": bool(_exe("rpc-server")),
        "rpc": {"running": _alive("rpc"), "port": llm["rpc_port"], "args": procs.get("rpc", {}).get("args"),
                "log": _log_tail("rpc")},
        "server": {"running": _alive("server"), "healthy": code == 200, "port": llm["server_port"],
                   "args": procs.get("server", {}).get("args"), "log": _log_tail("server")},
        "model": llm["model"], "ctx": llm["ctx"], "ngl": llm["ngl"],
        "ollama": [m["name"] for m in (ollama or {}).get("models", [])] if ollama else None,
        "lmstudio": [m["id"] for m in (lms or {}).get("data", [])] if lms else None,
        "install": install_state,
    }


def _spawn(key, args):
    stop(key)
    log = LOG_DIR / f"llama-{key}.log"
    fh = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen(args, stdout=fh, stderr=subprocess.STDOUT, cwd=llama_dir(), creationflags=NO_WINDOW)
    procs[key] = {"proc": proc, "args": args[1:], "log": str(log)}

    def wait():
        code = proc.wait()
        fh.close()
        if procs.get(key, {}).get("proc") is proc and code not in (0, 1, -9, 15):
            bus.emit("llm", f"llama {key} kapandı (kod {code})", _log_tail(key, 5), "error")

    threading.Thread(target=wait, daemon=True).start()


def start_rpc():
    exe = _exe("rpc-server")
    if not exe:
        raise FileNotFoundError("rpc-server.exe yok, önce llama.cpp kur")
    _spawn("rpc", [str(exe), "--host", "0.0.0.0", "--port", str(CFG["llm"]["rpc_port"])])
    bus.emit("llm", "GPU paylaşımı açıldı (rpc-server)", f"port {CFG['llm']['rpc_port']}")


def start_server(model=None, ctx=None, ngl=None, rpc_hosts=()):
    exe = _exe("llama-server")
    if not exe:
        raise FileNotFoundError("llama-server.exe yok, önce llama.cpp kur")
    llm = CFG["llm"]
    if model:
        llm["model"] = model
    if ctx:
        llm["ctx"] = int(ctx)
    if ngl is not None:
        llm["ngl"] = int(ngl)
    save(CFG)
    if not llm["model"]:
        raise ValueError("Model seçilmedi")
    args = [str(exe), "-m", llm["model"], "--host", "0.0.0.0", "--port", str(llm["server_port"]),
            "-c", str(llm["ctx"]), "-ngl", str(llm["ngl"]), "--jinja"]
    if rpc_hosts:
        args += ["--rpc", ",".join(rpc_hosts)]
    _spawn("server", args)
    bus.emit("llm", "Model yükleniyor", Path(llm["model"]).name + (f" + RPC {', '.join(rpc_hosts)}" if rpc_hosts else ""))


def stop(key):
    e = procs.pop(key, None)
    if e and e["proc"].poll() is None:
        kill_tree(e["proc"].pid)


async def chat(messages, max_tokens=512):
    url = f"http://127.0.0.1:{CFG['llm']['server_port']}/v1/chat/completions"
    async with httpx.AsyncClient(timeout=300) as c:
        r = await c.post(url, json={"messages": messages, "max_tokens": max_tokens})
        r.raise_for_status()
        return r.json()


# ---- installer: latest official CUDA build from github.com/ggml-org/llama.cpp ----

def install():
    if install_state["state"] == "running":
        return
    install_state.update(state="running", detail="Sürüm aranıyor")
    threading.Thread(target=_install, daemon=True).start()


def _cuda_ver(name):
    m = re.search(r"cuda-(\d+)\.(\d+)", name)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _install():
    try:
        with httpx.Client(timeout=60, follow_redirects=True) as c:
            rel = c.get("https://api.github.com/repos/ggml-org/llama.cpp/releases/latest").json()
            assets = rel["assets"]
            bins = [a for a in assets if re.search(r"bin-win-cuda-[\d.]+-x64\.zip$", a["name"])]
            if not bins:
                raise RuntimeError("CUDA Windows paketi bulunamadı")
            best = max(bins, key=lambda a: _cuda_ver(a["name"]))
            ver = re.search(r"cuda-[\d.]+", best["name"]).group(0)
            picks = [best] + [a for a in assets if a["name"].startswith("cudart-") and ver in a["name"]]
            dest = TOOLS_DIR / "llama"
            dest.mkdir(parents=True, exist_ok=True)
            for a in picks:
                install_state["detail"] = f"İndiriliyor: {a['name']} ({a['size'] / 1e6:.0f} MB)"
                data = c.get(a["browser_download_url"]).content
                zipfile.ZipFile(io.BytesIO(data)).extractall(dest)
        flat = next(dest.rglob("llama-server.exe")).parent
        CFG["llm"]["llama_dir"] = str(flat)
        save(CFG)
        install_state.update(state="done", detail=f"{rel['tag_name']} ({ver}) kuruldu: {flat}")
        bus.emit("llm", "llama.cpp kuruldu", install_state["detail"], "success")
    except Exception as e:
        install_state.update(state="error", detail=str(e))
        bus.emit("llm", "llama.cpp kurulamadı", str(e), "error")
