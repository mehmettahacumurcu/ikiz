"""A tiny stdio MCP server that chat harnesses (opencode, Goose, Hermes...) start for a local model: it gives the
model one tool, ask_claude, answered by Claude through the ikiz agent of this PC (POST /api/llm/ask-claude).

Run as a script (`python mcp_local.py`), not as part of the ikiz package: it needs only IKIZ_URL and IKIZ_TOKEN
from the environment the harness passes in (harness.py writes them into the harness' MCP settings).
"""
import json
import os
import urllib.error
import urllib.request

from mcp.server.fastmcp import FastMCP

def _agent():
    """(url, token) of this PC's ikiz agent: read from its config.json (IKIZ_CONFIG_FILE), so the token never
    appears on a command line; IKIZ_URL / IKIZ_TOKEN override."""
    url, token = os.environ.get("IKIZ_URL"), os.environ.get("IKIZ_TOKEN")
    path = os.environ.get("IKIZ_CONFIG_FILE")
    if path and (not url or not token):
        try:
            with open(path, encoding="utf-8-sig") as f:
                cfg = json.load(f)
            url = url or f"http://127.0.0.1:{cfg.get('port', 7777)}"
            token = token or cfg.get("token", "")
        except (OSError, ValueError):
            pass
    return url or "http://127.0.0.1:7777", token or ""


URL, TOKEN = _agent()
MODEL = os.environ.get("IKIZ_CLAUDE_MODEL", "sonnet")

mcp = FastMCP("ikiz-claude", instructions=(
    "ask_claude aracı soruyu Claude'a (güçlü bir bulut modeli) iletir. Emin olmadığın, güncel ya da uzmanlık "
    "gerektiren konularda veya kullanıcı Claude'a sormanı istediğinde kullan. Her çağrı kullanıcının Claude "
    "kotasından harcar; gereksiz yere çağırma."))


@mcp.tool()
def ask_claude(question: str, context: str = "") -> str:
    """Claude'a soru sor ve cevabını al. question: tek başına anlaşılır soru. context: (isteğe bağlı) sohbetin
    ilgili kısmı ya da ek bilgi; Claude sohbeti görmez, gerekeni buraya yaz."""
    body = json.dumps({"question": question, "context": context, "claude_model": MODEL}).encode("utf-8")
    req = urllib.request.Request(f"{URL}/api/llm/ask-claude", body, {
        "Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return "Claude'a ulaşılamadı: " + json.loads(e.read().decode("utf-8")).get("error", str(e))
        except ValueError:
            return f"Claude'a ulaşılamadı: {e}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return f"Claude'a ulaşılamadı (ikiz ajanı kapalı mı?): {e}"
    return data.get("text") or "(Claude boş cevap verdi)"


if __name__ == "__main__":
    mcp.run()
