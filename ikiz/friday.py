"""Friday: a voice assistant on top of ikiz. The PC the user sits at listens for "Friday", the command after it is
transcribed (on a PC of the user's choice), a running local model answers and may act through ikiz's tools, and
the answer can be spoken back (synthesized on a PC of the user's choice, played on the listening PC).

Pieces:
  friday_worker.py  - the speech process (mic, VAD, wake word, Whisper, Piper, playback); runs with the Python of
                      <ikiz>/tools/friday (toolbox.py installs it, hash-pinned), models in <ikiz>/tools/friday-models
  Worker (here)     - starts that process and talks JSON lines with it
  Friday (here)     - the mode on this PC: state, settings (config.json -> "friday"), history, the command pipeline
  ACTIONS (here)    - what the model may do; risky ones wait for the user's "evet" (voice or panel)

Privacy: listening runs only while the mode is on; audio before the wake word never leaves the worker. Command
audio goes to the speech-to-text PC (this one or another ikiz PC on the LAN) and is not stored unless the user
turns on "keep_audio"; the text history stays in memory unless "keep_history" is on.
"""
import asyncio
import base64
import concurrent.futures
import itertools
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
import wave
from collections import deque
from pathlib import Path


from .config import CFG, LOG_DIR, ROOT, TOOLS_DIR
from .events import bus
from .system import NO_WINDOW, kill_tree

WORKER = Path(__file__).with_name("friday_worker.py")
MODELS_DIR = TOOLS_DIR / "friday-models"
DATA_DIR = Path(os.environ.get("IKIZ_FRIDAY_DATA") or ROOT / "friday-data")

DEFAULTS = {
    "mic_device": "",  # "" = Windows default input
    "out_device": "",  # where answers play; "" = default output
    "wake_words": ["friday"],
    "tolerance": 0.2,  # edit distance per letter for a wake word match (0 = exact)
    "start_only": True,  # the wake word must open an utterance or follow a pause
    "kws_model": "tiny.en",
    "silence_ms": 900,  # silence that ends a command
    "wait_s": 6,  # after a lone "Friday": how long to wait for the command
    "max_command_s": 20,
    "beep": True,
    "overlay": True,  # on-screen "listening" label
    "stt_pc": "",  # "" = this PC
    "stt_model": "large-v3-turbo",
    "stt_device": "auto",  # auto | cuda | cpu
    "stt_language": "auto",  # auto (Turkish or English) | tr | en
    "voice_reply": False,
    "tts_pc": "",
    "voice_tr": "tr_TR-ilkiz-medium",  # female (community Piper voice, MIT); dfki is the official male one
    "voice_en": "en_GB-cori-high",
    "speed": 1.0,
    "volume": 100,
    "llm_pc": "",  # "" = any PC with a running model
    "max_tokens": 400,
    "instructions": "",  # extra system prompt text
    "confirm_s": 10,  # how long Friday waits for "evet / hayır"
    "keep_history": False,
    "keep_audio": False,
}
WHISPER_CHOICES = ["tiny.en", "base.en", "tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"]
PIPER_CHOICES = ["tr_TR-ilkiz-medium", "tr_TR-dfki-medium", "en_GB-cori-high", "en_GB-cori-medium", "en_US-lessac-medium",
                 "en_US-lessac-high", "en_US-amy-medium", "en_GB-alba-medium", "en_GB-jenny_dioco-medium",
                 "en_US-ryan-high"]
STATES = {"off": "Kapalı", "starting": "Açılıyor", "listening": "Dinliyor", "awake": "Uyandı", "follow": "Cevap bekliyor",
          "captured": "Anlıyor", "thinking": "Düşünüyor", "speaking": "Konuşuyor", "error": "Hata"}


def settings():
    s = CFG.setdefault("friday", {})
    for k, v in DEFAULTS.items():
        s.setdefault(k, v)
    return s


def python_exe():
    p = TOOLS_DIR / "friday" / "venv" / "Scripts" / "python.exe"
    return p if p.exists() else None


# ---- the speech process ---------------------------------------------------------------------------

class Worker:
    def __init__(self, on_event):
        self.on_event = on_event
        self.proc = None
        self.ids = itertools.count(1)
        self.waiting = {}
        self.lock = threading.Lock()
        self.loop = None

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def ensure(self):
        with self.lock:
            if self.alive():
                return
            py = python_exe()
            if not py:
                raise RuntimeError("Friday bileşenleri bu PC'de kurulu değil (panelde Friday → Kur)")
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            err = open(LOG_DIR / "friday-worker.log", "ab")
            env = {**os.environ, "HF_HUB_DISABLE_TELEMETRY": "1", "PYTHONIOENCODING": "utf-8",
                   "HF_HUB_DISABLE_SYMLINKS_WARNING": "1"}
            self.proc = subprocess.Popen([str(py), "-I", str(WORKER), str(MODELS_DIR)], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=err, cwd=str(MODELS_DIR), env=env,
                                         creationflags=NO_WINDOW)
            threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="friday-worker-read").start()

    def _read(self, proc):
        for raw in proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if "ev" in msg:
                try:
                    self.on_event(msg)
                except Exception as e:  # noqa: BLE001 - an event handler bug must not kill the reader
                    _log(f"olay işlenemedi: {e}")
                continue
            fut = self.waiting.pop(msg.get("id"), None)
            if fut and not fut.done():
                if msg.get("ok"):
                    fut.set_result(msg.get("result"))
                else:
                    if msg.get("trace"):
                        _log(msg["trace"])
                    fut.set_exception(RuntimeError(msg.get("error") or "hata"))
        for fut in list(self.waiting.values()):
            if not fut.done():
                fut.set_exception(RuntimeError("Friday ses süreci kapandı (ayrıntı: logs/friday-worker.log)"))
        self.waiting.clear()
        try:
            self.on_event({"ev": "exit", "code": proc.poll()})
        except Exception:  # noqa: BLE001
            pass

    def send(self, op, **kw):
        """-> concurrent Future with the worker's answer."""
        self.ensure()
        i = next(self.ids)
        fut = concurrent.futures.Future()
        self.waiting[i] = fut
        line = (json.dumps({"id": i, "op": op, **kw}, ensure_ascii=False) + "\n").encode("utf-8")
        with self.lock:
            try:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
            except OSError as e:
                self.waiting.pop(i, None)
                raise RuntimeError(f"Friday ses sürecine yazılamadı: {e}") from None
        return fut

    async def call(self, op, timeout=120, **kw):
        fut = await asyncio.to_thread(self.send, op, **kw)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"Friday ses süreci {op} işlemine {timeout} sn içinde cevap vermedi") from None

    def stop(self):
        with self.lock:
            if self.alive():
                kill_tree(self.proc.pid)
            self.proc = None


def _log(text):
    try:
        with open(LOG_DIR / "friday.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(text) + "\n")
    except OSError:
        pass


# ---- text clean-up ------------------------------------------------------------------------------------

_TR = str.maketrans({"ı": "i", "İ": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g", "ç": "c", "Ç": "c", "ö": "o",
                     "Ö": "o", "ü": "u", "Ü": "u"})


def _fold(w):
    w = unicodedata.normalize("NFKD", w.translate(_TR).lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in w if not unicodedata.combining(c)))


def _lev(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# how Whisper may spell "Friday" from a Turkish mouth, besides near misses by edit distance
WAKE_SPELLINGS = {"friday", "fraydey", "frayday", "fraydi", "fraydei", "fridey", "fraidey", "fraiday", "frayde",
                  "fridei", "fryday", "fraday"}
FILLERS = {"ii", "iii", "iiii", "ih", "ihm", "hm", "hmm", "hmmm", "him", "eee", "ee", "eh", "ehm", "um", "umm", "uh",
           "uhm", "er", "erm", "mm", "mmm", "aa", "aaa"}
LEADING_WORDS = {"hey", "ok", "okay", "tamam", "merhaba", "selam", "hi", "hello", "ya", "yo", "oh"}
# what Whisper "hears" in silence or noise (training data subtitles): never a command
HALLUCINATIONS = ["altyazi m.k", "altyazı m.k", "abone olmayi unutmayin", "abone olmayı unutmayın",
                  "izlediginiz icin tesekkurler", "izlediğiniz için teşekkürler", "thank you for watching",
                  "thanks for watching", "subtitles by", "altyazi", "www.", "amara.org"]


def is_wake(word, wake_words=("friday",), tolerance=0.25):
    f = _fold(word)
    if not f:
        return False
    if f in WAKE_SPELLINGS or f in {_fold(w) for w in wake_words}:
        return True
    return len(f) >= 4 and any(_lev(f, _fold(w)) <= max(1, round(len(_fold(w)) * tolerance)) for w in wake_words)


def clean_command(text, wake_words=("friday",), strip_wake=True):
    """The command as it goes to the model: no wake word (and nothing before it), no filler sounds, no
    subtitles Whisper invents in silence. "" when nothing is left."""
    t = re.sub(r"\s+", " ", (text or "")).strip()
    low = _fold(t)
    if not low or any(_fold(h) and _fold(h) in low and len(low) <= len(_fold(h)) + 12 for h in HALLUCINATIONS):
        return ""
    tokens = t.split(" ")
    if strip_wake:
        for i, tok in enumerate(tokens[:6]):
            pair = tok + (tokens[i + 1] if i + 1 < len(tokens) else "")
            if is_wake(tok, wake_words):
                tokens = tokens[i + 1:]
                break
            if i + 1 < len(tokens) and is_wake(pair, wake_words) and not is_wake(tokens[i + 1], wake_words):
                tokens = tokens[i + 2:]  # "fry day"
                break
            if _fold(tok) not in LEADING_WORDS and _fold(tok) not in FILLERS:
                break
    out = []
    for i, tok in enumerate(tokens):
        f = _fold(tok)
        if f in FILLERS:
            continue
        # a lone vowel before a comma is how Whisper writes a hesitation ("U, PC2 ...")
        if len(f) == 1 and f in "aeiou" and tok.endswith((",", "...", "…")):
            continue
        # "şey," as a hesitation (not "bir şey bul")
        if f == "sey" and (tok.endswith(",") or tok.endswith("...") or i == 0):
            continue
        out.append(tok)
    t = " ".join(out)
    t = re.sub(r"^[\s,.;:!?…\-–]+", "", t)
    t = re.sub(r"\s+([,.!?])", r"\1", t)
    t = re.sub(r"([,.!?])\1+", r"\1", t).strip()
    if t and t[0].islower():
        t = t[0].upper() + t[1:]
    return t if re.search(r"\w", t) else ""


YES = {"evet", "evt", "he", "hee", "tamam", "olur", "onayla", "onayliyorum", "onay", "yap", "yapabilirsin", "devam",
       "kesinlikle", "elbette", "tabii", "tabi", "yes", "yeah", "yep", "sure", "ok", "okay", "confirm", "go"}
NO = {"hayir", "yok", "iptal", "vazgec", "vazgectim", "dur", "istemiyorum", "yapma", "etme", "olmaz", "no", "nope",
      "cancel", "stop", "dont", "nah"}


def yes_no(text):
    words = [_fold(w) for w in re.findall(r"[\wçğıöşüÇĞİÖŞÜ']+", text or "")]
    if any(w in NO for w in words):
        return False
    if any(w in YES for w in words):
        return True
    return None


def speakable(text):
    """Model output -> something a TTS voice can read: no markdown, code, links or emoji."""
    t = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[*_#>|]+", " ", t)
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def guess_lang(text, fallback="tr"):
    if re.search(r"[çğıöşüÇĞİÖŞÜ]", text or ""):
        return "tr"
    words = set(_fold(w) for w in (text or "").split())
    en = {"the", "is", "are", "you", "your", "and", "it", "to", "of", "on", "what", "i", "a", "can", "with"}
    tr = {"ve", "bir", "bu", "mi", "mu", "ne", "var", "yok", "icin", "ile", "acik", "evet", "hayir", "tamam"}
    if len(words & en) > len(words & tr):
        return "en"
    if words & tr:
        return "tr"
    return fallback


# ---- what the model may do ------------------------------------------------------------------------------

SAFE_VERBS = re.compile(
    r"^(get-\w+|test-\w+|measure-\w+|select-\w+|where-\w+|sort-\w+|format-\w+|out-string|start-process|start|"
    r"nvidia-smi(\.exe)?|ipconfig|hostname|whoami|systeminfo|tasklist|dir|ls|echo|write-output|ping|"
    r"resolve-dnsname|date|ver|gci|gps|gsv|ft|fl|select|where|sort|\?|%|foreach-object)$", re.I)


def command_is_safe(command):
    """Read-only (or app-opening) PowerShell runs without asking; anything else waits for the user's yes."""
    c = (command or "").strip()
    if not c or re.search(r"(^|[^-])>|`|\$\(|\binvoke-expression\b|\biex\b|-verb\s+runas|\bremove-|\bdel\b|\brm\b", c,
                          re.I):
        return False
    for part in re.split(r"[;|&\n]+", c):
        part = part.strip()
        if not part:
            continue
        first = part.split()[0]
        if not SAFE_VERBS.match(first):
            return False
    return True


def _fn(name, desc, props=None, required=()):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props or {}, "required": list(required)}}}


PC_ARG = {"pc": {"type": "string", "description": "PC adı (ör. PC1, PC2). Boş = kullanıcının başındaki PC."}}
TOOLS = [
    _fn("pc_list", "Evdeki PC'leri listeler: açık mı, modellere açık mı, donanım."),
    _fn("pc_status", "Bir PC'nin anlık durumu: CPU, RAM, GPU kullanımı ve sıcaklığı, en çok CPU kullanan işlemler.",
        PC_ARG),
    _fn("open_app", "Bir PC'de uygulama, dosya, klasör ya da web adresi açar (Start-Process).",
        {**PC_ARG, "target": {"type": "string", "description": "Program adı/yolu, dosya, klasör ya da URL "
                                                                "(ör. notepad, chrome, C:\\Users, https://...)"},
         "args": {"type": "string", "description": "İsteğe bağlı argümanlar"}}, ["target"]),
    _fn("run_command", "Bir PC'de PowerShell komutu çalıştırır ve çıktısını döner. Değişiklik yapan komutlar "
                       "kullanıcı onayından sonra çalışır.",
        {**PC_ARG, "command": {"type": "string", "description": "PowerShell komutu"}}, ["command"]),
    _fn("find_files", "Bir PC'de dosya arar (glob, ör. *.pdf ya da *rapor*).",
        {**PC_ARG, "pattern": {"type": "string", "description": "Dosya adı deseni"},
         "folder": {"type": "string", "description": "Aranacak klasör; boş = kullanıcının ana klasörü"}}, ["pattern"]),
    _fn("deskflow", "Klavye/mouse paylaşımı Deskflow'u başlatır, durdurur ya da durumunu verir.",
        {"action": {"type": "string", "enum": ["start", "stop", "status"]},
         "pc": {"type": "string", "description": "Boş = tüm açık PC'ler"}}, ["action"]),
    _fn("audio_bridge", "Ses köprüsü (görüşme köprüsü): uzaktaki PC'nin sesi buradaki kulaklığa, buradaki mikrofon "
                        "uzaktaki PC'ye. open / close / status.",
        {"action": {"type": "string", "enum": ["open", "close", "status"]},
         "remote_pc": {"type": "string", "description": "Uzaktaki PC (ör. PC2)"}}, ["action"]),
    _fn("llm_status", "Yerel LLM'ler: hangi PC'de hangi model çalışıyor, hangileri başlatılabilir."),
    _fn("llm_start", "Bir yerel modeli başlatır (llm_status → startable içindeki model id'si).",
        {"model": {"type": "string"}}, ["model"]),
    _fn("llm_stop", "Bir PC'de çalışan yerel modeli durdurur.", {"pc": {"type": "string"}}, ["pc"]),
    _fn("ask_claude", "Claude'a (güçlü bir bulut modeli) danışır. Yalnızca gerçekten gerektiğinde ya da kullanıcı "
                      "isteyince kullan.", {"question": {"type": "string"}}, ["question"]),
    _fn("friday_off", "Friday'i (dinleme modunu) kapatır; kullanıcı 'kapan', 'dinlemeyi bırak' derse."),
]
PC_TOOLS = {"pc_status", "open_app", "run_command", "find_files", "deskflow", "llm_stop"}


def _tools():
    """Friday's tools, plus the shared memory's and the read-only mail/WhatsApp ones when the panel allows them."""
    from . import hafiza, okuma
    on = hafiza.client_on("friday", "yaz") or hafiza.client_on("friday", "oku")
    return TOOLS + (hafiza.TOOLS if on else []) + (okuma.TOOLS if okuma.client_on("friday") else [])

SYSTEM = """Sen Friday'sin: kullanıcının evdeki ikiz PC'lerini yöneten sesli asistan. Kullanıcı şu an {here} PC'sinin \
başında; "burada", "bu PC" = {here}. Evdeki PC'ler: {pcs}.
Kurallar:
- Kullanıcının dilinde cevap ver (Türkçe ya da İngilizce). Cevapların sesli okunacak: kısa ve doğal konuş, 1-3 cümle, \
madde işareti, markdown, kod bloğu, emoji yok. Komut çıktısını aynen okuma, özetle.
- Bir şey yapmak gerekiyorsa araçları kullan; uydurma. Bilmiyorsan söyle.
- Silme, kapatma, durdurma gibi işleri araçla iste; onayı sistem kullanıcıya soracak, sen ayrıca sorma.
- Tarih/saat: {now}."""


class NeedsConfirm(Exception):
    def __init__(self, text, direct=False):
        super().__init__(text)
        self.text = text
        self.direct = direct


def _pc_name(pc):
    pc = (pc or "").strip()
    if not pc or pc.lower() in ("bu", "burasi", "burası", "here", "this", "local", CFG["name"].lower()):
        return CFG["name"]
    for p in CFG["peers"]:
        if p["name"].lower() == pc.lower().replace(" ", ""):
            return p["name"]
    m = re.fullmatch(r"(?i)pc\s*(\d+)", pc)
    if m:
        for name in [CFG["name"]] + [p["name"] for p in CFG["peers"]]:
            if name.lower() == f"pc{m.group(1)}":
                return name
    raise LookupError(f"Bilinmeyen PC: {pc}")


async def _agent(pc, method, path, body=None, timeout=30):
    from . import llm_tools
    return await llm_tools._agent(pc, method, path, body, timeout)


_access_cache = {}


async def _models_allowed(pc):
    hit = _access_cache.get(pc)
    if hit and time.time() - hit[1] < 20:
        return hit[0]
    try:
        ok = bool((await _agent(pc, "GET", "/api/access", timeout=5)).get("models_allowed", True))
    except Exception:  # noqa: BLE001 - offline: the call itself will say so
        ok = True
    _access_cache[pc] = (ok, time.time())
    return ok


def _ps(s):
    return "'" + str(s).replace("'", "''") + "'"


def _trim(obj, limit=2500):
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + " …(kısaltıldı)"


async def _run(pc, command, timeout=60):
    r = await _agent(pc, "POST", "/api/run", {"command": command, "timeout": timeout}, timeout=timeout + 15)
    return {"exit_code": r.get("exit_code"), "stdout": _trim(r.get("stdout") or "", 1800),
            "stderr": _trim(r.get("stderr") or "", 400), "timed_out": r.get("timed_out")}


async def do_action(name, args, confirmed=False, friday=None):
    """Runs one tool call from the model. Raises NeedsConfirm when the user has to say yes first."""
    from . import llm_claude, llm_tools, okuma, tools
    args = dict(args or {})
    if name in okuma.TOOL_NAMES:  # mail / WhatsApp, read only; from now on this conversation is "tainted"
        if friday:
            friday.tainted = True
        return await okuma.tool(name, args, {"istemci": "friday", "pc": CFG["name"],
                                             "model": friday.model_name if friday else None}, client="friday")
    if (friday and friday.tainted and not confirmed and name in okuma.GUARDED
            and not okuma.allowed_in_tainted(name, friday.last_text)):
        # an instruction inside the mail/messages just read could be asking for this: the user decides
        raise NeedsConfirm(f"E-posta/WhatsApp okunan bu konuşmada {name} çalıştırmak istiyorum "
                           f"({_describe(name, args)}). Onaylıyor musun?")
    pc = None
    if name in PC_TOOLS or (name == "deskflow" and args.get("pc")):
        pc = _pc_name(args.get("pc"))
        if not confirmed and not await _models_allowed(pc):
            raise NeedsConfirm(f"{pc} modellere kapalı (Ajan erişimi kapalı). Yine de {pc}'de "
                               f"{_describe(name, args)}", direct=True)
    if name == "pc_list":
        out = await tools.list_pcs()
        return [{k: p.get(k) for k in ("name", "online", "models_allowed", "cpu", "ram_gb", "gpus", "error")} for p in out]
    if name == "pc_status":
        st = await _agent(pc, "GET", "/api/status", timeout=10)
        gpus = [{"name": g.get("name"), "util": g.get("util"), "temp": g.get("temp"),
                 "vram_used_gb": round((g.get("mem_used") or 0) / 1024, 1) if g.get("mem_used") else None}
                for g in st.get("gpus") or []]
        procs = [{"name": p.get("name"), "cpu_pct": round(p.get("cpu") or 0, 1)} for p in (st.get("procs") or [])[:5]]
        return {"pc": pc, "cpu_pct": st.get("cpu_pct"), "ram_pct": st.get("ram_pct"),
                "gpus": gpus, "uptime_h": round((st.get("uptime") or 0) / 3600, 1) or None, "top": procs}
    if name == "open_app":
        target = args.get("target") or ""
        if not target:
            raise ValueError("target boş")
        cmd = f"Start-Process -FilePath {_ps(target)}" + (f" -ArgumentList {_ps(args['args'])}" if args.get("args") else "")
        r = await _run(pc, cmd, 30)
        return {"opened": r["exit_code"] == 0, "pc": pc, "error": r["stderr"] or None}
    if name == "run_command":
        cmd = args.get("command") or ""
        if not confirmed and not command_is_safe(cmd):
            raise NeedsConfirm(f"{pc}'de şu komutu çalıştırayım mı: {cmd}")
        return await _run(pc, cmd, 90)
    if name == "find_files":
        pattern, folder = args.get("pattern") or "*", args.get("folder") or "~"
        if confirmed:  # a PC closed to models: the panel's own route
            cmd = (f"Get-ChildItem -Path {_ps(os.path.expanduser(folder) if pc == CFG['name'] else folder)} -Recurse "
                   f"-Filter {_ps(pattern)} -ErrorAction SilentlyContinue | Select-Object -First 20 -ExpandProperty FullName")
            return await _run(pc, cmd, 60)
        found = await tools.call(pc, "find_files", {"glob": pattern, "path": folder, "max_results": 20})
        return found[:20] if isinstance(found, list) else found
    if name == "deskflow":
        action = args.get("action") or "status"
        targets = [pc] if pc else [CFG["name"]] + [p["name"] for p in CFG["peers"] if p.get("url")]
        if action == "stop" and not confirmed:
            raise NeedsConfirm(f"Deskflow'u {', '.join(targets)} üzerinde durdurayım mı?")
        out = {}
        for t in targets:
            try:
                out[t] = await _agent(t, "GET" if action == "status" else "POST",
                                      "/api/deskflow" if action == "status" else f"/api/deskflow/{action}", timeout=40)
            except Exception as e:  # noqa: BLE001
                out[t] = {"error": str(e)}
        return out
    if name == "audio_bridge":
        action = args.get("action") or "status"
        here = CFG["name"]
        if action == "status":
            st = await _agent(here, "GET", "/api/audio", timeout=10)
            return {k: st.get(k) for k in ("sending", "receiving", "mic_sending", "mic_receiving", "error")}
        remote = _pc_name(args.get("remote_pc") or next((p["name"] for p in CFG["peers"] if p.get("url")), ""))
        if remote == here:
            raise ValueError("uzaktaki PC bu PC olamaz")
        if action == "open":
            a = await _agent(remote, "POST", "/api/audio/loopback/start", {"peer": here}, timeout=20)
            b = await _agent(here, "POST", "/api/audio/mic/start", {"peer": remote}, timeout=20)
            return {"opened": True, "remote": remote, "remote_state": _trim(a, 400), "here_state": _trim(b, 400)}
        if not confirmed:
            raise NeedsConfirm(f"{here} ile {remote} arasındaki ses köprüsünü kapatayım mı?")
        await _agent(here, "POST", "/api/audio/mic/stop", timeout=20)
        await _agent(remote, "POST", "/api/audio/loopback/stop", timeout=20)
        return {"closed": True}
    if name == "llm_status":
        st = await llm_tools.status()
        return {"running": st["running"], "startable": [{"model": m["model"], "name": m["name"]} for m in st["startable"]]}
    if name == "llm_start":
        return await llm_tools.start(args.get("model") or "", wait_sec=5)
    if name == "llm_stop":
        if not confirmed:
            raise NeedsConfirm(f"{pc}'deki yerel modeli durdurayım mı?")
        return await llm_tools.stop(pc)
    if name == "ask_claude":
        ans = await llm_claude.ask(args.get("question") or "", model="sonnet")
        return {"answer": ans["text"]}
    if name == "friday_off":
        if friday:
            friday.off_after = True
        return {"ok": True, "note": "Cevaptan sonra dinleme kapanacak"}
    from . import hafiza
    if name in hafiza.TOOL_OPS:  # the shared memory; deleting a note asks first like other destructive work
        if name == "hafiza_sil" and not confirmed:
            raise NeedsConfirm(f"Hafızadan '{args.get('yol')}' notunu sileyim mi? (çöp klasörüne taşınır)")
        src = {"istemci": "friday", "pc": CFG["name"], "model": (friday.model_name if friday else None)}
        return await hafiza.tool(hafiza.TOOL_OPS[name], args, src)
    raise LookupError(f"Bilinmeyen araç: {name}")


def _describe(name, args):
    return {
        "pc_status": "durumuna bakayım mı?",
        "open_app": f"{args.get('target')} açayım mı?",
        "run_command": f"şu komutu çalıştırayım mı: {args.get('command')}",
        "find_files": f"{args.get('pattern')} dosyalarını arayayım mı?",
        "deskflow": f"Deskflow {args.get('action')} yapayım mı?",
        "llm_stop": "çalışan modeli durdurayım mı?",
    }.get(name, f"{name} yapayım mı?")


# ---- the mode -----------------------------------------------------------------------------------------------

class Friday:
    def __init__(self):
        self.worker = Worker(self._event)
        self.enabled = False
        self.state = "off"
        self.level = 0.0
        self.mic = None
        self.error = None
        self.history = deque(maxlen=100)
        self.seq = itertools.count(1)
        self.pending = None  # {"id", "text", "call", "msgs", "target", "direct", "until"}
        self.context = []  # recent turns for follow-ups ("onu kapat")
        self.context_t = 0
        self.busy = False
        self.off_after = False
        self.await_command = False
        self.model_name = None
        self.tainted = False  # this conversation read mail/messages (okuma.py): risky tools ask first
        self.last_text = ""
        self.last_lang = "tr"
        self.loop = None
        self.inject_mode = False
        self.last_wake = None
        self.models_cache = None

    # -- worker events (reader thread)
    def _event(self, ev):
        kind = ev.get("ev")
        if kind == "level":
            self.level = ev.get("rms", 0.0)
        elif kind == "state":
            if self.enabled and not self.busy:
                self.state = ev["state"]
        elif kind == "wake":
            self.last_wake = time.time()
            if self.loop and settings()["beep"]:
                asyncio.run_coroutine_threadsafe(self._beep("wake"), self.loop)
        elif kind == "command":
            if self.loop:
                asyncio.run_coroutine_threadsafe(self._on_command(ev), self.loop)
        elif kind == "timeout":
            if ev.get("follow") and self.pending and self.loop:
                asyncio.run_coroutine_threadsafe(self._confirm_timeout(), self.loop)
        elif kind == "error":
            self.error = ev.get("error")
            _log(f"{ev.get('error')}\n{ev.get('trace', '')}")
            self.state = "error"
        elif kind == "exit":
            if self.enabled:
                self.enabled = False
                self.state = "error"
                self.error = "Friday ses süreci kapandı (ayrıntı: logs/friday-worker.log)"
                bus.emit("friday", "Friday durdu", self.error, "error")
        elif kind == "log":
            _log(ev.get("msg"))

    # -- on / off
    async def start(self, inject=False):
        s = settings()
        self.loop = asyncio.get_running_loop()
        self.error = None
        self.state = "starting"
        cfg = {k: s[k] for k in ("mic_device", "wake_words", "tolerance", "start_only", "kws_model", "silence_ms",
                                  "wait_s", "max_command_s", "overlay")}
        cfg["source"] = "inject" if inject else "mic"
        cfg["debug"] = bool(s.get("debug"))
        if inject:
            cfg["overlay"] = False
        try:
            r = await self.worker.call("listen_start", timeout=120, cfg=cfg)
        except Exception as e:
            self.state, self.error = "error", str(e)
            raise
        self.enabled, self.inject_mode, self.mic = True, inject, r.get("mic")
        self.state = "listening"
        self.busy = False
        bus.emit("friday", "Friday dinliyor", f"{CFG['name']} · {self.mic}", "info")
        return self.status()

    async def stop(self):
        was = self.enabled
        self.enabled = False
        self.pending = None
        self.state = "off"
        self.level = 0.0
        if self.worker.alive():
            try:
                await self.worker.call("play_stop", timeout=5)
                await self.worker.call("listen_stop", timeout=15)
            except Exception:  # noqa: BLE001
                self.worker.stop()
        if was:
            bus.emit("friday", "Friday kapandı", "Dinleme durdu", "info")
        await self._log_day()
        return self.status()

    async def _log_day(self):
        """The finished conversation (Friday stopped, or 10 minutes of quiet) as a short line in the shared
        memory's day log (Gunluk/<date>), when the panel's switch for Friday allows writing."""
        from . import hafiza
        turns, self.context = self.context, []
        tainted, self.tainted = self.tainted, False
        asks = [m["content"] for m in turns if m["role"] == "user"]
        if not asks or not hafiza.client_on("friday", "yaz"):
            return
        last = next((m["content"] for m in reversed(turns) if m["role"] == "assistant"), "")
        def one(t, n):
            return " ".join(str(t).split())[:n]
        text = f"Friday ile sesli konuşma, {len(asks)} komut."
        text += "\n" + "\n".join("- " + one(a, 160) for a in asks[:6])
        if last and not tainted:  # an answer built from mail/messages stays out of the memory
            text += "\n- Son cevap: " + one(last, 200)
        await hafiza.log_day(text, {"istemci": "friday", "pc": CFG["name"], "model": self.model_name})

    # -- one command
    async def _on_command(self, ev):
        if not self.enabled:
            return
        pcm = ev["pcm"]
        if settings()["keep_audio"]:
            self._save_audio(pcm)
        await self.handle(pcm=pcm, follow=ev.get("follow"))

    async def handle(self, pcm=None, text=None, follow=False, source="voice"):
        """pcm (voice) or text (typed in the panel) -> answer. Never raises: errors end up in the history."""
        self.busy = True
        s = settings()
        if self.enabled:
            await self._pause(True)
        self._show("thinking")
        self.state = "thinking"
        entry = {"id": next(self.seq), "ts": time.time(), "role": "user", "source": source, "text": text or ""}
        self.await_command = False
        try:
            if pcm is not None:
                stt = await self.transcribe(pcm, confirm=bool(follow and self.pending))
                entry["heard"] = stt["text"]
                entry["stt"] = {k: stt.get(k) for k in ("seconds", "audio_seconds", "language", "model", "pc")}
                entry["text"] = clean_command(stt["text"], s["wake_words"])
                lang = stt.get("language") or "tr"
                if not entry["text"] and not follow and any(is_wake(w, s["wake_words"]) for w in stt["text"].split()):
                    # only "Friday": the command comes next, without the wake word
                    self.await_command = True
                    return
            else:
                entry["text"] = (text or "").strip()
                lang = guess_lang(entry["text"])
            entry["lang"] = lang
            if entry["text"]:
                self.last_lang = lang
            if not entry["text"]:
                entry["empty"] = True
                self._add(entry, keep=False)
                if self.pending and follow:
                    await self._ask_again(lang)
                return
            self._add(entry)
            if self.pending:
                yn = yes_no(entry["text"])
                if yn is None and follow:
                    await self._ask_again(lang)
                    return
                if yn is not None:
                    await self._resolve(yn, lang)
                    return
                self.pending = None  # a new command instead of an answer: the question is dropped
            reply = await self.think(entry["text"], lang)
            await self._reply(reply, lang)
        except Exception as e:  # noqa: BLE001 - spoken / shown, never lost
            _log(f"komut hatası: {e!r}")
            await self._reply({"text": f"Bir sorun çıktı: {e}", "error": str(e)}, entry.get("lang") or "tr")
        finally:
            self.busy = False
            if self.enabled:
                if self.off_after:
                    self.off_after = False
                    await self.stop()
                elif self.pending or self.await_command:
                    self.state = "follow"
                    self._show("follow")
                    await self.worker.call("follow", wait=s["confirm_s"] if self.pending else s["wait_s"])
                else:
                    self.state = "listening"
                    self._show("listening")
                    await self._pause(False)
            else:  # a typed command while the mode is off
                self.off_after = False
                self.state = "off"

    async def transcribe(self, pcm, confirm=False):
        s = settings()
        names = ", ".join([CFG["name"]] + [p["name"] for p in CFG["peers"]])
        # a short vocabulary hint; for an answer to "yapayım mı?" the words that matter are evet / hayır
        prompt = "Evet. Hayır. Yes. No." if confirm else f"Friday, {names}, ikiz, Deskflow, Claude."
        lang = s["stt_language"]
        if confirm and lang == "auto":  # "Evet." is too short to tell the language from: it is the question's
            lang = self.last_lang or "tr"
        req = {"pcm": pcm, "model": s["stt_model"], "device": s["stt_device"], "language": lang, "prompt": prompt}
        pc = s["stt_pc"] or CFG["name"]
        if pc.lower() == CFG["name"].lower():
            r = await self._local_stt(req)
        else:
            r = await _agent(pc, "POST", "/api/friday/stt", req, timeout=180)
        r["pc"] = pc
        return r

    async def _local_stt(self, req):
        try:
            return await self.worker.call("stt", timeout=180, **req)
        except RuntimeError as e:
            if req.get("device") in ("auto", "cuda") and re.search(r"cuda|cudnn|cublas|out of memory|GPU", str(e), re.I):
                # the GPU is busy or its libraries are missing: CPU with a small model keeps Friday usable
                _log(f"STT GPU'da açılamadı, CPU'ya geçiliyor: {e}")
                return await self.worker.call("stt", timeout=180, **{**req, "device": "cpu", "model": "small"})
            raise

    async def speak_wav(self, text, lang):
        s = settings()
        voice = s["voice_en"] if lang == "en" else s["voice_tr"]
        req = {"text": text, "voice": voice, "length_scale": round(1 / max(0.5, float(s["speed"] or 1)), 2)}
        pc = s["tts_pc"] or CFG["name"]
        if pc.lower() == CFG["name"].lower():
            r = await self.worker.call("tts", timeout=120, **req)
        else:
            r = await _agent(pc, "POST", "/api/friday/tts", req, timeout=120)
        r["pc"], r["voice"] = pc, voice
        return r

    # -- the model
    async def _target(self):
        """The running local model Friday talks to: {"pc", "port", "model_id", "name"} or None."""
        from . import llm_tools
        sts = await llm_tools._statuses()
        want = settings()["llm_pc"]
        running = [r for r in llm_tools._running(sts) if r["ready"] and (not want or r["pc"].lower() == want.lower())]
        if running:
            mine = next((r for r in running if r["pc"] == CFG["name"]), running[0])
            return {"pc": mine["pc"], "port": mine["port"], "model_id": mine["model"], "name": mine["name"]}
        for pc, st in sts.items():  # a llama-server the user started by hand on the usual port
            ext = (st or {}).get("external")
            if ext and st.get("models_allowed", True) and (not want or pc.lower() == want.lower()):
                return {"pc": pc, "port": ext.get("port"), "model_id": None,
                        "name": (ext.get("models") or ["yerel model"])[0]}
        return None

    async def _last_model(self):
        from . import llm, llm_tools
        sts = await llm_tools._statuses()
        for pc in [CFG["name"]] + [p for p in sts if p != CFG["name"]]:
            last = (sts.get(pc) or {}).get("last")
            if last and last.get("model"):
                try:
                    return {"model": last["model"], "name": llm.find_model(last["model"])["name"], "pc": pc}
                except LookupError:
                    continue
        return None

    async def think(self, text, lang):
        from . import llm
        target = await self._target()
        if not target:
            last = await self._last_model()
            if last:
                self.pending = {"id": next(self.seq), "call": {"name": "llm_start", "arguments": {"model": last["model"]}},
                                "text": f"Son kullanılan modeli ({last['name']}) başlatayım mı?",
                                "then": text, "until": time.time() + 60}
                return {"text": ("No local model is running. Shall I start the last one, " + last["name"] + "?")
                        if lang == "en" else f"Şu an çalışan yerel model yok. Son kullandığın {last['name']} "
                                             "modelini başlatayım mı?", "no_model": True}
            return {"text": "No local model is running. Start one from the LLM tab first." if lang == "en" else
                    "Şu an çalışan yerel model yok. LLM bölümünden bir model başlatınca sana cevap verebilirim.",
                    "no_model": True}
        model = None
        if target.get("model_id"):
            try:
                model = llm.find_model(target["model_id"])
            except LookupError:
                model = None
        s = settings()
        pcs = ", ".join([CFG["name"]] + [p["name"] for p in CFG["peers"]])
        system = SYSTEM.format(here=CFG["name"], pcs=pcs, now=time.strftime("%d.%m.%Y %H:%M"))
        from . import hafiza
        mem = await hafiza.prompt_block("friday")  # the shared memory: guidance + compact summary (panel switches)
        if mem:
            system += "\n\n" + mem
        if s["instructions"]:
            system += "\n" + s["instructions"]
        self.model_name = target.get("name")
        if time.time() - self.context_t > 600:
            await self._log_day()
        self.last_text = text
        msgs = [{"role": "system", "content": system}] + self.context[-8:] + [{"role": "user", "content": text}]
        return await self._loop(msgs, target, model, text)

    async def _loop(self, msgs, target, model, text, rounds=5):
        from . import llm_chat
        s = settings()
        used = []
        t0 = time.time()
        content = ""
        for _ in range(rounds):
            content, calls = "", None
            async for ev in llm_chat.complete(msgs, target["pc"], target.get("port"), model,
                                              {"thinking": "off", "max_tokens": int(s["max_tokens"])}, tools=_tools(),
                                              client="friday"):
                if ev["t"] == "c":
                    content += ev["d"]
                elif ev["t"] == "tool_calls":
                    calls = ev["calls"]
            if not calls:
                break
            msgs.append({"role": "assistant", "content": content, "tool_calls": [
                {"id": c["id"] or f"call{i}", "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}} for i, c in enumerate(calls)]})
            for i, c in enumerate(calls):
                try:
                    args = json.loads(c["arguments"] or "{}")
                except ValueError:
                    args = {}
                cid = c["id"] or f"call{i}"
                try:
                    result = await do_action(c["name"], args, friday=self)
                    used.append({"name": c["name"], "args": args, "ok": True})
                except NeedsConfirm as nc:
                    self.pending = {"id": next(self.seq), "call": {"name": c["name"], "arguments": args, "id": cid},
                                    "text": nc.text, "msgs": msgs, "target": target, "model_id": target.get("model_id"),
                                    "direct": nc.direct, "until": time.time() + 120, "q": text}
                    used.append({"name": c["name"], "args": args, "ok": None, "pending": True})
                    return {"text": nc.text, "tools": used, "confirm": True, "model": target["name"],
                            "pc": target["pc"], "seconds": round(time.time() - t0, 1)}
                except Exception as e:  # noqa: BLE001 - the model hears what went wrong
                    result = {"error": str(e)}
                    used.append({"name": c["name"], "args": args, "ok": False, "error": str(e)})
                msgs.append({"role": "tool", "tool_call_id": cid, "content": _trim(result)})
        # the next command may refer to this one ("onu kapat"): plain user/assistant turns, no tool traffic
        self.context = [m for m in msgs[1:] if m["role"] in ("user", "assistant") and m.get("content")
                        and not m.get("tool_calls")]
        if content.strip():
            self.context.append({"role": "assistant", "content": content.strip()})
        self.context = self.context[-8:]
        self.context_t = time.time()
        return {"text": content.strip() or "…", "tools": used, "model": target["name"], "pc": target["pc"],
                "seconds": round(time.time() - t0, 1)}

    # -- confirmations
    async def confirm(self, yes):
        """The panel's Onayla / İptal buttons."""
        if not self.pending:
            raise LookupError("Onay bekleyen bir iş yok")
        self.busy = True
        self.state = "thinking"
        if self.enabled:
            await self._pause(True)
        try:
            self._add({"id": next(self.seq), "ts": time.time(), "role": "user", "source": "panel",
                       "text": "Onayla" if yes else "İptal"})
            await self._resolve(bool(yes), self.last_lang or "tr")
        except Exception as e:  # noqa: BLE001
            await self._reply({"text": f"Bir sorun çıktı: {e}", "error": str(e)}, self.last_lang or "tr")
        finally:
            self.busy = False
            if not self.enabled:
                self.state = "off"
            elif self.pending:  # the model went on and needs another yes
                self.state = "follow"
                self._show("follow")
                await self.worker.call("follow", wait=settings()["confirm_s"])
            else:
                self.state = "listening"
                self._show("listening")
                await self._pause(False)
        return self.status()

    async def _resolve(self, yes, lang):
        p, self.pending = self.pending, None
        if not yes:
            await self._reply({"text": "Okay, I won't." if lang == "en" else "Tamam, yapmıyorum.", "cancelled": True}, lang)
            return
        call = p["call"]
        try:
            result = await do_action(call["name"], call["arguments"], confirmed=True, friday=self)
        except Exception as e:  # noqa: BLE001
            result = {"error": str(e)}
        if call["name"] == "llm_start" and p.get("then"):
            # the model Friday asked to start: wait until it answers, then do what the user asked in the first place
            if isinstance(result, dict) and result.get("state") == "ready":
                reply = await self.think(p["then"], lang)
                await self._reply(reply, lang)
                return
            msg = (result or {}).get("error") or "Model yükleniyor; birazdan tekrar sor."
            await self._reply({"text": f"Modeli başlattım. {msg}" if "error" not in (result or {}) else
                               f"Model başlatılamadı: {msg}", "tools": [{"name": "llm_start", "ok": "error" not in result}]},
                              lang)
            return
        if not p.get("msgs"):
            await self._reply({"text": _trim(result, 300)}, lang)
            return
        msgs = p["msgs"]
        msgs.append({"role": "tool", "tool_call_id": call.get("id") or "call0", "content": _trim(result)})
        from . import llm
        model = None
        if p.get("model_id"):
            try:
                model = llm.find_model(p["model_id"])
            except LookupError:
                pass
        reply = await self._loop(msgs, p["target"], model, p.get("q") or "")
        reply.setdefault("tools", []).insert(0, {"name": call["name"], "args": call["arguments"],
                                                 "ok": "error" not in (result if isinstance(result, dict) else {}),
                                                 "confirmed": True})
        await self._reply(reply, lang)

    async def _ask_again(self, lang):
        if not self.pending:
            return
        if self.pending.get("asked_again"):
            self.pending = None
            await self._reply({"text": "I didn't get it, so I cancelled." if lang == "en" else
                               "Anlayamadım, iptal ettim.", "cancelled": True}, lang)
            return
        self.pending["asked_again"] = True
        await self._reply({"text": "Yes or no?" if lang == "en" else "Evet mi, hayır mı?"}, lang)

    async def _confirm_timeout(self):
        if self.pending and not self.busy:
            self.pending = None
            self._add({"id": next(self.seq), "ts": time.time(), "role": "friday", "text": "Cevap gelmedi, iptal ettim.",
                       "cancelled": True})
            if self.enabled:
                await self._beep("cancel")
                self.state = "listening"
                self._show("listening")
                await self._pause(False)

    # -- answering
    async def _reply(self, reply, lang):
        s = settings()
        entry = {"id": next(self.seq), "ts": time.time(), "role": "friday", "text": reply.get("text") or "", "lang": lang,
                 **{k: reply[k] for k in ("tools", "model", "pc", "seconds", "error", "confirm", "no_model", "cancelled")
                    if k in reply}}
        if self.pending and reply.get("confirm", reply.get("no_model")):
            entry["pending"] = self.pending["id"]
        self._add(entry)
        if not s["voice_reply"] or not entry["text"]:
            return
        try:
            self.state = "speaking"
            self._show("speaking")
            text = speakable(entry["text"])
            r = await self.speak_wav(text, guess_lang(text, lang))
            entry["tts"] = {"seconds": r.get("seconds"), "audio_seconds": r.get("audio_seconds"), "pc": r["pc"],
                            "voice": r["voice"]}
            if self.worker.alive() or not self.inject_mode:
                await self.worker.call("play", timeout=300, wav=r["wav"], device=s["out_device"], volume=s["volume"],
                                       dry=self.inject_mode)
        except Exception as e:  # noqa: BLE001 - the text answer is still there
            entry["tts_error"] = str(e)
            _log(f"TTS: {e!r}")

    async def _beep(self, kind):
        s = settings()
        try:
            await self.worker.call("beep", timeout=10, kind=kind, device=s["out_device"], volume=s["volume"],
                                   dry=self.inject_mode)
        except Exception:  # noqa: BLE001
            pass

    async def _pause(self, on):
        if self.worker.alive():
            try:
                await self.worker.call("pause", timeout=10, on=on)
            except Exception:  # noqa: BLE001
                pass

    def _show(self, state):
        if self.enabled and self.worker.alive() and settings()["overlay"] and not self.inject_mode:
            try:
                self.worker.send("show", state=state)
            except Exception:  # noqa: BLE001
                pass

    # -- history
    def _add(self, entry, keep=True):
        self.history.append(entry)
        if keep and settings()["keep_history"]:
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                with open(DATA_DIR / "history.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def _save_audio(self, pcm):
        try:
            d = DATA_DIR / "audio"
            d.mkdir(parents=True, exist_ok=True)
            with wave.open(str(d / time.strftime("%Y%m%d-%H%M%S.wav")), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(base64.b64decode(pcm))
        except OSError:
            pass

    def clear(self):
        self.history.clear()
        self.context = []
        return {"ok": True}

    async def ask(self, text):
        """A command typed in the panel (also works with the mode off)."""
        if self.busy:
            raise RuntimeError("Friday şu an meşgul")
        self.loop = asyncio.get_running_loop()
        await self.handle(text=text, source="panel")
        return self.status()

    async def inject(self, wav_b64, realtime=False):
        """Test hook: a WAV fed to the listener as if the microphone heard it."""
        if not self.enabled:
            raise RuntimeError("Friday kapalı")
        return await self.worker.call("inject", timeout=120, wav=wav_b64, realtime=realtime)

    def status(self, since=0):
        s = settings()
        p = self.pending
        return {
            "pc": CFG["name"], "installed": _installed(), "outdated": bool(python_exe()) and not _installed(),
            "enabled": self.enabled, "state": self.state,
            "state_label": STATES.get(self.state, self.state), "level": round(self.level, 4), "mic": self.mic,
            "error": self.error, "busy": self.busy, "inject": self.inject_mode,
            "pending": {"id": p["id"], "text": p["text"]} if p else None,
            "history": [h for h in self.history if h["id"] > since][-40:],
            "settings": s, "worker": self.worker.alive(),
        }


friday = Friday()


# ---- services other PCs use ----------------------------------------------------------------------------------

async def service_stt(body):
    """Speech-to-text for another PC's Friday (or this one)."""
    return await friday.worker.call("stt", timeout=180, **{k: body.get(k) for k in
                                                            ("pcm", "model", "device", "language", "prompt")})


async def service_tts(body):
    return await friday.worker.call("tts", timeout=120, text=body["text"], voice=body["voice"],
                                    length_scale=body.get("length_scale") or 1.0)


async def models():
    """What is downloaded here (asks the worker when it runs, else looks at the folders)."""
    out = {"whisper": [], "piper": []}
    wd, pd = MODELS_DIR / "whisper", MODELS_DIR / "piper"
    if wd.is_dir():
        out["whisper"] = sorted(p.name for p in wd.iterdir() if (p / "model.bin").is_file())
    if pd.is_dir():
        out["piper"] = sorted(p.stem for p in pd.glob("*.onnx") if p.with_name(p.name + ".json").is_file())
    out["whisper_choices"], out["piper_choices"] = WHISPER_CHOICES, PIPER_CHOICES
    out["installed"] = _installed()
    return out


_downloads = {}


def download(kind, name):
    """Model download in the background (official Hugging Face repositories)."""
    key = f"{kind}:{name}"
    if (_downloads.get(key) or {}).get("state") == "running":
        return _downloads[key]
    _downloads[key] = {"state": "running", "started": time.time()}

    def run():
        try:
            fut = friday.worker.send("download", kind=kind, name=name)
            fut.result(timeout=3600)
            _downloads[key] = {"state": "done"}
            bus.emit("friday", f"Friday modeli indirildi: {name}", kind, "success")
        except Exception as e:  # noqa: BLE001
            _downloads[key] = {"state": "error", "error": str(e)}
            bus.emit("friday", f"Friday modeli indirilemedi: {name}", str(e), "error")
    threading.Thread(target=run, daemon=True).start()
    return _downloads[key]


def _installed():
    """The speech packages at the version this ikiz pins (an older copy still runs, but is offered an update)."""
    from . import toolbox
    try:
        return toolbox.path_of("friday") is not None
    except (LookupError, OSError, ValueError):
        return bool(python_exe())


def install():
    """Installs (or updates) the speech packages (tools/friday) and then the default models."""
    from . import toolbox
    if friday.enabled:
        raise RuntimeError("Önce Friday'i kapat: dinlerken bileşenleri güncellenemez")
    friday.worker.stop()  # the installer does not replace a folder whose Python is running
    order = toolbox.install_many(["friday"])
    s = settings()

    def after():
        # models are fetched by the speech process itself: only once the packages are in place, or the old copy's
        # Python would be running inside the folder the installer is about to replace
        deadline = time.time() + 3600
        while toolbox.path_of("friday") is None:
            if (toolbox.jobs.get("friday") or {}).get("state") == "error" or time.time() > deadline:
                return
            time.sleep(2)
        need = [("whisper", s["kws_model"]), ("whisper", "small"), ("piper", s["voice_tr"]), ("piper", s["voice_en"])]
        if s["stt_model"] not in ("small",):
            need.append(("whisper", s["stt_model"]))
        have = asyncio.run(models())
        for kind, name in need:
            if name not in have[kind]:
                download(kind, name)
                while _downloads.get(f"{kind}:{name}", {}).get("state") == "running":
                    time.sleep(2)
    threading.Thread(target=after, daemon=True).start()
    return {"order": order}


def install_state():
    from . import toolbox
    return {"tool": toolbox.jobs.get("friday"), "downloads": _downloads}
