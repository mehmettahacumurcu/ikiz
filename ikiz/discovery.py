"""LAN auto-discovery and peer health: agents broadcast a beacon every few seconds, so peers keep finding each
other even when DHCP hands out new IPs. Only agents sharing the same token (compared by hash) are accepted.

Addresses are never trusted blindly: a peer URL is used only after its /api/hello answered with that peer's
name (a stale URL may now belong to another PC, or to this one). When a URL is dead and no beacon arrived,
the peer's Windows computer name (`host`, learned from beacons and /api/hello) is tried instead.
"""
import hashlib
import ipaddress
import json
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import httpx
import psutil

from .config import CFG, save
from .events import bus
from .system import lan_ip

PORT = int(os.environ.get("IKIZ_DISCOVERY_PORT") or 7779)
HOST = os.environ.get("IKIZ_HOSTNAME") or socket.gethostname()  # the name peers may try when our IP is stale
WATCH_EVERY = 10   # seconds between peer health checks
TRUST_FOR = 30     # a URL verified this recently is used without asking /api/hello again
LISTEN_RETRY = 5   # seconds before the beacon listener binds again
_wake = threading.Event()

_lock = threading.RLock()
state = {}  # peer name (lower) -> {"online", "url", "checked", "error"}


def _tag():
    return hashlib.sha256(CFG["token"].encode()).hexdigest()[:12]


def _ipv4s():
    out = []
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family == socket.AF_INET and a.netmask:
                out.append(a)
    return out


def _broadcasts():
    """(local ip, broadcast address) for every IPv4 interface. 255.255.255.255 alone leaves Windows only through
    one adapter, which may be a VirtualBox/WSL one instead of the LAN, so each interface gets its own beacon."""
    out = []
    for a in _ipv4s():
        if a.address.startswith(("127.", "169.254.")):
            continue
        net = ipaddress.IPv4Network(f"{a.address}/{a.netmask}", strict=False)
        out.append((a.address, str(net.broadcast_address)))
    return out


def own_addresses():
    """Every address this PC answers on right now (read fresh: DHCP may have changed it)."""
    return {a.address for a in _ipv4s()} | {lan_ip(), "127.0.0.1", "localhost", "::1", HOST.lower()}


def _port_of(url, default=7777):
    try:
        return urlsplit(url).port or default
    except ValueError:
        return default


def is_self_url(url):
    """True when `url` points at this very agent (our address and our port)."""
    if not url:
        return False
    host = (urlsplit(url).hostname or "").lower()
    return host in own_addresses() and _port_of(url) == CFG["port"]


# ---- beacons --------------------------------------------------------------------

def _beacon():
    while True:
        msg = json.dumps({"ikiz": 1, "name": CFG["name"], "host": HOST, "port": CFG["port"], "tag": _tag()}).encode()
        for ip, bcast in _broadcasts():  # re-read every round: follows this PC's own IP changes
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((ip, 0))
                    s.sendto(msg, (bcast, PORT))
            except OSError:
                pass
        time.sleep(5)


def handle_beacon(data, ip):
    try:
        msg = json.loads(data)
    except ValueError:
        return
    if not isinstance(msg, dict) or msg.get("ikiz") != 1 or msg.get("tag") != _tag():
        return
    name = str(msg.get("name") or "")
    if not name or name.lower() == CFG["name"].lower():
        return
    try:
        port = int(msg.get("port", 7777))
    except (TypeError, ValueError):
        return
    remember(name, f"http://{ip}:{port}", host=msg.get("host"))


def _listen(bind):
    """Receives the other PCs' beacons. The socket is made again whenever it breaks (a network adapter going away
    at sleep or an address change can leave it dead) and binding is retried (no network yet right after logon)."""
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((bind, PORT))
        except OSError:
            s.close()
            time.sleep(LISTEN_RETRY)
            continue
        errors = 0
        while errors < 5:
            try:
                data, (ip, _) = s.recvfrom(2048)
                errors = 0
            except OSError:  # e.g. WinError 10054/10052 after a network change: try again, then rebuild
                errors += 1
                time.sleep(1)
                continue
            try:
                handle_beacon(data, ip)
            except Exception as e:  # one bad packet must not end discovery
                bus.emit("error", "Keşif paketi işlenemedi", repr(e), "warn")
        s.close()
        time.sleep(LISTEN_RETRY)


# ---- the peer list ----------------------------------------------------------------

def _find(name):
    for p in CFG["peers"]:
        if p["name"].lower() == str(name).lower():
            return p
    return None


def remember(name, url, host=None):
    """Records where PC `name` is now. Any other entry still holding that URL is stale and gets cleared."""
    if is_self_url(url):
        return
    host = str(host)[:64] if host else None
    with _lock:
        changed = False
        for q in CFG["peers"]:
            if q["name"].lower() != name.lower() and q.get("url") == url:
                _clear(q)
                changed = True
                bus.emit("peer", f"{q['name']} eski adresini kaybetti", f"{url} artık {name} PC'sinde", "warn")
        p = _find(name)
        if p is None:
            p = {"name": name, "url": url}
            if host:
                p["host"] = host
            CFG["peers"].append(p)
            save(CFG)
            bus.emit("peer", f"Yeni PC bulundu: {name}", url, "success")
            return
        if p.get("url") != url:
            old, p["url"] = p.get("url"), url
            state.pop(name.lower(), None)
            changed = True
            bus.emit("peer", f"{p['name']} yeni adreste bulundu", f"{old or '?'} → {url}")
        if host and p.get("host") != host:
            p["host"] = host
            changed = True
        if changed:
            save(CFG)


def _clear(p):
    """Blanks p's URL but keeps its port for the hostname fallback."""
    if _port_of(p["url"]) != 7777:
        p["port"] = _port_of(p["url"])
    p["url"] = ""
    state.pop(p["name"].lower(), None)


def _forget_url(p, why):
    """Clears a peer's URL that is known to be wrong."""
    with _lock:
        url = p.get("url")
        if not url:
            return
        _clear(p)
        save(CFG)
    bus.emit("peer", f"{p['name']} için eski adres bırakıldı", f"{url}: {why}", "warn")


def drop_self():
    """Clears every peer entry that points at this agent (DHCP may have given us a peer's old address)."""
    for p in list(CFG["peers"]):
        if is_self_url(p.get("url")):
            _forget_url(p, "bu PC'nin kendi adresi")


# ---- verification -------------------------------------------------------------------

def hello(url, timeout=2.0):
    """The /api/hello answer at `url` (a dict), or None when nothing answers."""
    try:
        r = httpx.get(f"{url}/api/hello", timeout=timeout)
        if r.status_code == 200:
            j = r.json()
            return j if isinstance(j, dict) else None
    except (httpx.HTTPError, ValueError):
        pass
    return None


def _via_host(p):
    """Finds peer `p` by its Windows computer name when its URL failed; returns the verified URL or None."""
    host = p.get("host")
    if not host:
        return None
    port = _port_of(p.get("url") or "", p.get("port") or 7777)
    try:
        ips = {ai[4][0] for ai in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)}
    except OSError:
        return None
    for ip in sorted(ips):
        url = f"http://{ip}:{port}"
        if url == p.get("url") or is_self_url(url):
            continue
        h = hello(url)
        if h and str(h.get("name", "")).lower() == p["name"].lower():
            return url
    return None


def _mark(p, online, url, error=None):
    key = p["name"].lower()
    was = state.get(key, {}).get("online")
    state[key] = {"online": online, "url": url, "checked": time.time(), "error": error}
    if was is not None and was != online:
        bus.emit("peer", f"{p['name']} {'bağlandı' if online else 'bağlantısı koptu'}", url or (error or ""),
                 "success" if online else "error")
    return state[key]


def check(name):
    """Verifies peer `name` right now (asks /api/hello, falls back to its hostname) and returns its state."""
    p = _find(name)
    if p is None:
        return None
    url = p.get("url") or ""
    if url and is_self_url(url):
        _forget_url(p, "bu PC'nin kendi adresi")
        url = ""
    error = "adresi henüz bulunamadı" if not url else None
    if url:
        h = hello(url)
        other = str((h or {}).get("name", ""))
        if h is not None and other.lower() == p["name"].lower():
            if h.get("host") and p.get("host") != h["host"]:
                with _lock:
                    p["host"] = str(h["host"])[:64]
                    save(CFG)
            return _mark(p, True, url)
        if h is not None:
            error = "bu PC'nin kendi adresi" if other.lower() == CFG["name"].lower() else f"adres artık {other} PC'sine ait"
            _forget_url(p, error)
        else:
            error = "yanıt yok"
    new = _via_host(p)
    if new:
        remember(p["name"], new, p.get("host"))
        return _mark(p, True, new)
    return _mark(p, False, p.get("url") or "", error)


def trusted(p):
    """True when p's current URL answered with p's name within the last TRUST_FOR seconds."""
    s = state.get(p["name"].lower())
    return bool(s and s["online"] and s["url"] == p.get("url") and time.time() - s["checked"] < TRUST_FOR)


def online(name):
    s = state.get(str(name).lower())
    return None if s is None else s["online"]


def _watch():
    last_ip = lan_ip()
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="peer-check") as pool:
        while True:
            try:
                ip = lan_ip()
                if ip != last_ip:
                    bus.emit("system", f"{CFG['name']} adresi değişti", f"{last_ip} → {ip}", "warn")
                    last_ip = ip
                drop_self()
                list(pool.map(lambda p: check(p["name"]), list(CFG["peers"])))
            except Exception as e:  # keep watching whatever happens
                bus.emit("error", "Eş PC denetimi hata verdi", repr(e), "warn")
            _wake.wait(WATCH_EVERY)
            _wake.clear()


def wake():
    """The PC woke up (or its network came back): check the other PCs now, with a few retries while Wi-Fi/DHCP
    settle. Addresses that changed are found again by beacon or by computer name (check / _via_host)."""
    for delay in (0, 5, 15, 30):
        time.sleep(delay)
        _wake.set()


def start(beacons=True, bind="0.0.0.0"):
    """Starts the peer watcher and, unless disabled, the UDP beacon sender/listener."""
    threading.Thread(target=_watch, daemon=True, name="discovery-watch").start()
    if beacons:
        threading.Thread(target=_beacon, daemon=True, name="discovery-beacon").start()
    if bind:
        threading.Thread(target=_listen, args=(bind,), daemon=True, name="discovery-listen").start()
