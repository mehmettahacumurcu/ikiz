"""Reads Claude Code's own session files (~/.claude) to list live and recent sessions on this PC."""
import json
from pathlib import Path

import psutil

from .events import bus

CLAUDE_DIR = Path.home() / ".claude"
LIVE_DIR = CLAUDE_DIR / "sessions"
PROJECTS_DIR = CLAUDE_DIR / "projects"

_path_cache = {}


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
            s.update({k: v for k, v in summarize(path).items() if k != "cwd" or not s["cwd"]})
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
        out.append({"id": p.stem, "name": info["title"] or (info["last_prompt"] or "")[:80] or p.stem,
                    "cwd": info["cwd"], "last_reply": info["last_reply"], "pr": info["pr"],
                    "since": p.stat().st_mtime, "live": False})
        if len(out) >= limit:
            break
    return out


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

