"""Friday's audio worker: microphone, voice activity, wake word, speech-to-text, text-to-speech and playback.

Runs as its own process with the Python of <ikiz>/tools/friday/venv (faster-whisper, piper-tts, onnxruntime,
pyaudiowpatch, soxr), started by friday.py as `python -I friday_worker.py <models dir>`. It imports nothing from
ikiz: the heavy speech packages never load into the agent, and the agent keeps working when they are missing.

Protocol: one JSON object per line. stdin: requests {"id", "op", ...}; stdout: replies {"id", "ok", "result" |
"error"} and events {"ev": ...}. Audio travels as base64 16 kHz mono int16 PCM (commands) or WAV (speech).

Privacy: audio before the wake word lives only in this process's memory (a few seconds of ring buffer and the
current utterance) and is dropped as soon as the utterance ends without a wake word. Only the audio from the start
of the wake word to the end of the command is ever handed out (the "command" event).
"""
import base64
import io
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
import unicodedata
import wave

import numpy as np

def _cuda_dlls():
    """CTranslate2 loads cuBLAS / cuDNN by name when it first runs on the GPU: point Windows at the copies the
    nvidia-* wheels put in this venv (no system CUDA install needed)."""
    import site
    for sp in site.getsitepackages():
        root = os.path.join(sp, "nvidia")
        if not os.path.isdir(root):
            continue
        for lib in sorted(os.listdir(root)):
            d = os.path.join(root, lib, "bin")
            if os.path.isdir(d):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                try:
                    os.add_dll_directory(d)
                except (OSError, AttributeError):
                    pass


_cuda_dlls()

SR = 16000
CHUNK = 512  # Silero VAD frame (32 ms at 16 kHz)
MODELS = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tools", "friday-models")

_out_lock = threading.Lock()


def emit(obj):
    line = json.dumps(obj, ensure_ascii=False)
    with _out_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def log(msg):
    emit({"ev": "log", "msg": str(msg)[:2000]})


def b64pcm(x):
    return base64.b64encode((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()).decode()


def unpcm(s):
    return np.frombuffer(base64.b64decode(s), "<i2").astype(np.float32) / 32768


def wav_bytes(x, sr):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def read_wav(data):
    """WAV bytes -> (float32 mono, rate)."""
    with wave.open(io.BytesIO(data)) as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError("yalnızca 16 bit WAV")
    x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def to16k(x, sr):
    if sr == SR:
        return x.astype(np.float32)
    import soxr
    return soxr.resample(x, sr, SR).astype(np.float32)


# ---- models -------------------------------------------------------------------------------

_models = {}  # key -> {"m": model, "used": time}
_model_lock = threading.Lock()


def _cuda_ok():
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def whisper(name, device="cpu", compute="", threads=0):
    """A loaded faster-whisper model (cached). device: cpu | cuda | auto."""
    if device == "auto":
        device = "cuda" if _cuda_ok() else "cpu"
    compute = compute or ("float16" if device == "cuda" else "int8")
    key = ("whisper", name, device, compute)
    with _model_lock:
        if key not in _models:
            from faster_whisper import WhisperModel
            path = os.path.join(MODELS, "whisper", name)
            if not os.path.isfile(os.path.join(path, "model.bin")):
                raise FileNotFoundError(f"Whisper modeli indirilmemiş: {name}")
            t = time.time()
            m = WhisperModel(path, device=device, compute_type=compute, cpu_threads=int(threads or 4))
            log(f"whisper {name} yüklendi ({device}/{compute}, {time.time() - t:.1f} sn)")
            _models[key] = {"m": m}
        _models[key]["used"] = time.time()
        return _models[key]["m"]


def piper_voice(name):
    key = ("piper", name)
    with _model_lock:
        if key not in _models:
            from piper import PiperVoice
            path = os.path.join(MODELS, "piper", name + ".onnx")
            if not os.path.isfile(path):
                raise FileNotFoundError(f"Piper sesi indirilmemiş: {name}")
            _models[key] = {"m": PiperVoice.load(path)}
        _models[key]["used"] = time.time()
        return _models[key]["m"]


def unload_idle(max_idle, keep=()):
    """Frees models not used for max_idle seconds (VRAM on a GPU PC); `keep` keys stay."""
    with _model_lock:
        for k in list(_models):
            if k not in keep and time.time() - _models[k]["used"] > max_idle:
                del _models[k]
                log(f"{k[0]} {k[1]} bellekten çıkarıldı (boşta)")


class Vad:
    """Streaming Silero VAD (the v6 ONNX file that ships with faster-whisper): one probability per 512 samples."""

    def __init__(self):
        import onnxruntime
        import faster_whisper
        path = os.path.join(os.path.dirname(faster_whisper.__file__), "assets", "silero_vad_v6.onnx")
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self.s = onnxruntime.InferenceSession(path, providers=["CPUExecutionProvider"], sess_options=opts)
        self.reset()

    def reset(self):
        self.h = np.zeros((1, 1, 128), np.float32)
        self.c = np.zeros((1, 1, 128), np.float32)
        self.ctx = np.zeros(64, np.float32)

    def __call__(self, chunk):
        x = np.concatenate([self.ctx, chunk]).reshape(1, -1).astype(np.float32)
        self.ctx = chunk[-64:].copy()
        p, self.h, self.c = self.s.run(None, {"input": x, "h": self.h, "c": self.c})
        return float(np.asarray(p).reshape(-1)[0])


# ---- wake word ------------------------------------------------------------------------------

def _norm(w):
    w = unicodedata.normalize("NFKD", w.lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in w if not unicodedata.combining(c)))


def _lev(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


INTERJECTIONS = {"hey", "hi", "ok", "okay", "tamam", "merhaba", "selam", "ya", "hello", "oh", "so", "yo", "a", "eh"}


def wake_match(word, wake_words, tolerance):
    """True when `word` (already normalized) is one of the wake words or close enough (edit distance)."""
    for ww in wake_words:
        if word == ww:
            return True
        if tolerance > 0 and len(word) >= 4 and _lev(word, ww) <= max(1, round(len(ww) * tolerance)):
            return True
    return False


def find_wake(words, wake_words, tolerance, start_only, at_segment_start):
    """words: [(text, start, end)] of one window. -> (start, end) of the first wake word, or None.
    start_only: the wake word must open the utterance (after an optional "hey"/"tamam") or follow a pause, so
    "see you on Friday" in a conversation does not wake it."""
    norm = [(_norm(t), s, e) for t, s, e in words]
    for i, (w, s, e) in enumerate(norm):
        cands = [(w, s, e)]
        if i + 1 < len(norm):  # "fry day", "fri day"
            cands.append((w + norm[i + 1][0], s, norm[i + 1][2]))
        for cw, cs, ce in cands:
            if not cw or not wake_match(cw, wake_words, tolerance):
                continue
            if not start_only:
                return cs, ce
            before = [x for x in norm[:i] if x[0]]
            if not before and at_segment_start:
                return cs, ce
            if before and all(x[0] in INTERJECTIONS for x in before) and at_segment_start:
                return cs, ce
            if before and cs - before[-1][2] >= 0.35:
                return cs, ce
    return None


# ---- listener -------------------------------------------------------------------------------

class Listener:
    """mic (or injected audio) -> 16 kHz chunks -> VAD -> wake word -> command recording -> "command" event."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.q = queue.Queue(maxsize=2000)
        self.stop_ev = threading.Event()
        self.paused = False  # while Friday thinks / speaks (half duplex: it must not hear itself)
        self.follow = None  # {"until": t} while waiting for an answer without the wake word
        self.stream = None
        self.pa = None
        self.vad = Vad()
        self.kws = whisper(cfg.get("kws_model") or "tiny.en", "cpu", "int8", cfg.get("kws_threads") or 2)
        self.state = "idle"
        self.level = 0.0
        self._resampler = None
        self.th = threading.Thread(target=self._loop, daemon=True, name="friday-listen")

    # -- input
    def open_mic(self):
        import pyaudiowpatch as pa
        try:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0)
        except (OSError, AttributeError):
            pass
        self.pa = pa.PyAudio()
        w = self.pa.get_host_api_info_by_type(pa.paWASAPI)
        dev = None
        want = self.cfg.get("mic_device") or ""
        for i in range(self.pa.get_device_count()):
            d = self.pa.get_device_info_by_index(i)
            if d["hostApi"] == w["index"] and d["maxInputChannels"] and not d.get("isLoopbackDevice"):
                if (want and d["name"] == want) or (not want and i == w["defaultInputDevice"]):
                    dev = d
                    break
        if dev is None:
            raise RuntimeError(f"Mikrofon bulunamadı: {want or 'varsayılan giriş'}")
        rate, ch = int(dev["defaultSampleRate"]), int(dev["maxInputChannels"])
        import soxr
        self._resampler = soxr.ResampleStream(rate, SR, 1, dtype="float32")

        def cb(data, _n, _info, _status):
            x = np.frombuffer(data, "<i2").astype(np.float32) / 32768
            if ch > 1:
                x = x.reshape(-1, ch).mean(axis=1)
            y = self._resampler.resample_chunk(x)
            try:
                self.q.put_nowait(y)
            except queue.Full:
                pass
            return None, pa.paContinue

        self.stream = self.pa.open(format=pa.paInt16, channels=ch, rate=rate, input=True,
                                   input_device_index=dev["index"], frames_per_buffer=rate // 50, stream_callback=cb)
        self.mic_name = dev["name"]
        return dev["name"]

    def feed(self, x, realtime=False):
        """Injected audio (tests): 16 kHz float mono, put in as if the microphone heard it."""
        step = SR // 50
        for i in range(0, len(x), step):
            self.q.put(x[i:i + step])
            if realtime:
                time.sleep(step / SR)

    def start(self):
        if self.cfg.get("source") != "inject":
            self.open_mic()
        self.th.start()

    def stop(self):
        self.stop_ev.set()
        try:
            if self.stream:
                self.stream.stop_stream()
                self.stream.close()
            if self.pa:
                self.pa.terminate()
        except Exception:
            pass

    def set_state(self, s, **kw):
        if s != self.state or kw:
            self.state = s
            emit({"ev": "state", "state": s, **kw})

    # -- processing
    def _chunks(self):
        buf = np.zeros(0, np.float32)
        last_level = 0
        while not self.stop_ev.is_set():
            try:
                x = self.q.get(timeout=0.2)
            except queue.Empty:
                if self.cfg.get("source") == "inject":
                    yield None  # lets timeouts run while nothing is injected
                continue
            buf = np.concatenate([buf, x])
            while len(buf) >= CHUNK:
                c, buf = buf[:CHUNK], buf[CHUNK:]
                self.level = max(self.level * 0.85, float(np.sqrt(np.mean(c * c))))
                if time.monotonic() - last_level > 0.1:
                    last_level = time.monotonic()
                    emit({"ev": "level", "rms": round(self.level, 4)})
                yield c

    def _loop(self):
        try:
            self._run()
        except Exception as e:
            emit({"ev": "error", "error": f"dinleyici durdu: {e}", "trace": traceback.format_exc()[-1500:]})
            self.set_state("error")

    def _run(self):
        cfg = self.cfg
        on, off = float(cfg.get("vad_on", 0.5)), float(cfg.get("vad_off", 0.35))
        wake_words = [_norm(w) for w in cfg.get("wake_words") or ["friday"] if _norm(w)]
        tol = float(cfg.get("tolerance", 0.2))
        start_only = bool(cfg.get("start_only", True))
        silence_end = int(cfg.get("silence_ms", 900)) / 1000
        wait_cmd = float(cfg.get("wait_s", 6))
        max_cmd = float(cfg.get("max_command_s", 20))
        chunk_s = CHUNK / SR
        pre = []  # pre-roll: last 0.4 s before speech starts (memory only)
        seg = None  # current utterance while waiting for the wake word
        cmd = None  # recording after the wake word / during a follow-up
        speech_run = sil_run = 0
        self.set_state("listening")
        emit({"ev": "listening", "mic": getattr(self, "mic_name", None)})
        clock = 0.0  # audio time: injected audio runs faster than real time, timeouts must follow the audio
        for c in self._chunks():
            clock += chunk_s if c is not None else 0.2
            now = clock
            if self.follow and cmd is None and seg is None and not self.paused:
                cmd = {"audio": [], "speech": False, "since": now, "sil": 0.0, "follow": True, "t0": now}
                self.set_state("follow")
            if c is None:
                if cmd and self._cmd_timeout(cmd, now, wait_cmd):
                    cmd = None
                continue
            if self.paused:
                pre, seg, speech_run = [], None, 0
                if cmd and not cmd.get("follow"):
                    cmd = None
                continue
            p = self.vad(c)
            if cmd is not None:
                cmd["audio"].append(c)
                if p >= on:
                    cmd["speech"], cmd["sil"] = True, 0.0
                elif p < off:
                    cmd["sil"] += chunk_s
                dur = len(cmd["audio"]) * chunk_s
                if cmd["speech"] and (cmd["sil"] >= silence_end or dur >= max_cmd):
                    self._finish(cmd)
                    cmd, pre, seg = None, [], None
                elif self._cmd_timeout(cmd, now, wait_cmd):
                    cmd = None
                continue
            if seg is None:
                pre = (pre + [c])[-int(0.4 / chunk_s):]
                speech_run = speech_run + 1 if p >= on else 0
                if speech_run >= 2:
                    seg = {"audio": list(pre), "probs": [0.0] * (len(pre) - 2) + [p, p], "checked": 0,
                           "offset": 0}
                    pre, sil_run = [], 0
                continue
            seg["audio"].append(c)
            seg["probs"].append(p)
            sil_run = sil_run + 1 if p < off else 0
            seg_len = len(seg["audio"]) * chunk_s
            ended = sil_run * chunk_s >= 0.6
            pause = sil_run * chunk_s >= 0.25
            due = seg_len - seg["checked"] >= 1.0 or (pause and seg_len - seg["checked"] >= 0.3) or ended
            if due and seg_len >= 0.5:
                seg["checked"] = seg_len
                hit = self._kws(seg, wake_words, tol, start_only)
                if hit:
                    ws, we = hit
                    s0 = max(0, int((ws - 0.15) / chunk_s))
                    # Whisper's word end is often early: the wake word's own tail must not count as the command
                    e0 = min(len(seg["audio"]), int((we + 0.2) / chunk_s) + 1)
                    probs_after = seg["probs"][e0:]
                    trailing = 0
                    for q in reversed(probs_after):
                        if q >= off:
                            break
                        trailing += 1
                    # the command starts at the wake word: whatever was said before it stays here
                    cmd = {"audio": seg["audio"][s0:], "speech": sum(q >= on for q in probs_after) >= 6,
                           "sil": trailing * chunk_s, "since": now, "t0": now,
                           "wake_end": round(max(0.0, we - s0 * chunk_s), 2)}
                    emit({"ev": "wake", "word": hit, "at": round(ws, 2)})
                    self.set_state("awake")
                    seg, sil_run = None, 0
                    continue
            if ended:
                seg, sil_run = None, 0  # an utterance without the wake word: forgotten here
            elif seg_len > 12:  # a long talk: keep only the last 4 s (enough for the next windows)
                drop = len(seg["audio"]) - int(4 / chunk_s)
                seg["audio"], seg["probs"] = seg["audio"][drop:], seg["probs"][drop:]
                seg["offset"] += drop
                seg["checked"] = max(0.0, seg["checked"] - drop * chunk_s)

    def _cmd_timeout(self, cmd, now, wait_cmd):
        limit = float(self.follow["wait"]) if cmd.get("follow") and self.follow else wait_cmd
        if not cmd["speech"] and now - cmd["t0"] > limit:
            follow = cmd.get("follow")
            self.follow = None
            emit({"ev": "timeout", "follow": bool(follow)})
            self.set_state("listening")
            return True
        return False

    def _kws(self, seg, wake_words, tol, start_only):
        a = np.concatenate(seg["audio"])
        win = int(3.0 * SR)
        off = max(0, len(a) - win)
        w = a[off:]
        t = time.time()
        segs, _ = self.kws.transcribe(w, language="en", beam_size=1, best_of=1, temperature=0.0,
                                      word_timestamps=True, condition_on_previous_text=False,
                                      initial_prompt=self.cfg.get("kws_prompt", "Friday."), vad_filter=False,
                                      without_timestamps=False)
        words = [(x.word, x.start, x.end) for s in segs for x in (s.words or [])]
        took = time.time() - t
        hit = find_wake(words, wake_words, tol, start_only, at_segment_start=(off == 0 and seg["offset"] == 0))
        if self.cfg.get("debug"):
            log(f"kws {took:.2f}s {len(w) / SR:.1f}s: {' '.join(x[0].strip() for x in words)[:120]} -> {hit}")
        if not hit:
            return None
        return hit[0] + off / SR, hit[1] + off / SR

    def _finish(self, cmd):
        audio = np.concatenate(cmd["audio"])
        # trailing silence off (keep 0.2 s)
        cut = int(max(0.0, cmd["sil"] - 0.2) * SR)
        if cut:
            audio = audio[:-cut] if cut < len(audio) else audio
        follow = bool(cmd.get("follow"))
        self.follow = None
        emit({"ev": "command", "pcm": b64pcm(audio), "seconds": round(len(audio) / SR, 2), "follow": follow,
              "wake_end": cmd.get("wake_end")})
        self.set_state("captured")


# ---- STT / TTS / playback -------------------------------------------------------------------

def stt(req):
    x = unpcm(req["pcm"])
    m = whisper(req.get("model") or "small", req.get("device") or "cpu", req.get("compute") or "",
                req.get("threads") or 4)
    t = time.time()
    lang = req.get("language") or "auto"
    allowed = req.get("languages") or ["tr", "en"]
    probs = {}
    if lang == "auto":
        try:
            _l, _p, allp = m.detect_language(x)
            probs = {k: round(v, 3) for k, v in allp if k in allowed}
            lang = max(probs, key=probs.get) if probs else (_l if _l in allowed else allowed[0])
        except Exception as e:  # older faster-whisper: let transcribe detect
            log(f"dil tespiti: {e}")
            lang = None
    segs, info = m.transcribe(x, language=lang, beam_size=int(req.get("beam", 5)), vad_filter=False,
                              condition_on_previous_text=False, initial_prompt=req.get("prompt") or None,
                              temperature=0.0)
    text = " ".join(s.text.strip() for s in segs).strip()
    return {"text": text, "language": lang or info.language, "probs": probs, "seconds": round(time.time() - t, 2),
            "audio_seconds": round(len(x) / SR, 2), "model": req.get("model") or "small"}


def tts(req):
    from piper.config import SynthesisConfig
    v = piper_voice(req["voice"])
    t = time.time()
    syn = SynthesisConfig(length_scale=float(req.get("length_scale") or 1.0) or None)
    parts = [c.audio_float_array for c in v.synthesize(req["text"], syn_config=syn)]
    x = np.concatenate(parts) if parts else np.zeros(1, np.float32)
    sr = v.config.sample_rate
    return {"wav": base64.b64encode(wav_bytes(x, sr)).decode(), "sr": sr, "seconds": round(time.time() - t, 2),
            "audio_seconds": round(len(x) / sr, 2)}


_play_lock = threading.Lock()
_play_stop = threading.Event()


def play(req):
    """Plays WAV bytes on this PC's output device (default or req["device"]). Returns when done or stopped."""
    x, sr = read_wav(base64.b64decode(req["wav"]))
    gain = float(req.get("volume", 100)) / 100
    x = np.clip(x * gain, -1, 1)
    if req.get("dry"):  # tests: no sound
        time.sleep(min(len(x) / sr, 0.05))
        return {"played": False, "seconds": round(len(x) / sr, 2)}
    import pyaudiowpatch as pa
    import soxr
    _play_stop.clear()
    with _play_lock:
        p = pa.PyAudio()
        try:
            w = p.get_host_api_info_by_type(pa.paWASAPI)
            dev, want = None, req.get("device") or ""
            for i in range(p.get_device_count()):
                d = p.get_device_info_by_index(i)
                if d["hostApi"] == w["index"] and d["maxOutputChannels"] and not d.get("isLoopbackDevice"):
                    if (want and d["name"] == want) or (not want and i == w["defaultOutputDevice"]):
                        dev = d
                        break
            if dev is None:
                raise RuntimeError(f"Ses çıkışı bulunamadı: {want or 'varsayılan'}")
            rate, ch = int(dev["defaultSampleRate"]), int(dev["maxOutputChannels"])
            y = soxr.resample(x, sr, rate).astype(np.float32) if sr != rate else x
            y = np.repeat(y[:, None], ch, axis=1)
            data = (y * 32767).astype("<i2").tobytes()
            s = p.open(format=pa.paInt16, channels=ch, rate=rate, output=True, output_device_index=dev["index"])
            step = rate // 20 * ch * 2
            for i in range(0, len(data), step):
                if _play_stop.is_set():
                    break
                s.write(data[i:i + step])
            s.stop_stream()
            s.close()
        finally:
            p.terminate()
    return {"played": True, "seconds": round(len(x) / sr, 2), "stopped": _play_stop.is_set()}


def beep(kind="wake"):
    """A short two-tone earcon as WAV (wake: rising, done/cancel: falling)."""
    sr = 22050
    tones = {"wake": (660, 990), "cancel": (660, 440), "ok": (880, 880)}[kind]
    parts = []
    for f in tones:
        t = np.arange(int(sr * 0.08)) / sr
        env = np.minimum(1, np.minimum(t, t[::-1]) / 0.01)
        parts.append(0.25 * np.sin(2 * np.pi * f * t) * env)
        parts.append(np.zeros(int(sr * 0.02)))
    return base64.b64encode(wav_bytes(np.concatenate(parts).astype(np.float32), sr)).decode()


def models():
    out = {"whisper": [], "piper": []}
    wd, pd = os.path.join(MODELS, "whisper"), os.path.join(MODELS, "piper")
    if os.path.isdir(wd):
        out["whisper"] = sorted(n for n in os.listdir(wd) if os.path.isfile(os.path.join(wd, n, "model.bin")))
    if os.path.isdir(pd):
        out["piper"] = sorted(n[:-5] for n in os.listdir(pd) if n.endswith(".onnx")
                              and os.path.isfile(os.path.join(pd, n + ".json")))
    out["cuda"] = _cuda_ok()
    out["loaded"] = [list(k) for k in _models]
    return out


PIPER_COMMUNITY = {  # Piper voices from other Hugging Face repositories (rhasspy has no Turkish female voice)
    "tr_TR-ilkiz-medium": {
        "repo": "ilkeraktuna/piper-tts-tr-ilkiz-medium", "rev": "ecf42bcc271974d000542f5868d81bbcf4e4ec0f",
        "stem": "ilkiz", "license": "MIT",
        "sha256": {".onnx": "c8dbe6ea87210f2a4132efd53aaf6d548f187c756ca656dd7a20e8b251dd14c7",
                   ".onnx.json": "f6b72e99f239b180083edb87d70e5eb77fdede8a7454ac28d29eb996fdd8fa57"}},
}

WHISPER_REPOS = {  # faster-whisper's own names -> CTranslate2 conversions on Hugging Face (the ones it downloads)
    "tiny.en": "Systran/faster-whisper-tiny.en", "base.en": "Systran/faster-whisper-base.en",
    "tiny": "Systran/faster-whisper-tiny", "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small", "medium": "Systran/faster-whisper-medium",
    "large-v3": "Systran/faster-whisper-large-v3", "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}


def download(req):
    """Downloads a model from its official Hugging Face repository into the models folder."""
    kind, name = req["kind"], req["name"]
    if kind == "whisper":
        if name not in WHISPER_REPOS:
            raise ValueError(f"Bilinmeyen Whisper modeli: {name}")
        from huggingface_hub import snapshot_download
        dest = os.path.join(MODELS, "whisper", name)
        snapshot_download(WHISPER_REPOS[name], local_dir=dest,
                          allow_patterns=["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json",
                                          "vocabulary.*"])
        return {"path": dest}
    if kind == "piper":
        if not re.fullmatch(r"[a-z]{2}_[A-Z]{2}-[\w]+-(x_low|low|medium|high)", name):
            raise ValueError(f"Geçersiz Piper ses adı: {name}")
        import hashlib
        import urllib.request
        os.makedirs(os.path.join(MODELS, "piper"), exist_ok=True)
        extra = PIPER_COMMUNITY.get(name)
        if extra:  # a voice outside rhasspy/piper-voices: a pinned revision, checked against its sha256
            base = f"https://huggingface.co/{extra['repo']}/resolve/{extra['rev']}/{extra['stem']}"
        else:
            lang, rest = name.split("-", 1)
            voice, quality = rest.rsplit("-", 1)
            base = (f"https://huggingface.co/rhasspy/piper-voices/resolve/main/{lang.split('_')[0]}/{lang}/{voice}/"
                    f"{quality}/{name}")
        for ext in (".onnx.json", ".onnx"):
            dest = os.path.join(MODELS, "piper", name + ext)
            urllib.request.urlretrieve(base + ext, dest + ".part")
            if extra:
                h = hashlib.sha256()
                with open(dest + ".part", "rb") as f:
                    for block in iter(lambda: f.read(1 << 20), b""):
                        h.update(block)
                if h.hexdigest() != extra["sha256"][ext]:
                    os.remove(dest + ".part")
                    raise RuntimeError(f"{name}{ext}: sha256 tutmadı (bozuk ya da değişmiş dosya), silindi")
            os.replace(dest + ".part", dest)
        return {"path": os.path.join(MODELS, "piper", name + ".onnx")}
    raise ValueError(f"Bilinmeyen model türü: {kind}")


# ---- overlay ------------------------------------------------------------------------------------

class Overlay:
    """A small always-on-top label in the screen corner while Friday listens (tkinter, its own thread)."""
    COLORS = {"listening": "#2e7d32", "awake": "#1565c0", "follow": "#1565c0", "captured": "#6a1b9a",
              "thinking": "#6a1b9a", "speaking": "#ef6c00", "error": "#c62828"}
    TEXT = {"listening": "Friday dinliyor", "awake": "Friday: seni dinliyorum", "follow": "Friday: cevabını bekliyor",
            "captured": "Friday: anlıyor…", "thinking": "Friday düşünüyor…", "speaking": "Friday konuşuyor",
            "error": "Friday: hata"}

    def __init__(self):
        self.q = queue.Queue()
        threading.Thread(target=self._run, daemon=True, name="friday-overlay").start()

    def show(self, state):
        self.q.put(state)

    def close(self):
        self.q.put(None)

    def _run(self):
        import gc
        try:
            self._ui()
        except Exception as e:
            log(f"ekran göstergesi açılamadı: {e}")
        # Tcl objects must die in the thread that made them: collect the window's reference cycles here
        gc.collect()

    def _ui(self):
        import tkinter as tk
        root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.88)
        lbl = tk.Label(root, text="", fg="white", font=("Segoe UI", 10, "bold"), padx=12, pady=5)
        lbl.pack()

        def place():
            root.update_idletasks()
            w, h = root.winfo_reqwidth(), root.winfo_reqheight()
            root.geometry(f"+{root.winfo_screenwidth() - w - 16}+{root.winfo_screenheight() - h - 64}")

        def poll():
            try:
                while True:
                    s = self.q.get_nowait()
                    if s is None:
                        root.destroy()
                        return
                    color = self.COLORS.get(s, "#2e7d32")
                    lbl.config(text="● " + self.TEXT.get(s, "Friday dinliyor"), bg=color)
                    root.config(bg=color)
                    place()
            except queue.Empty:
                pass
            root.after(150, poll)
        root.after(0, poll)
        root.mainloop()


# ---- main ---------------------------------------------------------------------------------------

listener = None
overlay = None


def handle(req):
    global listener, overlay
    op = req["op"]
    if op == "ping":
        return {"pid": os.getpid(), "models": MODELS}
    if op == "models":
        return models()
    if op == "listen_start":
        if listener:
            listener.stop()
        listener = Listener(req.get("cfg") or {})
        listener.start()
        if (req.get("cfg") or {}).get("overlay"):
            overlay = overlay or Overlay()
            overlay.show("listening")
        return {"mic": getattr(listener, "mic_name", None) or "(enjekte)"}
    if op == "listen_stop":
        if listener:
            listener.stop()
            listener = None
        if overlay:
            overlay.close()
            overlay = None
        unload_idle(0)
        return {"stopped": True}
    if op == "pause":
        if listener:
            listener.paused = bool(req.get("on"))
            if not listener.paused:
                listener.vad.reset()
                listener.set_state("listening")
        return {}
    if op == "follow":
        if listener:
            listener.follow = {"wait": float(req.get("wait", 8))}
            listener.paused = False
            listener.vad.reset()
        return {}
    if op == "show":
        if overlay:
            overlay.show(req.get("state"))
        return {}
    if op == "inject":
        if not listener:
            raise RuntimeError("dinleyici kapalı")
        x, sr = read_wav(base64.b64decode(req["wav"]))
        listener.feed(to16k(x, sr), bool(req.get("realtime")))
        return {"seconds": round(len(x) / sr, 2)}
    if op == "stt":
        return stt(req)
    if op == "tts":
        return tts(req)
    if op == "play":
        return play(req)
    if op == "beep":
        return play({"wav": beep(req.get("kind", "wake")), "device": req.get("device"),
                     "volume": req.get("volume", 100), "dry": req.get("dry")})
    if op == "play_stop":
        _play_stop.set()
        return {}
    if op == "download":
        return download(req)
    if op == "unload":
        keep = []
        if listener:
            keep.append(("whisper", listener.cfg.get("kws_model") or "tiny.en", "cpu", "int8"))
        unload_idle(float(req.get("idle", 0)), keep)
        return {}
    raise ValueError(f"bilinmeyen işlem: {op}")


def serve(req):
    try:
        emit({"id": req.get("id"), "ok": True, "result": handle(req)})
    except Exception as e:
        emit({"id": req.get("id"), "ok": False, "error": str(e) or e.__class__.__name__,
              "trace": traceback.format_exc()[-1500:]})


SLOW = {"stt", "tts", "play", "beep", "download", "listen_start", "inject"}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    emit({"ev": "ready", "pid": os.getpid()})
    # one lane per kind: speech-to-text never waits behind a long playback, and the reader stays free
    lanes = {}
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if req.get("op") in SLOW:
            lane = req["op"] if req["op"] != "beep" else "play"
            if lane not in lanes:
                lanes[lane] = queue.Queue()

                def work(q=lanes[lane]):
                    while True:
                        serve(q.get())
                threading.Thread(target=work, daemon=True, name=f"friday-{lane}").start()
            lanes[lane].put(req)
        else:
            serve(req)
    if listener:
        listener.stop()


if __name__ == "__main__":
    main()
