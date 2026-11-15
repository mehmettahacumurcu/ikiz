"""Chat harnesses for local models: after a model is started in the panel, an outside chat/agent app (opencode,
Goose...) opens in a new window on this PC, already pointed at that model's llama-server.

The user's own configs of these apps are never touched: ikiz passes its settings through a separate config file
(opencode: OPENCODE_CONFIG, merged over the user's) or command-line options and environment variables (Goose).
Each harness also gets a small stdio MCP server (mcp_local.py) with an ask_claude tool, so the local model can
consult Claude through this agent. Harness sessions can be listed / deleted from the panel through their CLIs.
"""
import calendar
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil

from . import llm
from .config import CFG, CONFIG_PATH, LOG_DIR
from .system import NO_WINDOW

NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
MCP_LOCAL = Path(__file__).with_name("mcp_local.py")

# name, how to find it (relative to <drive>:\llm\apps or on PATH), what it is
HARNESSES = [
    {"id": "opencode", "name": "opencode", "kind": "terminal", "apps": [r"opencode-cli\opencode.exe"], "path": ["opencode"],
     "about": "Terminalde çalışan ajan/sohbet arayüzü. Düşünmeyi ayrı gösterir, MCP destekler, oturumları saklar.",
     "home": "https://opencode.ai"},
    {"id": "goose", "name": "Goose", "kind": "terminal", "apps": [r"goose-cli\goose-package\goose.exe",
                                                                 r"Goose\dist-windows\resources\bin\goose.exe"],
     "path": ["goose"], "about": "Block'un açık kaynak ajanı (CLI). MCP eklentileri temel tasarımında; oturumları saklar.",
     "home": "https://block.github.io/goose"},
    {"id": "pi", "name": "pi", "kind": "terminal", "apps": [], "path": ["pi"],
     "about": "Minimal terminal ajanı (pi.dev). Node.js ve Git Bash gerekir; MCP yerleşik değil.",
     "home": "https://pi.dev", "install": "Node.js + npm install -g @earendil-works/pi-coding-agent"},
    {"id": "hermes", "name": "Hermes Agent", "kind": "terminal", "apps": [], "path": ["hermes"],
     "about": "Nous Research'ün genel asistanı (hafıza, beceriler, MCP). Native Windows desteği yeni; en az 64k context ister.",
     "home": "https://hermes-agent.nousresearch.com", "install": "PowerShell: iex (irm https://hermes-agent.nousresearch.com/install.ps1)"},
]
LAUNCHABLE = {"opencode", "goose"}


def _drives():
    return [p.mountpoint for p in psutil.disk_partitions(all=False) if p.fstype and "cdrom" not in p.opts]


def find(hid):
    h = next((x for x in HARNESSES if x["id"] == hid), None)
    if not h:
        raise LookupError(f"Bilinmeyen harness: {hid}")
    own = ((CFG["llm"].get("harness_paths") or {}).get(hid) or "").strip()
    if own and Path(own).is_file():
        return h, Path(own)
    for d in [str(llm.home().parent)] + _drives():
        for rel in h["apps"]:
            p = Path(d) / "llm" / "apps" / rel
            if p.is_file():
                return h, p
    for name in h["path"]:
        w = shutil.which(name)
        if w:
            return h, Path(w)
    return h, None


def available():
    out = []
    for h in HARNESSES:
        _, exe = find(h["id"])
        out.append({k: v for k, v in h.items() if k not in ("apps", "path")} |
                   {"installed": bool(exe), "exe": str(exe) if exe else None, "launchable": h["id"] in LAUNCHABLE})
    return {"pc": CFG["name"], "harnesses": out, "default": CFG["llm"].get("harness") or "opencode"}


def _python():
    exe = Path(sys.executable)
    con = exe.with_name("python.exe")  # pythonw has no stdio: the MCP server needs a console python
    return str(con if con.is_file() else exe)


def _mcp_env():
    # the token stays in config.json: mcp_local.py reads it from there (it must not show up on command lines)
    return {"IKIZ_CONFIG_FILE": str(CONFIG_PATH), "IKIZ_CLAUDE_MODEL": CFG["llm"].get("claude_model") or "sonnet",
            "PYTHONIOENCODING": "utf-8"}


def _base_url(model_pc, port):
    from .llm_chat import server_url
    return server_url(model_pc, port)


def _work_dir():
    d = Path(CFG["llm"].get("harness_dir") or Path.home() / "llm-sohbet")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _opencode(exe, m, base, ctx, session=None):
    cfg_dir = LOG_DIR / "harness"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    think = (m.get("thinking") or {}).get("type", "none") != "none"
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "provider": {"ikiz": {"npm": "@ai-sdk/openai-compatible", "name": "ikiz (yerel model)",
                              "options": {"baseURL": f"{base}/v1", "apiKey": "yerel"},
                              "models": {m["id"]: {"name": m["name"], "tool_call": True, "reasoning": think,
                                                   "limit": {"context": ctx, "output": min(32768, ctx // 2)}}}}},
        "model": f"ikiz/{m['id']}", "small_model": f"ikiz/{m['id']}",
        "mcp": {"ikiz-claude": {"type": "local", "command": [_python(), str(MCP_LOCAL)], "enabled": True,
                                "environment": _mcp_env()}},
        "share": "disabled", "autoupdate": False,
    }
    path = cfg_dir / "opencode-ikiz.json"
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    argv = [str(exe), "-m", f"ikiz/{m['id']}"]
    if session:
        argv += ["-s", session]
    return argv, {"OPENCODE_CONFIG": str(path)}


def _goose(exe, m, base, ctx, session=None):
    ext = " ".join(f"{k}={v}" for k, v in _mcp_env().items() if k != "PYTHONIOENCODING")
    argv = [str(exe), "session", "--provider", "openai", "--model", m["id"],
            "--with-extension", f'ikiz-claude:{ext} "{_python()}" "{MCP_LOCAL}"']
    if session:
        argv += ["--resume", "--session-id", session]
    env = {"OPENAI_HOST": base, "OPENAI_BASE_PATH": "v1/chat/completions", "OPENAI_API_KEY": "yerel",
           "GOOSE_PROVIDER": "openai", "GOOSE_MODEL": m["id"], "GOOSE_CONTEXT_LIMIT": str(ctx)}
    return argv, env


def launch(hid, model_pc, port, model_id, ctx=None, session=None):
    """Opens harness `hid` in a new console window on this PC, talking to model_id on model_pc's llama-server."""
    h, exe = find(hid)
    if not exe:
        raise FileNotFoundError(f"{h['name']} bu PC'de ({CFG['name']}) kurulu değil" +
                                (f". Kurulum: {h['install']}" if h.get("install") else ""))
    if hid not in LAUNCHABLE:
        raise ValueError(f"{h['name']} için ikiz'den başlatma henüz yok")
    m = llm.find_model(model_id)
    base = _base_url(model_pc, port)
    ctx = int(ctx or 32768)
    argv, env = (_opencode if hid == "opencode" else _goose)(exe, m, base, ctx, session)
    full_env = {**os.environ, **env}
    for k in ("IKIZ_CONFIG", "IKIZ_LOG_DIR", "IKIZ_LLM_CHATS"):  # a test agent's paths must not leak into the app
        full_env.pop(k, None)
    proc = subprocess.Popen(argv, cwd=_work_dir(), env=full_env, creationflags=NEW_CONSOLE)
    return {"ok": True, "pid": proc.pid, "harness": h["name"], "pc": CFG["name"], "model": m["name"], "endpoint": base}


# ---- sessions --------------------------------------------------------------

def _run(argv, timeout=30):
    # in the folder harnesses are opened in: opencode lists that folder's sessions (= the ones opened from ikiz)
    r = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
                       cwd=_work_dir())
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def _json_in(text):
    m = re.search(r"(\[.*\]|\{.*\})", text, re.S)
    return json.loads(m.group(1)) if m else []


def sessions(limit=40):
    """Sessions of the harnesses that were opened from ikiz (their folder is the harness work dir); the user's
    other sessions in these apps are left out, so the panel never deletes them."""
    out, work = [], os.path.normcase(str(_work_dir()))
    for hid in ("opencode", "goose"):
        _, exe = find(hid)
        if not exe:
            continue
        try:
            if hid == "opencode":
                _, so, _ = _run([str(exe), "session", "list", "--format", "json", "-n", str(limit)])
                for s in _json_in(so):
                    out.append({"harness": hid, "id": s["id"], "title": s.get("title") or s["id"],
                                "updated": (s.get("updated") or 0) / 1000, "dir": s.get("directory")})
            else:
                _, so, _ = _run([str(exe), "session", "list", "--format", "json", "--limit", str(limit),
                                 "--working_dir", str(_work_dir())])
                for s in _json_in(so):
                    ts = s.get("updated_at") or s.get("modified") or s.get("created_at") or 0
                    if isinstance(ts, str):
                        try:
                            ts = calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))  # goose writes UTC
                        except ValueError:
                            ts = 0
                    out.append({"harness": hid, "id": s.get("id"), "title": s.get("name") or s.get("description") or s.get("id"),
                                "updated": ts, "dir": s.get("working_dir")})
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            continue
    out = [s for s in out if s["id"] and os.path.normcase(str(s.get("dir") or "")) == work]
    return sorted(out, key=lambda s: s["updated"] or 0, reverse=True)


def delete_session(hid, sid):
    if not re.fullmatch(r"[\w.-]{3,80}", sid or ""):
        raise ValueError("Geçersiz oturum kimliği")
    _, exe = find(hid)
    if not exe:
        raise FileNotFoundError(f"{hid} bu PC'de yok")
    if not any(s["harness"] == hid and s["id"] == sid for s in sessions(200)):
        raise PermissionError("Yalnızca ikiz'den açılmış sohbet uygulaması oturumları buradan silinebilir")
    if hid == "goose":
        # goose asks for a confirmation and needs a real console for it: open one, the user presses Enter there
        subprocess.Popen([str(exe), "session", "remove", "--session-id", sid], cwd=_work_dir(), creationflags=NEW_CONSOLE)
        return {"ok": True, "confirm_in_window": True}
    argv = [str(exe), "session", "delete", sid]
    code, so, se = _run(argv)
    if code != 0:
        raise RuntimeError(f"{hid} oturumu silinemedi: {(se or so).strip()[-300:]}")
    return {"ok": True}
