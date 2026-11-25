"""Goose Desktop as ikiz's GUI agent: a chat window like Claude Code's, with tool approvals, skills and session history,
pointed at the model the panel started, with every ikiz tool (both PCs, computer use) and the user's Claude Code MCP
servers and skills.

Everything stays in <ikiz>\\tools\\goose-desktop\\home (GOOSE_PATH_ROOT for the agent, --user-data-dir for the
Electron window), so a Goose the user installed is never touched. On every launch ikiz writes:
  - config/custom_providers/custom_ikiz.json: an OpenAI-compatible provider for the model's llama-server, with its
    context size and supports_vision (the running server's own answer: started with --mmproj), so pasted images and
    screenshots reach the model
  - config/config.yaml: provider, model, telemetry off; GOOSE_MODE smart_approve only when the user has not chosen a
    mode in the app; the extensions ikiz manages (ikiz = mcp_gui.py, kariyer, cc-<name> from Claude Code) are
    replaced, every other extension the user added in the app stays
  - config/permission.yaml: for ikiz's tools and Goose's own shell/write/edit, "ask before" or "always allow"
    (see mcp_gui.py); the user's other choices stay
  - config/skills: ikiz's skills and the Claude Code plugin skills (gui_esitle.py)
The API key reaches Goose only as an environment variable of its process, never in a file. A second launch (another
model) closes the running window first: Goose keeps its sessions on disk.
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

import psutil

from . import gui_esitle, llm, toolbox
from .config import CFG

HID = "goose-desktop"
PROVIDER = "custom_ikiz"
KEY_ENV = "IKIZ_LLM_API_KEY"
MANAGED_FILE = "ikiz-yonetilen.json"
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
MCP_GUI = Path(__file__).with_name("mcp_gui.py")
MCP_ENV = Path(__file__).with_name("mcp_env.py")
# Goose's own tools (developer extension, unprefixed): commands and file writes ask, reading does not
GOOSE_ASK = ["shell", "write", "edit"]
GOOSE_ALLOW = ["tree", "read_image"]


def home():
    return toolbox.home_dir(HID)


def config_dir():
    d = home() / "config"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- config.yaml: a few top-level keys and the extensions ikiz manages, the rest as the app wrote it --------------

def _y(v):
    return json.dumps(v, ensure_ascii=False)  # JSON is valid YAML (flow style)


def _blocks(text):
    """Top-level blocks: [[key or None, [lines]]] (a block is its key line plus the indented/blank lines after)."""
    out = []
    for line in text.splitlines():
        m = re.match(r"^([^\s#][^:]*):(\s|$)", line)
        if m:
            out.append([m.group(1).strip().strip("'\""), [line]])
        elif out:
            out[-1][1].append(line)
        else:
            out.append([None, [line]])
    return out


def _children(lines):
    """Children of a block-style mapping (the lines after its key line): [[name, [lines]]]."""
    out = []
    for line in lines:
        m = re.match(r"^  (?! )(['\"]?)(.+?)\1:(\s|$)", line)
        if m:
            out.append([m.group(2), [line]])
        elif out:
            out[-1][1].append(line)
        elif line.strip():
            out.append([None, [line]])
    return out


def update_yaml(text, top=None, top_if_missing=None, extensions=None, drop=()):
    """Sets top-level scalar keys, adds missing ones, replaces/removes children of `extensions`."""
    top, top_if_missing, extensions = top or {}, top_if_missing or {}, extensions or {}
    blocks = _blocks(text)
    keys = {b[0] for b in blocks}
    for b in blocks:
        if b[0] in top:
            b[1] = [f"{b[0]}: {_y(top[b[0]])}"]
    for k, v in {**{k: v for k, v in top_if_missing.items() if k not in keys}, **top}.items():
        if k not in keys:
            blocks.append([k, [f"{k}: {_y(v)}"]])
            keys.add(k)
    ext = next((b for b in blocks if b[0] == "extensions"), None)
    if ext is None:
        ext = ["extensions", ["extensions:"]]
        blocks.append(ext)
    head = ext[1][0]
    inline = head.split(":", 1)[1].strip()
    kids = [] if inline in ("", "{}") else None
    if kids is None:  # a flow mapping on one line (never written by Goose): keep it as JSON
        try:
            cur = json.loads(inline)
        except ValueError:
            cur = {}
        kids = [[k, [f"  {k}: {_y(v)}"]] for k, v in cur.items()]
    else:
        kids = _children(ext[1][1:])
    gone = set(drop) | set(extensions)
    kids = [c for c in kids if c[0] not in gone]
    kids += [[k, [f"  {k}: {_y(v)}"]] for k, v in extensions.items()]
    ext[1] = ["extensions:"] + [line for c in kids for line in c[1]] if kids else ["extensions: {}"]
    out = "\n".join(line for b in blocks for line in b[1]).rstrip() + "\n"
    return out


# ---- permission.yaml -----------------------------------------------------------------------------------------------

LEVELS = ("always_allow", "ask_before", "never_allow")


def parse_permissions(text):
    data, principal, level = {}, None, None
    for line in (text or "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"^([^\s:][^:]*):\s*(\{\})?\s*$", line)
        if m:
            principal = m.group(1).strip()
            data.setdefault(principal, {k: [] for k in LEVELS})
            level = None
            continue
        m = re.match(r"^\s+(always_allow|ask_before|never_allow):\s*(\[.*\])?\s*$", line)
        if m and principal:
            level = m.group(1)
            if m.group(2) and m.group(2) != "[]":
                try:
                    data[principal][level] = [str(x) for x in json.loads(m.group(2))]
                except ValueError:
                    data[principal][level] = [x.strip().strip("'\"") for x in m.group(2)[1:-1].split(",") if x.strip()]
            continue
        m = re.match(r"^\s*-\s*(.+?)\s*$", line)
        if m and principal and level:
            data[principal][level].append(m.group(1).strip("'\""))
    return data


def merge_permissions(text, ask, allow):
    """The user's permission choices, with ikiz's tools forced to `ask` / `allow`."""
    data = parse_permissions(text)
    user = data.setdefault("user", {k: [] for k in LEVELS})
    ours = set(ask) | set(allow)
    for k in LEVELS:
        user[k] = [t for t in user.get(k, []) if t not in ours]
    user["ask_before"] = sorted(set(user["ask_before"]) | set(ask))
    user["always_allow"] = sorted(set(user["always_allow"]) | set(allow))
    lines = []
    for principal, levels in data.items():
        lines.append(f"{principal}:")
        for k in LEVELS:
            lines.append(f"  {k}: {_y(sorted(set(levels.get(k, []))))}")
    return "\n".join(lines) + "\n"


def _ikiz_tool_lists():
    """(ask, allow) as Goose names them: <extension>__<tool> for ikiz's, plain names for Goose's own."""
    import ast
    src = MCP_GUI.read_text(encoding="utf-8")
    # the lists are plain set literals in mcp_gui.py: read them without importing it (it connects at import)
    ns = {}
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in ("READ_ONLY", "ASK", "ALLOW"):
            ns[node.targets[0].id] = set(ast.literal_eval(node.value))
    ask = [f"ikiz__{t}" for t in sorted(ns.get("ASK", ()))] + GOOSE_ASK
    allow = [f"ikiz__{t}" for t in sorted(ns.get("READ_ONLY", set()) | ns.get("ALLOW", set()))] + GOOSE_ALLOW
    return ask, allow


# ---- writing the configuration -------------------------------------------------------------------------------------

def _provider(m, base, ctx, vision):
    return {"name": PROVIDER, "engine": "openai", "display_name": "ikiz (yerel model)",
            "description": "ikiz'in panelden başlattığı yerel model (llama-server)", "api_key_env": KEY_ENV,
            "base_url": f"{base}/v1/chat/completions",
            "models": [{"name": m["id"], "context_limit": ctx, "supports_vision": bool(vision)}],
            "headers": None, "timeout_seconds": 1800, "supports_streaming": True, "requires_auth": True,
            "skip_canonical_filtering": True}


def _env_args(env):
    """--env KEY=VALUE pairs: Goose Desktop drops an extension's `envs` when it opens a session (the CLI keeps them),
    so the (non-secret) settings go on the command line too."""
    out = []
    for k, v in env.items():
        out += ["--env", f"{k}={v}"]
    return out


def _extensions(m, base, exts_from_claude):
    from . import harness
    env = {k: v for k, v in harness._mcp_env(HID, m, memory_in_mcp=True).items() if v}
    out = {"ikiz": {"enabled": True, "type": "stdio", "name": "ikiz",
                    "description": "ikiz: iki PC'yi yönetme, dosyalar, komutlar, Claude, yerel modeller, hafıza, "
                                   "e-posta/WhatsApp (okuma), ekran kontrolü",
                    "cmd": harness._python(), "args": [str(MCP_GUI)] + _env_args(env), "envs": env, "env_keys": [],
                    "timeout": 1900, "bundled": None}}
    k = harness._kariyer(base)
    if k:
        out["kariyer"] = {"enabled": True, "type": "stdio", "name": "kariyer",
                          "description": "Kariyer asistanı (ilan, uygunluk, CV, başvuru hazırlığı)",
                          "cmd": harness._python(), "args": [str(MCP_ENV)] + _env_args(k[1]) + ["--"] + k[0],
                          "envs": k[1], "env_keys": [], "timeout": 900, "bundled": None}
    for name, ext in exts_from_claude.items():
        ext = dict(ext)
        if ext.get("type") == "stdio" and ext.get("envs"):  # same reason as above: settings on the command line
            ext["args"] = [str(MCP_ENV)] + _env_args(ext["envs"]) + ["--", ext["cmd"]] + list(ext.get("args") or [])
            ext["cmd"] = harness._python()
        out[name] = ext
    return out


def server_vision(m, model_pc=""):
    """Can the running server see images? Its own answer (started with --mmproj: the catalog's vision projector is
    downloaded) from the PC that runs it; the catalog's vision flag only when that PC cannot be asked."""
    from . import harness
    try:
        if not model_pc or model_pc.lower() == CFG["name"].lower():
            info = llm.server_info()
        else:
            import httpx

            from .config import peer_by_name
            p = peer_by_name(model_pc)
            r = httpx.get(f"{p['url']}/api/llm", timeout=8,
                          headers={"Authorization": f"Bearer {p.get('token') or CFG['token']}",
                                   "X-Ikiz-Target": p["name"]})
            info = r.json().get("server") or {}
        if info.get("running") and info.get("model_id") in (None, m["id"]):
            return bool(info.get("vision"))
    except Exception:  # noqa: BLE001 - an older or unreachable agent: fall back to the catalog
        pass
    return harness._vision(m)


def write_config(m, base, ctx, model_pc=""):
    """Writes the provider, config.yaml, permission.yaml and skills; returns the Claude Code sync report."""
    cdir = config_dir()
    vision = server_vision(m, model_pc)
    prov = cdir / "custom_providers"
    prov.mkdir(parents=True, exist_ok=True)
    (prov / f"{PROVIDER}.json").write_text(json.dumps(_provider(m, base, ctx, vision), ensure_ascii=False, indent=2),
                                           encoding="utf-8")
    exts_cc, report = gui_esitle.sync(cdir, CFG.get("port", 7777))
    exts = _extensions(m, base, exts_cc)
    try:
        managed_before = set(json.loads((cdir / MANAGED_FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        managed_before = set()
    cfg_path = cdir / "config.yaml"
    try:
        text = cfg_path.read_text(encoding="utf-8")
    except OSError:
        text = "# Goose settings; ikiz updates the provider, the model and its own extensions on every launch\n"
    text = update_yaml(text,
                       top={"GOOSE_PROVIDER": PROVIDER, "GOOSE_MODEL": m["id"], "GOOSE_TELEMETRY_ENABLED": False},
                       top_if_missing={"GOOSE_MODE": "smart_approve"},
                       extensions=exts, drop=managed_before - set(exts))
    cfg_path.write_text(text, encoding="utf-8")
    (cdir / MANAGED_FILE).write_text(json.dumps(sorted(exts)), encoding="utf-8")
    perm = cdir / "permission.yaml"
    ask, allow = _ikiz_tool_lists()
    try:
        old = perm.read_text(encoding="utf-8")
    except OSError:
        old = ""
    perm.write_text(merge_permissions(old, ask, allow), encoding="utf-8")
    report.update(model=m["id"], vision=bool(vision), ctx=ctx, uzantilar=sorted(exts))
    gui_esitle.save_report(cdir, report)
    return report


def process_env(m, ctx):
    env = {"GOOSE_PROVIDER": PROVIDER, "GOOSE_MODEL": m["id"], "GOOSE_DEFAULT_PROVIDER": PROVIDER,
           "GOOSE_DEFAULT_MODEL": m["id"], "GOOSE_CONTEXT_LIMIT": str(ctx), KEY_ENV: llm.api_key(),
           "GOOSE_LOCALE": "tr", "GOOSE_DISABLE_AUTO_DOWNLOAD": "1", "GOOSE_TELEMETRY_ENABLED": "false"}
    node = toolbox.path_of("node")
    if node:  # MCP servers started with npx find ikiz's Node.js (Goose's npx shim wants Node 22+)
        env["PATH"] = f"{node.parent};{os.environ.get('PATH', '')}"
    return env


# ---- the running app -----------------------------------------------------------------------------------------------

def processes():
    root = os.path.normcase(str(toolbox.tool_dir(HID).resolve())) + os.sep
    out = []
    for p in psutil.process_iter(["exe", "name"]):
        exe = p.info.get("exe")
        if exe and os.path.normcase(exe).startswith(root):
            out.append(p)
    return out


def close(wait=8.0):
    """Closes a running Goose Desktop of ikiz's (its window processes, goose serve and the extensions it started)."""
    procs = processes()
    if not procs:
        return 0
    tree = []
    for p in procs:
        try:
            tree += [p] + p.children(recursive=True)
        except psutil.Error:
            pass
    for p in tree:
        try:
            p.terminate()
        except psutil.Error:
            pass
    psutil.wait_procs(tree, timeout=wait)
    return len(procs)


def _front(before, timeout=30.0):
    """Finds the app's window (a new top-level window of a process under tools\\goose-desktop; winfront.find_new
    only knows terminal windows) and brings it forward. {"found", "front", "how", "title"}; never raises."""
    from . import winfront
    root = os.path.normcase(str(toolbox.tool_dir(HID).resolve())) + os.sep
    end = time.time() + timeout
    try:
        while time.time() < end:
            for hwnd, (_cls, title) in winfront.top_windows().items():
                if hwnd in before or not title:
                    continue
                try:
                    exe = psutil.Process(winfront._pid(hwnd)).exe()
                except (psutil.Error, OSError):
                    continue
                if os.path.normcase(exe).startswith(root):
                    time.sleep(0.8)  # let the window finish showing before asking for the foreground
                    how = winfront.bring_to_front(hwnd)
                    return {"found": True, "front": bool(how), "how": how, "title": title}
            time.sleep(0.3)
    except Exception as e:  # noqa: BLE001 - only a convenience
        return {"found": False, "front": False, "how": None, "title": "", "error": str(e)}
    return {"found": False, "front": False, "how": None, "title": ""}


def launch(h, exe, m, base, ctx, cwd, model_pc=""):
    """Opens the window (no console) pointed at `base`; returns what harness.launch reports to the panel."""
    from . import harness, winfront
    closed = close()
    report = write_config(m, base, ctx, model_pc)
    env = {**os.environ, **harness._env(HID), **process_env(m, ctx)}
    for k in ("IKIZ_CONFIG", "IKIZ_LOG_DIR", "IKIZ_LLM_CHATS", "ELECTRON_RUN_AS_NODE"):
        env.pop(k, None)
    electron = home() / "electron"
    electron.mkdir(parents=True, exist_ok=True)
    before = winfront.top_windows()
    t0 = time.time()
    proc = subprocess.Popen(exe + ["--dir", str(cwd), f"--user-data-dir={electron}"], cwd=str(cwd), env=env,
                            creationflags=DETACHED, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True)
    win = _front(before, timeout=30.0)
    code = proc.poll()
    out = {"ok": True, "pid": proc.pid, "harness": h["name"], "pc": CFG["name"], "model": m["name"],
           "endpoint": base, "window": win.get("title") or "Goose", "front": win.get("front"),
           "front_how": win.get("how"), "dir": str(cwd), "git": harness._is_git(cwd), "gui": True,
           "vision": report.get("vision"), "restarted": bool(closed),
           "synced": {k: sum(1 for r in report.get(k, []) if r["durum"] in ("aktarıldı", "doğrudan", "ikiz"))
                      for k in ("mcp", "skill")}}
    if code is not None and code != 0 and not processes():
        out.update(ok=False, exit=code, secs=round(time.time() - t0, 1), tail=[],
                   error=f"{h['name']} açılır açılmaz kapandı (çıkış kodu {code})")
    elif not win.get("found") and not processes():
        out.update(ok=False, error=f"{h['name']} başlamadı (penceresi görünmedi)")
    return out


def status():
    from . import ekran
    inst = bool(toolbox.path_of(HID))
    rep = gui_esitle.load_report(home() / "config") if inst else None
    return {"pc": CFG["name"], "installed": inst, "running": bool(processes()) if inst else False,
            "rapor": rep, "ekran": ekran.status()}


def resync():
    """Re-reads Claude Code's MCP servers and skills now (skills are written; extensions at the next launch)."""
    cdir = config_dir()
    _, report = gui_esitle.sync(cdir, CFG.get("port", 7777))
    old = gui_esitle.load_report(cdir) or {}
    report.update({k: old[k] for k in ("model", "vision", "ctx", "uzantilar") if k in old})
    report["not"] = "MCP sunucuları bir sonraki açılışta Goose'a yazılır."
    gui_esitle.save_report(cdir, report)
    return report
