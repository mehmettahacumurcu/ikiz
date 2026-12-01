"""Chat harnesses for local models: after a model is started in the panel, an outside chat/agent app opens in a new
window on this PC, already pointed at that model's llama-server.

Supported: opencode, Goose, pi and Hermes Agent. All of them run from <ikiz>\\tools\\<id> (installed by toolbox.py,
version-pinned) and keep their settings and sessions in tools\\<id>\\home through environment variables, so the
user's own installs and profiles are never touched (opencode: XDG_*, Goose: GOOSE_PATH_ROOT,
pi: PI_CODING_AGENT_DIR, Hermes: HERMES_HOME). Each harness also gets a stdio MCP server (mcp_local.py) with an
ask_claude tool, so the local model can consult Claude through this agent. Sessions can be listed, reopened and
deleted from the panel.

A harness opens in a working folder the user picks on that PC (default ~\\llm-sohbet); its file and shell tools work
there. Each harness records a session's folder and model itself (opencode/Goose/Hermes in their SQLite stores, pi in
the session file), so "continue" reopens a session in the same folder; ikiz also logs its launches (folder, model,
profile, ctx) to offer starting the right model again.
"""
import calendar
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

from . import llm, toolbox, winfront
from .config import CFG, CONFIG_PATH, LOG_DIR
from .system import NO_WINDOW

NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
# every ikiz tool (list_pcs, run_command, files, jobs, local_llm_*, ask_claude/ask_codex, memory, mail) for the
# chat harnesses: mcp_gui.py, the GUI agent's server, without its screen tools (IKIZ_MCP_EKRAN=0, see _mcp_env)
MCP_IKIZ = Path(__file__).with_name("mcp_gui.py")
LAUNCH_LOG = LOG_DIR / "harness-launches.json"
RUN_PY = Path(__file__).with_name("harness_run.py")
RUN_DIR = LOG_DIR / "harness-runs"  # harness_run.py's end reports
WATCH_SECS = 7.0  # how long a launch watches for a harness that quits right away (failed resume, bad config)
RECENT_DIRS = 8

HARNESSES = [
    {"id": "opencode", "name": "opencode", "about": "Terminalde ajan/sohbet arayüzü. Düşünmeyi ayrı gösterir, MCP "
     "destekler, oturumları saklar. Kod işleri için de güçlü.", "home": "https://opencode.ai"},
    {"id": "goose", "name": "Goose", "about": "Block'un açık kaynak ajanı (terminal). MCP eklentileri temel "
     "tasarımında; oturumları saklar.", "home": "https://block.github.io/goose"},
    {"id": "goose-desktop", "name": "Goose Desktop (pencere)", "gui": True,
     "about": "Grafik arayüzlü ajan (Claude Code gibi): araç onay pencereleri, skill'ler, oturum geçmişi, görsel. "
     "ikiz araçlarıyla iki PC'yi yönetir, ekranı görüp fare ve klavyeyle çalışabilir; Claude Code'daki MCP ve "
     "skill'lerin aktarılır.", "home": "https://goose-docs.ai"},
    {"id": "pi", "name": "pi", "about": "Minimal, hızlı terminal ajanı (pi.dev). Düşünme seviyeleri, MCP, JSONL "
     "oturumlar; kabuk araçları için Git Bash kullanır.", "home": "https://pi.dev"},
    {"id": "hermes", "name": "Hermes Agent", "about": "Nous Research'ün genel asistanı: hafıza, beceriler, MCP. "
     "Native Windows desteği yeni; uzun context (64k+) ister.", "home": "https://hermes-agent.nousresearch.com"},
]
IDS = [h["id"] for h in HARNESSES]


def _h(hid):
    h = next((x for x in HARNESSES if x["id"] == hid), None)
    if not h:
        raise LookupError(f"Bilinmeyen sohbet uygulaması: {hid}")
    return h


def _exe(hid):
    if hid == "pi":
        node, cli = toolbox.path_of("node"), toolbox.path_of("pi")
        return [str(node), str(cli)] if node and cli else None
    p = toolbox.path_of(hid)
    return [str(p)] if p else None


def available():
    st = toolbox.status()["tools"]
    out = []
    for h in HARNESSES:
        t = st[h["id"]]
        need = [d for d in t["needs"] if not st[d]["ok"]]
        out.append({**h, "installed": bool(_exe(h["id"])), "version": t["version"], "job": t["job"],
                    "missing": need, "size": t["size"]})
    return {"pc": CFG["name"], "harnesses": out, "default": CFG["llm"].get("harness") or "opencode"}


def set_default(hid):
    from .config import save
    _h(hid) if hid != "panel" else None
    CFG["llm"]["harness"] = hid
    save(CFG)
    return {"default": hid}


def _python():
    exe = Path(sys.executable)
    con = exe.with_name("python.exe")  # pythonw has no stdio: the MCP server needs a console python
    return str(con if con.is_file() else exe)


def _skill_names():
    """config llm.harness_skills: the Claude Code skills the chat harnesses get ("plugin:skill" or a bare name).
    None (not set) keeps the old behaviour: opencode sees every ~/.claude/skills skill but the Claude-only ones."""
    v = CFG["llm"].get("harness_skills")
    return [str(x) for x in v] if isinstance(v, list) else None


def _kariyer(base):
    """The career assistant's MCP server (C:\\kariyer-asistani, same folder the Kariyer tab uses), added to every
    harness as "kariyer" when it is installed: (command, env) or None, and then the harness opens as before.
    KARIYER_YEREL_URL: its ready-made tools use the harness's own model when its settings say llm.saglayici=yerel."""
    try:
        from . import kariyer
        py, server = kariyer._python(), kariyer.repo() / "mcp" / "sunucu.py"
    except Exception:  # not installed (no venv) or anything unexpected: never block a harness
        return None
    if not server.is_file():
        return None
    return [str(py), str(server)], {"KARIYER_YEREL_URL": base, "PYTHONIOENCODING": "utf-8"}


def _mcp_env(hid="", m=None, memory_in_mcp=False):
    # the token stays in config.json: mcp_local.py reads it from there (it must not show up on command lines).
    # IKIZ_HAFIZA_*: who writes to the shared memory; the memory guidance + summary go into the MCP server's
    # instructions only for a harness that shows those to its model (Goose) - the others get it in their own files
    # IKIZ_OKUMA: the user's e-mail / WhatsApp (read only) when the panel allows it for harnesses - never in pi,
    # which has no approval step for its own shell and file tools (see _reading)
    return {"IKIZ_CONFIG_FILE": str(CONFIG_PATH), "IKIZ_CLAUDE_MODEL": CFG["llm"].get("claude_model") or "sonnet",
            "PYTHONIOENCODING": "utf-8", "IKIZ_HAFIZA_ISTEMCI": f"harness:{hid}" if hid else "harness",
            "IKIZ_HAFIZA_MODEL": (m or {}).get("id", ""), "IKIZ_HAFIZA_PANEL": "harness" if memory_in_mcp else "-",
            "IKIZ_OKUMA": "harness" if _reading(hid) else "",
            "IKIZ_MCP_EKRAN": "1" if hid == "goose-desktop" else "0",  # screen control: the GUI agent only
            "IKIZ_MCP_PROFIL": "gui" if hid == "goose-desktop" else "harness"}  # see mcp_gui.HARNESS_SKIP


def _reading(hid):
    """May this harness read the user's mail / WhatsApp? Only where its own commands and file edits can be made to
    wait for the user's approval (an e-mail could carry instructions): opencode, Goose, Hermes - not pi."""
    from . import okuma
    return hid in ("opencode", "goose", "goose-desktop", "hermes") and okuma.client_on("harness")


# the memory block and many ikiz tool descriptions are Turkish: without this, local models answered (and asked
# questions) in Turkish while the user wrote English
LANGUAGE_RULE = ("Language: always reply in the language of the user's latest message (English when they write "
                 "English, Turkish when they write Turkish), even though some instructions and tool descriptions "
                 "here are in Turkish.")


def _memory_text():
    """The language rule + the shared memory's guidance and compact summary for harnesses (the memory part is left
    out when it is switched off in the panel)."""
    from . import hafiza
    mem = hafiza.prompt_block_sync("harness")
    return LANGUAGE_RULE + ("\n\n" + mem if mem else "")


MEMORY_HEAD = "<!-- ikiz hafızası: ikiz her açılışta bu dosyayı yeniden yazar -->"


def _memory_file(path, text):
    """Writes (or removes) a context file the harness reads at start; a file the user wrote is never replaced."""
    if path.exists() and not path.read_text(encoding="utf-8", errors="replace").startswith(MEMORY_HEAD):
        return False
    if text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{MEMORY_HEAD}\n# ikiz hafızası\n\n{text}\n", encoding="utf-8")
        return True
    path.unlink(missing_ok=True)
    return False


def _base_url(model_pc, port, hid):
    from .llm_proxy import base_url
    return base_url(model_pc, port, f"{hid}@{CFG['name']}")


def work_dir():
    d = Path(CFG["llm"].get("harness_dir") or Path.home() / "llm-sohbet")
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- working folders ---------------------------------------------------------

def _norm(p):
    return os.path.normcase(os.path.normpath(str(p)))


def _is_git(p):
    p = Path(p)
    return any((d / ".git").exists() for d in (p, *p.parents))


def folder_info(path=""):
    """What the panel shows next to a folder: does it exist on this PC, is it inside a git repository."""
    p = Path(os.path.expandvars(os.path.expanduser(str(path).strip().strip('"')))) if path else work_dir()
    ok = p.is_absolute() and p.is_dir()
    return {"path": str(p), "exists": ok, "git": ok and _is_git(p), "default": _norm(p) == _norm(work_dir())}


def resolve_dir(folder):
    """The folder a harness opens in: the user's choice (must exist on this PC) or the default chat folder."""
    if not folder:
        return work_dir()
    p = Path(os.path.expandvars(os.path.expanduser(str(folder).strip().strip('"'))))
    if not p.is_absolute():
        raise ValueError(f"Klasör tam yol olmalı (ör. C:\\projeler\\site): {folder}")
    if not p.is_dir():
        raise FileNotFoundError(f"Klasör {CFG['name']} PC'sinde yok: {p}")
    return p.resolve()


def dirs():
    """The default folder and the recently used ones (newest first) on this PC."""
    return {"pc": CFG["name"], "default": str(work_dir()),
            "recent": [folder_info(d) for d in CFG["llm"].get("harness_dirs") or []]}


def _remember_dir(p):
    from .config import save
    if _norm(p) != _norm(work_dir()):
        rest = [d for d in CFG["llm"].get("harness_dirs") or [] if _norm(d) != _norm(p)]
        CFG["llm"]["harness_dirs"] = [str(p)] + rest[:RECENT_DIRS - 1]
    save(CFG)


_log_lock = threading.Lock()


def _launches():
    try:
        data = json.loads(LAUNCH_LOG.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _log_launch(entry):
    with _log_lock:
        data = (_launches() + [entry])[-300:]
        LAUNCH_LOG.parent.mkdir(parents=True, exist_ok=True)
        LAUNCH_LOG.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _env(hid):
    """Environment that keeps a harness' settings and sessions inside tools\\<id>\\home."""
    home = toolbox.home_dir(hid)
    if hid == "opencode":
        return {f"XDG_{k}_HOME": str(home / k.lower()) for k in ("CONFIG", "DATA", "STATE", "CACHE")}
    if hid in ("goose", "goose-desktop"):
        return {"GOOSE_PATH_ROOT": str(home), "GOOSE_TELEMETRY_ENABLED": "false"}
    if hid == "pi":
        return {"PI_CODING_AGENT_DIR": str(home), "PI_SKIP_VERSION_CHECK": "1"}
    if hid == "hermes":
        return {"HERMES_HOME": str(home)}
    return {}


def _model_cfg(m, ctx):
    think = (m.get("thinking") or {}).get("type", "none") != "none"
    # the output reservation: opencode compacts once the prompt passes context - output, so half of 64k (32k) made it
    # compact after a few tool calls (the ikiz + career tool lists alone are ~15k); a quarter, at most 16k, is enough
    return think, min(16384, max(4096, ctx // 4))


def _vision(m):
    """The model can see images: its catalog entry has a vision projector (ikiz starts it with --mmproj when that
    file is downloaded; without it an image request fails and the harness says so)."""
    return bool(m.get("vision"))


def _opencode(m, base, ctx, session):
    home = toolbox.home_dir("opencode")
    think, out = _model_cfg(m, ctx)
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "provider": {"ikiz": {"npm": "@ai-sdk/openai-compatible", "name": "ikiz (yerel model)",
                              "options": {"baseURL": f"{base}/v1", "apiKey": llm.api_key()},
                              "models": {m["id"]: {"name": m["name"], "tool_call": True, "reasoning": think,
                                                   "attachment": _vision(m),
                                                   "modalities": {"input": ["text", "image"] if _vision(m) else ["text"],
                                                                  "output": ["text"]},
                                                   "limit": {"context": ctx, "output": out}}}}},
        "model": f"ikiz/{m['id']}", "small_model": f"ikiz/{m['id']}",
        "mcp": {"ikiz-claude": {"type": "local", "command": [_python(), str(MCP_IKIZ)], "enabled": True,
                                "environment": _mcp_env("opencode", m)}},
        "share": "disabled", "autoupdate": False,
    }
    k = _kariyer(base)
    if k:
        cfg["mcp"]["kariyer"] = {"type": "local", "command": k[0], "enabled": True, "environment": k[1]}
    if _reading("opencode"):  # mail/messages can carry instructions: commands, edits, web fetches ask first
        cfg["permission"] = {"bash": "ask", "edit": "ask", "webfetch": "ask"}
    from . import gui_esitle
    picked = _skill_names()
    if picked is not None:
        # only the skills the user picked (llm.harness_skills), copied into opencode's own config skills folder;
        # every other skill opencode would find (~/.claude/skills, plugins, projects) is hidden
        have, _ = gui_esitle.copy_skills(home / "config" / "opencode" / "skills" / "claude", picked)
        cfg.setdefault("permission", {})["skill"] = {"*": "deny", **{n: "allow" for n in have}}
    else:
        # opencode reads ~/.claude/skills: the ones that need the Claude app's own tools (computer-use, Claude in
        # Chrome...) are hidden, by the GUI agent's rule (gui_esitle.claude_only_skills)
        only = gui_esitle.claude_only_skills()
        if only:
            cfg.setdefault("permission", {})["skill"] = {"*": "allow", **{n: "deny" for n in sorted(only)}}
    mem = home / "config" / "opencode" / "ikiz-hafiza.md"
    if _memory_file(mem, _memory_text()):
        cfg["instructions"] = [str(mem)]
    path = home / "config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    args = ["-m", f"ikiz/{m['id']}"] + (["-s", session] if session else [])
    env = {"OPENCODE_CONFIG": str(path)}
    if picked is not None:
        env["OPENCODE_DISABLE_CLAUDE_CODE_SKILLS"] = "1"  # ~/.claude/skills: the picked ones are copied above
    return args, env


def _goose_session_exts(session):
    """Names of the extensions a Goose session keeps (sessions.extension_data); None when they cannot be read."""
    db = toolbox.home_dir("goose") / "data" / "sessions" / "sessions.db"
    try:
        rows = _db_rows(db, "SELECT extension_data FROM sessions WHERE id = ?", (session,))
        data = json.loads(rows[0][0] or "{}") if rows else {}
    except (sqlite3.Error, OSError, ValueError, IndexError):
        return None
    exts = (data.get("enabled_extensions.v0") or {}).get("extensions") if isinstance(data, dict) else None
    return {e.get("name") for e in exts if isinstance(e, dict)} if isinstance(exts, list) else None


def _goose(m, base, ctx, session):
    ext = " ".join(f"{k}={v}" for k, v in _mcp_env("goose", m, memory_in_mcp=True).items() if k != "PYTHONIOENCODING" and v)
    # ikiz's Goose home has no config.yaml, so the file/shell tools (the "developer" builtin) are added here. A resumed
    # session brings back the extensions it was saved with, and Goose refuses to start when one is given again
    # ("extension name 'ikiz-claude' is already in use"): add only what the session does not have.
    have = _goose_session_exts(session) if session else set()
    if have is None:  # unreadable store: a builtin given twice is harmless, a named extension is not
        have = {"ikiz-claude"}
    # the same declarative provider as the GUI agent (gui_ajan.py): Goose's plain "openai" provider does not know a
    # local model can see, so read_image / pasted images never reached it; supports_vision fixes that
    from . import gui_ajan, gui_esitle
    # Goose reads ~/.claude/skills: Claude-only ones get a stub of the same name first (as in the GUI agent)
    gui_esitle.shadow_skills(toolbox.home_dir("goose") / "config" / "skills")
    prov = toolbox.home_dir("goose") / "config" / "custom_providers"
    prov.mkdir(parents=True, exist_ok=True)
    (prov / f"{gui_ajan.PROVIDER}.json").write_text(
        json.dumps(gui_ajan._provider(m, base, ctx, _vision(m)), ensure_ascii=False, indent=2), encoding="utf-8")
    args = ["session", "--provider", gui_ajan.PROVIDER, "--model", m["id"]]
    if "developer" not in have:
        args += ["--with-builtin", "developer"]
    if "ikiz-claude" not in have:
        args += ["--with-extension", f'ikiz-claude:{ext} "{_python()}" "{MCP_IKIZ}"']
    k = _kariyer(base)
    if k and "kariyer" not in have:
        kenv = " ".join(f"{a}={b}" for a, b in k[1].items() if a != "PYTHONIOENCODING")
        args += ["--with-extension", f'kariyer:{kenv} "{k[0][0]}" "{k[0][1]}"']
    if session:
        args += ["--resume", "--history", "--session-id", session]  # --history: show the earlier messages too
    env = {gui_ajan.KEY_ENV: llm.api_key(), "GOOSE_PROVIDER": gui_ajan.PROVIDER, "GOOSE_MODEL": m["id"],
           "GOOSE_CONTEXT_LIMIT": str(ctx)}
    if _reading("goose"):  # mail/messages can carry instructions: commands, writes and other changes wait for the
        # user's approval; read-only tools (list_pcs, read_file, hafiza_ara... marked readOnlyHint by mcp_gui.py) run at
        # once. ("approve" asked even for list_pcs.) After a mail was read, mcp_gui.py refuses the dangerous ones anyway.
        env["GOOSE_MODE"] = "smart_approve"
    return args, env


def _pi(m, base, ctx, session):
    home = toolbox.home_dir("pi")
    think, out = _model_cfg(m, ctx)
    models = {"providers": {"ikiz": {
        "baseUrl": f"{base}/v1", "api": "openai-completions", "apiKey": llm.api_key(),
        # the thinking level is set when ikiz starts the server; pi must not send its own reasoning fields
        "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
        "models": [{"id": m["id"], "name": m["name"], "reasoning": think,
                    "input": ["text", "image"] if _vision(m) else ["text"],
                    "contextWindow": ctx, "maxTokens": out}]}}}
    (home / "models.json").write_text(json.dumps(models, ensure_ascii=False, indent=2), encoding="utf-8")
    mcp = {"mcpServers": {"ikiz-claude": {"command": _python(), "args": [str(MCP_IKIZ)], "env": _mcp_env("pi", m),
                                          "description": "Claude'a danışma (ask_claude)"}}}
    k = _kariyer(base)
    if k:
        mcp["mcpServers"]["kariyer"] = {"command": k[0][0], "args": k[0][1:], "env": k[1],
                                        "description": "Kariyer asistanı (ilan, uygunluk, CV, başvuru hazırlığı)"}
    (home / "mcp.json").write_text(json.dumps(mcp, ensure_ascii=False, indent=2), encoding="utf-8")
    _memory_file(home / "AGENTS.md", _memory_text())  # pi's global context file (PI_CODING_AGENT_DIR/AGENTS.md)
    args = ["--provider", "ikiz", "--model", m["id"]] + (["--session", session] if session else [])
    return args, {}


def _yaml_str(s):
    return json.dumps(str(s), ensure_ascii=False)  # a JSON string is valid YAML


def _hermes(m, base, ctx, session):
    home = toolbox.home_dir("hermes")
    env = "\n".join(f"      {k}: {_yaml_str(v)}" for k, v in _mcp_env("hermes", m).items())
    mem = _memory_text()
    text = (
        "# written by ikiz each time it opens Hermes for a local model\n"
        "model:\n"
        f"  default: {_yaml_str(m['id'])}\n"
        "  provider: custom\n"
        f"  base_url: {_yaml_str(base + '/v1')}\n"
        f"  api_key: {_yaml_str(llm.api_key())}\n"
        f"  context_length: {ctx}\n"
        f"  supports_vision: {'true' if _vision(m) else 'false'}\n"
        # Hermes adds agent.environment_hint to its system prompt: the shared memory's guidance + summary
        + (f"agent:\n  environment_hint: {_yaml_str(mem)}\n" if mem else "")
        # mail/messages can carry instructions: Hermes asks before its dangerous commands
        + ("approvals:\n  mode: manual\n" if _reading("hermes") else "")
        # Hermes hides MCP tools behind tool_search/tool_call once their schemas pass 10% of the context: the ikiz and
        # career tools always did at 64k, and local models then used Hermes' own memory instead of hafiza_*
        + "tools:\n  tool_search:\n    enabled: auto\n    threshold_pct: 40\n"
        # Hermes' own tools, without the browser (12 tools), speech, image generation, cron, Home Assistant, kanban
        # and its own memory (ikiz's shared memory is hafiza_*): ~10k tokens less to read before the first answer
        + "toolsets: [terminal, file, vision, skills, todo, session_search, clarify, code_execution, delegation, web, "
          "mcp-ikiz-claude, mcp-kariyer]\n"
        + "mcp_servers:\n"
        "  ikiz-claude:\n"
        f"    command: {_yaml_str(_python())}\n"
        f"    args: [{_yaml_str(MCP_IKIZ)}]\n"
        "    env:\n" + env + "\n"
    )
    picked = _skill_names()
    if picked is not None:
        # only the skills the user picked (llm.harness_skills), from an ikiz-managed folder; Hermes' own bundled
        # skills are not seeded (its .no-bundled-skills marker)
        from . import gui_esitle
        sk = home / "claude-skills"
        gui_esitle.copy_skills(sk, picked)
        (home / ".no-bundled-skills").write_text("ikiz: llm.harness_skills is set\n", encoding="utf-8")
        text = text.replace("mcp_servers:\n", f"skills:\n  external_dirs: [{_yaml_str(sk)}]\nmcp_servers:\n", 1)
    k = _kariyer(base)
    if k:
        text += ("  kariyer:\n"
                 f"    command: {_yaml_str(k[0][0])}\n"
                 f"    args: [{_yaml_str(k[0][1])}]\n"
                 "    timeout: 900\n"
                 "    env:\n" + "\n".join(f"      {a}: {_yaml_str(b)}" for a, b in k[1].items()) + "\n")
    (home / "config.yaml").write_text(text, encoding="utf-8")
    return ["chat"] + (["--resume", session] if session else []), {"PYTHONIOENCODING": "utf-8"}


BUILDERS = {"opencode": _opencode, "goose": _goose, "pi": _pi, "hermes": _hermes}


def launch(hid, model_pc, port, model_id, ctx=None, session=None, folder=None, profile=None):
    """Opens harness `hid` in a new console window on this PC, talking to model_id on model_pc's llama-server, in
    `folder` (default: the chat folder; a resumed session without one opens where it was)."""
    h = _h(hid)
    exe = _exe(hid)
    if not exe:
        raise FileNotFoundError(f"{h['name']} bu PC'de ({CFG['name']}) kurulu değil: önce 'Kur'a bas")
    m = llm.find_model(model_id)
    base = _base_url(model_pc, port, hid)
    ctx = int(ctx or 32768)
    if hid == "hermes" and ctx < 65536:
        pass  # Hermes warns below 64k but works; the panel shows the note
    if session and not folder:
        folder = next((s.get("dir") for s in sessions() if s["harness"] == hid and s["id"] == session), None)
    cwd = resolve_dir(folder)
    if h.get("gui"):  # a window app (Goose Desktop): no console, no harness_run wrapper (gui_ajan.py)
        from . import gui_ajan
        out = gui_ajan.launch(h, exe, m, base, ctx, cwd, model_pc)
        CFG["llm"]["harness"] = hid
        _remember_dir(cwd)
        _log_launch({"h": hid, "dir": str(cwd), "model": model_id, "profile": profile, "model_pc": model_pc,
                     "ctx": ctx, "sid": None, "endpoint": base, "t": time.time()})
        return out
    args, env = BUILDERS[hid](m, base, ctx, session)
    full_env = {**os.environ, **_env(hid), **env}
    for k in ("IKIZ_CONFIG", "IKIZ_LOG_DIR", "IKIZ_LLM_CHATS"):  # a test agent's paths must not leak into the app
        full_env.pop(k, None)
    # the harness runs under harness_run.py, which reports a failed start (exit code + last screen lines) to `status`
    # and keeps the window open with the error; `python -I`: the cwd is the user's folder, nothing is imported from it
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    status = RUN_DIR / f"{hid}-{int(time.time() * 1000)}.json"
    wrap = [_python(), "-I", str(RUN_PY), str(status), h["name"], "--"]
    before = winfront.top_windows()
    t0 = time.time()
    proc = subprocess.Popen(wrap + exe + args, cwd=cwd, env=full_env, creationflags=NEW_CONSOLE)
    CFG["llm"]["harness"] = hid
    _remember_dir(cwd)
    _log_launch({"h": hid, "dir": str(cwd), "model": model_id, "profile": profile, "model_pc": model_pc, "ctx": ctx,
                 "sid": session, "endpoint": base, "t": time.time()})
    # the agent runs in the background, so Windows may leave the new window behind the browser: find it (with
    # Windows Terminal as the default terminal it is WT's window, not our child's) and bring it forward
    win = winfront.front_after_launch(before)
    done = _watch(status, proc, t0)
    _forget_sessions()
    _prune_runs()
    out = {"ok": True, "pid": proc.pid, "harness": h["name"], "pc": CFG["name"], "model": m["name"], "endpoint": base,
           "window": win["title"], "front": win["front"], "front_how": win["how"], "dir": str(cwd),
           "git": _is_git(cwd)}
    if done:
        code = done.get("exit")
        out.update(ok=False, exit=code, secs=done.get("secs"), tail=done.get("tail") or [],
                   error=f"{h['name']} {done.get('secs', 0):g} sn içinde kapandı "
                         f"({'çıkış kodu ' + str(code) if code is not None else 'başlatılamadı'})")
    return out


def _watch(status, proc, t0, secs=WATCH_SECS):
    """Waits until `secs` after the start: the harness' end report if it quit by then, else None (still running)."""
    while True:
        try:
            data = json.loads(status.read_text(encoding="utf-8"))
            if "exit" in data:
                return data
        except (OSError, ValueError):
            if proc.poll() is not None:  # the wrapper itself died (no python?) before writing anything
                return {"exit": proc.returncode, "secs": round(time.time() - t0, 1),
                        "tail": ["harness_run.py çalışmadı"]}
        if time.time() - t0 >= secs:
            return None
        time.sleep(0.25)


def _prune_runs(keep=40):
    try:
        old = sorted(RUN_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime)[:-keep]
        for p in old:
            p.unlink(missing_ok=True)
    except OSError:
        pass


# ---- sessions --------------------------------------------------------------

def _run(hid, args, timeout=30, cwd=None):
    exe = _exe(hid)
    env = {**os.environ, **_env(hid), "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run(exe + args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, env=env,
                       creationflags=NO_WINDOW, cwd=cwd or work_dir())
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def _json_in(text):
    m = re.search(r"(\[.*\]|\{.*\})", text, re.S)
    return json.loads(m.group(1)) if m else []


def _utc(ts):
    try:
        return calendar.timegm(time.strptime(str(ts)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return 0


def _model_of(raw, key):
    """The model id inside a harness' JSON model field (opencode: id, Goose: model_name), or the plain value."""
    try:
        v = json.loads(raw)
        return v.get(key) if isinstance(v, dict) else raw
    except (TypeError, ValueError):
        return raw


def _db_rows(path, sql, args=()):
    # read-only: the harness may be running and writing to it
    if not Path(path).is_file():
        return []
    with closing(sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=3)) as c:
        return c.execute(sql, args).fetchall()


def _opencode_db(limit):
    rows = _db_rows(toolbox.home_dir("opencode") / "data" / "opencode" / "opencode.db",
                    "SELECT id, title, directory, model, time_created, time_updated FROM session "
                    "WHERE parent_id IS NULL AND time_archived IS NULL ORDER BY time_updated DESC LIMIT ?", (limit,))
    return [{"harness": "opencode", "id": i, "title": t or i, "dir": d, "model_id": _model_of(m, "id"),
             "created": (tc or 0) / 1000, "updated": (tu or 0) / 1000} for i, t, d, m, tc, tu in rows]


def _goose_db(limit):
    rows = _db_rows(toolbox.home_dir("goose") / "data" / "sessions" / "sessions.db",
                    "SELECT id, name, working_dir, model_config_json, created_at, updated_at FROM sessions "
                    "WHERE session_type = 'user' AND archived_at IS NULL AND parent_session_id IS NULL "
                    "ORDER BY updated_at DESC LIMIT ?", (limit,))
    return [{"harness": "goose", "id": i, "title": n or i, "dir": d, "model_id": _model_of(m, "model_name"),
             "created": _utc(c), "updated": _utc(u)} for i, n, d, m, c, u in rows]


def _hermes_db(limit):
    rows = _db_rows(toolbox.home_dir("hermes") / "state.db",
                    "SELECT s.id, s.title, s.cwd, s.model, s.started_at, "
                    "COALESCE((SELECT MAX(timestamp) FROM messages WHERE session_id = s.id), s.ended_at, s.started_at), "
                    "(SELECT content FROM messages WHERE session_id = s.id AND role = 'user' ORDER BY id LIMIT 1) "
                    "FROM sessions s WHERE s.source = 'cli' AND s.parent_session_id IS NULL "
                    "AND COALESCE(s.archived, 0) = 0 ORDER BY s.started_at DESC LIMIT ?", (limit,))
    return [{"harness": "hermes", "id": i, "title": (t or first or i)[:80], "dir": d, "model_id": m,
             "created": st or 0, "updated": up or st or 0} for i, t, d, m, st, up, first in rows]


def _cli_sessions(hid, limit):
    """The harness' own listing command, used when its store can't be read (newer format...)."""
    if hid == "opencode":
        _, so, _ = _run(hid, ["session", "list", "--format", "json", "-n", str(limit)])
        return [{"harness": hid, "id": s["id"], "title": s.get("title") or s["id"], "dir": s.get("directory"),
                 "updated": (s.get("updated") or 0) / 1000, "created": (s.get("created") or 0) / 1000}
                for s in _json_in(so)]
    if hid == "goose":
        _, so, _ = _run(hid, ["session", "list", "--format", "json", "--limit", str(limit)])
        return [{"harness": hid, "id": s.get("id"), "title": s.get("name") or s.get("id"), "dir": s.get("working_dir"),
                 "updated": _utc(s.get("updated_at") or s.get("created_at")), "created": _utc(s.get("created_at"))}
                for s in _json_in(so)]
    # Hermes: a text table "Preview | Workspace | Last Active | Src | ID" (the ID starts with the local start time)
    _, so, _ = _run(hid, ["sessions", "list", "--limit", str(limit)])
    out = []
    for line in so.splitlines():
        m = re.search(r"(\d{8}_\d{6}_\w+)\s*$", line)
        if not m:
            continue
        try:
            ts = time.mktime(time.strptime(m.group(1)[:15], "%Y%m%d_%H%M%S"))
        except ValueError:
            ts = 0
        out.append({"harness": hid, "id": m.group(1), "title": line[:38].strip() or m.group(1), "updated": ts,
                    "created": ts})
    return out


def _pi_sessions():
    out = []
    for f in (toolbox.home_dir("pi") / "sessions").rglob("*.jsonl"):
        title, sid, cwd, model, created = None, f.stem.split("_", 1)[-1], None, None, 0
        try:
            with open(f, encoding="utf-8") as fh:
                for i, line in enumerate(fh):
                    if i > 400 or (title and model and cwd):
                        break
                    e = json.loads(line)
                    if e.get("type") == "session":
                        sid, cwd = e.get("id") or sid, e.get("cwd") or cwd
                        created = _utc(e.get("timestamp")) or created
                    elif e.get("type") == "model_change":
                        model = e.get("modelId") or model
                    msg = e.get("message") or {}
                    model = model or msg.get("model")
                    if not title and msg.get("role") == "user":
                        c = msg.get("content")
                        title = c if isinstance(c, str) else " ".join(
                            x.get("text", "") for x in c or [] if isinstance(x, dict))
        except (OSError, ValueError):
            continue
        out.append({"harness": "pi", "id": sid, "title": (title or f.stem)[:80], "updated": f.stat().st_mtime,
                    "created": created or f.stat().st_ctime, "dir": cwd, "model_id": model, "file": str(f)})
    return out


_sess = {"ts": 0, "data": None}
_sess_lock = threading.Lock()


def sessions(limit=40, fresh=False):
    """Sessions of the harnesses ikiz runs, cached ~60 s (the panel asks often). One listing at a time; callers that
    arrive meanwhile get its result."""
    with _sess_lock:
        if not fresh and _sess["data"] is not None and time.time() - _sess["ts"] < 60:
            return _sess["data"]
        data = _list_sessions(limit)
        _sess.update(ts=time.time(), data=data)
        return data


def _forget_sessions():
    _sess["data"] = None


def _with_launch_info(out):
    """Adds what ikiz knows from its own launches: the profile/ctx/model PC a session last ran with (a resumed session
    by its id; a new one by the launch of the same harness in the same folder just before it was created)."""
    log = _launches()
    for s in out:
        hit = [e for e in log if e.get("h") == s["harness"] and e.get("sid") == s["id"]]
        if not hit and s.get("dir"):
            hit = [e for e in log if e.get("h") == s["harness"] and not e.get("sid")
                   and _norm(e.get("dir") or "") == _norm(s["dir"]) and e.get("t", 0) <= (s.get("created") or 0) + 5]
        if hit:
            e = hit[-1]
            s["model_id"] = s.get("model_id") or e.get("model")
            if s["model_id"] == e.get("model"):  # the harness may say another model: then the profile is not for it
                s.update(profile=e.get("profile"), ctx=e.get("ctx"), model_pc=e.get("model_pc"))
        s["dir_exists"] = bool(s.get("dir")) and Path(s["dir"]).is_dir()
    return out


def _list_sessions(limit=40):
    """Sessions of the harnesses ikiz runs (their homes are ikiz's own), newest first, with folder and model. Read
    from each harness' own store (read-only); its CLI listing is the fallback."""
    out = []
    readers = {"opencode": _opencode_db, "goose": _goose_db, "hermes": _hermes_db, "pi": lambda _: _pi_sessions()}
    for hid in IDS:
        if hid not in readers or not _exe(hid):  # Goose Desktop lists its sessions in its own window
            continue
        try:
            try:
                out += readers[hid](limit)
            except sqlite3.Error:
                out += _cli_sessions(hid, limit)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            continue
    out = [s for s in out if s.get("id")]
    out = sorted(out, key=lambda s: s["updated"] or 0, reverse=True)[:limit * 2]
    return _with_launch_info(out)


def delete_session(hid, sid):
    if not re.fullmatch(r"[\w.-]{3,120}", sid or ""):
        raise ValueError("Geçersiz oturum kimliği")
    _h(hid)
    if not _exe(hid):
        raise FileNotFoundError(f"{hid} bu PC'de kurulu değil")
    found = next((s for s in sessions(500, fresh=True) if s["harness"] == hid and s["id"] == sid), None)
    _forget_sessions()
    if not found:
        raise LookupError("Oturum bulunamadı")
    if hid == "pi":
        Path(found["file"]).unlink()
        return {"ok": True}
    if hid == "goose":
        # goose asks for a confirmation and needs a real console for it: open one, the user presses Enter there
        subprocess.Popen(_exe(hid) + ["session", "remove", "--session-id", sid], cwd=work_dir(),
                         env={**os.environ, **_env(hid)}, creationflags=NEW_CONSOLE)
        return {"ok": True, "confirm_in_window": True}
    args = ["session", "delete", sid] if hid == "opencode" else ["sessions", "delete", "--yes", sid]
    # opencode keeps sessions per project (the folder's git repository): delete from the session's folder
    here = found.get("dir") if hid == "opencode" and found.get("dir_exists") else None
    code, so, se = _run(hid, args, cwd=here)
    if code != 0:
        raise RuntimeError(f"{hid} oturumu silinemedi: {(se or so).strip()[-300:]}")
    return {"ok": True}


def which_bash():
    """pi's shell tool wants Git Bash on Windows."""
    for p in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe",
              Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Git" / "bin" / "bash.exe"):
        if p.is_file():
            return str(p)
    return shutil.which("bash")
