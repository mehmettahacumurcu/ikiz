"""Headless Claude Code runs on this PC: `claude -p --output-format stream-json`, parsed into run items."""
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from . import chat_pcs, chat_queue, claude, models
from .config import CFG
from .events import bus
from .system import NO_WINDOW, kill_tree

KEEP_RUNS = 30
FALLBACK_MODES = ["acceptEdits", "bypassPermissions", "default", "plan"]
NOT_LOGGED_IN = ("Claude Code bu PC'de oturum açmamış. Panelde 'Giriş yap'a basın ya da bu PC'de bir kez "
                 "`claude auth login` çalıştırın; giriş bu PC'nin tarayıcısında tamamlanır.")
NO_CLI = ("Claude Code bu PC'de kurulu değil. Bu PC'de Claude masaüstü uygulamasını açıp Code sekmesini bir kez aç "
          "(Claude Code'u uygulama o sırada indirir) ya da Claude Code'u kur; sonra panelde 'Yeniden kontrol et'e bas. "
          "Ardından bir kez giriş yapman gerekir.")
_AUTH_HINTS = ("not logged in", "/login", "oauth", "401", "authentication_failed", "invalid api key",
               "please run /login", "token has expired")
_SESSION_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_MODEL_RE = re.compile(r"^[\w.\-\[\]:/]{1,80}$")

class RunNotFound(KeyError):
    """A KeyError (so the API answers 404) whose message is not wrapped in quotes."""

    def __str__(self):
        return str(self.args[0]) if self.args else ""


_runs = OrderedDict()
_lock = threading.Lock()
_by_secret = {}  # X-Ikiz-Run header value -> run id (only while the run is running)
_cli_cache = {"ts": 0.0, "info": None}
_cli_lock = threading.Lock()
_cost_seen = {}  # session id -> the cumulative cost the CLI last reported for it (this agent's memory only)
STREAM_MIN_VERSION = (2, 1, 321)  # the Claude Code version the streaming-input behaviour was verified on


# ---- locating the CLI ----------------------------------------------------------

def _version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:4]) or (0,)


def _child_env():
    """Our own environment minus the variables a parent Claude process injects (they confuse the child)."""
    env = {k: v for k, v in os.environ.items()
           if not (k.upper().startswith("CLAUDE") or k.upper() in ("AI_AGENT",))}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _argv(path):
    """Command prefix that runs the CLI at `path` (real exe, npm .cmd/.ps1 shim, or a plain script)."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext in (".cmd", ".bat", ".ps1", ""):
        # npm shims sit next to node_modules; run the package directly so stdin/quoting are not cmd's problem
        pkg = p.parent / "node_modules" / "@anthropic-ai" / "claude-code"
        for exe in (pkg / "bin" / "claude.exe", pkg / "claude.exe"):
            if exe.is_file():
                return [str(exe)]
        node = shutil.which("node")
        if node and (pkg / "cli.js").is_file():
            return [node, str(pkg / "cli.js")]
    if ext == ".ps1":
        ps = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
        return [ps, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(p)]
    return [str(p)]


def _call(argv, timeout=30):
    r = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                       creationflags=NO_WINDOW, env=_child_env())
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def _candidates():
    """(version or None, path) of every Claude CLI on this PC."""
    found = []
    local = os.environ.get("LOCALAPPDATA", "")
    for base in (Path(local) / "Claude-Data", Path(os.environ.get("APPDATA", "")) / "Claude"):
        for exe in base.glob("*/claude-code/*/*/claude.exe") if base.is_dir() else []:
            found.append((exe.parent.parent.name, exe))
        for exe in base.glob("claude-code/*/*/claude.exe") if base.is_dir() else []:
            found.append((exe.parent.parent.name, exe))
    # Microsoft Store (MSIX) install of the desktop app: its %APPDATA%/%LOCALAPPDATA% writes are redirected into
    # Packages\<family>\LocalCache\{Roaming\Claude,Local\Claude-Data}; only the known sub-folders are globbed
    for pkg in Path(local, "Packages").glob("Claude_*") if local and Path(local, "Packages").is_dir() else []:
        cache = pkg / "LocalCache"
        for pat in ("Roaming/Claude/claude-code/*/*/claude.exe", "Roaming/Claude/*/claude-code/*/*/claude.exe",
                    "Local/Claude-Data/claude-code/*/*/claude.exe", "Local/Claude-Data/*/claude-code/*/*/claude.exe"):
            for exe in cache.glob(pat):
                found.append((exe.parent.parent.name, exe))
    for name in ("claude.exe", "claude.cmd", "claude.ps1", "claude"):
        w = shutil.which(name)
        if w:
            found.append((None, Path(w)))
    for p in (Path.home() / ".local" / "bin" / "claude.exe", Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd"):
        if p.is_file():
            found.append((None, p))
    seen, out = set(), []
    for v, p in found:
        key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            out.append((v, p))
    return out


def _version_of(path):
    try:
        _, out, _ = _call(_argv(path) + ["--version"], timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\d+\.\d+\.\d+", out)
    return m.group(0) if m else None


def _help(path):
    try:
        return _call(_argv(path) + ["--help"], timeout=30)[1]
    except (OSError, subprocess.SubprocessError):
        return ""


def _modes(path, text=None):
    out = _help(path) if text is None else text
    if not out:
        return list(FALLBACK_MODES)
    m = re.search(r"--permission-mode\b.*?\(choices:(.*?)\)", out, re.S)
    modes = re.findall(r'"([^"]+)"', m.group(1)) if m else []
    return modes or list(FALLBACK_MODES)


def _efforts(text):
    """Reasoning effort levels this CLI can set headless (--effort <level> (low, medium, ...)); [] = not supported."""
    m = re.search(r"--effort\b[^\n]*\n?[^()]*?\(([^)]*)\)", text or "")
    return [x.strip() for x in m.group(1).split(",") if re.match(r"^[a-z]+$", x.strip())] if m else []


def _aliases(text):
    """{alias or id: label or None} this PC offers: config.json -> claude.models if set, else the aliases every CLI
    knows plus fable when its --help mentions it. Real names/versions come from models.describe()."""
    given = (CFG.get("claude", {}) or {}).get("models")
    out = {}
    if isinstance(given, list) and given:
        for x in given:
            mid, label = (x.get("id"), x.get("label")) if isinstance(x, dict) else (x, None)
            mid = str(mid or "").strip()
            if _MODEL_RE.match(mid):
                out[mid] = str(label) if label else None
        if out:
            return out
    ids = ["opus", "sonnet", "haiku"] + (["fable"] if re.search(r"\bfable\b", text or "", re.I) else [])
    return dict.fromkeys(ids)


def _default_model():
    """What the CLI uses when no model is given, as far as it is written down (config, then ~/.claude/settings.json)."""
    v = (CFG.get("claude", {}) or {}).get("default_model")
    if not v:
        try:
            v = json.loads((claude.CLAUDE_DIR / "settings.json").read_text(encoding="utf-8")).get("model")
        except (OSError, ValueError, AttributeError):
            v = None
    return v if isinstance(v, str) and v.strip() else None


def _logged_in(path):
    """True / False from `claude auth status`, None when this CLI cannot tell."""
    try:
        _, out, _ = _call(_argv(path) + ["auth", "status"], timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\{.*\}", out, re.S)
    try:
        return bool(json.loads(m.group(0))["loggedIn"]) if m else None
    except (ValueError, KeyError):
        return None


def _detect():
    cfg = CFG.get("claude", {}) or {}
    info = {"found": False, "path": None, "version": None, "modes": [], "default_mode": None,
            "models": [], "default_model": None, "efforts": [], "logged_in": None, "error": None}
    path = (cfg.get("path") or "").strip()
    if path:
        if not Path(path).is_file():
            info["error"] = f"config.json → claude.path bulunamadı: {path}"
            return info
        version = _version_of(path)
    else:
        best, best_key = None, None
        for v, p in _candidates():
            v = v or _version_of(p)
            try:
                key = (_version_tuple(v), p.stat().st_mtime)  # same version in two folders: newest install
            except OSError:
                continue
            if best_key is None or key > best_key:
                best, best_key = (v, p), key
        if not best:
            info["error"] = NO_CLI
            return info
        version, path = best[0], str(best[1])
    text = _help(path)
    modes = _modes(path, text)
    want = (cfg.get("permission_mode") or "").strip()
    default = want if want in modes else "auto" if "auto" in modes else "acceptEdits"
    info.update(found=True, path=path, version=version, modes=modes, default_mode=default, _aliases=_aliases(text),
                default_model=_default_model(), efforts=_efforts(text), logged_in=_logged_in(path), _help=text)
    if info["logged_in"] is False:
        info["error"] = NOT_LOGGED_IN
    return info


def _stream_input(text, version):
    """Can this PC's Claude Code take further messages on stdin while it works (--input-format stream-json)?
    Needs the flags in --help and a version it was verified on; config.json -> claude.stream_input true/false forces it."""
    forced = (CFG.get("claude", {}) or {}).get("stream_input")
    if isinstance(forced, bool):
        return forced
    t = text or ""
    return ("--input-format" in t and "--replay-user-messages" in t and "stream-json" in t
            and _version_tuple(version) >= STREAM_MIN_VERSION)


def _features(text, d, version=None):
    """What this CLI can do per chat headless (the panel hides the rest for this PC's chats)."""
    t, cmds = text or "", d.get("commands")
    return {
        "fast": "--settings" in t and d.get("fast") is not None, "style": "--settings" in t,
        "light": "--strict-mcp-config" in t and "--setting-sources" in t, "dirs": "--add-dir" in t,
        "instructions": "--append-system-prompt" in t, "max_turns": d.get("max_turns_ok") is True,
        "budget": "--max-budget-usd" in t, "worktree": "--worktree" in t, "fork": "--fork-session" in t,
        "rename": bool(cmds) and "rename" in cmds, "fresh_prompt": "--system-prompt-snapshot" in t,
        "stream_input": _stream_input(t, version),
    }


def cli(refresh=False):
    """Where the Claude CLI is, its version, permission modes, login state (cached ~60 s), plus the real model
    behind each offered alias, output styles, fast mode and the per-chat features this CLI supports."""
    with _cli_lock:
        if refresh or not _cli_cache["info"] or time.time() - _cli_cache["ts"] > 60:
            _cli_cache["info"] = _detect()
            _cli_cache["ts"] = time.time()
        info = dict(_cli_cache["info"])
    if info.get("found"):
        if info.get("logged_in") is not False:
            models.ensure(info["version"], _argv(info["path"]), _child_env(), info.get("_help") or "")
        aliases = info.get("_aliases") or {}
        d = models.describe(info["version"], list(aliases), CFG["name"], models.peer_models())
        for m in d["models"]:
            if aliases.get(m["id"]):
                m["label"] = aliases[m["id"]]  # config.json -> claude.models label wins
        info.update(models=d["models"], default_resolved=d["default_resolved"], styles=d["styles"], fast=d["fast"],
                    model_probe=d["probe"], features=_features(info.get("_help"), d, info.get("version")))
    return {k: v for k, v in info.items() if not k.startswith("_")}


def _mark_logged_out():
    with _cli_lock:
        if _cli_cache["info"]:
            _cli_cache["info"].update(logged_in=False, error=NOT_LOGGED_IN)


# ---- runs ----------------------------------------------------------------------

def _public(run, since=None):
    out = {k: v for k, v in run.items() if not k.startswith("_") and k != "items"}
    if since is not None:
        out["items"] = run["items"][max(0, int(since)):]
    return out


def _trim():
    with _lock:
        while len(_runs) > KEEP_RUNS:
            old = next((k for k, r in _runs.items() if r["state"] != "running"), None)
            if old is None:
                break
            del _runs[old]


def _clip(text, n):
    text = text or ""
    return text if len(text) <= n else text[: n - 1] + "…"


def _is_auth_error(text):
    t = (text or "").lower()
    return any(h in t for h in _AUTH_HINTS)


EXTRA = tuple(k for k in chat_pcs.SETTINGS if k not in ("model", "effort", "mode"))
EXTRA_TR = {"fast": "hızlı mod", "style": "çıktı stili", "light": "hafif mod", "dirs": "ek klasörler",
            "instructions": "özel talimat", "max_turns": "tur sınırı", "budget": "bütçe sınırı", "worktree": "ayrı çalışma ağacı"}


def _extra_args(info, ext, explicit, session_id):
    """CLI arguments for the settings beyond model / effort / mode, plus notes about what was skipped.
    A setting this CLI cannot do fails the run when it was asked for now, and is skipped when only saved."""
    feat, args, notes, sj = info.get("features") or {}, [], [], {}

    def ok(k):
        if feat.get(k):
            return True
        if k in explicit:
            raise ValueError(f"{CFG['name']} PC'sindeki Claude Code ({info['version'] or '?'}) {EXTRA_TR[k]} ayarını "
                             "desteklemiyor.")
        notes.append(f"{EXTRA_TR[k]} {CFG['name']} PC'sindeki Claude Code sürümünde yok; atlandı")
        return False

    if ext.get("fast") == "on" and ok("fast"):
        sj["fastMode"] = True
    style = ext.get("style")
    if style and ok("style"):
        known = [x["id"] for x in info.get("styles") or []]
        if known and style.lower() not in (x.lower() for x in known):
            if "style" in explicit:
                raise ValueError(f"Bilinmeyen çıktı stili: {style}. Bu PC'de olanlar: {', '.join(known)}")
            notes.append(f"'{style}' çıktı stili {CFG['name']} PC'sinde yok; varsayılan stil kullanıldı")
        else:
            sj["outputStyle"] = next((x for x in known if x.lower() == style.lower()), style)
    if sj:
        args += ["--settings", json.dumps(sj, ensure_ascii=False)]
    if ext.get("light") == "on" and ok("light"):
        # no user-scope settings (that is where the plugins are switched on) and no MCP server but ikiz's own
        args += ["--strict-mcp-config", "--setting-sources", "project,local"]
    if ext.get("dirs") and ok("dirs"):
        for d in ext["dirs"]:
            full = os.path.expandvars(os.path.expanduser(d))
            if Path(full).is_dir():
                args += ["--add-dir", full]
            else:
                notes.append(f"ek klasör {CFG['name']} PC'sinde yok, atlandı: {d}")
    if ext.get("max_turns") and ok("max_turns"):
        args += ["--max-turns", ext["max_turns"]]
    if ext.get("budget") and ok("budget"):
        args += ["--max-budget-usd", ext["budget"]]
    if ext.get("worktree") == "on" and not session_id and ok("worktree"):
        args += ["--worktree", time.strftime("ikiz-%m%d-%H%M%S")]
    return args, notes


def start(cwd, prompt, session_id=None, mode=None, model=None, fork=False, origin="panel", pcs=None, pcs_limit=None,
          effort=None, settings=None, queue_id=None, parent=None):
    """Starts a headless Claude run in `cwd` (resuming `session_id` if given) and returns it at once.

    pcs: the PCs this chat may use besides this one ("all" or names); None = the saved selection of the chat
    (or of its project, else all). pcs_limit: a cap set by the run that started this one through claude_run
    (a model may narrow, never widen, its own list).
    model / effort / mode and settings {fast, style, light, dirs, instructions, max_turns, budget, worktree}: None or
    missing = the chat's saved value, else its project's, else the CLI's / PC's default; "" = the default on purpose
    (nothing forced); anything else = this run's choice (the panel saves it for the chat, a model's choice is not
    saved). worktree only applies to a new chat. A panel run on a Claude Code that supports it keeps stdin open
    (streaming input) so send() can hand it further messages while it works."""
    plan = _plan(cwd, prompt, session_id, mode, model, fork, origin, pcs, pcs_limit, effort, settings)
    plan[0]["from_queue"] = queue_id
    plan[0]["parent"] = parent
    return _launch(*plan)


def _plan(cwd, prompt, session_id=None, mode=None, model=None, fork=False, origin="panel", pcs=None, pcs_limit=None,
          effort=None, settings=None, check_busy=True):
    """Validates a request and resolves its settings; returns (run dict, argv, prompt, notes, cwd). Spawns nothing."""
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("Boş istem gönderilemez.")
    info = cli()
    if not info["found"]:
        raise FileNotFoundError(info["error"] or "Claude Code CLI bu PC'de bulunamadı.")
    if info["logged_in"] is False and time.time() - _cli_cache["ts"] > 5:
        info = cli(refresh=True)  # the user may have logged in since the last check
    if info["logged_in"] is False:
        raise ValueError(NOT_LOGGED_IN)
    cwd = os.path.expandvars(os.path.expanduser(str(cwd or "").strip()))
    if not cwd or not Path(cwd).is_dir():
        raise FileNotFoundError(f"Klasör bu PC'de yok: {cwd or '(boş)'}")
    if session_id:
        session_id = str(session_id).strip()
        if not _SESSION_RE.match(session_id):
            raise ValueError(f"Geçersiz sohbet kimliği: {session_id}")
        busy = _running_for(session_id) if check_busy else None
        if busy:
            raise ValueError(f"Bu sohbette zaten çalışan bir iş var ({busy['id']}); bitmesini bekleyin ya da durdurun.")
        if check_busy and not fork:
            for s in claude.live_sessions(detail=False):
                if s["id"] == session_id and s["status"] == "busy":
                    raise ValueError("Bu sohbet bu PC'de Claude uygulamasında açık ve şu an çalışıyor. Bitmesini "
                                     "bekleyin ya da 'çatalla' (fork) seçeneğiyle yeni bir kolda devam edin.")
    explicit_set = {k: v for k, v in (("model", model), ("effort", effort), ("mode", mode)) if v is not None}
    extra_in = chat_pcs.clean({k: v for k, v in (settings or {}).items() if k in EXTRA and v is not None})
    saved = chat_pcs.get_settings(session_id, cwd)["settings"]
    ext = {k: extra_in[k] if k in extra_in else saved.get(k) for k in EXTRA}
    if mode is None:
        mode = saved["mode"] if saved["mode"] in info["modes"] else None  # a saved mode this CLI lacks is ignored
    mode = mode or info["default_mode"]
    if mode not in info["modes"]:
        raise ValueError(f"Bilinmeyen izin modu: {mode}. Geçerli olanlar: {', '.join(info['modes'])}")
    model = (saved["model"] if model is None else model) or None
    if model and not _MODEL_RE.match(model):
        raise ValueError(f"Geçersiz model adı: {model}")
    if effort is None:
        effort = saved["effort"] if saved["effort"] in info["efforts"] else None
    effort = effort or None
    if effort and effort not in info["efforts"]:
        raise ValueError(f"{CFG['name']} PC'sindeki Claude Code sürümü ({info['version'] or '?'}) "
                         + (f"'{effort}' akıl yürütme düzeyini bilmiyor. Geçerli olanlar: {', '.join(info['efforts'])}."
                            if info["efforts"] else "akıl yürütme düzeyi ayarını desteklemiyor."))
    explicit = pcs is not None
    # a fork starts with its parent chat's selection; a new chat with its project's default
    pcs = chat_pcs.normalize(pcs) if explicit else chat_pcs.get(session_id, cwd)["pcs"]
    if pcs_limit is not None:
        pcs = chat_pcs.intersect(pcs, chat_pcs.normalize(pcs_limit))
    extra_args, notes = _extra_args(info, ext, extra_in, session_id)
    secret = secrets.token_urlsafe(24)

    # streaming input (further messages while it works): panel runs only, never for slash commands, and not with
    # --max-turns / --max-budget-usd (verified on 2.1.321: --max-turns is not enforced in this mode)
    stream, stream_off = False, None
    if origin == "panel" and (info.get("features") or {}).get("stream_input"):
        if prompt.startswith("/"):
            stream_off = "komutlar tek seferlik çalışır"
        elif ext.get("max_turns") or ext.get("budget"):
            stream_off = "tur ya da bütçe sınırı açıkken Claude Code çalışırken mesaj alamaz"
        else:
            stream = True
    elif origin == "panel":
        stream_off = f"{CFG['name']} PC'sindeki Claude Code ({info['version'] or '?'}) çalışırken mesaj almayı desteklemiyor"
    argv = _argv(info["path"]) + ["-p", "--output-format", "stream-json", "--verbose", "--permission-mode", mode]
    if stream:
        argv += ["--input-format", "stream-json", "--replay-user-messages"]
    if session_id:
        argv += ["--resume", session_id]
        if fork:
            argv.append("--fork-session")
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    argv += extra_args
    if (info.get("features") or {}).get("fresh_prompt"):
        # the CLI otherwise freezes the appended system prompt at the chat's first request (verified on 2.1.321):
        # the PC list and the chat's own instruction must follow the current settings
        argv += ["--system-prompt-snapshot", "off"]
    argv += _mcp_args(cwd, secret, pcs, (ext.get("instructions") or "") if (info.get("features") or {}).get("instructions") else "")

    run = {
        "id": uuid.uuid4().hex[:12], "pc": CFG["name"], "cwd": cwd,
        "session_id": None if fork else session_id, "prompt": prompt, "mode": mode, "model": model, "effort": effort,
        "model_used": None, "context": None, "num_turns": None, "origin": origin, "state": "running", "started": time.time(), "ended": None, "result": None,
        "error": None, "cost_usd": None, "items": [], "next": 0, "pcs": pcs,
        "_proc": None, "_stopped": False, "_auth": False, "_tools": {}, "_stderr": [], "_sid_wanted": session_id,
        # every key exists before the run is shared: _public() iterates the dict while the pump thread writes
        "pid": None, "_err_thread": None, "_result_seen": False, "_model_bad": False, "model_init": None,
        "_secret": secret, "_pcs_save": explicit and origin == "panel",
        "_set_save": {**explicit_set, **{k: v for k, v in extra_in.items() if k != "worktree"}} if origin == "panel" else {},
        # the other settings are only kept for a chat when chosen for it: otherwise it follows its project's defaults
        "_set_now": {"model": model or "", "effort": effort or "", "mode": mode},
        "settings": {k: v for k, v in ext.items() if v and (k != "worktree" or not session_id)},
        "model_label": None, "style_used": None, "dirs_used": None, "fast_state": None, "title": None, "note": None,
        "cwd_used": None, "mcp": None, "plugins": None, "fast_why": None,
        "_cli_version": info.get("version"),
        # streaming input / queue / cost: every key exists before the run is shared (see above)
        "stream": stream, "stream_off": stream_off, "phase": None, "bg": 0, "bg_names": [], "can_send": False,
        "sent": [], "interrupted": False, "from_queue": None, "cost_session_usd": None,
        "_stdin_open": False, "_wlock": threading.Lock(), "_init_seen": False, "_idle_since": None, "_prompt_in": not stream,
        "_interrupting": False, "_cost_run": None, "_fork": bool(fork), "_extra_in": extra_in,
        "_cost_prev": 0.0 if not session_id and not fork else _cost_seen.get(session_id),
        "parent": None,  # the chat whose run started this one through claude_run (set by start())
    }
    return run, argv, prompt, notes, cwd


def _launch(run, argv, prompt, notes, cwd):
    session_id, fork, pcs, secret = run["_sid_wanted"], run["_fork"], run["pcs"], run["_secret"]
    try:
        proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=NO_WINDOW, env=_child_env())
    except OSError as e:
        raise FileNotFoundError(f"Claude CLI başlatılamadı: {e}") from e
    run["_proc"] = proc
    run["pid"] = proc.pid
    run["_stdin_open"] = run["stream"]
    run["can_send"] = run["stream"]
    run["phase"] = "working" if run["stream"] else None
    with _lock:
        _runs[run["id"]] = run
        _by_secret[secret] = run["id"]
    if session_id and not fork:
        _save_choices(run, pcs, cwd, session_id)
    _trim()
    for n in notes:
        _add(run, "system", n)
    run["_err_thread"] = threading.Thread(target=_drain_stderr, args=(run,), daemon=True, name=f"run-err-{run['id']}")
    run["_err_thread"].start()
    threading.Thread(target=_pump, args=(run, prompt), daemon=True, name=f"run-{run['id']}").start()
    if run["stream"]:
        threading.Thread(target=_watch, args=(run,), daemon=True, name=f"run-watch-{run['id']}").start()
    return _public(run)


def _add(run, kind, text, name=None):
    run["items"].append({"kind": kind, "text": text, "name": name, "ts": time.time()})
    run["next"] = len(run["items"])


def _drain_stderr(run):
    for raw in iter(run["_proc"].stderr.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip()
        if line:
            run["_stderr"] = (run["_stderr"] + [line])[-40:]


def _write(run, obj):
    """One JSON line to a streaming run's stdin; False when stdin is already closed or broken."""
    with run["_wlock"]:
        if not run["_stdin_open"] or not run["_proc"]:
            return False
        try:
            run["_proc"].stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            run["_proc"].stdin.flush()
            return True
        except (OSError, ValueError):
            run["_stdin_open"] = run["can_send"] = False
            return False


def _close_stdin(run):
    """End of input: the CLI finishes what it does (background work included) and exits by itself, nothing is killed."""
    with run["_wlock"]:
        run["can_send"] = False
        if run["_stdin_open"]:
            run["_stdin_open"] = False
            try:
                run["_proc"].stdin.close()
            except (OSError, ValueError, AttributeError):
                pass


def _user_line(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def _watch(run):
    """Safety net of a streaming run: when it is idle (turn over, no background work, nothing unread) for a while and
    stdin is still open, close it so the process can never wait for input forever."""
    while run["state"] == "running":
        time.sleep(2)
        grace = 4 if run["phase"] == "idle" else 20  # idle: nothing left to wait for, only a short grace for a late message
        if (run["_stdin_open"] and run["phase"] in ("waiting", "idle") and not run["bg"] and run["_idle_since"]
                and not any(x["state"] == "sent" for x in run["sent"]) and time.time() - run["_idle_since"] > grace):
            _close_stdin(run)


def _pump(run, prompt):
    proc = run["_proc"]
    if run["stream"]:
        if not _write(run, _user_line(prompt)):
            run["error"] = "İstem Claude'a yazılamadı."
    else:
        try:
            proc.stdin.write(prompt.encode("utf-8"))
            proc.stdin.close()
        except OSError:
            pass
    try:
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                _add(run, "system", _clip(line, 600))
                continue
            if isinstance(ev, dict):
                _handle(run, ev)
    except Exception as e:  # never leave a run stuck in "running"
        run["error"] = f"Çıktı okunamadı: {e!r}"
    proc.wait()
    run["_err_thread"].join(timeout=2)
    _finish(run, proc.returncode)


def _handle(run, ev):
    t = ev.get("type")
    if t == "system":
        sub = ev.get("subtype")
        if sub == "init" and run["_init_seen"]:
            # a streaming run sends one init per turn: only the first one is reported
            run["phase"] = "working"
            run["_idle_since"] = None
        elif sub == "init":
            run["_init_seen"] = True
            if run["stream"]:
                run["phase"] = "working"
            run["session_id"] = ev.get("session_id") or run["session_id"]
            _remember_pcs(run)
            run["model_init"] = ev.get("model")
            run["model_label"] = models.label(ev.get("model")) if ev.get("model") else None
            run["style_used"] = ev.get("output_style")
            run["dirs_used"] = ev.get("additional_directories")
            run["fast_state"] = ev.get("fast_mode_state")
            run["mcp"] = [m.get("name") for m in ev.get("mcp_servers") or [] if isinstance(m, dict)]
            run["plugins"] = len(ev.get("plugins") or [])
            if ev.get("cwd") and os.path.normcase(ev["cwd"]) != os.path.normcase(run["cwd"]):
                run["cwd_used"] = ev["cwd"]  # e.g. a new chat started in its own git worktree
            if run["model"] is None or run["model"] in models.ALIASES:
                models.learn(run["_cli_version"], run["model"] or "", ev.get("model"))
            parts = [f"model {run['model_label'] or '?'}" + (f" ({ev.get('model')})" if run["model_label"] != ev.get("model") else ""),
                     f"mod {ev.get('permissionMode') or run['mode']}"]
            if run["style_used"] and run["style_used"] != "default":
                parts.append(f"stil {run['style_used']}")
            if run["settings"].get("light"):
                parts.append("hafif mod")
            if run["dirs_used"]:
                parts.append(f"{len(run['dirs_used'])} ek klasör")
            if run["fast_state"] == "on":
                parts.append("hızlı mod")
            if run.get("cwd_used"):
                parts.append(f"çalışma ağacı {run['cwd_used']}")
            _add(run, "system", "Oturum başladı · " + " · ".join(parts))
        elif sub == "background_tasks_changed":
            tasks = [t_ for t_ in ev.get("tasks") or [] if isinstance(t_, dict)]
            run["bg"] = len(tasks)
            run["bg_names"] = [_clip(str(t_.get("description") or t_.get("task_type") or "iş"), 80) for t_ in tasks[:5]]
        elif sub == "session_title_changed":
            run["title"] = ev.get("title") or run["title"]
        elif sub == "compact_boundary":
            meta = ev.get("compact_metadata") or {}
            pre, post = meta.get("pre_tokens"), meta.get("post_tokens")
            if isinstance(post, int):
                run["context"] = {"tokens": post, "model": run["model_used"], "compacted": True,
                                  "window": claude.context_window(run["model_used"])}
            _add(run, "system", "Sohbet sıkıştırıldı" + (f" · {pre:,} → {post:,} token".replace(",", ".")
                                                          if isinstance(pre, int) and isinstance(post, int) else ""))
        elif sub == "api_retry":
            _add(run, "system", f"API yeniden deneniyor ({ev.get('attempt') or '?'})")
        return
    if ev.get("parent_tool_use_id"):
        return  # subagent traffic: the parent's tool call/result already stands for it
    if t == "assistant":
        run["_prompt_in"] = True
        if ev.get("error") == "authentication_failed":
            run["_auth"] = True
        if ev.get("error") == "model_not_found":
            run["_model_bad"] = True
        msg = ev.get("message") or {}
        used, n = msg.get("model"), claude.usage_tokens(msg.get("usage"))
        if used and not used.startswith("<") and n:  # the model that really answered (init only names the request)
            run["model_used"] = used
            run["context"] = {"tokens": n, "model": used, "compacted": False, "window": claude.context_window(used)}
        for c in (ev.get("message") or {}).get("content") or []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "text" and (c.get("text") or "").strip():
                _add(run, "text", c["text"].strip())
            elif c.get("type") == "tool_use":
                run["_tools"][c.get("id")] = c.get("name")
                _add(run, "tool", claude.tool_summary(c.get("name"), c.get("input"), 300), c.get("name"))
    elif t == "user":
        content = (ev.get("message") or {}).get("content")
        if ev.get("isReplay"):
            run["_prompt_in"] = True  # the CLI took in the initial prompt: results from now on are real turn ends
        if isinstance(content, str) and ev.get("isReplay"):
            for x in run["sent"]:  # the CLI echoes a message when it actually takes it in
                if x["state"] == "sent" and x["text"] == content.strip():
                    x["state"] = "read"
                    break
        for c in content if isinstance(content, list) else []:
            if not isinstance(c, dict) or c.get("type") != "tool_result":
                continue
            body = c.get("content")
            if isinstance(body, list):
                body = "\n".join(b.get("text", "") for b in body if isinstance(b, dict) and b.get("type") == "text")
            text = _clip(str(body or "").strip(), 600)
            if c.get("is_error"):
                text = "HATA: " + text
            _add(run, "tool_result", text, run["_tools"].get(c.get("tool_use_id")))
    elif t == "result":
        run["session_id"] = ev.get("session_id") or run["session_id"]
        if run["stream"] and not run["_prompt_in"] and not ev.get("is_error"):
            return  # synthetic result the CLI emits at resume, before it takes in the prompt: not a turn end
        run["result"] = ev.get("result") if isinstance(ev.get("result"), str) else None
        _account_cost(run, ev)
        if run["stream"]:  # one result per turn: turns add up, and a later turn's outcome replaces an earlier one
            run["num_turns"] = (run["num_turns"] or 0) + (ev.get("num_turns") or 0)
            run["error"] = run["note"] = None
        else:
            run["num_turns"] = ev.get("num_turns")
        run["fast_state"] = ev.get("fast_mode_state") or run["fast_state"]
        run["fast_why"] = ev.get("fast_mode_disabled_reason")
        for mname, mu in (ev.get("modelUsage") or {}).items():
            if isinstance(mu, dict):
                claude.learn_window(mname, mu.get("contextWindow"))
                if mname == run["model_init"] and (run["model"] is None or run["model"] in models.ALIASES):
                    models.learn(run["_cli_version"], run["model"] or "", mname, mu.get("contextWindow"))
        if run["context"]:
            run["context"]["window"] = claude.context_window(run["context"].get("model"))
        sub = ev.get("subtype")
        if run["_interrupting"] and sub == "error_during_execution":
            # our own soft stop (control_request interrupt): the step was cut, the process and its background work live on
            run["interrupted"] = True
            run["note"] = "Geçerli adım durduruldu; Claude ve arka plan işleri açık kaldı."
            _add(run, "system", run["note"])
        elif ev.get("is_error") and sub in ("error_max_turns", "error_max_budget_usd"):
            # a limit the user set stopped the run: not a failure, the chat can simply be continued
            if sub == "error_max_turns":
                run["note"] = (f"Tur sınırına ulaşıldı ({run['settings'].get('max_turns') or '?'} tur); Claude işi yarıda bırakmış "
                               "olabilir. Devam etmesi için yeni bir mesaj gönder ya da sınırı Gelişmiş ayarlardan artır.")
            else:
                run["note"] = (f"Bütçe sınırına ulaşıldı (${run['settings'].get('budget') or '?'}); iş durduruldu. Devam etmesi "
                               "için yeni bir mesaj gönder ya da sınırı Gelişmiş ayarlardan artır.")
            _add(run, "system", run["note"])
        elif ev.get("is_error"):
            text = run["result"] or sub or "bilinmeyen hata"
            if run["_model_bad"] or "selected model" in text:
                run["result"] = None  # the CLI's English sentence says the same
                run["error"] = (f"'{run['model'] or run['model_init'] or '?'}' modeli {CFG['name']} PC'sindeki Claude Code "
                                f"({(cli().get('version') or '?')}) tarafından kabul edilmedi: adı yanlış olabilir, hesabın erişimi "
                                "olmayabilir ya da bu sürüm o takma adı bilmiyor. Modeli değiştirip yeniden dene.")
            elif run["_auth"] or _is_auth_error(text):
                run["_auth"] = True
                run["error"] = f"{NOT_LOGGED_IN} (CLI: {_clip(text, 200)})"
            else:
                run["error"] = text
        run["_result_seen"] = True
        run["_interrupting"] = False
        if run["stream"]:
            _turn_over(run, ev)


def _finish(run, code):
    run["can_send"] = False
    run["_stdin_open"] = False
    run["phase"] = None
    if run["_stopped"]:
        run["state"] = "stopped"
        run["error"] = run["error"] or "Durduruldu"
    elif run["error"] or not run.get("_result_seen"):
        run["state"] = "error"
        if not run["error"]:
            tail = "\n".join(run["_stderr"][-8:])
            run["error"] = f"Claude CLI sonuç vermeden kapandı (çıkış kodu {code}). {tail}".strip()
            if _is_auth_error(tail):
                run["_auth"] = True
                run["error"] = f"{NOT_LOGGED_IN} (CLI: {_clip(tail, 200)})"
    else:
        run["state"] = "done"
    if run["_auth"]:
        _mark_logged_out()
    if run["state"] == "error":
        _add(run, "error", run["error"])
    run["ended"] = time.time()
    run["_proc"] = None
    with _lock:
        _by_secret.pop(run["_secret"], None)  # the run's MCP identity dies with it
    label = Path(run["cwd"]).name or run["cwd"]
    if run["state"] == "done":
        bus.emit("claude", f"Claude işi bitti: {label}", _clip(run["result"] or "", 200), "success")
    elif run["state"] == "stopped":
        bus.emit("claude", f"Claude işi durduruldu: {label}", _clip(run["prompt"], 120), "warn")
    else:
        bus.emit("claude", f"Claude işi hata verdi: {label}", _clip(run["error"], 200), "error")
    try:
        _after_run(run)
    except Exception as e:  # the queue must never take the pump thread down
        _add(run, "system", f"Kuyruk işlenemedi: {e}")


def _save_choices(run, pcs, cwd, sid):
    """Remembers what a run was started with for its chat: the panel's explicit choices are saved, a model-started
    run only fills in what the chat has none of yet (so the chat keeps behaving the same later)."""
    if run["_pcs_save"]:
        chat_pcs.set_session(sid, pcs, cwd)
    else:
        chat_pcs.set_session_if_missing(sid, pcs, cwd)
    if run["_set_save"]:
        chat_pcs.set_settings(run["_set_save"], sid, cwd)
    else:
        chat_pcs.set_settings_if_missing(sid, run["_set_now"], cwd)
    if not run["_sid_wanted"] or run["_fork"]:  # a chat this run created: who started it (panel / a model, and which chat)
        chat_pcs.set_origin_if_missing(sid, run["origin"], run.get("parent"), cwd)


def _remember_pcs(run):
    """The chat got its real id (new chat / fork): its PC selection and settings follow it."""
    sid = run["session_id"]
    if not sid:
        return
    try:
        _save_choices(run, run["pcs"], run["cwd"], sid)
    except (OSError, ValueError) as e:
        _add(run, "system", f"Sohbet ayarları kaydedilemedi: {e}")


def by_secret(secret):
    """The running run an MCP request belongs to (its X-Ikiz-Run header), or None."""
    with _lock:
        rid = _by_secret.get(secret or "")
        run = _runs.get(rid) if rid else None
    return run if run and run["state"] == "running" else None


# ---- the run's own MCP connection ----------------------------------------------
# Each run gets the `ikiz` MCP server through --mcp-config (an inline JSON string, so nothing with the token is
# written to disk) with an extra X-Ikiz-Run header holding an unguessable per-run secret. A server given with
# --mcp-config overrides a user- or project-scope server of the same name (verified with CLI 2.1.321), so the
# run's `ikiz` tools always carry its identity and the hub (tools.call) holds it to its PC list. Other
# registrations that also reach an ikiz agent (legacy `ikiz-pc1`, `ikiz-pc2`, ... from older installs) would
# bypass that, so their tools are disallowed for the run (--disallowedTools). --strict-mcp-config is not used:
# it would also drop the user's plugin and project MCP servers.
# This is a guard, not a security boundary: the run has a shell on this PC, can read config.json's token and
# call any agent's /api/tool directly.

_IKIZ_URL = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?/(peer/[^/]+/)?mcp/?$", re.I)


def _other_ikiz_servers(cwd):
    """MCP servers (user, local and project scope) other than `ikiz` itself that point at an ikiz agent."""
    found = {}
    try:
        j = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        j = {}
    found.update(j.get("mcpServers") or {})
    want = os.path.normcase(os.path.normpath(cwd))
    for proj, d in (j.get("projects") or {}).items():
        if isinstance(d, dict) and os.path.normcase(os.path.normpath(proj)) == want:
            found.update(d.get("mcpServers") or {})
    try:
        found.update(json.loads((Path(cwd) / ".mcp.json").read_text(encoding="utf-8")).get("mcpServers") or {})
    except (OSError, ValueError, AttributeError):
        pass
    out = []
    for name, v in found.items():
        url = str(v.get("url") or "") if isinstance(v, dict) else ""
        if name != "ikiz" and (name.lower().startswith("ikiz") or _IKIZ_URL.match(url)):
            out.append(name)
    return sorted(out)


def _safe(text):
    return re.sub(r"[^\w .:\\/()-]", "", str(text))[:300]


def system_prompt(home, cwd, pcs):
    """What a run is told about where it runs and which PCs its chat may use."""
    if pcs == chat_pcs.ALL:
        allowed = "evdeki bütün ikiz PC'leri (kullanıcının modellere kapattıkları hariç)"
    else:
        others = [_safe(p) for p in pcs if p.lower() != home.lower()]
        allowed = f"yalnızca {_safe(home)}" + (f" ve {', '.join(others)}" if others else " (başka PC yok)")
    return (f"Bu Claude Code oturumu ikiz altında {_safe(home)} adlı PC'de, {_safe(cwd)} klasöründe başsız (headless) "
            f"çalışıyor. Kullanıcı bu sohbet için şu PC'lere izin verdi: {allowed}. Bu liste şu anki ayardır ve sohbetin "
            "önceki kısımlarındakinden farklı olabilir; daha önce reddedilen bir PC artık açık olabilir. Başka bir PC'de iş gerekiyorsa "
            "önce ikiz MCP sunucusunun list_pcs aracını çağır (hangi PC'lerin açık olduğunu ve bu sohbetin hangilerini "
            "kullanabileceğini gösterir), sonra araçlara hedef PC'yi pc parametresiyle ver. İzin verilmeyen PC'yi "
            "kullanmaya çalışma; gerekiyorsa kullanıcıya panelden (Projeler → sohbet → PC seçimi) izin vermesini söyle.")


def full_prompt(home, cwd, pcs, own=""):
    """ikiz's note plus the chat's own instruction (the user's words, after ikiz's)."""
    text = system_prompt(home, cwd, pcs)
    from . import hafiza
    mem = hafiza.prompt_block_sync("claude")  # guidance + compact memory, per the panel's switches for Claude
    if mem:
        text += "\n\n" + mem
    own = (own or "").strip()
    if own:
        text += "\n\nKullanıcının bu sohbet için verdiği kalıcı talimat (her mesajda geçerli):\n" + own
    return text


def _mcp_args(cwd, secret, pcs, own=""):
    server = {"type": "http", "url": f"http://127.0.0.1:{CFG['port']}/mcp",
              "headers": {"Authorization": f"Bearer {CFG['token']}", "X-Ikiz-Run": secret}}
    args = ["--mcp-config", json.dumps({"mcpServers": {"ikiz": server}}, separators=(",", ":")),
            "--append-system-prompt", full_prompt(CFG["name"], cwd, pcs, own)]
    legacy = _other_ikiz_servers(cwd)
    if legacy:
        args += ["--disallowedTools", ",".join(f"mcp__{n}" for n in legacy)]
    return args


def get(run_id, since=0):
    run = _runs.get(run_id)
    if not run:
        raise RunNotFound(f"Böyle bir iş yok: {run_id}")
    return _public(run, since)


def list_runs():
    with _lock:
        runs = list(_runs.values())
    return [_public(r) for r in sorted(runs, key=lambda r: r["started"], reverse=True)]


def _running_for(session_id):
    with _lock:
        return next((r for r in _runs.values() if r["state"] == "running" and r["session_id"] == session_id), None)


# ---- cost ----------------------------------------------------------------------
# Verified on Claude Code 2.1.321 (see README): `total_cost_usd` and `modelUsage` of a result are CUMULATIVE for the
# whole session (a --resume run starts from the session's earlier total, and a streaming process adds up its turns),
# while `usage` and `model_usage_since_last_result` are what the last turn / this run added. So a run's own cost is
# the sum of model_usage_since_last_result[*].costUSD (older CLIs without it: the step in total_cost_usd against the
# last cumulative figure this agent saw for the chat); the cumulative figure is kept apart as cost_session_usd.

def _account_cost(run, ev):
    total = ev.get("total_cost_usd")
    total = float(total) if isinstance(total, (int, float)) else None
    since, delta = ev.get("model_usage_since_last_result"), None
    if isinstance(since, dict):
        delta = sum(v["costUSD"] for v in since.values() if isinstance(v, dict) and isinstance(v.get("costUSD"), (int, float)))
    elif total is not None and run["_cost_prev"] is not None:
        delta = max(0.0, total - run["_cost_prev"])
    if total is not None:
        run["cost_session_usd"] = total
        run["_cost_prev"] = total
        if run["session_id"]:
            _cost_seen[run["session_id"]] = total
    if delta:  # a run that did nothing (error before the first request) has no cost of its own
        run["_cost_run"] = (run["_cost_run"] or 0.0) + delta
    run["cost_usd"] = round(run["_cost_run"], 6) if run["_cost_run"] is not None else None


# ---- streaming input: one turn over, messages while it works, soft stop ----------

def _turn_over(run, ev):
    """A streaming run got a `result` (one per turn). Nothing more to wait for -> end of input, the CLI exits by itself;
    background work still running (or a turn already queued / an unread message) -> keep stdin open so the user can
    still reach Claude."""
    run["_idle_since"] = time.time()
    unread = any(x["state"] == "sent" for x in run["sent"])
    if run["error"] or (not run["bg"] and not unread and not (ev.get("queued_turn_count") or 0)):
        run["phase"] = "idle"  # _watch closes stdin after a short grace, if still idle then
        if run["error"]:
            _close_stdin(run)
    else:
        run["phase"] = "waiting"


def _deliver(run, text):
    """Writes a user message to a running streaming run; the CLI takes it in at the next tool boundary of the turn
    (or starts a turn with it when idle). None when stdin is no longer open."""
    sent = {"id": uuid.uuid4().hex[:8], "text": text, "ts": time.time(), "state": "sent"}
    run["sent"].append(sent)
    _add(run, "user", text, sent["id"])
    if not _write(run, _user_line(text)):
        run["sent"].remove(sent)
        if run["items"] and run["items"][-1].get("name") == sent["id"]:
            run["items"].pop()
            run["next"] = len(run["items"])
        return None
    if run["phase"] != "working":
        run["phase"], run["_idle_since"] = "working", None
    return sent


def _differs(run, plan):
    """True when the message was sent with other model / effort / mode / settings than the running run has: those
    cannot change mid-run, so the message is queued for a run that starts with them."""
    return (any((plan[k] or None) != (run[k] or None) for k in ("model", "effort", "mode"))
            or plan["settings"] != run["settings"])


def send(cwd, prompt, session_id=None, queue_only=False, mode=None, model=None, fork=False, origin="panel", pcs=None,
         pcs_limit=None, effort=None, settings=None, parent=None):
    """Sends a message to a chat whatever it is doing; returns {"outcome": ...}:
      started   the chat was idle: a new run started ({run}).
      delivered the chat's run takes messages (streaming input): written to Claude, who reads it at its next tool
                step ({run_id, sent_id}). Panel runs only; never when the settings differ from the running run's.
      queued    stored on this PC and started as the next run when the current one ends ({queue_id, position, held,
                reason, why}); see chat_queue.py for the rules. Always works, also for model-started runs."""
    kw = dict(mode=mode, model=model, effort=effort, origin=origin, pcs=pcs, pcs_limit=pcs_limit, settings=settings,
              parent=parent)
    sid = str(session_id or "").strip() or None
    if not sid or fork:
        return {"outcome": "started", "run": start(cwd, prompt, session_id=sid, fork=fork, **kw)}

    def busy():
        return _running_for(sid) is not None or chat_queue.has_items(sid)

    if not busy():
        try:
            return {"outcome": "started", "run": start(cwd, prompt, session_id=sid, **kw)}
        except ValueError:
            if not busy():
                raise  # a real refusal (bad model, not logged in, open in the app, ...)
    plan = _plan(cwd, prompt, sid, mode, model, False, origin, pcs, pcs_limit, effort, settings, check_busy=False)[0]
    why = None
    with chat_queue.lock:
        run = _running_for(sid)
        if run is None and not chat_queue.has_items(sid):
            return {"outcome": "started", "run": start(cwd, prompt, session_id=sid, **kw)}
        if run is not None:
            if queue_only:
                why = "queue_only"
            elif origin != "panel":
                why = "model"
            elif not run["stream"]:
                why = "no_stream"
            elif not run["_stdin_open"]:
                why = "closing"
            elif _differs(run, plan):
                why = "settings"
            else:
                sent = _deliver(run, plan["prompt"])
                if sent:
                    return {"outcome": "delivered", "run_id": run["id"], "sent_id": sent["id"], "session_id": sid}
                why = "closing"
        item, pos = chat_queue.add(sid, {
            "session_id": sid, "cwd": plan["cwd"], "prompt": plan["prompt"], "model": plan["model"] or "",
            "effort": plan["effort"] or "", "mode": plan["mode"], "origin": origin, "pcs": pcs, "pcs_limit": pcs_limit, "parent": parent,
            "settings": {k: v for k, v in (settings or {}).items() if k in EXTRA and v is not None}})
        q = chat_queue.get(sid)
        held, reason = q["held"], q["reason"]
    if run is None and not held:
        _kick(sid)
    return {"outcome": "queued", "queue_id": item["id"], "position": pos, "session_id": sid, "held": held,
            "reason": reason, "why": why}


def _kick(sid, strict=False):
    """Starts the first waiting message of a chat if nothing runs for it and the queue is not held."""
    with chat_queue.lock:
        if _running_for(sid):
            return None
        item = chat_queue.take_head(sid)
    if not item:
        return None
    try:
        run = start(item["cwd"], item["prompt"], session_id=sid, mode=item.get("mode"), model=item.get("model"),
                    effort=item.get("effort"), origin=item.get("origin") or "panel", pcs=item.get("pcs"),
                    pcs_limit=item.get("pcs_limit"), settings=item.get("settings"), queue_id=item["id"],
                    parent=item.get("parent"))
    except (ValueError, OSError) as e:
        chat_queue.start_done(sid, item, failed=str(e))
        if strict:
            raise
        return None
    chat_queue.start_done(sid)
    return run


def _after_run(run):
    """A run ended: its chat's waiting messages go on (done), or stay held for the user (error / hard stop)."""
    sid = run["session_id"]
    if not sid or not chat_queue.has_items(sid):
        return
    if run["state"] == "done":
        _kick(sid)
    elif run["state"] == "stopped":
        chat_queue.hold(sid, "stopped")
    else:
        chat_queue.hold(sid, "error", _clip(run["error"] or "", 300))


def queue_release(session_id):
    """The user's "Başlat": lets a held queue go on and starts its first message now (when nothing runs)."""
    sid = str(session_id or "").strip()
    chat_queue.release(sid)
    run = None if _running_for(sid) else _kick(sid, strict=True)
    return {"session_id": sid, "started": run}


def queue_edit(queue_id, prompt):
    return chat_queue.snapshot(chat_queue.edit(queue_id, prompt))


def queue_remove(queue_id):
    sid = chat_queue.remove(queue_id)
    return {"session_id": sid, "queue": chat_queue.snapshot(sid).get(sid)}


def queue_list(session_id=None):
    return chat_queue.snapshot(str(session_id).strip() if session_id else None)


def interrupt(run_id):
    """Soft stop: cuts the step Claude is on (control_request interrupt) without killing the process; background work
    keeps running and the chat stays open for the next message. Only for streaming runs that are in a step."""
    run = _runs.get(run_id)
    if not run:
        raise RunNotFound(f"Böyle bir iş yok: {run_id}")
    if run["state"] != "running":
        return _public(run)
    if not run["stream"] or not run["_stdin_open"]:
        raise ValueError("Bu çalışma adım durdurmayı desteklemiyor; 'Her şeyi kapat' ile durdurabilirsin.")
    if run["phase"] != "working":
        raise ValueError("Claude şu an bir adımda değil (arka plan işlerini bekliyor); durduracak adım yok.")
    run["_interrupting"] = True
    if not _write(run, {"type": "control_request", "request_id": "ikiz_" + uuid.uuid4().hex[:8],
                        "request": {"subtype": "interrupt"}}):
        run["_interrupting"] = False
        raise ValueError("Durdurma isteği Claude'a yazılamadı.")
    return _public(run)


def stop(run_id):
    """Hard stop: kills the whole process tree, background work and sub-agents included."""
    run = _runs.get(run_id)
    if not run:
        raise RunNotFound(f"Böyle bir iş yok: {run_id}")
    proc = run["_proc"]
    if run["state"] == "running" and proc:
        run["_stopped"] = True
        kill_tree(proc.pid)
        for _ in range(50):
            if run["state"] != "running":
                break
            time.sleep(0.1)
    return _public(run)


_TITLE_RE = re.compile(r"^[^\x00-\x1f]{1,100}$")


def _chat_cwd(session_id):
    path = claude._transcript(session_id) if _SESSION_RE.match(session_id or "") else None
    if not path:
        raise FileNotFoundError(f"Sohbet bulunamadı: {session_id}")
    cwd = claude.start_cwd(path, claude.summarize(path)["cwd"])
    if not cwd or not Path(cwd).is_dir():
        raise FileNotFoundError(f"Bu sohbetin klasörü {CFG['name']} PC'sinde yok: {cwd or '(bilinmiyor)'}")
    return path, cwd


def _local_command(cwd, session_id, text, fork=False):
    """Runs a local slash command (no API call) on a chat: `/rename` writes the title into its transcript;
    with fork it first copies the chat to a new id (--fork-session). Returns (init, result)."""
    info = cli()
    if not info["found"]:
        raise FileNotFoundError(info["error"] or "Claude Code CLI bu PC'de bulunamadı.")
    if info["logged_in"] is False:
        raise ValueError(NOT_LOGGED_IN)
    argv = _argv(info["path"]) + ["-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
                                  "--resume", session_id] + (["--fork-session"] if fork else [])
    try:
        r = subprocess.run(argv, input=text.encode("utf-8"), capture_output=True, timeout=90, cwd=cwd,
                           creationflags=NO_WINDOW, env=_child_env())
    except subprocess.TimeoutExpired:
        raise ValueError("Claude Code yanıt vermedi (90 sn).") from None
    init = res = None
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("subtype") == "init":
            init = ev
        elif isinstance(ev, dict) and ev.get("type") == "result":
            res = ev
    if not init or not res or res.get("is_error"):
        why = (res or {}).get("result") or r.stderr.decode("utf-8", "replace").strip()[-300:] or f"çıkış kodu {r.returncode}"
        raise ValueError(f"Claude Code bu işlemi yapamadı: {why}")
    return init, res


def _not_busy(session_id, what):
    with _lock:
        busy = [r for r in _runs.values() if r["state"] == "running" and r["session_id"] == session_id]
    if busy:
        raise ValueError(f"Bu sohbette çalışan bir iş var; {what} için bitmesini bekle ya da durdur.")
    for s in claude.live_sessions(detail=False):
        if s["id"] == session_id and s["status"] == "busy":
            raise ValueError(f"Bu sohbet {CFG['name']} PC'sinde Claude uygulamasında çalışıyor; {what} için bitmesini bekle.")


def rename(session_id, title):
    """Gives a chat a new title the way Claude Code's own /rename does (a custom-title entry in its transcript);
    the panel list and Claude Code's /resume picker show it. Costs nothing (local command)."""
    session_id, title = str(session_id or "").strip(), " ".join(str(title or "").split())
    if not _TITLE_RE.match(title):
        raise ValueError("Başlık 1-100 karakter, tek satır olmalı.")
    if not (cli().get("features") or {}).get("rename"):
        raise ValueError(f"{CFG['name']} PC'sindeki Claude Code sürümü sohbet adı vermeyi desteklemiyor ya da henüz denenmedi.")
    _, cwd = _chat_cwd(session_id)
    _not_busy(session_id, "ad vermek")
    _, res = _local_command(cwd, session_id, f"/rename {title}")
    if "renamed" not in str(res.get("result") or "").lower():
        raise ValueError(f"Claude Code adı değiştirmedi: {res.get('result') or '?'}")
    return {"session_id": session_id, "title": title}


def fork_chat(session_id, title=None):
    """Copies a chat to a new chat (Claude Code's --fork-session) without sending anything: the copy keeps the
    whole conversation, its PC list and settings, and gets its own title. Costs nothing (local command)."""
    session_id = str(session_id or "").strip()
    info = cli()
    if not (info.get("features") or {}).get("fork"):
        raise ValueError(f"{CFG['name']} PC'sindeki Claude Code sürümü sohbet kopyalamayı desteklemiyor.")
    path, cwd = _chat_cwd(session_id)
    if title is None or not str(title).strip():
        meta = claude.summarize(path)
        title = f"{meta['title'] or (meta['last_prompt'] or '').strip()[:60] or 'Sohbet'} (kopya)"
    title = " ".join(str(title).split())[:100]
    rename_ok = (info.get("features") or {}).get("rename")
    init, _ = _local_command(cwd, session_id, f"/rename {title}" if rename_ok else "/context", fork=True)
    new = init.get("session_id")
    if not new or new == session_id or not claude._transcript(new):
        raise ValueError("Claude Code kopyayı oluşturmadı.")
    chat_pcs.copy_chat(session_id, new, cwd)
    return {"session_id": new, "from": session_id, "cwd": cwd, "title": title if rename_ok else None}


def login_command(path):
    """The cmd.exe line login() runs; `/k` keeps the window open so the user can read the outcome."""
    return f'cmd.exe /k "{subprocess.list2cmdline(_argv(path) + ["auth", "login"])}"'


def login():
    """Opens a visible console on THIS PC running `claude auth login`; the user finishes it in the browser."""
    info = cli()
    if not info["found"]:
        raise FileNotFoundError(info["error"] or "Claude Code CLI bu PC'de bulunamadı.")
    proc = subprocess.Popen(login_command(info["path"]), creationflags=subprocess.CREATE_NEW_CONSOLE,
                            env=_child_env(), cwd=str(Path.home()))
    with _cli_lock:
        _cli_cache["ts"] = 0.0  # re-check login state on the next cli() call
    bus.emit("claude", "Claude girişi başlatıldı", f"{CFG['name']} üzerinde bir pencere açıldı; girişi orada tamamlayın.")
    return {"ok": True, "pid": proc.pid,
            "message": f"{CFG['name']} üzerinde bir giriş penceresi açıldı. Girişi o PC'de tarayıcıdan tamamlayın; "
                       "bu yalnızca bir kez gerekir."}


chat_queue.load()
