"""Reads Claude Code's own session files (~/.claude) to list live and recent sessions on this PC."""
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

from . import chat_pcs
from .config import CFG
from .events import bus
from .system import NO_WINDOW

# IKIZ_CLAUDE_DIR: test instances only (a fake ~/.claude to simulate another PC's chats)
CLAUDE_DIR = Path(os.environ.get("IKIZ_CLAUDE_DIR") or Path.home() / ".claude")
LIVE_DIR = CLAUDE_DIR / "sessions"
PROJECTS_DIR = CLAUDE_DIR / "projects"

_path_cache = {}
_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,80}$")


def _transcript(session_id):
    p = _path_cache.get(session_id)
    if p and p.exists():
        return p
    for p in PROJECTS_DIR.glob(f"*/{session_id}.jsonl"):
        _path_cache[session_id] = p
        return p
    return None


def _tail_entries(path, max_bytes=400_000):
    """Parses the last part of a transcript, newest entry first."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        f.seek(max(0, size - max_bytes))
        chunk = f.read()
    lines = chunk.split(b"\n")
    if size > max_bytes:
        lines = lines[1:]
    for raw in reversed(lines):
        try:
            yield json.loads(raw)
        except ValueError:
            continue


# context window sizes: learned from headless runs (result.modelUsage[model].contextWindow) or set in
# config.json -> claude.context_windows ({"model id prefix": tokens}); unknown = the panel shows tokens only
_WINDOWS = {}


def learn_window(model, tokens):
    if model and isinstance(tokens, int) and tokens > 0 and _WINDOWS.get(str(model)) != tokens:
        _WINDOWS[str(model)] = tokens
        try:
            chat_pcs.remember_window(str(model), tokens)  # survives restarts (same state file as the chat settings)
        except OSError:
            pass


def context_window(model):
    if not model:
        return None
    for k, v in ((CFG.get("claude") or {}).get("context_windows") or {}).items():
        if str(model).startswith(str(k)) and isinstance(v, int):
            return v
    if not _WINDOWS:
        try:
            _WINDOWS.update(chat_pcs.windows())
        except OSError:
            pass
    return _WINDOWS.get(str(model))


def usage_tokens(usage):
    """Tokens a request put in the context window: all input figures plus what it produced."""
    if not isinstance(usage, dict):
        return None
    n = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                             "cache_creation_input_tokens", "output_tokens"))
    return n or None


def context_info(path, max_bytes=600_000):
    """How full the conversation's context is, from the last main-chain assistant message in the transcript
    tail (or from the newest compaction when nothing was said since). Subagent entries are ignored."""
    compacted = None
    for e in _tail_entries(path, max_bytes):
        if not isinstance(e, dict) or e.get("isSidechain"):
            continue
        if compacted is None and e.get("type") == "system" and e.get("subtype") == "compact_boundary":
            n = (e.get("compactMetadata") or {}).get("postTokens")
            if isinstance(n, int):
                compacted = {"tokens": n, "model": None, "window": None, "compacted": True, "ts": _ts(e)}
            continue
        if e.get("type") != "assistant":
            continue
        m = e.get("message") or {}
        model, n = m.get("model"), usage_tokens(m.get("usage"))
        if not n or not model or model.startswith("<") or e.get("isApiErrorMessage"):
            continue
        if compacted:  # nothing was said since the compaction: its size, with the model that was in use
            return dict(compacted, model=model, window=context_window(model))
        return {"tokens": n, "model": model, "window": context_window(model), "compacted": False, "ts": _ts(e)}
    return compacted


def _text_of(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        return "\n".join(p for p in parts if p)
    return ""


def summarize(path):
    info = {"title": None, "last_prompt": None, "last_reply": None, "cwd": None, "pr": None}
    for e in _tail_entries(path):
        t = e.get("type")
        if t in ("custom-title", "agent-name") and not info["title"]:
            info["title"] = e.get("customTitle") or e.get("agentName")
        elif t == "last-prompt" and not info["last_prompt"]:
            info["last_prompt"] = e.get("lastPrompt")
        elif t == "pr-link" and not info["pr"]:
            info["pr"] = e.get("prUrl")
        elif t == "assistant" and not info["last_reply"] and not e.get("isSidechain"):
            txt = _text_of(e.get("message", {})).strip()
            if txt:
                info["last_reply"] = txt[:400]
        if not info["cwd"] and e.get("cwd"):
            info["cwd"] = e["cwd"]
        if all(info.values()):
            break
    return info


def _head_cwd(path, max_bytes=200_000):
    """The cwd from the start of a transcript, for files whose tail never mentions it."""
    try:
        with open(path, "rb") as f:
            chunk = f.read(max_bytes)
    except OSError:
        return None
    for raw in chunk.split(b"\n"):
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("cwd"):
            return e["cwd"]
    return None


_CWD_RE = re.compile(rb'"cwd"\s*:\s*("(?:[^"\\]|\\.)*")')
_start_cwd_cache = {}  # str(path) -> cwd the chat was started in (the start of a file never changes)


def start_cwd(path, tail_cwd=None, max_bytes=8_000_000):
    """The folder a chat was STARTED in (first cwd in the transcript), cached per file.
    Falls back to tail_cwd only when the head has none. Reads the head in bounded chunks."""
    key = str(path)
    if key in _start_cwd_cache:
        return _start_cwd_cache[key] or tail_cwd
    found, done = None, False
    try:
        with open(path, "rb") as f:
            read = 0
            while read < max_bytes:
                line = f.readline(1_000_000)
                if not line:
                    done = True
                    break
                read += len(line)
                if b'"cwd"' not in line:
                    continue
                m = _CWD_RE.search(line)
                if m:
                    try:
                        found = json.loads(m.group(1)) or None
                    except ValueError:
                        found = None
                    if found:
                        break
    except OSError:
        return tail_cwd
    if found or done or read >= max_bytes:
        _start_cwd_cache[key] = found  # a miss is cached too once the whole file / the cap was scanned
    return found or tail_cwd


_ENTRY_RE = re.compile(rb'"entrypoint"\s*:\s*"([^"]*)"')
_head_cache = {}   # str(path) -> (facts from the start of the file, final?, size when read)
_NO_FACTS = {"entrypoint": None, "origin_known": False, "origin_kind": None, "first_prompt": None}
_head_title_cache = {}  # str(path) -> title record found in the head (None = none)
NAME_MAX = 70


def _head_lines(path, max_bytes):
    """Lines of the start of a file, at most max_bytes read. Yields (line, complete): a line longer than 1 MB comes
    as its first MB with complete=False and the rest of it is skipped. Raises OSError."""
    with open(path, "rb") as f:
        read, skipping = 0, False
        while read < max_bytes:
            line = f.readline(1_000_000)
            if not line:
                return
            read += len(line)
            whole = line.endswith(b"\n")
            if skipping:
                skipping = not whole
                continue
            skipping = not whole
            yield line, whole


def _prompt_text(e):
    """The text of a real user prompt record (None for tool results, hidden system turns, empty ones)."""
    if e.get("isMeta") or e.get("isCompactSummary") or e.get("toolUseResult") is not None:
        return None
    content = (e.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return None
        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    text = content.strip() if isinstance(content, str) else ""
    return text if text and not text.startswith(_HIDDEN_USER) else None


def _one_line(text, limit=NAME_MAX):
    line = next((x.strip() for x in text.splitlines() if x.strip()), "")
    line = " ".join(line.split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def head_facts(path, max_bytes=4_000_000):
    """What the start of a transcript says, cached per file: {entrypoint, origin_known, origin_kind, first_prompt}.
    entrypoint: claude-desktop (the user's chats), sdk-cli (headless: ikiz runs and lane chats), ...; origin_kind:
    the `origin.kind` of the first user record ("human" for chats the user typed in the app), None when it has none
    (origin_known False when that record was too big to read or is not written yet). The result is final once the
    prompt was found or the read cap was hit; before that (a file just created) it is looked at again when the
    file grew."""
    key = str(path)
    try:
        size = os.path.getsize(path)
    except OSError:
        return dict(_NO_FACTS)
    hit = _head_cache.get(key)
    if hit and (hit[1] or hit[2] == size):
        return hit[0]
    facts = dict(_NO_FACTS)
    first_user_seen, users, final, read_all = False, 0, False, True
    try:
        for line, whole in _head_lines(path, max_bytes):
            if facts["entrypoint"] is None:
                m = _ENTRY_RE.search(line)
                if m:
                    facts["entrypoint"] = m.group(1).decode("utf-8", "replace")
            if b'"user"' not in line or users > 300:
                continue
            if not whole:  # a huge first record (e.g. a pasted image): origin stays unknown
                first_user_seen = first_user_seen or any(t in line[:2000] for t in (b'"type":"user"', b'"type": "user"'))
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("type") != "user" or e.get("isSidechain"):
                continue
            users += 1
            facts["entrypoint"] = facts["entrypoint"] or e.get("entrypoint")
            if not first_user_seen:
                first_user_seen = True
                o = e.get("origin")
                facts["origin_known"] = True
                facts["origin_kind"] = (o.get("kind") if isinstance(o, dict) else None) or None
            if facts["first_prompt"] is None:
                t = _prompt_text(e)
                if t:
                    facts["first_prompt"] = _one_line(t)
            if facts["first_prompt"]:
                final, read_all = True, False
                break
        else:
            read_all = size <= max_bytes  # whole file read: it may still grow
            final = not read_all  # read cap hit: the start will not change
    except OSError:
        return facts  # not cached: try again next time
    _head_cache[key] = (facts, final, size)
    return facts


def head_title(path, max_bytes=4_000_000):
    """A title record from the START of a transcript (the newest one inside that window), cached per file. Only used
    when the tail has none (Claude Code re-writes title records as the chat goes on, so the tail usually has one)."""
    key = str(path)
    if key in _head_title_cache:
        return _head_title_cache[key]
    title = None
    try:
        for line, whole in _head_lines(path, max_bytes):
            if not whole or (b'"custom-title"' not in line and b'"agent-name"' not in line):
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("type") in ("custom-title", "agent-name"):
                title = e.get("customTitle") or e.get("agentName") or title
    except OSError:
        return None
    _head_title_cache[key] = title
    return title


def chat_name(path, info, live_name=None):
    """A chat's name: its live name, a title record (tail, else head), the first line of the first real prompt,
    else the id. Never the last prompt: it changes all the time and is often an automated message."""
    return live_name or info.get("title") or head_title(path) or head_facts(path)["first_prompt"] or Path(path).stem


def auto_agent(path, info):
    """Does the transcript say this is a sub-agent ("lane") chat? Headless (sdk-cli), its first user record has no
    `origin` (the user's own chats have {"kind": "human"}) and it never got a title. ikiz's own record and the
    user's override are applied on top of this (api_claude._with_pcs); `session-owner` records do NOT help: every
    headless chat has one, naming only itself."""
    f = head_facts(path)
    return f["entrypoint"] == "sdk-cli" and f["origin_known"] and not f["origin_kind"]         and not (info.get("title") or head_title(path))


def _web_url(bridge_id):
    return f"https://claude.ai/code/{bridge_id}" if bridge_id else None


def live_sessions(detail=True):
    out = []
    for f in LIVE_DIR.glob("*.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        pid = j.get("pid")
        try:
            if not pid or "claude" not in psutil.Process(pid).name().lower():
                continue
        except psutil.Error:
            continue
        s = {
            "id": j.get("sessionId"), "pid": pid, "name": j.get("name"), "cwd": j.get("cwd"),
            "status": j.get("status", "unknown"), "since": (j.get("statusUpdatedAt") or 0) / 1000,
            "started": (j.get("startedAt") or 0) / 1000, "entrypoint": j.get("entrypoint"),
            "kind": j.get("kind"), "remote": bool(j.get("bridgeSessionId")),
            "url": _web_url(j.get("bridgeSessionId")), "live": True,
        }
        path = _transcript(s["id"]) if detail and s["id"] else None
        if path:
            info = summarize(path)
            s.update({k: v for k, v in info.items() if k != "cwd"})
            s["cwd"] = start_cwd(path, info["cwd"] or s["cwd"]) or s["cwd"]
            s["name"] = s["name"] or s["title"]
        out.append(s)
    return sorted(out, key=lambda s: s["since"], reverse=True)


def recent_sessions(limit=15):
    live_ids = {s["id"] for s in live_sessions()}
    files = []
    for proj in PROJECTS_DIR.iterdir() if PROJECTS_DIR.exists() else []:
        if proj.is_dir():
            files.extend(p for p in proj.glob("*.jsonl"))
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for p in files:
        if p.stem in live_ids:
            continue
        info = summarize(p)
        out.append({"id": p.stem, "name": chat_name(p, info),
                    "cwd": start_cwd(p, info["cwd"]), "last_reply": info["last_reply"], "pr": info["pr"],
                    "since": p.stat().st_mtime, "live": False})
        if len(out) >= limit:
            break
    return out


# ---- every transcript, grouped by project ------------------------------------

_summary_cache = {}  # path -> ((mtime, size), info)
_summary_lock = threading.Lock()
_HIDDEN_USER = ("<command-", "<local-command", "<system-reminder", "<task-notification",
                "<user-prompt-submit-hook", "Caveat: ")


def _summary(path, st):
    key = (st.st_mtime, st.st_size)
    hit = _summary_cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    try:
        info = summarize(path)
    except OSError:
        info = {"title": None, "last_prompt": None, "last_reply": None, "cwd": None, "pr": None}
    info["cwd"] = start_cwd(path, info["cwd"])
    with _summary_lock:
        _summary_cache[path] = (key, info)
    return info


def _transcript_files():
    if not PROJECTS_DIR.exists():
        return []
    out = []
    for proj in PROJECTS_DIR.iterdir():
        if proj.is_dir():
            out.extend(proj.glob("*.jsonl"))  # top level only; subagent transcripts live in subfolders
    return out


def all_sessions():
    """Every transcript on this PC (newest first), with live state from the running Claude processes."""
    live = {s["id"]: s for s in live_sessions(detail=False)}
    out = []
    files = []
    for p in _transcript_files():
        try:
            files.append((p, p.stat()))
        except OSError:
            continue
    # the same session id can sit in two project folders (copied/imported chats): list it once, newest copy
    files.sort(key=lambda x: x[1].st_mtime, reverse=True)
    seen = set()
    for p, st in files:
        if p.stem in seen:
            continue
        seen.add(p.stem)
        _path_cache[p.stem] = p
        info = _summary(p, st)
        ls = live.get(p.stem)
        status = ls["status"] if ls and ls["status"] in ("busy", "idle") else None
        name = chat_name(p, info, ls and ls["name"])
        out.append({"id": p.stem, "name": name, "cwd": info["cwd"] or (ls and ls["cwd"]) or None,  # start folder
                    "since": st.st_mtime, "size": st.st_size, "live": bool(ls), "status": status,
                    "last_reply": info["last_reply"], "last_prompt": (info["last_prompt"] or "")[:200] or None,
                    "pr": info["pr"], "agent_auto": auto_agent(p, info)})
    return sorted(out, key=lambda s: s["since"], reverse=True)


def git_branch(cwd):
    """Current git branch of a folder, read straight from .git/HEAD (None if not a repo)."""
    git = Path(cwd) / ".git"
    try:
        if git.is_file():  # worktree / submodule: "gitdir: <path>"
            target = git.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip()
            git = (Path(cwd) / target).resolve()
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if head.startswith("ref: refs/heads/"):
        return head[len("ref: refs/heads/"):]
    if head.startswith("ref:"):
        return head[4:].strip()
    return head[:8] or None


_remote_cache = {}  # .git/config path -> (mtime, normalised origin url)


def norm_remote(url):
    """'host/owner/repo': lower-case host, no credentials/port/.git/trailing slash, so ssh and https forms of one repo are equal."""
    u = (url or "").strip()
    if not u:
        return None
    if re.match(r"^[A-Za-z]:[\/]", u) or u.startswith(("/", ".", "\\\\")):  # a local path as remote
        return os.path.normcase(os.path.normpath(u)).replace("\\", "/").rstrip("/").removesuffix(".git") or None
    m = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://(?:[^@/]*@)?(\[[^\]]+\]|[^/:]+)(?::\d+)?/(.*)$", u)
    if not m:
        m = re.match(r"^(?:[^@/:\s]+@)?([^:/\s]+):(?!//)/?(.*)$", u)  # scp form: git@host:owner/repo
    if not m:
        return None
    host, path = m.group(1).lower(), m.group(2).strip().strip("/")
    path = path.removesuffix(".git").rstrip("/")
    return f"{host}/{path}" if host and path else None


def git_remote(cwd):
    """Normalised URL of remote 'origin', read from .git/config without spawning git (None if none)."""
    git = Path(cwd) / ".git"
    try:
        if git.is_file():  # worktree: the config lives in the common dir
            git = (Path(cwd) / git.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip()).resolve()
            cd = git / "commondir"
            if cd.is_file():
                git = (git / cd.read_text(encoding="utf-8").strip()).resolve()
        cfg = git / "config"
        mt = cfg.stat().st_mtime
        hit = _remote_cache.get(str(cfg))
        if hit and hit[0] == mt:
            return hit[1]
        text = cfg.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    url, in_origin = None, False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            in_origin = bool(re.match(r'^\[remote\s+"origin"\s*\]', line, re.I))
        elif in_origin and url is None:
            m = re.match(r"^url\s*=\s*(.+)$", line, re.I)
            if m:
                url = m.group(1).strip().strip('"')
    out = norm_remote(url)
    _remote_cache[str(cfg)] = (mt, out)
    return out


_root_cache = {}  # folder -> (root commit or None, when looked up)
_ROOT_RETRY = 300  # seconds before a miss (no git, no commits yet) is looked up again


def git_root(cwd):
    """Hash of the repository's first commit (None if not a repo / empty / no git). The root commit never changes,
    so a hit is cached for the life of the process and a miss for a few minutes; git runs at most once per folder."""
    key = os.path.normcase(os.path.normpath(str(cwd)))
    hit = _root_cache.get(key)
    if hit and (hit[0] or time.time() - hit[1] < _ROOT_RETRY):
        return hit[0]
    out = None
    if (Path(cwd) / ".git").exists():
        try:
            r = subprocess.run(["git", "-C", str(cwd), "rev-list", "--max-parents=0", "HEAD"], capture_output=True, text=True,
                               timeout=5, creationflags=NO_WINDOW)
            lines = r.stdout.split() if r.returncode == 0 else []
            out = lines[-1] if lines and re.fullmatch(r"[0-9a-f]{40,64}", lines[-1]) else None
        except (OSError, subprocess.SubprocessError):
            out = None
    _root_cache[key] = (out, time.time())
    return out


def projects():
    """Sessions grouped by project folder, newest project first."""
    groups = {}
    for s in all_sessions():
        cwd = s["cwd"] or ""
        key = os.path.normcase(os.path.normpath(cwd)) if cwd else ""
        g = groups.get(key)
        if not g:
            exists = bool(cwd) and Path(cwd).is_dir()
            g = groups[key] = {
                "cwd": cwd or None, "name": (Path(cwd).name or cwd) if cwd else "(bilinmeyen klasör)",
                "exists": exists, "scratch": "scratch-workspaces" in cwd.lower(),
                "branch": git_branch(cwd) if exists else None,
                "remote": git_remote(cwd) if exists else None, "root": git_root(cwd) if exists else None, "last": s["since"], "sessions": [],
            }
        g["sessions"].append(s)
    return sorted(groups.values(), key=lambda g: g["last"], reverse=True)


def _ts(e):
    try:
        return datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def tool_summary(name, inp, limit=200):
    """One short line describing a tool call's input."""
    text = None
    if isinstance(inp, dict):
        for k in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt", "skill"):
            if inp.get(k):
                text = str(inp[k])
                if k == "pattern" and inp.get("path"):
                    text += f"  ({inp['path']})"
                break
        if text is None:
            text = json.dumps(inp, ensure_ascii=False)
    else:
        text = "" if inp is None else str(inp)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def transcript(session_id, max_bytes=1_500_000, limit=80):
    """The readable part of a conversation (oldest first), from the last `max_bytes` of its transcript."""
    session_id = str(session_id or "").strip()
    path = _transcript(session_id) if _ID_RE.match(session_id) else None  # the id goes into a glob
    if not path:
        raise FileNotFoundError(f"Sohbet bulunamadı: {session_id}")
    max_bytes = max(10_000, int(max_bytes))
    size = path.stat().st_size
    with open(path, "rb") as f:
        f.seek(max(0, size - max_bytes))
        chunk = f.read()
    lines = chunk.split(b"\n")
    if size > max_bytes:
        lines = lines[1:]
    items, cwd, title = [], None, None
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        t = e.get("type")
        cwd = e.get("cwd") or cwd
        if t in ("custom-title", "agent-name"):
            title = e.get("customTitle") or e.get("agentName") or title
            continue
        if t not in ("user", "assistant") or e.get("isSidechain"):
            continue
        content = (e.get("message") or {}).get("content")
        ts = _ts(e)
        if t == "user":
            if e.get("isMeta") or e.get("isCompactSummary") or e.get("toolUseResult") is not None:
                continue
            if isinstance(content, list):
                if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
                    continue
                text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
            else:
                text = content if isinstance(content, str) else ""
            text = text.strip()
            if text and not text.startswith(_HIDDEN_USER):
                items.append({"role": "user", "text": text, "ts": ts})
            continue
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for c in content or []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "text" and (c.get("text") or "").strip():
                items.append({"role": "assistant", "text": c["text"].strip(), "ts": ts})
            elif c.get("type") == "tool_use":
                items.append({"role": "tool", "name": c.get("name"), "ts": ts,
                              "text": tool_summary(c.get("name"), c.get("input"))})
    limit = int(limit)
    truncated = size > max_bytes or (limit > 0 and len(items) > limit)
    if limit > 0 and len(items) > limit:
        items = items[-limit:]
    if not title:
        title = summarize(path)["title"]
    ctx = context_info(path)
    return {"id": session_id, "cwd": start_cwd(path, cwd), "title": title, "truncated": truncated,
            "items": items, "context": ctx}


class Watcher:
    """Emits an event when a session finishes a turn, starts or closes."""

    def __init__(self):
        self.prev = None

    def __call__(self):
        now = {s["id"]: s for s in live_sessions(detail=False)}
        if self.prev is not None:
            for sid, s in now.items():
                old = self.prev.get(sid)
                label = s["name"] or Path(s["cwd"] or "").name or sid[:8]
                if old is None:
                    bus.emit("claude", f"Claude oturumu açıldı: {label}", s["cwd"] or "")
                elif old["status"] == "busy" and s["status"] != "busy":
                    path = _transcript(sid)
                    reply = (summarize(path)["last_reply"] or "") if path else ""
                    bus.emit("claude", f"Claude bitirdi: {label}", reply[:200], "success")
            for sid, old in self.prev.items():
                if sid not in now:
                    bus.emit("claude", f"Claude oturumu kapandı: {old['name'] or sid[:8]}", "")
        self.prev = now


watch = Watcher()
watch.__name__ = "claude"


def mcp_registered():
    """Which ikiz MCP servers Claude Code knows about on this PC (user scope in ~/.claude.json)."""
    try:
        j = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return sorted(k for k in j.get("mcpServers", {}) if k.startswith("ikiz"))

