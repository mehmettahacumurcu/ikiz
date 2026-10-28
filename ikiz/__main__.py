import os

import uvicorn

from .config import CFG


def main():
    from .app import app

    # IKIZ_HOST=127.0.0.1 keeps the agent reachable only from this PC (handy for testing)
    host = os.environ.get("IKIZ_HOST", "0.0.0.0")
    uvicorn.run(app, host=host, port=CFG["port"], log_level="warning")


if __name__ == "__main__":
    main()
