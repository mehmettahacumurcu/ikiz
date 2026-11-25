"""Messaging gateway: Hermes Agent's `hermes gateway` run and supervised by ikiz on this PC, so the user can talk to a
local model from their phone over Telegram and WhatsApp.

- Hermes comes from <ikiz>\\tools\\hermes (toolbox, pinned) and the WhatsApp bridge (Baileys, Node) from
  <ikiz>\\tools\\hermes-wa (locks\\hermes-whatsapp: the bridge source of the same Hermes release + its npm lockfile).
- The gateway keeps its own Hermes home (tools\\hermes\\home\\ikiz-gateway): its config, sessions, memory and the
  WhatsApp login are separate from the Hermes chat window the panel opens.
- The model is the one running on a chosen PC, reached through that PC's ikiz LLM proxy (any model with 64k+
  context; Hermes refuses less).
- Remote messages must not get remote control of the PC: the gateway's tools are limited to a fixed safe list
  (no terminal, files, code, browser, sub-agents, scheduled jobs, skills or MCP servers), slash commands are gated
  to a harmless set, and only the user's own Telegram id / WhatsApp number get answers (strangers are ignored).
- The Telegram bot token is typed into the panel once and kept in the Windows Credential Manager (wincred.py); it
  is handed to the gateway process in its environment and never written to config, logs or API answers.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time

import httpx
import psutil

from . import llm, toolbox, wincred
from .config import CFG, CONFIG_PATH, LOG_DIR, ROOT, save
from .events import bus
from .system import NO_WINDOW, kill_tree

TOOL, WA_TOOL = "hermes", "hermes-wa"
MEMORY_TOOLSET = "ikiz-hafiza"  # ikiz's shared memory: mcp_local.py in memory-only mode, Hermes toolset mcp-ikiz-hafiza
READING_TOOLSET = "ikiz-okuma"  # the user's e-mail / WhatsApp, read only: the same small server (okuma.py)
HOME_NAME = "ikiz-gateway"
LOG_PATH = LOG_DIR / "hermes-gateway.log"
STATE_PATH = LOG_DIR / "hermes-gateway.json"
TG_SECRET = "ikiz/hermes-gateway/telegram-bot-token"  # a test instance (own config file) keeps its own
if CONFIG_PATH.resolve() != (ROOT / "config.json").resolve():
    TG_SECRET += f"@{CFG['port']}"
MIN_CTX = 64000  # Hermes refuses models with less context (agent/model_metadata.py MINIMUM_CONTEXT_LENGTH)
NO_ADMIN = "ikiz-yonetici-yok"  # an id no sender has: turns Hermes' slash-command gating on with no admin at all
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB: keep running when ikiz restarts

# Hermes toolsets the user may switch on for messaging; everything else is never given to the gateway.
TOOLSETS = [
    {"id": "memory", "name": "Hafıza", "about": "Senin hakkında kısa notlar tutar (Hermes'in kendi klasöründe)",
     "default": True},
    {"id": "todo", "name": "Yapılacaklar listesi", "about": "Uzun bir işte adımları takip eder", "default": True},
    {"id": "session_search", "name": "Geçmiş sohbetlerde arama", "about": "Bu geçidin eski sohbetlerinde arar",
     "default": True},
    {"id": "clarify", "name": "Seçenekli soru", "about": "Emin olmadığında sana seçenekli soru sorar",
     "default": True},
    {"id": "web", "name": "Web arama ve sayfa okuma",
     "about": "Hermes'in web sağlayıcısı (Firecrawl, Exa...) anahtarı yoksa çalışmaz", "default": False},
    {"id": "vision", "name": "Görsel inceleme", "about": "Gönderdiğin resmi inceler; görsel destekli model ister",
     "default": False},
    {"id": MEMORY_TOOLSET, "name": "ikiz hafızası (ortak)",
     "about": "Evdeki tüm modellerle ortak kalıcı hafıza; yalnızca not arama/okuma/yazma (ayrı, sınırlı bir MCP "
              "sunucusu: ask_claude ve başka araç yok)", "default": True},
    {"id": READING_TOOLSET, "name": "E-posta ve WhatsApp okuma (ikiz)",
     "about": "Kullanıcının e-postası ve WhatsApp'ı, yalnızca okuma (gönderme yok). Ayrıca E-posta / WhatsApp "
              "sekmesinde geçit için açık olmalı", "default": True},
]
LOCKED = [  # shown in the panel as "kapalı": a message from the phone never gets these
    {"id": "terminal", "name": "Komut çalıştırma (terminal)"},
    {"id": "file", "name": "Dosya okuma / yazma"},
    {"id": "code_execution", "name": "Kod çalıştırma"},
    {"id": "browser", "name": "Tarayıcı kontrolü"},
    {"id": "delegation", "name": "Alt ajan başlatma"},
    {"id": "cronjob", "name": "Zamanlanmış görev"},
    {"id": "skills", "name": "Beceri yazma / çalıştırma"},
    {"id": "computer_use", "name": "Bilgisayar kontrolü"},
    {"id": "mcp", "name": "MCP sunucuları (ask_claude, kariyer)"},
]
# slash commands the user may run from the phone (plus Hermes' own /help and /whoami); /update, /model, /sethome,
# /rollback, /reload-mcp, /bg, skill commands and the rest stay closed
USER_COMMANDS = ["new", "reset", "retry", "undo", "stop", "status", "title", "resume", "sessions", "usage",
                 "compress", "reasoning", "btw"]
# Hermes 0.19.0's other messaging platforms (gateway/config.py Platform, plugins/platforms)
OTHER_PLATFORMS = ["discord", "whatsapp_cloud", "slack", "signal", "mattermost", "matrix", "homeassistant", "email",
                   "sms", "dingtalk", "webhook", "msgraph_webhook", "feishu", "wecom", "wecom_callback", "weixin",
                   "bluebubbles", "google_chat", "irc", "line", "ntfy", "photon", "raft", "simplex", "teams", "qqbot",
                   "yuanbao"]
DEFAULTS = {
    "autostart": False,
    "model_pc": "",
    "model_id": "",
    "ctx": 65536,
    "telegram": {"enabled": False, "users": ""},
    "whatsapp": {"enabled": False, "mode": "self-chat", "number": ""},
    "tools": [t["id"] for t in TOOLSETS if t["default"]],
}

_lock = threading.RLock()
_pair = {"state": "idle"}  # WhatsApp QR pairing: state idle|starting|qr|connected|error|cancelled
_qr_cache = {}


# ---- settings ----------------------------------------------------------------

def settings():
    s = json.loads(json.dumps(DEFAULTS))
    saved = CFG.get("gateway") or {}
    for k, v in saved.items():
        if isinstance(v, dict) and isinstance(s.get(k), dict):
            s[k].update(v)
        else:
            s[k] = v
    if not s["model_pc"]:
        s["model_pc"] = next((p["name"] for p in CFG["peers"] if p["name"].upper() == "PC1"), CFG["name"])
    s["tools"] = [t for t in s["tools"] if t in {x["id"] for x in TOOLSETS}]
    return s


def _ids(text, what, lo, hi):
    """'123, 456' -> '123,456': digits only (a Telegram user id, a phone number with country code, no +)."""
    out = []
    for part in re.split(r"[,\s;]+", str(text or "").strip()):
        p = part.strip().lstrip("+")
        if not p:
            continue
        if not p.isdigit() or not lo <= len(p) <= hi:
            raise ValueError(f"{what} yalnızca rakam olmalı ({lo}-{hi} hane): {part[:20]}")
        out.append(p)
    return ",".join(dict.fromkeys(out))


def update_settings(body):
    with _lock:
        s = settings()
        if "autostart" in body:
            s["autostart"] = bool(body["autostart"])
        if "model_pc" in body:
            s["model_pc"] = str(body["model_pc"] or "").strip()
        if "model_id" in body:
            mid = str(body["model_id"] or "").strip()
            if mid:
                llm.find_model(mid)  # LookupError for an unknown id
            s["model_id"] = mid
        if "ctx" in body:
            ctx = int(body["ctx"] or 0)
            if ctx < MIN_CTX:
                raise ValueError(f"Hermes en az 64k context ister (verilen: {ctx})")
            s["ctx"] = ctx
        tg, wa = body.get("telegram") or {}, body.get("whatsapp") or {}
        if "enabled" in tg:
            s["telegram"]["enabled"] = bool(tg["enabled"])
        if "users" in tg:
            s["telegram"]["users"] = _ids(tg["users"], "Telegram kullanıcı kimliği", 4, 15)
        if "enabled" in wa:
            s["whatsapp"]["enabled"] = bool(wa["enabled"])
        if "mode" in wa:
            if wa["mode"] not in ("self-chat", "bot"):
                raise ValueError("WhatsApp modu self-chat ya da bot olmalı")
            s["whatsapp"]["mode"] = wa["mode"]
        if "number" in wa:
            num = _ids(wa["number"], "WhatsApp numarası", 8, 15)
            if "," in num:
                raise ValueError("WhatsApp için tek numara gir (ülke koduyla, + olmadan; ör. 905321234567)")
            s["whatsapp"]["number"] = num
        if "tools" in body:
            allowed = {t["id"] for t in TOOLSETS}
            bad = [t for t in body["tools"] if t not in allowed]
            if bad:
                raise ValueError(f"Bu araçlar mesajlaşmada açılamaz: {', '.join(map(str, bad))}")
            s["tools"] = [t["id"] for t in TOOLSETS if t["id"] in body["tools"]]
        CFG["gateway"] = s
        save(CFG)
    return status()


def set_telegram_token(value):
    """Stores (or with an empty value removes) the bot token. The value is never logged or returned."""
    value = str(value or "").strip()
    if not value:
        wincred.delete(TG_SECRET)
        return status()
    if not re.fullmatch(r"\d{5,15}:[A-Za-z0-9_-]{30,64}", value):
        raise ValueError("Bu bir Telegram bot token'ına benzemiyor (BotFather'ın verdiği 123456789:ABC... biçimi)")
    wincred.write(TG_SECRET, value)
    return status()


# ---- Telegram: connect, test message, finding the user's id --------------------------------------------
# These talk to the Bot API directly with the stored token (never returned or logged). IKIZ_TELEGRAM_API points them
# and the gateway (platforms.telegram.extra.base_url) at another Bot API server: tests use a fake one.

def tg_api():
    return (os.environ.get("IKIZ_TELEGRAM_API") or "https://api.telegram.org").rstrip("/")


def _tg(method, payload=None, token=None, timeout=20):
    token = token or wincred.read(TG_SECRET)
    if not token:
        raise ValueError("Önce bot token'ını yapıştırıp Bağla'ya bas")
    try:
        r = httpx.post(f"{tg_api()}/bot{token}/{method}", json=payload or {}, timeout=timeout)
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise ConnectionError(f"Telegram'a ulaşılamadı: {mask(str(e))}") from None
    if not data.get("ok"):
        desc = str(data.get("description") or f"HTTP {r.status_code}")
        if r.status_code == 401:
            raise PermissionError("Telegram bu token'ı tanımadı (BotFather'dan yeniden kopyala)")
        raise RuntimeError(f"Telegram: {mask(desc)}")
    return data.get("result")


def telegram_connect(token=None):
    """Bağla: stores a new token when given, checks it with getMe and starts (or restarts) the gateway when the
    Telegram switch and the user id are set. Returns the bot's name, never the token."""
    if token:
        set_telegram_token(token)
    me = _tg("getMe")
    s = settings()
    s["telegram"]["enabled"] = True
    CFG["gateway"] = s
    save(CFG)
    out = {"bot": {"username": me.get("username"), "name": me.get("first_name")}, "started": False}
    problems = _checks(s)
    if problems:
        out["problems"] = problems
        return out
    if running():
        stop()
    start()
    out["started"] = True
    return out


def telegram_test():
    """Test mesajı: sends one message from the bot to each allowed user id (the only people it answers)."""
    s = settings()
    ids = [x for x in (s["telegram"].get("users") or "").split(",") if x]
    if not ids:
        raise ValueError("Önce Telegram kullanıcı kimliğini gir")
    me = _tg("getMe")
    sent = []
    for chat in ids:
        _tg("sendMessage", {"chat_id": int(chat), "text": (
            f"ikiz bağlantı testi ✓ Bu bot ({'@' + me.get('username') if me.get('username') else 'ikiz'}) "
            "yalnızca sana cevap verir. Bir şey yaz, yerel model cevaplasın.")})
        sent.append(chat)
    bus.emit("gateway", "Telegram test mesajı gönderildi", f"{len(sent)} kişiye", "success")
    return {"sent": sent, "bot": me.get("username")}


def telegram_whoami():
    """Kimliğimi bul: the people who wrote to the bot lately (Telegram keeps undelivered updates for a day). Only
    while the gateway is stopped: two readers of the same bot conflict."""
    if running():
        raise RuntimeError("Geçit çalışırken kimlik aranamaz: önce durdur, bota bir mesaj yaz, sonra tekrar dene")
    updates = _tg("getUpdates", {"timeout": 0, "allowed_updates": ["message"]}) or []
    seen = {}
    for u in updates:
        f = (u.get("message") or {}).get("from") or {}
        if f.get("id") and not f.get("is_bot"):
            seen[str(f["id"])] = {"id": str(f["id"]), "name": " ".join(x for x in (f.get("first_name"),
                                                                                  f.get("last_name")) if x),
                                  "username": f.get("username")}
    return {"people": list(seen.values())}


# ---- paths -------------------------------------------------------------------

def home():
    d = toolbox.home_dir(TOOL) / HOME_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def session_dir():
    return home() / "platforms" / "whatsapp" / "session"


def paired():
    return (session_dir() / "creds.json").is_file()


def _hermes_exe():
    return toolbox.path_of(TOOL)


def _bridge():
    d = toolbox.tool_dir(WA_TOOL)
    return d / "bridge.js" if toolbox.path_of(WA_TOOL) and (d / "bridge.js").is_file() else None


def _node():
    return toolbox.path_of("node")


# ---- Hermes config -------------------------------------------------------------

def _y(v):
    return json.dumps(v, ensure_ascii=False)  # JSON scalars and lists are valid YAML


def config_text(s, base, api_key, bridge=None):
    """The gateway's config.yaml. Only the platforms the user switched on get a toolset; both get the same
    safe list, so a platform enabled outside the panel still has no dangerous tool."""
    from . import okuma
    memory = MEMORY_TOOLSET in s["tools"]
    reading = READING_TOOLSET in s["tools"] and okuma.client_on("gecit")
    # Hermes names an MCP server's toolset mcp-<server>: one small server of ikiz's, with memory and/or read-only
    # mail/WhatsApp tools only (no ask_claude, no commands)
    tools = [t for t in s["tools"] if t not in (MEMORY_TOOLSET, READING_TOOLSET)]
    if memory or reading:
        tools.append(f"mcp-{MEMORY_TOOLSET}")
    m = llm.find_model(s["model_id"])
    lines = [
        "# written by ikiz each time it starts the messaging gateway; edits here are overwritten",
        "model:",
        f"  default: {_y(m['id'])}",
        "  provider: custom",
        f"  base_url: {_y(base + '/v1')}",
        f"  api_key: {_y(api_key)}",
        f"  context_length: {int(s['ctx'])}",
        # photos from Telegram / WhatsApp go to the model as pixels when it can see (its catalog entry has a vision
        # projector; ikiz starts it with --mmproj once that file is downloaded)
        f"  supports_vision: {'true' if m.get('vision') else 'false'}",
        "platform_toolsets:",
        f"  telegram: {_y(tools)}",
        f"  whatsapp: {_y(tools)}",
        f"  api_server: {_y(tools)}",  # localhost only, never enabled by ikiz (test instances use it)
        "approvals:",
        "  mode: manual",
        "  cron_mode: deny",
        "unauthorized_dm_behavior: ignore",
    ]
    on = [p for p in ("telegram", "whatsapp") if s[p]["enabled"]]
    for plat in on:  # a top-level block also creates the platform in Hermes: only for the ones switched on
        lines += [
            f"{plat}:",
            "  unauthorized_dm_behavior: ignore",
            f"  allow_admin_from: {_y([NO_ADMIN])}",
            f"  group_allow_admin_from: {_y([NO_ADMIN])}",
            f"  user_allowed_commands: {_y(USER_COMMANDS)}",
        ]
    # every other platform is switched off explicitly: a credential inherited from the environment (a
    # DISCORD_BOT_TOKEN...) must not open it with Hermes' default, full toolset
    lines.append("platforms:")
    for plat in [p for p in ("telegram", "whatsapp") if p not in on] + OTHER_PLATFORMS:
        lines += [f"  {plat}:", "    enabled: false"]
    if bridge and "whatsapp" in on:
        lines += ["  whatsapp:", "    extra:", f"      bridge_script: {_y(str(bridge))}"]
    if "telegram" in on and os.environ.get("IKIZ_TELEGRAM_API"):  # another Bot API server (tests: a fake one)
        lines += ["  telegram:", "    extra:", f"      base_url: {_y(tg_api() + '/bot')}",
                  f"      base_file_url: {_y(tg_api() + '/file/bot')}"]
    if memory or reading:
        lines += _memory_lines(memory, reading)
    return "\n".join(lines) + "\n"


def _memory_lines(memory=True, reading=False):
    """The shared memory for the gateway: a memory-only MCP server, and its guidance + summary in the system prompt
    (Hermes adds agent.environment_hint there). Nothing else from ikiz reaches a message from the phone."""
    import sys
    from pathlib import Path

    from . import hafiza
    exe = Path(sys.executable)
    py = exe.with_name("python.exe") if exe.with_name("python.exe").is_file() else exe
    env = {"IKIZ_CONFIG_FILE": str(CONFIG_PATH), "IKIZ_MCP_TOOLS": "hafiza" if memory else "okuma",
           "IKIZ_OKUMA": "gecit" if reading else "", "IKIZ_HAFIZA_ISTEMCI": "gecit",
           "IKIZ_HAFIZA_MODEL": settings().get("model_id") or "", "IKIZ_HAFIZA_PANEL": "-", "PYTHONIOENCODING": "utf-8"}
    lines = ["mcp_servers:", f"  {MEMORY_TOOLSET}:", f"    command: {_y(str(py))}",
             f"    args: [{_y(str(Path(__file__).with_name('mcp_local.py')))}]", "    env:"]
    lines += [f"      {k}: {_y(v)}" for k, v in env.items()]
    hint = hafiza.prompt_block_sync("gecit") if memory else ""
    if reading:
        from .okuma import UNTRUSTED_NOTE
        hint = (hint + "\n\n" if hint else "") + ("eposta_* ve whatsapp_* araçları kullanıcının e-postasını ve "
                                                 "WhatsApp'ını yalnızca okur. " + UNTRUSTED_NOTE)
    if hint:
        lines += ["agent:", f"  environment_hint: {_y(hint)}"]
    return lines


def gateway_env(s, token=None, node_dir=None):
    """Environment of the gateway process: Hermes home, the platform switches and allowlists, the token."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("TELEGRAM_", "WHATSAPP_", "GATEWAY_", "IKIZ_"))
           and not k.endswith(("_ALLOW_ALL_USERS", "_ALLOWED_USERS"))}
    env.update(HERMES_HOME=str(home()), PYTHONIOENCODING="utf-8", PYTHONUTF8="1", NO_COLOR="1")
    if node_dir:
        env["PATH"] = str(node_dir) + os.pathsep + env.get("PATH", "")
    tg, wa = s["telegram"], s["whatsapp"]
    if tg["enabled"] and token:
        # the home channel is the user's own chat: without one Hermes greets them with an English "/sethome" notice
        env.update(TELEGRAM_BOT_TOKEN=token, TELEGRAM_ALLOWED_USERS=tg["users"],
                   TELEGRAM_HOME_CHANNEL=tg["users"].split(",")[0])
    if wa["enabled"]:
        env.update(WHATSAPP_ENABLED="true", WHATSAPP_MODE=wa["mode"], WHATSAPP_ALLOWED_USERS=wa["number"],
                   WHATSAPP_DM_POLICY="allowlist", WHATSAPP_GROUP_POLICY="disabled")
    else:
        env["WHATSAPP_ENABLED"] = "false"
    return env


def _bridge_stamp(bridge):
    """Hermes reinstalls the bridge's npm packages (npm install, unpinned) unless node_modules carries the hash of
    the package.json it was installed from. ikiz installed them with npm ci from the lockfile: say so."""
    d = bridge.parent
    if not (d / "node_modules").is_dir():
        return
    want = hashlib.sha256((d / "package.json").read_bytes()).hexdigest()[:16]
    stamp = d / "node_modules" / ".hermes-pkg-hash"
    try:
        if stamp.read_text().strip() == want:
            return
    except OSError:
        pass
    stamp.write_text(want)


# ---- process -------------------------------------------------------------------

def _state():
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _drop_state():
    for _ in range(20):  # another thread may be reading it this moment (Windows refuses to delete an open file)
        try:
            STATE_PATH.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.1)


def _proc():
    """The running gateway process (matched by pid and start time), or None."""
    st = _state()
    if not st.get("pid"):  # never psutil.Process(0): that is Windows' System Idle Process
        return None
    try:
        p = psutil.Process(int(st["pid"]))
        if abs(p.create_time() - float(st.get("created") or 0)) < 2 and p.is_running():
            return p
    except (psutil.Error, ValueError, TypeError):
        pass
    return None


def running():
    return _proc() is not None


def _settings_hash(s):
    keep = {k: s[k] for k in ("model_pc", "model_id", "ctx", "telegram", "whatsapp", "tools")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()[:12]


def _rotate_log():
    try:
        if LOG_PATH.stat().st_size > 2 << 20:
            LOG_PATH.replace(LOG_PATH.with_suffix(".log.1"))
    except OSError:
        pass


def _checks(s):
    """What keeps the gateway from starting with these settings (Turkish, for the panel); [] when nothing."""
    out = []
    if not _hermes_exe():
        out.append("Hermes Agent kurulu değil (LLM → Kurulum → Hermes Agent → Kur)")
    tg, wa = s["telegram"], s["whatsapp"]
    if not tg["enabled"] and not wa["enabled"]:
        out.append("Telegram ya da WhatsApp'tan en az birini aç")
    if tg["enabled"]:
        if not tg["users"]:
            out.append("Telegram: kendi kullanıcı kimliğini gir (yalnızca o kimliğe cevap verilir)")
        if not wincred.exists(TG_SECRET):
            out.append("Telegram: bot token'ını gir")
    if wa["enabled"]:
        if not _bridge() or not _node():
            out.append("WhatsApp köprüsü kurulu değil (LLM → Kurulum → WhatsApp köprüsü → Kur)")
        if not wa["number"]:
            out.append("WhatsApp: kendi numaranı gir (ülke koduyla, + olmadan)")
        if not paired():
            out.append("WhatsApp: önce telefonla QR eşleştirmesi yap")
    if not s["model_id"]:
        out.append("Model seç")
    if int(s["ctx"]) < MIN_CTX:
        out.append("Hermes en az 64k context ister")
    return out


def start():
    with _lock:
        if running():
            return status()
        if _pair.get("state") in ("starting", "qr"):
            raise RuntimeError("WhatsApp eşleştirmesi sürüyor; bitince ya da iptal edince başlat")
        s = settings()
        problems = _checks(s)
        if problems:
            raise ValueError("Geçit başlamadı: " + "; ".join(problems))
        from .llm_proxy import base_url
        port = int(CFG["llm"].get("server_port") or 8080)
        base = base_url(s["model_pc"], port, f"hermes-gateway@{CFG['name']}")
        bridge = _bridge() if s["whatsapp"]["enabled"] else None
        if bridge:
            _bridge_stamp(bridge)
        (home() / "config.yaml").write_text(config_text(s, base, llm.api_key(), bridge), encoding="utf-8")
        token = wincred.read(TG_SECRET) if s["telegram"]["enabled"] else None
        node = _node()
        env = gateway_env(s, token, node.parent if node else None)
        work = home() / "calisma"  # an empty folder: Hermes reads AGENTS.md and the like from its cwd
        work.mkdir(exist_ok=True)
        _rotate_log()
        argv = [str(_hermes_exe()), "gateway", "run", "--replace", "--external-supervisor", "-v"]
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} ikiz geçidi başlatıyor "
                     f"(model {s['model_id']} @ {s['model_pc']}) =====\n")
            fh.flush()
            kw = dict(cwd=str(work), env=env, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            try:
                proc = subprocess.Popen(argv, creationflags=NO_WINDOW | NEW_GROUP | BREAKAWAY, **kw)
            except OSError:  # the job ikiz runs in does not allow breakaway
                proc = subprocess.Popen(argv, creationflags=NO_WINDOW | NEW_GROUP, **kw)
        created = psutil.Process(proc.pid).create_time()
        STATE_PATH.write_text(json.dumps({"pid": proc.pid, "created": created, "started": time.time(),
                                          "hash": _settings_hash(s)}), encoding="utf-8")
        threading.Thread(target=_reap, args=(proc,), daemon=True).start()
    # a gateway that quits at once (bad config, port in use...) is reported here, not later
    t0 = time.time()
    while time.time() - t0 < 8:
        if proc.poll() is not None:
            _drop_state()
            raise RuntimeError(f"Geçit {time.time() - t0:.0f} sn içinde kapandı (kod {proc.returncode}): "
                               + " | ".join(log_tail(6)))
        time.sleep(0.5)
    bus.emit("gateway", "Mesajlaşma geçidi başladı", f"{CFG['name']} · model {s['model_id']} @ {s['model_pc']}",
             "success")
    return status()


def _reap(proc):
    code = proc.wait()
    st = _state()
    if st.get("pid") == proc.pid and not st.get("stopping"):
        _drop_state()
        bus.emit("gateway", f"Mesajlaşma geçidi kapandı (kod {code})", " | ".join(log_tail(4))[-400:], "error")


def stop():
    with _lock:
        p = _proc()
        if p:
            st = _state()
            STATE_PATH.write_text(json.dumps({**st, "stopping": True}), encoding="utf-8")
            kill_tree(p.pid)  # the bridge (node) is its child and goes with it
            try:
                p.wait(10)
            except psutil.Error:
                pass
        _drop_state()
    return status()


def autostart():
    """Called once when ikiz starts (after logon): start the gateway when the user asked for it."""
    s = settings()
    if not s["autostart"] or running():
        return
    time.sleep(20)  # let discovery find the model PC first
    try:
        start()
    except Exception as e:  # noqa: BLE001 - shown as a notification, ikiz keeps running
        bus.emit("gateway", "Mesajlaşma geçidi otomatik başlamadı", str(e)[:400], "error")


# ---- status and logs ---------------------------------------------------------------

def _secrets():
    out = [llm.api_key()]
    try:
        tok = wincred.read(TG_SECRET)
        if tok:
            out.append(tok)
    except OSError:
        pass
    return [x for x in out if x]


_TOKENISH = re.compile(r"(?<!\d)\d{5,15}:[A-Za-z0-9_-]{30,64}(?![A-Za-z0-9_-])")  # also inside .../bot<token>/...


def mask(text, secrets=None):
    for sec in secrets if secrets is not None else _secrets():
        text = text.replace(sec, "••••")
    return _TOKENISH.sub("••••", text)


def log_tail(n=200):
    try:
        with open(LOG_PATH, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 96_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    secrets = _secrets()
    return [mask(x, secrets) for x in lines[-n:]]


def _hermes_state():
    try:
        d = json.loads((home() / "gateway_state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    plats = {k: {"state": v.get("state"), "error": mask(str(v.get("error_message") or ""))[:300] or None}
             for k, v in (d.get("platforms") or {}).items() if isinstance(v, dict)}
    return {"state": d.get("gateway_state"), "platforms": plats, "active": d.get("active_agents"),
            "updated": d.get("updated_at")}


def _only_on(h, s):
    """Hermes keeps platform entries from earlier runs in gateway_state.json: show only the switched-on ones."""
    if h.get("platforms"):
        h["platforms"] = {k: v for k, v in h["platforms"].items() if (s.get(k) or {}).get("enabled")}
    return h


def status():
    s = settings()
    p = _proc()
    st = _state() if p else {}
    tools = [{**t, "on": t["id"] in s["tools"], "locked": False} for t in TOOLSETS]
    tools += [{**t, "on": False, "locked": True} for t in LOCKED]
    return {
        "pc": CFG["name"],
        "settings": s,
        "installed": {"hermes": bool(_hermes_exe()), "bridge": bool(_bridge()), "node": bool(_node())},
        "telegram_token": wincred.exists(TG_SECRET),
        "whatsapp_paired": paired(),
        "running": bool(p),
        "pid": p.pid if p else None,
        "since": st.get("started"),
        "restart_needed": bool(p) and st.get("hash") != _settings_hash(s),
        "hermes": _only_on(_hermes_state(), s) if p else {},
        "problems": _checks(s),
        "pairing": pair_status(svg=False),
        "tools": tools,
        "commands": USER_COMMANDS,
        "min_ctx": MIN_CTX,
    }


# ---- WhatsApp pairing (QR) -----------------------------------------------------------

def pair_start():
    with _lock:
        if _pair.get("state") in ("starting", "qr"):
            return pair_status()
        if running():
            raise RuntimeError("Eşleştirmeden önce geçidi durdur (ikisi aynı WhatsApp oturumunu kullanır)")
        bridge, node = _bridge(), _node()
        if not bridge or not node:
            raise FileNotFoundError("WhatsApp köprüsü kurulu değil (LLM → Kurulum → WhatsApp köprüsü → Kur)")
        mode = settings()["whatsapp"]["mode"]
        sess = session_dir()
        sess.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("WHATSAPP_", "IKIZ_"))}
        env.update(WHATSAPP_MODE=mode, HOME=str(home()))
        proc = subprocess.Popen([str(node), str(bridge), "--pair-only", "--pair-json", "--session", str(sess),
                                 "--mode", mode], cwd=str(bridge.parent), env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        _pair.clear()
        _pair.update(state="starting", pid=proc.pid, started=time.time(), qr=None, error=None, user=None, mode=mode)
        threading.Thread(target=_pair_read, args=(proc,), daemon=True).start()
        threading.Timer(300, _pair_timeout, args=(proc.pid,)).start()
    return pair_status()


def _pair_read(proc):
    tail = []
    for raw in iter(proc.stdout.readline, b""):
        line = raw.decode("utf-8", "replace").strip()
        try:
            ev = json.loads(line) if line.startswith("{") else None
        except ValueError:
            ev = None
        if not isinstance(ev, dict):
            if line:
                tail = (tail + [line[:300]])[-5:]
            continue
        kind = ev.get("event")
        if _pair.get("pid") != proc.pid:
            continue
        if kind == "qr" and ev.get("qr"):
            _pair.update(state="qr", qr=str(ev["qr"]), qr_at=time.time())
        elif kind == "connected":
            user = ev.get("user") or {}
            _pair.update(state="connected", qr=None, user=user.get("name") or "bağlandı")
        elif kind == "error":
            _pair.update(state="error", qr=None, error=str(ev.get("error") or "bilinmeyen hata")[:300])
    code = proc.wait()
    if _pair.get("pid") == proc.pid and _pair.get("state") in ("starting", "qr"):
        _pair.update(state="error", qr=None,
                     error=f"köprü kapandı (kod {code})" + (": " + " | ".join(tail) if tail else ""))
    if _pair.get("pid") == proc.pid and _pair.get("state") == "connected":
        bus.emit("gateway", "WhatsApp eşleşti", "Geçidi başlatabilirsin", "success")


def _pair_timeout(pid):
    if _pair.get("pid") == pid and _pair.get("state") in ("starting", "qr"):
        kill_tree(pid)
        _pair.update(state="error", qr=None, error="5 dakikada eşleşme olmadı; tekrar dene")


def pair_cancel():
    pid = _pair.get("pid")
    if pid and _pair.get("state") in ("starting", "qr"):
        _pair.update(state="cancelled", qr=None)
        kill_tree(pid)
    return pair_status()


def _qr_svg(data):
    """The QR as SVG, drawn by the qrcode package in Hermes' own venv (no image library needed)."""
    if data in _qr_cache:
        return _qr_cache[data]
    py = toolbox.tool_dir(TOOL) / "venv" / "Scripts" / "python.exe"
    code = ("import sys, qrcode, qrcode.image.svg as s\n"
            "img = qrcode.make(sys.stdin.read(), image_factory=s.SvgPathImage, box_size=8, border=2)\n"
            "sys.stdout.write(img.to_string(encoding='unicode'))")
    r = subprocess.run([str(py), "-I", "-c", code], input=data.encode(), capture_output=True, timeout=30,
                       creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError("QR çizilemedi: " + r.stderr.decode("utf-8", "replace")[-200:])
    svg = r.stdout.decode("utf-8")
    _qr_cache.clear()
    _qr_cache[data] = svg
    return svg


def pair_status(svg=True):
    out = {k: _pair.get(k) for k in ("state", "error", "user", "started", "qr_at", "mode")}
    out["paired"] = paired()
    if svg and _pair.get("state") == "qr" and _pair.get("qr"):
        try:
            out["qr_svg"] = _qr_svg(_pair["qr"])
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            out["qr_error"] = str(e)
    return out


def unlink():
    """Forgets this PC's WhatsApp login (the phone still lists the device until it is removed there)."""
    with _lock:
        if running():
            raise RuntimeError("Önce geçidi durdur")
        if _pair.get("state") in ("starting", "qr"):
            raise RuntimeError("Önce eşleştirmeyi iptal et")
        shutil.rmtree(session_dir(), ignore_errors=True)
        _pair.clear()
        _pair["state"] = "idle"
    return status()
