"""Starts the agent when it is not running: `pythonw -m ikiz.bekci` (from Task Scheduler at logon and every few
minutes, see scripts/bekci-gorevi.ps1). Quiet and quick when the agent is up.

It does not start a second agent while one is restarting (/api/restart's helper wrote logs/restart.log in the last
RESTART_GRACE seconds) or while one is still starting. Like ikiz.restart, it never imports ikiz.config, so it does not
touch config.json; it only reads the port from it.
"""
import json
import os
import sys
import time
from pathlib import Path

from .restart import ROOT, _listening, _spawn, pythonw

LOG_DIR = Path(os.environ.get("IKIZ_LOG_DIR") or ROOT / "logs")
CONFIG = Path(os.environ.get("IKIZ_CONFIG") or ROOT / "config.json")
RESTART_GRACE = 90   # seconds after a restart/start during which a missing port is not acted on
CHECKS, CHECK_GAP = 3, 2.0


def _log(msg):
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_DIR / "yasam.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [bekçi {os.getpid()}] {msg}\n")
    except OSError:
        pass


def port():
    try:
        return int(json.loads(CONFIG.read_text(encoding="utf-8-sig")).get("port") or 7777)
    except (OSError, ValueError, TypeError):
        return 7777


def _recent(path, secs):
    try:
        return time.time() - path.stat().st_mtime < secs
    except OSError:
        return False


def run():
    p = port()
    for i in range(CHECKS):
        if _listening(p):
            return 0  # running
        if i < CHECKS - 1:
            time.sleep(CHECK_GAP)
    if _recent(LOG_DIR / "restart.log", RESTART_GRACE) or _recent(LOG_DIR / "bekci-baslatti", RESTART_GRACE):
        return 0  # a restart or an earlier start of ours is still under way
    _log(f"ajan çalışmıyor ({p} portunda kimse yok): başlatılıyor")
    proc = _spawn([pythonw(), "-m", "ikiz"])
    try:
        (LOG_DIR / "bekci-baslatti").write_text(str(proc.pid), encoding="utf-8")
    except OSError:
        pass
    for _ in range(60):
        time.sleep(1)
        if _listening(p):
            _log(f"ajan başladı (pid {proc.pid})")
            return 0
        if proc.poll() is not None:
            break
    _log(f"ajan başlamadı (çıkış kodu {proc.poll()}): logs/agent.log'a bak")
    return 1


if __name__ == "__main__":
    sys.exit(run())
