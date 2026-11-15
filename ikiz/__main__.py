import logging
import os
import sys
import traceback

import uvicorn

from .config import CFG, LOG_DIR


def main():
    # pythonw has no console: send output to logs/agent.log so startup crashes are visible
    if sys.stdout is None or sys.stderr is None:
        log = open(LOG_DIR / "agent.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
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
