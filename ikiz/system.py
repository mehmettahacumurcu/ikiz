"""Machine status sampling and command execution."""
import asyncio
import os
import platform
import shutil
import socket
import subprocess
import threading
import time

import psutil

from .config import CFG
from .events import Latch, bus

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def cpu_name():
    if os.name == "nt":
        try:
            import winreg

            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    return platform.processor()


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def gpus():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    q = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,fan.speed"
    try:
        out = subprocess.run(
            [exe, f"--query-gpu={q}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    result = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) < 8:
            continue
        result.append({
            "name": p[0], "util": _num(p[1]), "mem_used": _num(p[2]), "mem_total": _num(p[3]),
            "temp": _num(p[4]), "power": _num(p[5]), "power_limit": _num(p[6]), "fan": _num(p[7]),
        })
    return result


def disks():
    out = []
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        out.append({"mount": part.mountpoint, "total": u.total, "free": u.free, "pct": u.percent})
    return out


class Sampler:
    """Collects status every 2 s in a background thread so API calls are instant."""

    def __init__(self):
        self.status = {}
        self._procs = {}
        self._net_prev = None
        self._latch = Latch()
        self._watchers = []
        self._static = {
            "name": CFG["name"], "host": socket.gethostname(), "ip": lan_ip(),
            "os": f"{platform.system()} {platform.release()}", "cpu": cpu_name(),
            "cores": psutil.cpu_count(), "ram_total": psutil.virtual_memory().total,
            "boot": psutil.boot_time(),
        }
        psutil.cpu_percent(None)

    def add_watcher(self, fn):
        self._watchers.append(fn)

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="sampler").start()

    def _loop(self):
        tick = 0
        while True:
            try:
                self._sample(tick)
            except Exception as e:  # keep sampling even if one probe breaks
                bus.emit("error", "Durum okunamadı", repr(e), "warn")
            for w in self._watchers:
                try:
                    w()
                except Exception as e:
                    bus.emit("error", f"İzleyici hatası: {w.__name__}", repr(e), "warn")
            tick += 1
            time.sleep(2)

    def _top_procs(self):
        seen = {}
        for p in psutil.process_iter(["name", "memory_info"]):
            proc = self._procs.get(p.pid) or p
            try:
                cpu = proc.cpu_percent(None)
                mi = p.info.get("memory_info")
                mem = mi.rss if mi else 0
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            seen[p.pid] = proc
            if p.pid == 0:
                continue
            yield {"pid": p.pid, "name": p.info["name"], "cpu": cpu / psutil.cpu_count(), "mem": mem}
        self._procs = seen

    def _sample(self, tick):
        now = time.time()
        net = psutil.net_io_counters()
        rx = tx = 0.0
        if self._net_prev:
            dt = now - self._net_prev[0]
            rx = (net.bytes_recv - self._net_prev[1]) / dt
            tx = (net.bytes_sent - self._net_prev[2]) / dt
        self._net_prev = (now, net.bytes_recv, net.bytes_sent)

        vm = psutil.virtual_memory()
        st = dict(self._static)
        st.update({
            # DHCP can change the address while the agent runs; lan_ip() is a cheap local socket lookup
            "ts": now, "uptime": now - self._static["boot"], "ip": lan_ip(),
            "cpu_pct": psutil.cpu_percent(None),
            "per_cpu": psutil.cpu_percent(None, percpu=True),
            "ram_used": vm.used, "ram_pct": vm.percent,
            "gpus": gpus(), "disks": disks(), "net_rx": rx, "net_tx": tx,
        })
        if tick % 2 == 0 or "procs" not in self.status:
            procs = list(self._top_procs())
            st["procs"] = sorted(procs, key=lambda p: p["cpu"], reverse=True)[:8]
            st["procs_mem"] = sorted(procs, key=lambda p: p["mem"], reverse=True)[:8]
        else:
            st["procs"] = self.status.get("procs", [])
            st["procs_mem"] = self.status.get("procs_mem", [])
        self.status = st
        self._alerts(st)

    def _alerts(self, st):
        a = CFG["alerts"]
        for i, g in enumerate(st["gpus"]):
            if g["temp"] is not None and self._latch.check(f"gpu{i}", g["temp"] >= a["gpu_temp"]):
                bus.emit("alert", f"GPU sıcak: {g['temp']:.0f}°C", g["name"], "warn")
        if self._latch.check("ram", st["ram_pct"] >= a["ram_pct"]):
            bus.emit("alert", f"RAM dolu: %{st['ram_pct']:.0f}", "", "warn")
        for d in st["disks"]:
            low = d["free"] < a["disk_free_gb"] * 1024**3
            if self._latch.check("disk" + d["mount"], low):
                bus.emit("alert", f"{d['mount']} diski doluyor", f"{d['free'] / 1024**3:.1f} GB boş", "warn")


sampler = Sampler()


def _shell_argv(command, shell):
    if shell == "cmd":
        return ["cmd.exe", "/d", "/s", "/c", f"chcp 65001>nul & {command}"]
    exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
    prefix = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; "
    return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", prefix + command]


async def run_command(command, cwd=None, timeout=120, shell="powershell", limit=200_000):
    """Run a shell command and return its output. Used by the panel terminal and the MCP tool."""
    cwd = os.path.expandvars(os.path.expanduser(cwd)) if cwd else str(os.path.expanduser("~"))
    started = time.time()
    proc = await asyncio.create_subprocess_exec(
        *_shell_argv(command, shell), cwd=cwd,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, creationflags=NO_WINDOW,
    )
    timed_out = False
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        timed_out = True
        kill_tree(proc.pid)
        out, err = await proc.communicate()

    def dec(b):
        text = b.decode("utf-8", errors="replace")
        return text if len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit} karakter kesildi)"

    return {
        "exit_code": proc.returncode, "stdout": dec(out), "stderr": dec(err),
        "timed_out": timed_out, "seconds": round(time.time() - started, 2), "cwd": cwd,
    }


def kill_tree(pid):
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    for p in parent.children(recursive=True) + [parent]:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
