"""Per-chat settings of Claude chats: which PCs a chat may use, its model, reasoning effort, permission mode and the
other headless Claude Code options (SETTINGS: fast mode, output style, light mode, extra folders, own instruction,
turn and budget limits, worktree for new chats). Each is kept per chat (session id) with a per-project (cwd)
default; an ikiz-only "archived" flag per chat hides it in the panel.

Stored on the PC that hosts the project, in chat_pcs.json next to config.json (never in config.json), so every
panel and every model sees the same selection. A selection is "all" or a list of PC names; the PC the chat
runs on is always usable on top of it. The global `models_allowed` switch of each PC still wins.
The other settings (SETTINGS) are strings ("dirs" a list); "" means "the CLI's / PC's default" and still counts as
a choice, a missing key falls through to the project default and then to the default. Old files without them
keep loading.

This is a guard that keeps a model inside the PCs the user picked, not a security boundary: a run has a shell
on its PC and every PC shares one token (see runs.py / tools.py).
"""
import json
import os
import re
import threading
import time

from .config import CFG, CONFIG_PATH

# test instances with their own config file (test1.json) get their own state file (test1.chat_pcs.json)
PATH = CONFIG_PATH.with_name("chat_pcs.json" if CONFIG_PATH.name == "config.json" else CONFIG_PATH.stem + ".chat_pcs.json")
ALL = "all"
KEEP_SESSIONS = 2000
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
SETTINGS = ("model", "effort", "mode", "fast", "style", "light", "dirs", "instructions", "max_turns", "budget", "worktree")
_VALUE_RE = re.compile(r"^[\w.\-\[\]:/]{0,80}$")
_FLAGS = ("archived", "origin", "agent")
_lock = threading.RLock()


def _key(cwd):
    return os.path.normcase(os.path.normpath(str(cwd))) if cwd else ""


def _load():
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for k in ("sessions", "projects"):
        if not isinstance(data.get(k), dict):
            data[k] = {}
    return data


def _save(data):
    """Atomic write, like config.save()."""
    tmp = PATH.with_name(PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PATH)


def known_pcs():
    """This PC first, then every peer in config (names as configured)."""
    return [CFG["name"]] + [p["name"] for p in CFG.get("peers", []) if p.get("name")]


def normalize(pcs):
    """"all" / None-like / list of names -> ALL or a de-duplicated list of names (validated, never raises on
    case: a known name is written the way config spells it). Raises ValueError on garbage."""
    if pcs is None or pcs == ALL or (isinstance(pcs, str) and pcs.strip().lower() in ("all", "hepsi", "*")):
        return ALL
    if isinstance(pcs, str):
        pcs = [x for x in re.split(r"[,\s]+", pcs) if x]
    if not isinstance(pcs, (list, tuple)):
        raise ValueError("pcs \"all\" ya da PC adları listesi olmalı")
    canon = {n.lower(): n for n in known_pcs()}
    out = []
    for n in pcs:
        n = str(n).strip()
        if not _NAME_RE.match(n):
            raise ValueError(f"Geçersiz PC adı: {n!r}")
        n = canon.get(n.lower(), n)
        if n.lower() not in (x.lower() for x in out):
            out.append(n)
    return out


def intersect(a, b):
    """Narrowest of two selections (ALL is the identity)."""
    if a == ALL:
        return b
    if b == ALL:
        return a
    want = {x.lower() for x in b}
    return [x for x in a if x.lower() in want]


def with_home(pcs, home):
    """A selection as an explicit set that includes the PC the chat runs on (ALL stays ALL)."""
    if pcs == ALL:
        return ALL
    return pcs if any(x.lower() == home.lower() for x in pcs) else [home] + list(pcs)


def allows(pcs, pc, home):
    """May a chat with selection `pcs` running on `home` use PC `pc`?"""
    if not pc or str(pc).lower() == home.lower() or pcs == ALL:
        return True
    return str(pc).lower() in (x.lower() for x in pcs)


def get(session_id=None, cwd=None):
    """Effective selection for a chat: its own, else its project's default, else ALL."""
    data = _load()
    project = data["projects"].get(_key(cwd)) if cwd else None
    s = data["sessions"].get(session_id) if session_id else None
    if s and "pcs" in s:
        pcs, source = s["pcs"], "session"
    elif project and "pcs" in project:
        pcs, source = project["pcs"], "project"
    else:
        pcs, source = ALL, "default"
    return {"pcs": pcs, "source": source, "project_pcs": project.get("pcs", ALL) if project else ALL,
            "project_saved": bool(project and "pcs" in project), "home": CFG["name"], "known": known_pcs()}


def set_session(session_id, pcs, cwd=None):
    pcs = normalize(pcs)
    with _lock:
        data = _load()
        ent = data["sessions"].setdefault(str(session_id), {})
        ent.update(pcs=pcs, cwd=cwd or ent.get("cwd") or None, ts=time.time())
        if len(data["sessions"]) > KEEP_SESSIONS:  # forget the oldest; they fall back to the project default
            # entries that carry a flag (archived / origin / agent override) go last: forgetting them would change
            # how the chat is listed
            old = sorted(data["sessions"].items(), key=lambda kv: (any(f in kv[1] for f in _FLAGS), kv[1].get("ts") or 0))
            for k, _ in old[: len(old) - KEEP_SESSIONS]:
                del data["sessions"][k]
        _save(data)
    return pcs


def set_session_if_missing(session_id, pcs, cwd=None):
    """Remembers a selection for a chat that has none yet (a new chat or a fork got its real id)."""
    with _lock:
        if "pcs" in _load()["sessions"].get(str(session_id), {}):
            return False
        set_session(session_id, pcs, cwd)
    return True


def set_project(cwd, pcs):
    if not cwd:
        raise ValueError("cwd gerekli")
    pcs = normalize(pcs)
    with _lock:
        data = _load()
        data["projects"].setdefault(_key(cwd), {}).update(pcs=pcs, cwd=str(cwd), ts=time.time())
        _save(data)
    return pcs


def snapshot():
    """(sessions, projects) maps for decorating project lists in one read."""
    data = _load()
    return ({k: v["pcs"] for k, v in data["sessions"].items() if "pcs" in v},
            {k: v["pcs"] for k, v in data["projects"].items() if "pcs" in v})


def label(pcs, home):
    """Human/model readable list, home first."""
    if pcs == ALL:
        return "evdeki bütün PC'ler"
    return ", ".join(with_home(pcs, home))


def windows():
    """Context window sizes (tokens) per model id, learned from finished runs (the CLI reports them)."""
    w = _load().get("windows")
    return {k: v for k, v in w.items() if isinstance(v, int)} if isinstance(w, dict) else {}


def remember_window(model, tokens):
    with _lock:
        data = _load()
        w = data.get("windows") if isinstance(data.get("windows"), dict) else {}
        if w.get(model) != tokens:
            w[model] = tokens
            data["windows"] = w
            _save(data)


# ---- model, effort, permission mode and the other per-chat settings -------------

def _check(k, v):
    """One setting's value in its stored form; raises ValueError with a Turkish message."""
    if k == "dirs":  # extra folders the chat may use (--add-dir): a list of paths on the chat's PC
        if v in (None, ""):
            return []
        if isinstance(v, str):
            v = re.split(r"[\r\n]+", v)
        if not isinstance(v, (list, tuple)):
            raise ValueError("dirs bir klasör listesi olmalı")
        out = []
        for d in v:
            d = str(d or "").strip().strip('"')
            if not d:
                continue
            if len(d) > 260 or any(ord(c) < 32 for c in d) or d.startswith("-"):
                raise ValueError(f"Geçersiz klasör: {d!r}")
            if d.lower() not in (x.lower() for x in out):
                out.append(d)
        if len(out) > 10:
            raise ValueError("En fazla 10 ek klasör eklenebilir")
        return out
    v = "" if v is None else str(v).strip()
    if k == "instructions":  # the chat's own instruction, appended to the system prompt
        v = v.replace("\r\n", "\n")
        if len(v) > 4000:
            raise ValueError("Özel talimat en fazla 4000 karakter olabilir")
        return v
    if k in ("fast", "light", "worktree"):
        if v not in ("", "on"):
            raise ValueError(f"{k} boş ya da \"on\" olmalı")
        return v
    if k == "max_turns":
        if v and not (v.isdigit() and 1 <= int(v) <= 1000):
            raise ValueError("Tur sınırı 1 ile 1000 arasında bir tam sayı olmalı")
        return str(int(v)) if v else ""
    if k == "budget":
        v = v.replace(",", ".")
        try:
            ok = not v or 0.01 <= float(v) <= 1000
        except ValueError:
            ok = False
        if not ok:
            raise ValueError("Bütçe sınırı 0,01 ile 1000 dolar arasında olmalı")
        return f"{float(v):g}" if v else ""
    if k == "style":
        if not re.match(r"^[\w .:-]{0,60}$", v):
            raise ValueError(f"Geçersiz çıktı stili: {v!r}")
        return v
    if not _VALUE_RE.match(v):
        raise ValueError(f"Geçersiz {k} değeri: {v!r}")
    return v


def _clean(values):
    out = {}
    for k, v in (values or {}).items():
        if k not in SETTINGS:
            raise ValueError(f"Bilinmeyen ayar: {k}")
        out[k] = _check(k, v)
    return out


def settings_snapshot():
    """({session id: {setting: value}}, {project key: {setting: value}}) for decorating project lists."""
    data = _load()
    pick = lambda d: {k: {n: v[n] for n in SETTINGS if n in v} for k, v in d.items() if any(n in v for n in SETTINGS)}
    return pick(data["sessions"]), pick(data["projects"])


def archived():
    """Ids of the chats hidden in the panel (an ikiz-only flag; the Claude app keeps its own)."""
    return {k for k, v in _load()["sessions"].items() if v.get("archived")}


def set_archived(session_id, on, cwd=None):
    with _lock:
        data = _load()
        ent = data["sessions"].setdefault(str(session_id), {})
        if on:
            ent.update(archived=True, cwd=cwd or ent.get("cwd") or None, ts=time.time())
        else:
            ent.pop("archived", None)
        _save(data)


def archived_projects():
    """Keys (normalized folders) of the projects hidden in the panel (ikiz-only; nothing on disk changes)."""
    return {k for k, v in _load()["projects"].items() if v.get("archived")}


def set_project_archived(cwd, on):
    if not cwd:
        raise ValueError("cwd gerekli")
    with _lock:
        data = _load()
        ent = data["projects"].setdefault(_key(cwd), {})
        if on:
            ent.update(archived=True, cwd=str(cwd), ts=time.time())
        else:
            ent.pop("archived", None)
        _save(data)


# ---- sub-agent chats: who started a chat (ikiz's own record) and the user's override ------------

def agent_snapshot():
    """({session id: {"origin": "panel"|"model", "parent": session id|None}}, {session id: bool override})."""
    data = _load()
    origins = {k: {"origin": v["origin"], "parent": v.get("parent") or None}
               for k, v in data["sessions"].items() if v.get("origin") in ("panel", "model")}
    over = {k: v["agent"] for k, v in data["sessions"].items() if isinstance(v.get("agent"), bool)}
    return origins, over


def set_origin_if_missing(session_id, origin, parent=None, cwd=None):
    """Remembers who started a chat: "panel" (the user, from the panel) or "model" (another Claude run through the
    claude_run tool; `parent` = that run's chat when known). Only the first answer counts."""
    if origin not in ("panel", "model") or not session_id:
        return
    with _lock:
        data = _load()
        ent = data["sessions"].setdefault(str(session_id), {})
        if ent.get("origin"):
            return
        ent.update(origin=origin, cwd=cwd or ent.get("cwd") or None, ts=time.time())
        if parent and str(parent) != str(session_id):
            ent["parent"] = str(parent)
        _save(data)


def set_agent(session_id, value, cwd=None):
    """The user's override of the sub-agent decision: True / False, None = back to the automatic decision."""
    if not session_id:
        raise ValueError("session_id gerekli")
    with _lock:
        data = _load()
        ent = data["sessions"].setdefault(str(session_id), {})
        if isinstance(value, bool):
            ent.update({"agent": value, "cwd": cwd or ent.get("cwd") or None, "ts": time.time()})
        else:
            ent.pop("agent", None)
        _save(data)


def get_settings(session_id=None, cwd=None):
    """Effective settings of a chat: {setting: value or None, ...} plus where each came from and the project's."""
    data = _load()
    project = data["projects"].get(_key(cwd)) if cwd else None
    s = data["sessions"].get(str(session_id)) if session_id else None
    out, source = {}, {}
    for n in SETTINGS:
        if s and n in s:
            out[n], source[n] = s[n], "session"
        elif project and n in project:
            out[n], source[n] = project[n], "project"
        else:
            out[n], source[n] = None, "default"
    return {"settings": out, "source": source, "home": CFG["name"],
            "project": {n: project[n] for n in SETTINGS if project and n in project}}


def set_settings(values, session_id=None, cwd=None, reset=()):
    """Saves the given settings (only those keys) for a chat, or for the project when there is no session.
    reset: keys to forget again (a chat then follows its project's default, a project the PC's default)."""
    values = _clean(values)
    reset = [k for k in (reset or ()) if k in SETTINGS]
    if not session_id and not cwd:
        raise ValueError("session_id ya da cwd gerekli")
    with _lock:
        data = _load()
        if session_id:
            ent = data["sessions"].setdefault(str(session_id), {})
            ent.update(values, cwd=cwd or ent.get("cwd") or None, ts=time.time())
        else:
            ent = data["projects"].setdefault(_key(cwd), {})
            ent.update(values, cwd=str(cwd), ts=time.time())
        for k in reset:
            ent.pop(k, None)
        _save(data)


def set_settings_if_missing(session_id, values, cwd=None):
    """Remembers settings a new chat / fork ran with, for the keys the chat has no value for yet."""
    values = _clean(values)
    with _lock:
        have = _load()["sessions"].get(str(session_id), {})
        new = {k: v for k, v in values.items() if k not in have}
        if new:
            set_settings(new, session_id, cwd)


def copy_chat(src, dst, cwd=None):
    """A fork starts with everything its parent chat had saved (PCs and settings), not the project's defaults."""
    with _lock:
        data = _load()
        s = data["sessions"].get(str(src)) or {}
        keep = {k: v for k, v in s.items() if k in SETTINGS or k == "pcs"}
        if keep:
            ent = data["sessions"].setdefault(str(dst), {})
            ent.update({k: v for k, v in keep.items() if k not in ent})
            ent.update(cwd=cwd or s.get("cwd"), ts=time.time())
            _save(data)


# ---- other per-PC state kept in the same file (what each model alias resolves to: models.py) -----

def state(key):
    v = _load().get(key)
    return v if isinstance(v, dict) else {}


def put_state(key, value):
    with _lock:
        data = _load()
        data[key] = value
        _save(data)


clean = _clean  # public: validates settings given to runs.start
