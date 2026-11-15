"""Deskflow (keyboard/mouse sharing) status and start/stop.

Three processes matter:
- deskflow-daemon: a Windows service (SYSTEM, session 0). Always running once installed; we never touch it.
- deskflow.exe: the GUI. With startCoreWithGui=true it starts the core using the saved settings.
- deskflow-core: the actual server/client. "Connected" means this one is up.
"""
import configparser
import os
import subprocess
import time
from pathlib import Path

import psutil

from .config import CFG
from .system import kill_tree

PORT = 24800
CONF = Path(os.environ.get("APPDATA", "")) / "Deskflow" / "Deskflow.conf"
CORE_WAIT = 12  # seconds the GUI gets to bring the core up
MODES = {"1": "client", "2": "server"}


def _procs():
    return [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().startswith("deskflow")]


def _named(name):
    return [p for p in _procs() if (p.info["name"] or "").lower() == name]


def _service_owned(p):
    """In service mode the daemon (SYSTEM) runs the core itself: we cannot kill it, and it reconnects on its own."""
    try:
        parent = p.parent()
        return bool(parent) and parent.name().lower() == "deskflow-daemon.exe"
    except psutil.Error:
        return False


def _own_cores():
    return [p for p in _named("deskflow-core.exe") if not _service_owned(p)]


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


def _exe():
    exe = Path(CFG["deskflow_dir"]) / "deskflow.exe"
    if not exe.exists():
        raise FileNotFoundError(f"Deskflow bulunamadı: {exe}")
    return exe


def status():
    names = sorted({p.info["name"] for p in _procs()})
    links, listening = [], False
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == "LISTEN" and c.laddr.port == PORT:
                listening = True
            elif c.status == "ESTABLISHED" and c.raddr and PORT in (c.laddr.port, c.raddr.port):
                links.append(c.raddr.ip)
    except psutil.Error:
        pass
    conf = _conf()
    remote = conf.get("client.remotehost")
    mode = MODES.get(conf.get("core.coremode", ""))
    gui = bool(_named("deskflow.exe"))
    cores = _named("deskflow-core.exe")
    core = bool(cores)
    service_core = any(_service_owned(p) for p in cores)
    role = "server" if listening else ("client" if core and mode == "client" else None)
    return {
        "installed": (Path(CFG["deskflow_dir"]) / "deskflow.exe").exists(),
        # the daemon service is always up, so it does not count as "running"
        "running": gui or core, "gui": gui, "core": core, "service_core": service_core,
        "daemon": bool(_named("deskflow-daemon.exe")), "processes": names,
        "mode": mode, "role": role, "remote_host": remote, "connected_to": sorted(set(links)),
    }


def _kill(procs):
    for p in procs:
        try:
            kill_tree(p.pid)
        except psutil.Error:
            pass


def start():
    exe = _exe()
    if _named("deskflow-core.exe"):
        return status()
    # a GUI that is open with its core stopped would only raise its window on a second launch
    _kill(_named("deskflow.exe"))
    subprocess.Popen([str(exe)], cwd=exe.parent, creationflags=subprocess.DETACHED_PROCESS)
    deadline = time.monotonic() + CORE_WAIT
    while time.monotonic() < deadline and not _named("deskflow-core.exe"):
        time.sleep(0.5)
    st = status()
    if not st["core"]:
        raise RuntimeError("Deskflow açıldı ama bağlantıyı başlatmadı: Deskflow penceresinde Start'a bas "
                           "(ayarlardan 'Start core with GUI' açık olmalı)")
    return st


def _stop():
    _kill(_named("deskflow.exe") + _own_cores())
    for _ in range(10):
        if not _own_cores():
            break
        time.sleep(0.3)
    if _own_cores():
        raise RuntimeError("deskflow-core kapatılamadı (yönetici olarak çalışıyor olabilir)")


def stop():
    _stop()
    st = status()
    if st["service_core"]:
        raise RuntimeError("Deskflow bu PC'de servis modunda: bağlantıyı Deskflow servisi tutuyor. "
                           "Kapatmak için Deskflow penceresinde Stop'a bas.")
    return st


def restart():
    _stop()
    if _named("deskflow-core.exe"):  # service-owned core: it keeps retrying the server by itself
        return status()
    time.sleep(1)
    return start()
