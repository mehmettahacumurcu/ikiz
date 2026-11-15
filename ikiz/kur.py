"""Setup helper called by kur.ps1: writes config.json and registers the single `ikiz` MCP server in Claude Code.

    python -m ikiz.kur --ad PC2 --eslestir 192.168.1.100 [--token X]
    python -m ikiz.kur --mcp-only        # only redo the MCP registration from the existing config.json
"""
import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from .config import CFG, save

SERVER = "ikiz"


def claude_json_path():
    return Path.home() / ".claude.json"


def _is_legacy(name, entry):
    """Old per-PC registrations: ikiz-<name> pointing at an ikiz /mcp endpoint (local or peer relay)."""
    url = str(entry.get("url", "")) if isinstance(entry, dict) else ""
    return name.lower().startswith("ikiz-") and "/mcp" in url


def register_mcp(url, token, path=None):
    """Registers ONE `ikiz` MCP server (user scope) and removes legacy `ikiz-<name>` entries.

    Uses the claude CLI when available, else edits ~/.claude.json directly (path is injectable for tests).
    The direct edit preserves every other key and replaces the file atomically."""
    path = Path(path) if path else claude_json_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    except ValueError as e:
        raise SystemExit(f"{path} geçerli JSON değil, dokunulmadı: {e}")
    servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else {}
    legacy = [n for n, e in servers.items() if _is_legacy(n, e)]

    claude = shutil.which("claude")
    if claude:
        for n in legacy + [SERVER]:
            subprocess.run([claude, "mcp", "remove", "--scope", "user", n], capture_output=True)
        r = subprocess.run([claude, "mcp", "add", "--scope", "user", "--transport", "http", SERVER, url,
                            "--header", f"Authorization: Bearer {token}"], capture_output=True, text=True)
        if r.returncode == 0:
            return f"{SERVER}: claude mcp add" + (f" (eski kayıtlar silindi: {', '.join(legacy)})" if legacy else "")
    # no CLI (e.g. only the desktop app is installed), or it failed: edit the user config directly
    data.setdefault("mcpServers", {})
    if not isinstance(data["mcpServers"], dict):
        data["mcpServers"] = {}
    for n in legacy:
        data["mcpServers"].pop(n, None)
    data["mcpServers"][SERVER] = {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {token}"}}
    tmp = path.with_name(path.name + ".ikiz-tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return f"{SERVER}: {path}" + (f" (eski kayıtlar silindi: {', '.join(legacy)})" if legacy else "")


def pair(ip, name):
    """Asks the agent at ip to let this PC join; returns (token, peer) once approved in its panel."""
    import time

    import httpx

    base = f"http://{ip}:7777"
    pid = httpx.post(f"{base}/api/pair", json={"name": name, "port": CFG["port"]}, timeout=10).json()["id"]
    print(f"Eşleştirme isteği gönderildi. Şimdi {ip} panelinde (http://{ip}:7777) 'Onayla'ya bas…")
    for _ in range(300):
        r = httpx.get(f"{base}/api/pair/{pid}", timeout=10).json()
        if r["state"] == "approved":
            return r["token"], {"name": r["name"], "url": f"http://{ip}:{r['port']}"}
        if r["state"] == "rejected":
            raise SystemExit("Eşleştirme reddedildi")
        time.sleep(2)
    raise SystemExit("Eşleştirme zaman aşımına uğradı")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eslestir", default="", help="Katılınacak PC'nin IP'si; onaylanınca token otomatik gelir")
    ap.add_argument("--ad", default="", help="Bu PC'nin adı, ör. PC1 (boşsa config.json'daki)")
    ap.add_argument("--token", default="", help="Diğer PC'deki token; boşsa mevcut/yeni token")
    ap.add_argument("--esler", default="", help='Diğer PC\'ler: "PC1=http://ip:7777,PC3=..."')
    ap.add_argument("--mcp-yok", action="store_true", help="Claude MCP kaydını atla")
    ap.add_argument("--mcp-only", action="store_true", help="Yalnızca MCP kaydını mevcut config.json'dan yenile")
    a = ap.parse_args()

    if a.mcp_only:
        print(register_mcp(f"http://127.0.0.1:{CFG['port']}/mcp", CFG["token"]))
        return
    if not a.ad:
        ap.error("--ad gerekli (yalnızca --mcp-only ile gerekmez)")

    CFG["name"] = a.ad
    if a.token:
        CFG["token"] = a.token
    peers = []
    for item in filter(None, (x.strip() for x in a.esler.split(","))):
        name, url = item.split("=", 1)
        if name.lower() != a.ad.lower():
            peers.append({"name": name, "url": url.rstrip("/")})
    if a.eslestir:
        CFG["token"], peer = pair(a.eslestir, a.ad)
        peers = [p for p in peers if p["name"].lower() != peer["name"].lower()] + [peer]
        print(f"Eşleşti: {peer['name']} ({peer['url']})")
    if peers:
        CFG["peers"] = peers
    save(CFG)
    print(f"config.json: {CFG['name']}, eşler: {[p['name'] for p in CFG['peers']]}")

    if not a.mcp_yok:
        # one server for every PC: the local agent relays to the others by name (pc argument)
        print(register_mcp(f"http://127.0.0.1:{CFG['port']}/mcp", CFG["token"]))


if __name__ == "__main__":
    main()
