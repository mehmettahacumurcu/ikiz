"""Restarting the agent in place (POST /api/restart).

The agent calls schedule(), which starts this module as a detached, windowless helper:
    pythonw -m ikiz.restart <old pid> <port>
The helper waits until the old agent has exited and the port is free, then starts `pythonw -m ikiz` in the
project root with the same environment, and retries a couple of times if the new agent does not come up.
It never imports ikiz.config, so it does not touch config.json. Its log is logs/restart.log.
"""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = Path(os.environ.get("IKIZ_LOG_DIR") or ROOT / "logs") / "restart.log"
DETACHED = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB: survive a job object the old agent was started in


def pythonw():
    """pythonw.exe next to the running interpreter (same venv), else the interpreter itself."""
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.is_file() else exe)


def _spawn(argv):
    # no std handles: pythonw then sees sys.stdout None and the agent logs to logs/agent.log itself
    kw = dict(cwd=str(ROOT), env=os.environ.copy(), close_fds=True)
    if os.name != "nt":
        return subprocess.Popen(argv, start_new_session=True, **kw)
    try:
        return subprocess.Popen(argv, creationflags=DETACHED | BREAKAWAY, **kw)
    except OSError:  # the job does not allow breakaway
        return subprocess.Popen(argv, creationflags=DETACHED, **kw)


def schedule(port):
    """Starts the helper for this process; returns its pid. The caller then exits."""
    return _spawn([pythonw(), "-m", "ikiz.restart", str(os.getpid()), str(port)]).pid


def _log(msg):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def _listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _wait_exit(pid, timeout):
    import psutil

    try:
        proc = psutil.Process(pid)
        proc.wait(timeout)
    except psutil.NoSuchProcess:
        return True
    except psutil.TimeoutExpired:
        _log(f"eski ajan {pid} {timeout} sn'de kapanmadı, sonlandırılıyor")
        try:
            proc.kill()
            proc.wait(10)
        except psutil.Error:
            return False
    return True


def main(pid, port):
    _log(f"yeniden başlatma: eski pid {pid}, port {port}, {pythonw()} (cwd {ROOT})")
    _wait_exit(pid, 30)
    deadline = time.time() + 30
    while _listening(port) and time.time() < deadline:
        time.sleep(0.5)
    for attempt in range(1, 4):
        proc = _spawn([pythonw(), "-m", "ikiz"])
        deadline = time.time() + 40
        while time.time() < deadline and proc.poll() is None:
            if _listening(port):
                _log(f"yeni ajan çalışıyor (deneme {attempt}, başlatıcı pid {proc.pid})")
                return 0
            time.sleep(0.5)
        _log(f"deneme {attempt}: yeni ajan açılmadı (çıkış kodu {proc.poll()}); ayrıntı logs/agent.log")
        if proc.poll() is None:
            proc.kill()
        time.sleep(3)
    _log("vazgeçildi: ajan başlatılamadı")
    return 1


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
