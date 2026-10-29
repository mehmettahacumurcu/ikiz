"""LAN auto-discovery: agents broadcast a beacon every few seconds, so peers keep finding each other
even when DHCP hands out new IPs. Only agents sharing the same token (compared by hash) are accepted."""
import hashlib
import ipaddress
import json
import socket
import threading
import time

import psutil

from .config import CFG, save
from .events import bus

PORT = 7779


def _tag():
    return hashlib.sha256(CFG["token"].encode()).hexdigest()[:12]


def _broadcasts():
    """(local ip, broadcast address) for every IPv4 interface. 255.255.255.255 alone leaves Windows only through
    one adapter, which may be a VirtualBox/WSL one instead of the LAN, so each interface gets its own beacon."""
    out = []
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family != socket.AF_INET or not a.netmask or a.address.startswith(("127.", "169.254.")):
                continue
            net = ipaddress.IPv4Network(f"{a.address}/{a.netmask}", strict=False)
            out.append((a.address, str(net.broadcast_address)))
    return out


def _beacon():
    while True:
        msg = json.dumps({"ikiz": 1, "name": CFG["name"], "port": CFG["port"], "tag": _tag()}).encode()
        for ip, bcast in _broadcasts():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((ip, 0))
                    s.sendto(msg, (bcast, PORT))
            except OSError:
                pass
        time.sleep(5)


def _listen():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("0.0.0.0", PORT))
    except OSError:
        return
    while True:
        data, (ip, _) = s.recvfrom(2048)
        try:
            msg = json.loads(data)
        except ValueError:
            continue
        if msg.get("ikiz") != 1 or msg.get("tag") != _tag() or msg.get("name") == CFG["name"]:
            continue
        remember(msg["name"], f"http://{ip}:{msg.get('port', 7777)}")


def remember(name, url):
    for p in CFG["peers"]:
        if p["name"].lower() == name.lower():
            if p["url"] != url:
                old, p["url"] = p["url"], url
                save(CFG)
                bus.emit("peer", f"{name} yeni adreste bulundu", f"{old} → {url}")
            return
    CFG["peers"].append({"name": name, "url": url})
    save(CFG)
    bus.emit("peer", f"Yeni PC bulundu: {name}", url, "success")


def start():
    threading.Thread(target=_beacon, daemon=True, name="discovery-beacon").start()
    threading.Thread(target=_listen, daemon=True, name="discovery-listen").start()
