"""Deskflow (keyboard/mouse sharing) status and start/stop."""
import configparser
import os
import subprocess
from pathlib import Path

import psutil

from .config import CFG
from .system import kill_tree

PORT = 24800
CONF = Path(os.environ.get("APPDATA", "")) / "Deskflow" / "Deskflow.conf"


def _procs():
    return [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().startswith("deskflow")]


def _conf():
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        cp.read(CONF, encoding="utf-8")
    except (OSError, configparser.Error):
        return {}
    flat = {}
    for sec in cp.sections():
        for k, v in cp.items(sec):
            flat[f"{sec}.{k}"] = v
    return flat


def status():
    procs = _procs()
    names = sorted({p.info["name"] for p in procs})
    links = []
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == "ESTABLISHED" and c.raddr and PORT in (c.laddr.port, c.raddr.port):
                links.append(c.raddr.ip)
    except psutil.Error:
        pass
    conf = _conf()
    remote = conf.get("client.remotehost")
    listening = any(c.status == "LISTEN" and c.laddr.port == PORT for c in psutil.net_connections(kind="tcp"))
    role = "server" if listening else ("client" if remote and links else None)
    return {
        "installed": (Path(CFG["deskflow_dir"]) / "deskflow.exe").exists(),
        "running": bool(procs), "processes": names, "core": any("core" in n.lower() for n in names),
        "role": role, "remote_host": remote, "connected_to": sorted(set(links)),
    }


def start():
    exe = Path(CFG["deskflow_dir"]) / "deskflow.exe"
    if not exe.exists():
        raise FileNotFoundError(f"Deskflow bulunamadı: {exe}")
    # the daemon runs as a service on its own; the GUI is what starts the core
    if not any((p.info["name"] or "").lower() == "deskflow.exe" for p in _procs()):
        subprocess.Popen([str(exe)], cwd=exe.parent, creationflags=subprocess.DETACHED_PROCESS)
    return status()


def stop():
    for p in _procs():
        kill_tree(p.pid)
    return status()
