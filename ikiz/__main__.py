import logging
import os
import sys
import time
import traceback

import uvicorn

from .config import CFG, LOG_DIR


def _ikiz_on(port):
    """Is an ikiz agent already answering on this port? (Startup shortcut and the watchdog task can both start one.)"""
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hello", timeout=3) as r:
            return isinstance(json.loads(r.read()), dict)
    except (OSError, ValueError):
        return False


def main():
    # pythonw has no console: send output to logs/agent.log so startup crashes are visible
    if sys.stdout is None or sys.stderr is None:
        log = open(LOG_DIR / "agent.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    from . import yasam
    print(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} ikiz ajanı başlıyor (pid {os.getpid()}, port {CFG['port']})",
          flush=True)
    if _ikiz_on(CFG["port"]):
        yasam.log(f"ikinci başlatma: {CFG['port']} portunda ikiz zaten çalışıyor, çıkılıyor")
        print("ikiz zaten çalışıyor; bu kopya çıkıyor", flush=True)
        return
    yasam.log(f"ajan başlıyor (port {CFG['port']})")
    yasam.install_hooks()
    # httpx logs every request at INFO (peer checks every 10 s) and mcp every tool call: keep the log small
    for name in ("httpx", "httpcore", "mcp"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        from .app import app

        # IKIZ_HOST=127.0.0.1 keeps the agent reachable only from this PC (handy for testing)
        host = os.environ.get("IKIZ_HOST", "0.0.0.0")
        uvicorn.run(app, host=host, port=CFG["port"], log_level="warning")
    except BaseException:
        traceback.print_exc()
        raise


if __name__ == "__main__":
    main()
