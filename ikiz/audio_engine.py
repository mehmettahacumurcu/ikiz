"""The audio engine: runs in its own process (started by ikiz.audio), so the agent's other threads
never hold the GIL while a WASAPI callback is waiting for it.

Every agent listens on audio_port. A stream is one TCP connection: a JSON header line, then raw
16-bit PCM. Two kinds:
- "loopback": WASAPI loopback of one or more of the sender's output devices (Sonar splits apps over
  Gaming/Chat endpoints, so several are captured and mixed), played on the receiver's speakers.
- "mic": one input device of the sender, played into the receiver's virtual cable (VB-CABLE's
  "CABLE Input", SteelSeries Sonar's "Microphone" render endpoint...).

Senders send WIRE_RATE PCM (stereo for loopback, mono for mic); older senders send their device's
own format. Either way the receiver converts what the header says to its output device's format.
The receiver keeps a jitter buffer that refills to its target after an underrun, raises the target
a little on each underrun (and lowers it again after a quiet stretch) and drops the oldest audio
when it falls behind, so latency stays low instead of growing. Senders reconnect until stopped.

The parent talks to engine_main over a multiprocessing Pipe: it sends {"op": ...} dicts and gets
("reply", id, ok, result), ("state", dict) and ("event", args) tuples back. This process never
writes config.json; the parent pushes peers and audio settings to it.
"""
import json
import os
import socket
import sys
import threading
import time
import traceback

from .config import CFG, LOG_DIR, peer_by_name
from .events import bus

try:
    import pyaudiowpatch as pa
except ImportError:  # non-Windows or missing dependency
    pa = None
try:
    import numpy as np
except ImportError:  # updated without `uv sync`: say so instead of failing somewhere else
    np = None
MISSING = [name for name, mod in (("pyaudiowpatch", pa), ("numpy", np)) if mod is None]

WIRE_RATE = 48000
BLOCK_MS = 10
MAX_BUFFER_MS = 150
DEFAULT_BUFFER_MS = 40
RETRY_SEC = 3
MAX_RETRY_SEC = 60
ACK_TIMEOUT = 4  # receivers answer the header with {"ok": ...}; older ones never do
RECV_TIMEOUT = 5  # new senders never go quiet (they send silence), so this means the sender is gone
REPEAT_EVENT_SEC = 600  # the same receiver error is announced once per this long
KINDS = ("loopback", "mic")
SETTING_KEYS = ("sources", "play_device", "mic_device", "mic_sink", "buffer_ms", "mic_gain")
# render endpoints whose audio comes back out of a capture endpoint: (render name part, what apps pick)
VIRTUAL_CABLES = [
    ("CABLE Input", "CABLE Output (VB-Audio Virtual Cable)"),
    ("SteelSeries Sonar - Microphone", "SteelSeries Sonar - Microphone"),
]

# "sending"/"receiving" are the loopback streams (the names older panels read); mic_* the mic ones
state = {"sending": None, "receiving": None, "mic_sending": None, "mic_receiving": None, "error": None}
_STATE_KEY = {("send", "loopback"): "sending", ("recv", "loopback"): "receiving",
              ("send", "mic"): "mic_sending", ("recv", "mic"): "mic_receiving"}
_pa_lock = threading.Lock()  # PortAudio init/terminate/open/close are not thread-safe
_senders = {}  # kind -> _Sender
# kind -> (connection, sender name). A reconnect from the same PC replaces its old connection;
# another PC is turned away while one is playing (two senders would keep knocking each other off)
_receivers = {}
_recv_lock = threading.Lock()
_recv_errors = {}  # (sender, kind, message) -> when it was last announced
emit = bus.emit  # engine_main points this at the pipe to the agent


class Refused(RuntimeError):
    """The receiver answered the header with an error (no virtual cable, another PC is sending...)."""


class Unsupported(RuntimeError):
    """The receiver cannot take this stream at all (an older ikiz): retrying will not help."""


def settings():
    s = CFG.setdefault("audio", {})
    s.setdefault("sources", [])  # output devices whose loopback is sent; [] = automatic
    s.setdefault("play_device", "")  # where incoming loopback plays; "" = default output
    s.setdefault("mic_device", "")  # microphone to send; "" = default input
    s.setdefault("mic_sink", "")  # where an incoming mic plays; "" = first virtual cable found
    s.setdefault("buffer_ms", DEFAULT_BUFFER_MS)
    s.setdefault("mic_gain", 100)  # percent applied to the mic this PC sends
    return s


# ---- devices ------------------------------------------------------------

def _com_init():
    """WASAPI needs COM on every thread that opens a stream; PortAudio only sets it up on the thread
    that first initialised it (in this process: whichever stream or device scan came first)."""
    try:
        import ctypes

        ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED; S_FALSE if already done
    except (OSError, AttributeError):
        pass


class _PA:
    """A PyAudio instance; with the lock held while it is created and terminated."""

    def __enter__(self):
        _com_init()
        with _pa_lock:
            self.p = pa.PyAudio()
        return self.p

    def __exit__(self, *_):
        with _pa_lock:
            self.p.terminate()


def _scan(p):
    """WASAPI devices: {"outputs": [...], "inputs": [...], "loopbacks": [...], "default_output", "default_input"}."""
    w = p.get_host_api_info_by_type(pa.paWASAPI)
    found = {"outputs": [], "inputs": [], "loopbacks": [], "default_output": None, "default_input": None}
    for i in range(p.get_device_count()):
        try:
            d = p.get_device_info_by_index(i)
        except OSError:  # a device that went away while enumerating
            continue
        if d["hostApi"] != w["index"]:
            continue
        if d.get("isLoopbackDevice"):
            found["loopbacks"].append(d)
        elif d["maxOutputChannels"]:
            found["outputs"].append(d)
        elif d["maxInputChannels"]:
            found["inputs"].append(d)
        if i == w["defaultOutputDevice"]:
            found["default_output"] = d
        if i == w["defaultInputDevice"]:
            found["default_input"] = d
    return found


def _by_name(devs, name):
    return next((d for d in devs if d["name"] == name), None)


def _sink(found):
    """The output device an incoming mic plays into: the configured one, else the first virtual cable."""
    want = settings()["mic_sink"]
    if want:
        return _by_name(found["outputs"], want)
    for part, _ in VIRTUAL_CABLES:
        d = next((d for d in found["outputs"] if d["name"].startswith(part)), None)
        if d:
            return d
    return None


def _app_mic_name(sink_name):
    """What apps on this PC list as the microphone fed by sink_name."""
    for part, mic in VIRTUAL_CABLES:
        if sink_name and sink_name.startswith(part):
            return mic
    return None


def _sources(found):
    """Output devices whose loopback is sent: the configured ones, else the default output (with Sonar:
    all its endpoints, since it puts games and chat apps on different ones). Never the mic sink: that
    would send the peer's own voice back to it."""
    sink = _sink(found)
    names = settings()["sources"]
    if names:
        outs = [d for d in found["outputs"] if d["name"] in names]
    else:
        default = found["default_output"]
        outs = [default] if default else []
        if default and "SteelSeries Sonar" in default["name"]:
            outs = [d for d in found["outputs"] if "SteelSeries Sonar" in d["name"]]
    return [d for d in outs if not sink or d["name"] != sink["name"]]


def _loopback_of(found, out):
    return next((lb for lb in found["loopbacks"] if lb["name"].startswith(out["name"])), None)


_dev_cache = {"t": 0, "v": None}


def devices():
    """Device lists and what each role resolves to now. Cached briefly: the panel polls it."""
    if not pa:
        return {}
    if time.time() - _dev_cache["t"] < 3 and _dev_cache["v"]:
        return _dev_cache["v"]
    with _PA() as p:
        f = _scan(p)
    sink = _sink(f)
    s = settings()
    v = {
        "output": f["default_output"]["name"] if f["default_output"] else "",  # older panels read this
        "outputs": [d["name"] for d in f["outputs"]],
        "inputs": [d["name"] for d in f["inputs"]],
        "default_output": f["default_output"]["name"] if f["default_output"] else "",
        "default_input": f["default_input"]["name"] if f["default_input"] else "",
        "sources": [d["name"] for d in _sources(f)],
        "play": s["play_device"] or (f["default_output"] or {}).get("name", ""),
        "mic": s["mic_device"] or (f["default_input"] or {}).get("name", ""),
        "sink": sink["name"] if sink else "",
        "sink_app_name": _app_mic_name(sink["name"]) if sink else None,
        "virtual": [d["name"] for d in f["outputs"] if any(d["name"].startswith(p) for p, _ in VIRTUAL_CABLES)],
        "vbcable": any(d["name"].startswith("CABLE Input") for d in f["outputs"]),
        "settings": {k: s[k] for k in SETTING_KEYS},
    }
    _dev_cache.update(t=time.time(), v=v)
    return v


def apply_settings(audio_settings):
    old = settings()
    CFG["audio"] = dict(audio_settings)
    _dev_cache["t"] = 0
    if all(old.get(k) == CFG["audio"].get(k) for k in SETTING_KEYS if k != "mic_gain"):
        return  # only the gain changed: the sender reads it per block, nothing to reopen
    # running senders pick the new devices up on their next connection; receivers are dropped and
    # come back when their sender reconnects
    for snd in list(_senders.values()):
        snd.restart()
    for conn, _who in list(_receivers.values()):
        _close(conn)


# ---- format conversion --------------------------------------------------

def _mix_matrix(in_ch, out_ch):
    """in_ch x out_ch gains. Down to stereo: front + 0.7 x centre/rear/side (LFE dropped); up: into front L/R."""
    if in_ch == out_ch:
        return None
    d = np.zeros((in_ch, 2), np.float32)  # in_ch -> stereo
    if in_ch == 1:
        d[0] = 1
    else:
        d[0, 0] = d[1, 1] = 1
        extra = {2: [], 3: [(2, 0.7, 0.7)], 4: [(2, 0.7, 0), (3, 0, 0.7)]}.get(in_ch)
        if extra is None:  # 5.1 / 7.1 order: FL FR C LFE BL BR [SL SR]
            extra = [(2, 0.7, 0.7)] + [(c, 0.7, 0) if c % 2 == 0 else (c, 0, 0.7) for c in range(4, in_ch)]
        for c, gl, gr in extra:
            d[c] = (gl, gr)
    if out_ch == 1:
        return d.mean(axis=1, keepdims=True) if in_ch > 1 else None
    e = np.zeros((2, out_ch), np.float32)  # stereo -> out_ch
    e[0, 0] = e[1, 1] = 1
    m = d @ e
    if in_ch == 1:
        m[0, :2] = 1
    return m


class Converter:
    """Streaming int16 PCM conversion: channel layout, then sample rate by linear interpolation."""

    def __init__(self, in_rate, in_ch, out_rate, out_ch):
        self.in_ch, self.out_ch = in_ch, out_ch
        self.matrix = _mix_matrix(in_ch, out_ch)
        self.ratio = in_rate / out_rate
        self.pos = 1.0  # next output frame, in input frames; frame 0 is the previous chunk's last one
        self.prev = np.zeros((1, out_ch), np.float32)
        self.rest = b""  # a partial frame left over from the last chunk (TCP reads split anywhere)

    def floats(self, data):
        data = self.rest + data
        cut = len(data) - len(data) % (self.in_ch * 2)
        data, self.rest = data[:cut], data[cut:]
        x = np.frombuffer(data, np.int16).reshape(-1, self.in_ch).astype(np.float32)
        if self.matrix is not None:
            x = x @ self.matrix
        if self.ratio == 1 or not len(x):
            return x
        buf = np.concatenate([self.prev, x])
        last = len(buf) - 1
        n = int((last - self.pos) // self.ratio) + 1 if last >= self.pos else 0
        t = self.pos + np.arange(n) * self.ratio
        i = t.astype(np.int64)
        f = (t - i)[:, None].astype(np.float32)
        y = buf[i] * (1 - f) + buf[np.minimum(i + 1, last)] * f
        self.pos += n * self.ratio - last
        self.prev = buf[-1:]
        return y

    def __call__(self, data):
        return to_pcm(self.floats(data))


def to_pcm(x):
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()


def _peak(x):
    return float(np.abs(x).max()) / 32768 if len(x) else 0.0


# ---- sending ------------------------------------------------------------

class _Source:
    """One capture stream; its callback converts to the wire format and queues frames for the mixer."""

    def __init__(self, p, dev, wire_ch):
        self.name = dev["name"]
        self.rate, self.ch = int(dev["defaultSampleRate"]), dev["maxInputChannels"]
        self.conv = Converter(self.rate, self.ch, WIRE_RATE, wire_ch)
        self.buf = np.zeros((0, wire_ch), np.float32)
        self.lock = threading.Lock()
        self.last = 0.0
        self.stream = p.open(format=pa.paInt16, channels=self.ch, rate=self.rate, input=True,
                             input_device_index=dev["index"], frames_per_buffer=self.rate * BLOCK_MS // 1000,
                             stream_callback=self._cb)
        self.latency_ms = self.stream.get_input_latency() * 1000

    def _cb(self, data, _n, _info, _status):
        y = self.conv.floats(data)
        with self.lock:
            self.buf = np.concatenate([self.buf, y])[-WIRE_RATE * MAX_BUFFER_MS // 1000:]
            self.last = time.monotonic()
        return None, pa.paContinue

    def take(self, n):
        with self.lock:
            y, self.buf = self.buf[:n], self.buf[n:]
        return y


class _Sender:
    def __init__(self, kind, peer_name):
        self.kind, self.peer = kind, peer_name
        self.stop_ev = threading.Event()
        self.restart_ev = threading.Event()
        self.key = _STATE_KEY[("send", kind)]
        self.thread = threading.Thread(target=self._run, daemon=True, name=f"audio-send-{kind}")
        self.thread.start()

    def restart(self):
        self.restart_ev.set()

    def stop(self):
        self.stop_ev.set()
        self.thread.join(timeout=3)

    def _wait(self, secs):
        end = time.monotonic() + secs
        while time.monotonic() < end and not self.stop_ev.is_set() and not self.restart_ev.is_set():
            time.sleep(0.2)

    def _run(self):
        failed, delay = None, RETRY_SEC
        st = state[self.key] = {"to": self.peer, "since": time.time(), "connected": False, "devices": [],
                                "level": 0.0, "latency_ms": None, "error": None}
        while not self.stop_ev.is_set():
            self.restart_ev.clear()
            started = time.time()
            try:
                self._stream(st)
                failed, delay = None, RETRY_SEC
            except Unsupported as e:  # an older ikiz on the other side: say so and stay down
                st.update(connected=False, error=str(e), level=0.0, gave_up=True)
                emit("audio", f"{self._label()} başlatılamadı", str(e), "error")
                break
            except Exception as e:  # device gone, peer offline, refused...: retry, less often the longer it fails
                msg = str(e) or type(e).__name__
                st.update(connected=False, error=msg, level=0.0)
                if msg != failed:
                    emit("audio", f"{self._label()} kesildi, yeniden deneniyor", msg, "warn")
                failed = msg
                if st.get("since_connect", 0) >= started and time.time() - st["since_connect"] > 10:
                    delay = RETRY_SEC  # it was streaming fine: a fresh hiccup, not the same failure again
                self._wait(0 if self.restart_ev.is_set() else delay)
                delay = min(delay * 2, MAX_RETRY_SEC)
                continue
            self._wait(0 if self.restart_ev.is_set() else delay)
        if state[self.key] is st and not st.get("gave_up"):
            state[self.key] = None

    def _label(self):
        return f"{CFG['name']} sesi → {self.peer}" if self.kind == "loopback" else f"{CFG['name']} mikrofonu → {self.peer}"

    def _stream(self, st):
        peer = peer_by_name(self.peer)
        host = peer["url"].split("//")[1].split(":")[0]
        wire_ch = 2 if self.kind == "loopback" else 1
        sources, sock = [], None
        with _PA() as p:
            try:
                f = _scan(p)
                if self.kind == "loopback":
                    devs = [_loopback_of(f, o) for o in _sources(f)]
                    devs = [d for d in devs if d]
                    if not devs:
                        raise RuntimeError("Yakalanacak hoparlör yok (loopback cihazı bulunamadı)")
                else:
                    want = settings()["mic_device"]
                    d = _by_name(f["inputs"], want) if want else f["default_input"]
                    if not d:
                        raise RuntimeError(f"Mikrofon bulunamadı: {want or 'varsayılan giriş yok'}")
                    devs = [d]
                with _pa_lock:
                    for d in devs:
                        sources.append(_Source(p, d, wire_ch))
                sock = socket.create_connection((host, peer.get("audio_port", CFG["audio_port"])), timeout=5)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                latency = max(s.latency_ms for s in sources) + BLOCK_MS
                header = {"token": peer.get("token") or CFG["token"], "rate": WIRE_RATE, "channels": wire_ch,
                          "from": CFG["name"], "kind": self.kind, "latency_ms": round(latency, 1)}
                sock.sendall((json.dumps(header) + "\n").encode())
                self._await_ack(sock)
                st.update(connected=True, error=None, devices=[s.name.removesuffix(" [Loopback]") for s in sources],
                          latency_ms=round(latency, 1), since_connect=time.time())
                emit("audio", f"{self._label()} akıyor", ", ".join(st["devices"]))
                self._pump(sources, sock, st)
            finally:
                with _pa_lock:
                    for s in sources:
                        try:
                            s.stream.close()
                        except Exception:
                            pass
                if sock:
                    sock.close()
                st.update(connected=False, level=0.0)

    def _await_ack(self, sock):
        """Reads the receiver's answer to the header. An older receiver says nothing: it can still play a
        loopback stream, but it would play a mic on its speakers (and feed it back), so a mic stops here."""
        sock.settimeout(ACK_TIMEOUT)
        line = b""
        try:
            while not line.endswith(b"\n") and len(line) < 4096:
                chunk = sock.recv(1)
                if not chunk:
                    raise RuntimeError(f"{self.peer} bağlantıyı kapattı")
                line += chunk
        except socket.timeout:
            if self.kind == "mic":
                raise Unsupported(f"{self.peer} eski bir ikiz sürümünde, mikrofon akışını desteklemiyor: o PC'yi güncelle")
            return
        try:
            ans = json.loads(line)
        except ValueError:
            raise RuntimeError(f"{self.peer} anlaşılmayan yanıt verdi") from None
        if not ans.get("ok"):
            raise Refused(ans.get("error") or f"{self.peer} akışı reddetti")

    def _pump(self, sources, sock, st):
        block = WIRE_RATE * BLOCK_MS // 1000
        peak, peak_t = 0.0, time.monotonic()
        frame_bytes = sources[0].buf.shape[1] * 2
        sent_until = time.monotonic()  # stream time covered so far (for filling silence)
        sock.settimeout(5)
        while not self.stop_ev.is_set() and not self.restart_ev.is_set():
            time.sleep(BLOCK_MS / 1000 / 2)
            now = time.monotonic()
            for s in sources:
                if not s.stream.is_active():
                    raise RuntimeError(f"{s.name} kayıttan düştü")
            # mix: wait for every source that is producing (silent loopbacks produce nothing), but
            # never let one that stalls hold the others back by more than a few blocks
            sizes = [len(s.buf) for s in sources]
            live = [n for s, n in zip(sources, sizes) if now - s.last < 0.1]
            n = min(live) if live else 0
            if not n and max(sizes) >= 3 * block:
                n = max(sizes)
            if n < block:
                # every source silent (a loopback with nothing playing delivers no data at all): send
                # silence in real time, so the receiver's buffer stays level and a dead connection is
                # noticed now rather than when sound starts again
                if not live and max(sizes) < block and now - sent_until >= BLOCK_MS / 1000:
                    frames = min(int((now - sent_until) * WIRE_RATE), 5 * block)
                    sock.sendall(bytes(frames * frame_bytes))
                    sent_until = max(sent_until + frames / WIRE_RATE, now - 0.05)
                    st["level"] = 0.0
                continue
            sent_until = now
            out = None
            for s in sources:
                y = s.take(n)
                if out is None:
                    out = np.zeros((n, y.shape[1]), np.float32)
                out[: len(y)] += y
            if self.kind == "mic":
                out *= settings()["mic_gain"] / 100
            peak = max(peak, _peak(out))
            sock.sendall(to_pcm(out))
            if now - peak_t > 0.25:
                st["level"], peak, peak_t = round(peak, 3), 0.0, now


def start(kind, peer_name):
    stop(kind)
    _senders[kind] = _Sender(kind, peer_name)


def stop(kind):
    snd = _senders.pop(kind, None)
    if snd:
        snd.stop()
        if (state[snd.key] or {}).get("gave_up"):
            state[snd.key] = None


# ---- receiving ----------------------------------------------------------

def _listen():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # on Windows SO_REUSEADDR would let a second process bind the same port and take our connections;
    # exclusive use makes bind fail instead while the previous engine still holds it
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    srv.setsockopt(socket.SOL_SOCKET, exclusive or socket.SO_REUSEADDR, 1)
    while True:
        try:
            # IKIZ_HOST=127.0.0.1 (local-only test instances) keeps the port off the LAN
            srv.bind((os.environ.get("IKIZ_HOST", "0.0.0.0"), CFG["audio_port"]))
            break
        except OSError as e:  # e.g. the previous engine has not let go of the port yet
            state["error"] = f"Ses portu açılamadı: {e}"
            time.sleep(2)
    state["error"] = None
    srv.listen(4)
    while True:
        try:
            conn, addr = srv.accept()
        except OSError:  # e.g. a client that reset before accept: keep listening
            time.sleep(0.1)
            continue
        threading.Thread(target=_play, args=(conn, addr), daemon=True, name="audio-play").start()


def _reply(conn, ok, error=None):
    """Answers a sender's header; older senders never read it and the bytes are just dropped."""
    try:
        conn.sendall((json.dumps({"ok": ok, "error": error}, ensure_ascii=False) + "\n").encode())
    except OSError:
        pass


def _announce_error(who, kind, msg):
    """Puts a receiver error in the state, and in the event feed unless it was just said (a sender that
    keeps retrying against a missing device would otherwise post the same error every few seconds)."""
    state["error"] = f"{who} → {kind}: {msg}"
    key, now = (who, kind, msg), time.monotonic()
    if now - _recv_errors.get(key, -REPEAT_EVENT_SEC) >= REPEAT_EVENT_SEC:
        _recv_errors[key] = now
        emit("audio", f"{who} akışı çalınamadı", msg, "error")


def _close(conn):
    try:
        conn.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    conn.close()


def _play(conn, addr):
    conn.settimeout(10)
    f = conn.makefile("rb")
    try:
        header = json.loads(f.readline(4096))
    except (ValueError, OSError):
        conn.close()
        return
    if header.get("token") != CFG["token"]:
        _reply(conn, False, "Yetkisiz: token yanlış")
        conn.close()
        return
    kind = header.get("kind", "loopback")
    who = header.get("from")
    if kind not in KINDS:
        _reply(conn, False, f"Bilinmeyen akış türü: {kind}")
        conn.close()
        return
    key = _STATE_KEY[("recv", kind)]
    with _recv_lock:
        cur = _receivers.get(kind)
        if cur and cur[1] != who:
            what = "mikrofon" if kind == "mic" else "ses"
            _reply(conn, False, f"{CFG['name']} şu an {cur[1]}'den {what} alıyor; önce onu durdur")
            conn.close()
            return
        _receivers[kind] = (conn, who)
    if cur:
        _close(cur[0])  # the same PC reconnected: its new connection takes over
    try:
        with _PA() as p:
            found = _scan(p)
            if kind == "mic":
                dev = _sink(found)
                if not dev:
                    raise RuntimeError("Sanal mikrofon kablosu yok (VB-CABLE kur ya da cihaz seç)")
            else:
                want = settings()["play_device"]
                dev = _by_name(found["outputs"], want) if want else found["default_output"]
                if not dev:
                    raise RuntimeError(f"Çalınacak hoparlör bulunamadı: {want or 'varsayılan çıkış yok'}")
            _play_on(p, conn, f, header, dev, key, addr)
    except Exception as e:
        _reply(conn, False, str(e))  # read by the sender only if the device never opened
        _announce_error(who, kind, str(e))
    finally:
        with _recv_lock:
            if (_receivers.get(kind) or (None,))[0] is conn:
                _receivers.pop(kind, None)
        conn.close()


def _play_on(p, conn, f, header, dev, key, addr):
    rate, ch = int(dev["defaultSampleRate"]), dev["maxOutputChannels"]
    conv = Converter(int(header["rate"]), int(header["channels"]), rate, ch)
    frame = ch * 2
    bytes_per_ms = rate * frame / 1000
    base_ms = settings()["buffer_ms"]
    buf = bytearray()
    lock = threading.Lock()
    st = {"from": header.get("from"), "from_ip": addr[0], "since": time.time(), "device": dev["name"],
          "buffer_ms": 0, "target_ms": base_ms, "latency_ms": None, "level": 0.0, "underruns": 0, "dropped_ms": 0}
    # jitter buffer: refill to target after an underrun instead of playing every packet the moment it
    # lands; each underrun raises the target a little, a quiet stretch lowers it back towards buffer_ms
    jb = {"filling": True, "target": base_ms, "last_under": time.monotonic(), "cb_t": time.monotonic()}

    def callback(_in, frame_count, _info, _status):
        need = frame_count * frame
        jb["cb_t"] = time.monotonic()
        with lock:
            if jb["filling"] and len(buf) < jb["target"] * bytes_per_ms:
                return b"\0" * need, pa.paContinue
            jb["filling"] = False
            out = bytes(buf[:need])
            del buf[:need]
            if len(out) < need:
                jb["filling"] = True
                if out.strip(b"\0"):  # ran dry mid-sound (not in silence)
                    st["underruns"] += 1
                    jb["target"] = min(MAX_BUFFER_MS - 40, jb["target"] + 10)
                    jb["last_under"] = jb["cb_t"]
        return out + b"\0" * (need - len(out)), pa.paContinue

    with _pa_lock:
        stream = p.open(format=pa.paInt16, channels=ch, rate=rate, output=True, output_device_index=dev["index"],
                        frames_per_buffer=rate * BLOCK_MS // 1000, stream_callback=callback)
    out_latency = stream.get_output_latency() * 1000
    _reply(conn, True)
    state[key] = st
    emit("audio", f"{st['from']} {'mikrofonu' if key == 'mic_receiving' else 'sesi'} çalınıyor", dev["name"])
    peak, peak_t, depth = 0.0, time.monotonic(), []
    try:
        # new senders send silence when quiet, so a long gap means the sender is gone; older ones
        # (no "kind" in the header) really do go quiet between sounds
        conn.settimeout(RECV_TIMEOUT if "kind" in header else None)
        while True:
            data = f.read1(16384)
            if not data:
                break
            now = time.monotonic()
            if now - jb["cb_t"] > 1.5:  # e.g. an HDMI monitor went to sleep: reopen instead of buffering into nothing
                raise RuntimeError(f"{dev['name']} çalmayı bıraktı")
            y = conv.floats(data)
            pcm = to_pcm(y)
            with lock:
                buf.extend(pcm)
                # behind by too much (clock drift, a burst after a stall): drop the oldest audio
                excess = len(buf) - int((jb["target"] + 60) * bytes_per_ms)
                if excess > 0:
                    excess += int(40 * bytes_per_ms)
                    excess -= excess % frame
                    del buf[:excess]
                    st["dropped_ms"] += round(excess / bytes_per_ms)
                depth.append(len(buf))
            peak = max(peak, _peak(y))
            if now - peak_t > 0.25:
                if jb["target"] > base_ms and now - jb["last_under"] > 10:
                    jb["target"], jb["last_under"] = max(base_ms, jb["target"] - 5), now
                # the buffer never drained below target + 20 ms in this window (audio that piled up while
                # the device opened, a burst after a network hiccup): trim it, at once if it is quiet
                slack = min(depth) / bytes_per_ms - jb["target"] - 10
                jb["slack_windows"] = jb.get("slack_windows", 0) + 1 if slack > 10 else 0
                if jb["slack_windows"] >= (2 if peak < 0.03 else 8):
                    with lock:
                        cut = min(int(slack * bytes_per_ms), len(buf))
                        cut -= cut % frame
                        del buf[:cut]
                    st["dropped_ms"] += round(cut / bytes_per_ms)
                    jb["slack_windows"] = 0
                st["buffer_ms"] = round(sum(depth) / len(depth) / bytes_per_ms)
                st["target_ms"] = jb["target"]
                st["latency_ms"] = round((header.get("latency_ms") or BLOCK_MS * 2) + st["buffer_ms"] + out_latency)
                st["level"], peak, peak_t, depth = round(peak, 3), 0.0, now, []
    except OSError:
        pass
    finally:
        if state[key] is st:
            state[key] = None
        with _pa_lock:
            stream.close()
        emit("audio", f"{st['from']} {'mikrofon' if key == 'mic_receiving' else 'ses'} akışı bitti", "")


# ---- process entry ----------------------------------------------------------

def engine_main(conn, audio_settings, peers):
    """Runs in the engine process until the agent's end of the pipe closes (or it says "exit")."""
    global emit
    # under pythonw this process has no stderr: keep tracebacks (thread crashes included) in logs/audio.log
    log_path = LOG_DIR / "audio.log"
    try:
        if log_path.exists() and log_path.stat().st_size > 1_000_000:
            os.replace(log_path, log_path.with_name("audio.log.1"))
        sys.stdout = sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)
        print(time.strftime("%Y-%m-%d %H:%M:%S"), f"ses motoru başladı (pid {os.getpid()})")
    except OSError:
        pass
    send_lock = threading.Lock()

    def send(msg):
        with send_lock:
            conn.send(msg)

    def log_crash():
        print(time.strftime("%Y-%m-%d %H:%M:%S ") + traceback.format_exc(), file=sys.stderr)

    emit = lambda *args: send(("event", args))  # noqa: E731
    CFG["audio"], CFG["peers"] = dict(audio_settings), peers
    sys.setswitchinterval(0.001)  # callbacks wait for the GIL: hand it over sooner than the default 5 ms
    threading.Thread(target=_listen, daemon=True, name="audio-listen").start()

    def publish():
        last = None
        while True:
            try:
                snap = json.dumps(state, default=str)
            except RuntimeError:  # a stream thread changed a dict mid-dump: take the next snapshot
                snap = last
            if snap != last:
                send(("state", json.loads(snap)))
                last = snap
            time.sleep(0.25)

    threading.Thread(target=publish, daemon=True, name="audio-state").start()
    ops = {"start": lambda m: start(m["kind"], m["peer"]), "stop": lambda m: stop(m["kind"]),
           "devices": lambda m: devices(), "settings": lambda m: apply_settings(m["settings"])}
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            break
        if msg.get("op") == "exit":
            break
        if "peers" in msg:
            CFG["peers"] = msg["peers"]
        fn = ops.get(msg.get("op"))
        if not fn:
            continue
        try:
            send(("reply", msg.get("id"), True, fn(msg)))
        except Exception as e:
            log_crash()
            send(("reply", msg.get("id"), False, str(e)))
    for kind in list(_senders):
        stop(kind)
    os._exit(0)
