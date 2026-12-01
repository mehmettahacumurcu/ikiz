"""Asking Claude from the local-LLM features (consulting in a panel chat, Claude <-> local model debates).

Uses this PC's Claude Code CLI (found by runs.cli()) in its lightest form: one `claude -p` per question, no tools,
no MCP servers, no saved session (unless a caller keeps one to continue it), our own system prompt. The prompt goes in on stdin, so long transcripts are fine.
Every call counts against the user's Claude plan, so callers keep the prompts short.
"""
import asyncio
import json
import re
import secrets
import subprocess
import time

from . import runs
from .config import LOG_DIR
from .system import NO_WINDOW, kill_tree

WORK_DIR = LOG_DIR / "claude-llm"  # empty folder: no project CLAUDE.md, nothing to read

CONSULT_SYSTEM = (
    "Sen Claude'sun. Kullanıcının kendi bilgisayarında çalışan bir yerel dil modeli bir konuda sana danışıyor ya "
    "da kullanıcı yerel modelle yaptığı sohbette senin görüşünü istiyor. Sana sohbetin özeti ve soru verilecek. "
    "Doğrudan, doğru ve kısa cevap ver; gerekiyorsa yerel modelin hatasını açıkça düzelt. Araç kullanamazsın. "
    "Soru hangi dildeyse o dilde yaz (çoğunlukla Türkçe)."
)


def available():
    """(ok, reason) for the panel: is there a logged-in Claude Code on this PC?"""
    info = runs.cli()
    if not info.get("found"):
        return False, info.get("error") or "Claude Code bu PC'de bulunamadı"
    if info.get("logged_in") is False:
        return False, runs.NOT_LOGGED_IN
    return True, None


def models():
    info = runs.cli()
    return [{"id": m["id"], "label": m.get("label") or m["id"]} for m in info.get("models") or []
            if m["id"] in ("opus", "sonnet", "haiku", "fable")]


_SESSION_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


async def ask(prompt, system=CONSULT_SYSTEM, model="sonnet", effort="low", timeout=600, keep=False, session=None):
    """One answer from Claude: {"text", "model", "cost_usd", "seconds"}. Cancelling the caller kills the CLI.
    keep=True saves the CLI session and adds its "session_id"; session= continues such a session (Claude then sees
    the earlier turns itself)."""
    info = runs.cli()
    if not info.get("found"):
        raise FileNotFoundError(info.get("error") or "Claude Code bu PC'de bulunamadı")
    if info.get("logged_in") is False:
        raise PermissionError(runs.NOT_LOGGED_IN)
    if model and not runs._MODEL_RE.match(model):
        raise ValueError(f"Geçersiz Claude modeli: {model}")
    if session and not _SESSION_RE.match(str(session)):
        raise ValueError(f"Geçersiz konuşma kimliği: {session}")
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    # the system prompt goes in a file and the question on stdin: no user text on the command line, which a
    # .cmd-shimmed CLI would hand to cmd.exe
    sys_file = WORK_DIR / f"system-{secrets.token_hex(6)}.txt"
    sys_file.write_text(system, encoding="utf-8")
    argv = runs._argv(info["path"]) + ["-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
                                       "--system-prompt-file", str(sys_file)]
    if session:
        argv += ["--resume", str(session)]
    elif not keep:
        argv += ["--no-session-persistence"]
    if model:
        argv += ["--model", model]
    if effort and effort in (info.get("efforts") or []):
        argv += ["--effort", effort]
    t0 = time.time()
    proc = subprocess.Popen(argv, cwd=WORK_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=NO_WINDOW, env=runs._child_env())
    try:
        out, err = await asyncio.wait_for(asyncio.to_thread(proc.communicate, prompt.encode("utf-8")), timeout)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        kill_tree(proc.pid)
        raise
    finally:
        sys_file.unlink(missing_ok=True)
    text = out.decode("utf-8", "replace").strip()
    data = None
    for line in reversed(text.splitlines()):
        try:
            data = json.loads(line)
            break
        except ValueError:
            continue
    if not isinstance(data, dict):
        msg = (err.decode("utf-8", "replace") or text or f"çıkış kodu {proc.returncode}").strip()[-600:]
        if runs._is_auth_error(msg):
            raise PermissionError(runs.NOT_LOGGED_IN)
        raise RuntimeError(f"Claude cevap vermedi: {msg}")
    if data.get("is_error") or data.get("subtype") not in (None, "success"):
        msg = str(data.get("result") or data.get("subtype") or "hata")
        if runs._is_auth_error(msg):
            raise PermissionError(runs.NOT_LOGGED_IN)
        raise RuntimeError(f"Claude hatası: {msg[:600]}")
    used = list((data.get("modelUsage") or {}).keys())
    out = {"text": data.get("result") or "", "model": used[0] if used else model,
           "cost_usd": data.get("total_cost_usd"), "seconds": round(time.time() - t0, 1)}
    if keep or session:
        out["session_id"] = data.get("session_id") or session
    return out


def transcript(messages, local_name="Yerel model", limit_chars=12000):
    """A conversation as plain text for Claude (newest kept when it is long)."""
    who = {"user": "Kullanıcı", "local": local_name, "claude": "Claude", "codex": "Codex"}
    parts = []
    for m in messages:
        if not m.get("content"):
            continue
        name = who.get(m.get("author") or ("local" if m["role"] == "assistant" else "user"), m.get("author"))
        if m.get("author") == "local" and m.get("model_name"):
            name = f"{m['model_name']} (yerel model)"
        parts.append(f"### {name}\n{m['content'].strip()}")
    text = "\n\n".join(parts)
    if len(text) > limit_chars:
        text = "…(önceki kısım kısaltıldı)…\n\n" + text[-limit_chars:]
    return text
