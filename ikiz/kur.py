"""Setup helper called by kur.ps1: writes config.json and registers every PC's MCP server in Claude Code.

    python -m ikiz.kur --ad PC2 --esler "PC1=http://192.168.1.100:7777" [--token X]
"""
import argparse
import json
import shutil
import subprocess
from pathlib import Path

from .config import CFG, save


def register_mcp(name, url, token):
    server = f"ikiz-{name.lower()}"
    claude = shutil.which("claude")
    if claude:
        subprocess.run([claude, "mcp", "remove", "--scope", "user", server], capture_output=True)
        r = subprocess.run([claude, "mcp", "add", "--scope", "user", "--transport", "http", server, f"{url}/mcp",
                            "--header", f"Authorization: Bearer {token}"], capture_output=True, text=True)
        if r.returncode == 0:
            return f"{server}: claude mcp add"
    # no CLI (e.g. only the desktop app is installed): edit the user config directly
    path = Path.home() / ".claude.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.setdefault("mcpServers", {})[server] = {
        "type": "http", "url": f"{url}/mcp", "headers": {"Authorization": f"Bearer {token}"},
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return f"{server}: ~/.claude.json"


def pair(ip, name):
    """Asks the agent at ip to let this PC join; returns (token, peer) once approved in its panel."""
    import time

    import httpx

    base = f"http://{ip}:7777"
    pid = httpx.post(f"{base}/api/pair", json={"name": name, "port": CFG["port"]}, timeout=10).json()["id"]
    print(f"Eşleştirme isteği gönderildi. Şimdi {ip} panelinde (http://localhost:7777) 'Onayla'ya bas…")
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
    ap.add_argument("--ad", required=True, help="Bu PC'nin adı, ör. PC1")
    ap.add_argument("--token", default="", help="Diğer PC'deki token; boşsa mevcut/yeni token")
    ap.add_argument("--esler", default="", help='Diğer PC\'ler: "PC1=http://ip:7777,PC3=..."')
    ap.add_argument("--mcp-yok", action="store_true", help="Claude MCP kaydını atla")
    a = ap.parse_args()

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
        local = f"http://127.0.0.1:{CFG['port']}"
        print(register_mcp(CFG["name"], local, CFG["token"]))
        # peers go through the local agent's relay, which follows their current IP
        for p in CFG["peers"]:
            print(register_mcp(p["name"], f"{local}/peer/{p['name']}", CFG["token"]))


if __name__ == "__main__":
    main()
