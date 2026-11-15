"""Streams what one PC is playing (WASAPI loopback) to the other PC's speakers over TCP.

Every agent listens on audio_port. Sending = capture the default output device's loopback
and push raw 16-bit PCM; the receiver plays it with a small jitter buffer that drops audio
when it falls behind, so latency stays low instead of growing.
"""
import json
import os
import socket
import threading
import time

from .config import CFG
from .events import bus

try:
    import pyaudiowpatch as pa
except ImportError:  # non-Windows or missing dependency
    pa = None

FRAMES = 480  # 10 ms at 48 kHz
MAX_BUFFER_MS = 120

state = {"sending": None, "receiving": None, "error": None, "available": pa is not None}
_stop_send = threading.Event()


def _loopback(p):
    wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
    spk = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if spk.get("isLoopbackDevice"):
        return spk
    for lb in p.get_loopback_device_info_generator():
        if spk["name"] in lb["name"]:
            return lb
    raise RuntimeError("Varsayılan hoparlör için loopback cihazı yok")


def devices():
    if not pa:
        return {}
    p = pa.PyAudio()
    try:
        wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
        return {"output": p.get_device_info_by_index(wasapi["defaultOutputDevice"])["name"]}
    finally:
        p.terminate()


# ---- sending ------------------------------------------------------------

def send_to(peer):
    if not pa:
        raise RuntimeError("pyaudiowpatch kurulu değil")
    rec = state["receiving"]
    if rec and rec["from_ip"] == peer["url"].split("//")[1].split(":")[0]:
        raise RuntimeError(f"{peer['name']} zaten bu PC'ye ses gönderiyor; iki yön aynı anda yankı yapar")
    stop_send()
    _stop_send.clear()
    threading.Thread(target=_send_loop, args=(peer,), daemon=True, name="audio-send").start()


def stop_send():
    _stop_send.set()
    for _ in range(50):
        if not state["sending"]:
            break
        time.sleep(0.02)


def _send_loop(peer):
    host = peer["url"].split("//")[1].split(":")[0]
    p = pa.PyAudio()
    stream = sock = None
    try:
        dev = _loopback(p)
        rate, ch = int(dev["defaultSampleRate"]), dev["maxInputChannels"]
        frames = int(rate / 100)
        sock = socket.create_connection((host, peer.get("audio_port", CFG["audio_port"])), timeout=5)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        header = {"token": peer.get("token") or CFG["token"], "rate": rate, "channels": ch, "from": CFG["name"]}
        sock.sendall((json.dumps(header) + "\n").encode())
        stream = p.open(format=pa.paInt16, channels=ch, rate=rate, input=True,
                        input_device_index=dev["index"], frames_per_buffer=frames)
        state["sending"] = {"to": peer["name"], "since": time.time(), "device": dev["name"]}
        state["error"] = None
        bus.emit("audio", f"Ses {peer['name']}'e gönderiliyor", dev["name"])
        while not _stop_send.is_set():
            data = stream.read(frames, exception_on_overflow=False)
            sock.sendall(data)
    except Exception as e:
        state["error"] = str(e)
        bus.emit("audio", "Ses gönderimi durdu", str(e), "error")
    finally:
        state["sending"] = None
        for closer in (lambda: stream and stream.close(), lambda: sock and sock.close(), p.terminate):
            try:
                closer()
            except Exception:
                pass


# ---- receiving ----------------------------------------------------------

def start_listener():
    if not pa:
        return
    threading.Thread(target=_listen, daemon=True, name="audio-listen").start()


def _listen():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((os.environ.get("IKIZ_HOST", "0.0.0.0"), CFG["audio_port"]))  # test instances: loopback only
    except OSError as e:
        state["error"] = f"Ses portu açılamadı: {e}"
        return
    srv.listen(1)
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=_play, args=(conn, addr), daemon=True, name="audio-play").start()


def _play(conn, addr):
    conn.settimeout(10)
    f = conn.makefile("rb")
    try:
        header = json.loads(f.readline(4096))
    except ValueError:
        conn.close()
        return
    if header.get("token") != CFG["token"]:
        conn.close()
        return
    rate, ch = int(header["rate"]), int(header["channels"])
    bytes_per_ms = rate * ch * 2 // 1000
    buf = bytearray()
    lock = threading.Lock()

    def callback(_in, frame_count, _info, _status):
        need = frame_count * ch * 2
        with lock:
            out = bytes(buf[:need])
            del buf[:need]
        return out + b"\0" * (need - len(out)), pa.paContinue

    p = pa.PyAudio()
    stream = p.open(format=pa.paInt16, channels=ch, rate=rate, output=True,
                    frames_per_buffer=int(rate / 100), stream_callback=callback)
    state["receiving"] = {"from": header.get("from"), "from_ip": addr[0], "since": time.time()}
    bus.emit("audio", f"{header.get('from')} sesi çalınıyor", "")
    try:
        conn.settimeout(None)
        while True:
            data = conn.recv(16384)
            if not data:
                break
            with lock:
                buf.extend(data)
                excess = len(buf) - MAX_BUFFER_MS * bytes_per_ms
                if excess > 0:
                    excess -= excess % (ch * 2)
                    del buf[:excess]
    except OSError:
        pass
    finally:
        state["receiving"] = None
        stream.close()
        p.terminate()
        conn.close()
        bus.emit("audio", f"{header.get('from')} ses akışı bitti", "")
