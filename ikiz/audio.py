"""Audio bridge between PCs: what one PC plays goes to another PC's speakers ("loopback"), and a
microphone of one PC goes into a virtual cable on another PC so apps there can use it as a mic ("mic").

The streaming itself runs in a separate engine process (audio_engine.py): in the agent's process
the WASAPI callbacks kept missing their deadline while other threads held the GIL, which came out
as clicks and a buffer that kept overflowing. This module is the agent's side: it starts the
engine (and restarts it if it dies), mirrors its state, keeps the user's choices in config.json
(device settings, and whether the loopback stream is on so it comes back after a restart) and
installs VB-CABLE. The mic is never switched back on by a restart: only by the user.
"""
import itertools
import multiprocessing
import subprocess
import threading
import time
import zipfile

from . import audio_engine
from .config import CFG, TOOLS_DIR, peer_by_name, save
from .events import bus

KINDS = audio_engine.KINDS
DEFAULT_BUFFER_MS = audio_engine.DEFAULT_BUFFER_MS
CABLE_URL = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip"
MISSING = audio_engine.MISSING
AVAILABLE = not MISSING
MISSING_MSG = (f"{' ve '.join(MISSING)} kurulu değil: bu PC'de ikiz klasöründe 'uv sync' çalıştır "
               "(ya da kur.ps1'i yeniden çalıştır), sonra ajanı yeniden başlat") if MISSING else None
RESTORED = ("loopback",)  # streams that come back after a restart; never the mic

# mirrored from the engine; "available", "missing" and "cable" belong to this side
state = {"sending": None, "receiving": None, "mic_sending": None, "mic_receiving": None,
         "error": MISSING_MSG, "available": AVAILABLE, "missing": MISSING, "cable": None}
_eng = {"conn": None, "proc": None, "replies": {}, "ids": itertools.count(1)}
_send_lock = threading.Lock()


def settings():
    s = CFG.setdefault("audio", {})
    s.setdefault("sources", [])  # output devices whose loopback is sent; [] = automatic
    s.setdefault("play_device", "")  # where incoming loopback plays; "" = default output
    s.setdefault("mic_device", "")  # microphone to send; "" = default input
    s.setdefault("mic_sink", "")  # where an incoming mic plays; "" = first virtual cable found
    s.setdefault("buffer_ms", DEFAULT_BUFFER_MS)
    s.setdefault("mic_gain", 100)  # percent applied to the mic this PC sends
    s.setdefault("active", {})  # kind -> peer name, restarted with the agent (loopback only)
    return s


def _engine_settings():
    return {k: v for k, v in settings().items() if k != "active"}


# ---- engine process -------------------------------------------------------

def start_listener():
    """Starts the engine (it listens on audio_port) and the streams that were on before."""
    if AVAILABLE:
        threading.Thread(target=_supervise, daemon=True, name="audio-engine").start()


def _supervise():
    ctx = multiprocessing.get_context("spawn")
    s = settings()
    if any(k not in RESTORED for k in s["active"]):  # written by an earlier version
        s["active"] = {k: v for k, v in s["active"].items() if k in RESTORED}
        save(CFG)
    fails = 0
    while True:
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=audio_engine.engine_main, args=(child, _engine_settings(), CFG["peers"]),
                           daemon=True, name="ikiz-audio")
        started = time.monotonic()
        try:
            proc.start()
        except Exception as e:
            proc, error = None, f"başlatılamadı: {e}"
        else:
            child.close()
            _eng.update(conn=parent, proc=proc)
            for kind, peer in list(settings()["active"].items()):
                bus.emit("audio", f"{CFG['name']} sesi → {peer} yeniden açılıyor", "ajan başlarken açık bırakılmıştı")
                _call("start", wait=False, kind=kind, peer=peer)
            _read(parent)  # returns when the engine exits
            _eng.update(conn=None, proc=None)
            for key in ("sending", "receiving", "mic_sending", "mic_receiving"):
                state[key] = None
            for ev, box in list(_eng["replies"].values()):
                box.append((False, "ses motoru kapandı"))
                ev.set()
            proc.join(timeout=1)
            error = f"kapandı (çıkış kodu {proc.exitcode})"
        # a crash right after start would otherwise restart (and announce) every 2 s forever
        fails = 1 if time.monotonic() - started > 60 else fails + 1
        delay = min(2 ** fails, 60)
        state["error"] = f"Ses motoru {error}; {delay} sn sonra yeniden denenecek (ayrıntı: logs/audio.log)"
        if fails == 1:
            bus.emit("audio", "Ses motoru kapandı, yeniden başlatılıyor", f"{error}; ayrıntı logs/audio.log", "warn")
        elif fails == 5:
            bus.emit("audio", "Ses motoru açılır açılmaz kapanıyor", f"{error}; ayrıntı logs/audio.log", "error")
        time.sleep(delay)


def _read(conn):
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            return
        if msg[0] == "state":
            state.update(msg[1])
        elif msg[0] == "event":
            bus.emit(*msg[1])
        elif msg[0] == "reply":
            ev, box = _eng["replies"].pop(msg[1], (None, None))
            if ev:
                box.append((msg[2], msg[3]))
                ev.set()


def _call(op, wait=True, timeout=10, **kw):
    conn = _eng["conn"]
    if not conn:
        raise RuntimeError("Ses motoru çalışmıyor")
    msg = {"op": op, "id": next(_eng["ids"]), "peers": CFG["peers"], **kw}
    ev, box = threading.Event(), []
    if wait:
        _eng["replies"][msg["id"]] = (ev, box)
    with _send_lock:
        conn.send(msg)
    if not wait:
        return None
    if not ev.wait(timeout):
        _eng["replies"].pop(msg["id"], None)
        raise RuntimeError("Ses motoru yanıt vermedi")
    ok, result = box[0]
    if not ok:
        raise RuntimeError(result)
    return result


# ---- API --------------------------------------------------------------------

_dev_cache = {"t": 0, "v": None}


def devices():
    """Device lists and what each role resolves to now. Cached briefly: the panel polls it."""
    if not AVAILABLE or not _eng["conn"]:
        return {}
    if time.time() - _dev_cache["t"] < 3 and _dev_cache["v"]:
        return _dev_cache["v"]
    try:
        v = _call("devices")
    except RuntimeError:  # engine restarting: the panel just shows the devices a poll later
        return {}
    _dev_cache.update(t=time.time(), v=v)
    return v


def update_settings(body):
    s = settings()
    for k in audio_engine.SETTING_KEYS:
        if k in body:
            s[k] = body[k]
    s["buffer_ms"] = max(10, min(audio_engine.MAX_BUFFER_MS - 40, int(s["buffer_ms"] or DEFAULT_BUFFER_MS)))
    s["mic_gain"] = max(20, min(800, int(s["mic_gain"] or 100)))
    save(CFG)
    _call("settings", settings=_engine_settings())
    _dev_cache["t"] = 0
    return devices()


def start(kind, peer_name):
    if not AVAILABLE:
        raise RuntimeError(MISSING_MSG)
    if kind not in KINDS:
        raise ValueError(f"Bilinmeyen akış: {kind}")
    peer = peer_by_name(peer_name)  # unknown PC: fail now, not in the engine's retry loop
    if kind == "loopback":
        rec = state["receiving"]
        if rec and rec["from_ip"] == peer["url"].split("//")[1].split(":")[0]:
            raise RuntimeError(f"{peer['name']} zaten bu PC'ye ses gönderiyor; iki yön aynı anda yankı yapar")
    _call("start", kind=kind, peer=peer["name"])
    s = settings()
    if kind in RESTORED and s["active"].get(kind) != peer["name"]:
        s["active"][kind] = peer["name"]
        save(CFG)


def stop(kind):
    if _eng["conn"]:
        _call("stop", kind=kind)
    s = settings()
    if s["active"].pop(kind, None):
        save(CFG)


# older API names (app.py routes)
def send_to(peer):
    start("loopback", peer["name"])


def stop_send():
    stop("loopback")


# ---- VB-CABLE -------------------------------------------------------------

def install_cable():
    """Downloads VB-CABLE from vb-audio.com and runs its setup elevated (Windows asks for consent on this PC)."""
    if (state["cable"] or {}).get("state") == "running":
        return state["cable"]
    state["cable"] = {"state": "running", "detail": "indiriliyor…"}
    threading.Thread(target=_install_cable, daemon=True, name="vbcable-install").start()
    return state["cable"]


def _install_cable():
    import httpx

    c = state["cable"]
    d = TOOLS_DIR / "vbcable"
    try:
        d.mkdir(parents=True, exist_ok=True)
        z = d / CABLE_URL.rsplit("/", 1)[1]
        with httpx.stream("GET", CABLE_URL, follow_redirects=True, timeout=60) as r:
            r.raise_for_status()
            with open(z, "wb") as out:
                for chunk in r.iter_bytes():
                    out.write(chunk)
        with zipfile.ZipFile(z) as zf:
            zf.extractall(d / "pack")
        setup = d / "pack" / "VBCABLE_Setup_x64.exe"
        if not setup.exists():
            raise RuntimeError("Paketten VBCABLE_Setup_x64.exe çıkmadı")
        # run it only if Windows says it is validly signed by VB-Audio
        ps = (f"$s = Get-AuthenticodeSignature -LiteralPath '{setup}'; "
              "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'VB-Audio|Burel') "
              "{ Write-Output ('imza: ' + $s.Status + ' ' + $s.SignerCertificate.Subject); exit 3 }; "
              f"$p = Start-Process -FilePath '{setup}' -ArgumentList '-i','-h' -Verb RunAs -Wait -PassThru; exit $p.ExitCode")
        c["detail"] = "kuruluyor: bu PC'de Windows izin penceresini onayla…"
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                           timeout=600, creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode == 3:
            raise RuntimeError(f"İndirilen kurulum dosyasının imzası doğrulanamadı ({r.stdout.strip()})")
        if r.returncode:
            raise RuntimeError(f"Kurulum iptal edildi ya da hata verdi (kod {r.returncode}) {r.stderr.strip()[:200]}")
        # the engine only sees new devices once PortAudio is re-initialised: restart it
        proc = _eng["proc"]
        if proc and not any(state[k] for k in ("sending", "receiving", "mic_sending", "mic_receiving")):
            proc.terminate()
        c.update(state="done", detail="Kurulum bitti. Cihaz listede görünmüyorsa ses akışlarını kapatıp aç ya da PC'yi yeniden başlat")
        bus.emit("audio", "VB-CABLE kuruldu", c["detail"], "success")
    except Exception as e:
        c.update(state="error", detail=str(e))
        bus.emit("audio", "VB-CABLE kurulamadı", str(e), "error")
