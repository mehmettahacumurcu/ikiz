"""Asking OpenAI's Codex from the local-LLM features, the same way llm_claude asks Claude (a consult tool in a panel
chat, asking in a chat, local model <-> Codex debates, a harness' ask_codex tool).

Uses the pinned Codex CLI from the toolbox (tools/codex, npm @openai/codex) in its lightest form: one
`codex exec` per question, read-only sandbox (it cannot write files or run anything that changes the PC), an
ephemeral session (nothing saved), an empty working folder, the prompt on stdin. The login is the user's own: the
CLI reads it from its home (~/.codex, the Codex desktop app's sign-in). ikiz never opens that file; it only checks
that a login exists, and leaves signing in to the user (`codex login`).
"""
import asyncio
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from .config import LOG_DIR
from .system import NO_WINDOW, kill_tree

TOOL = "codex"
WORK_DIR = LOG_DIR / "codex-llm"  # empty folder: no AGENTS.md, nothing to read
NOT_LOGGED_IN = ("Codex'e giriş yapılmamış: bu PC'de bir kez Codex masaüstü uygulamasında ya da terminalde "
                 "`codex login` ile giriş yap")

CONSULT_SYSTEM = (
    "Sen OpenAI'ın Codex'isin. Kullanıcının kendi bilgisayarında çalışan bir yerel dil modeli bir konuda sana "
    "danışıyor ya da kullanıcı yerel modelle yaptığı sohbette senin görüşünü istiyor. Sana sohbetin özeti ve soru "
    "verilecek. Doğrudan, doğru ve kısa cevap ver; gerekiyorsa yerel modelin hatasını açıkça düzelt. Dosya okuma, "
    "komut çalıştırma ya da araç kullanma; yalnızca cevap yaz. Soru hangi dildeyse o dilde yaz (çoğunlukla Türkçe)."
)


def _home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def exe():
    """codex.exe of the pinned toolbox install, or None."""
    from . import toolbox
    p = toolbox.path_of(TOOL)
    return p if p and p.is_file() else None


def available():
    """(ok, reason) for the panel: is the Codex CLI installed here and is there a Codex login?"""
    if not exe():
        return False, "Codex CLI kurulu değil: LLM → Kurulum'dan 'Codex CLI'ı kur"
    if not (_home() / "auth.json").exists():  # existence only: the file itself is never read
        return False, NOT_LOGGED_IN
    return True, None


def _is_auth_error(msg):
    m = (msg or "").lower()
    return any(k in m for k in ("not logged in", "login", "unauthorized", "401", "authentication"))


async def ask(prompt, system=CONSULT_SYSTEM, model=None, timeout=600, **_):
    """One answer from Codex: {"text", "model", "cost_usd", "seconds"}. Cancelling the caller kills the CLI."""
    ok, why = available()
    if not ok:
        raise (PermissionError if why == NOT_LOGGED_IN else FileNotFoundError)(why)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    out_file = WORK_DIR / f"cevap-{secrets.token_hex(6)}.txt"
    argv = [str(exe()), "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--color", "never",
            "-C", str(WORK_DIR), "--output-last-message", str(out_file)]
    if model:
        argv += ["--model", str(model)]
    argv.append("-")  # the prompt comes on stdin: no user text on the command line
    text = f"{system}\n\n---\n\n{prompt}" if system else prompt
    t0 = time.time()
    proc = subprocess.Popen(argv, cwd=WORK_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=NO_WINDOW, env={**os.environ, "NO_COLOR": "1"})
    try:
        out, err = await asyncio.wait_for(asyncio.to_thread(proc.communicate, text.encode("utf-8")), timeout)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        kill_tree(proc.pid)
        out_file.unlink(missing_ok=True)
        raise
    try:
        answer = out_file.read_text(encoding="utf-8").strip() if out_file.exists() else ""
    finally:
        out_file.unlink(missing_ok=True)
    if proc.returncode != 0 or not answer:
        msg = (err.decode("utf-8", "replace") or out.decode("utf-8", "replace") or
               f"çıkış kodu {proc.returncode}").strip()[-600:]
        if _is_auth_error(msg):
            raise PermissionError(NOT_LOGGED_IN)
        if "usage limit" in msg.lower():  # the ChatGPT plan's quota, not an ikiz error
            when = re.search(r"try again at ([^.\n]+)", msg)
            raise RuntimeError("Codex kullanım sınırı doldu (ChatGPT planının kotası)"
                               + (f"; yeniden deneme: {when.group(1).strip()}" if when else "")
                               + ". O zamana kadar Claude'a danışılabilir.")
        raise RuntimeError(f"Codex cevap vermedi: {msg}")
    return {"text": answer, "model": model or "codex", "cost_usd": None, "seconds": round(time.time() - t0, 1)}


# ---- the consultants: Claude or Codex ---------------------------------------------------------------------

def consultant(name):
    """The module that answers for `name` ("claude" or "codex"), with its display name."""
    from . import llm_claude
    if (name or "claude") == "codex":
        import sys
        return sys.modules[__name__], "Codex"
    return llm_claude, "Claude"
