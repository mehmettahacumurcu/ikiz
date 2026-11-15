"""MCP server mounted at /mcp: one interface to every PC in the house.

Each tool takes an optional `pc` (a PC name from list_pcs; empty = the PC serving this endpoint) and goes
through tools.call, which runs it here or forwards it to that PC's /api/tool/<name>. Parameter names of the
original tools are unchanged, so older per-PC registrations (/mcp, /peer/<name>/mcp) keep working.

A headless Claude run of this PC connects with its own X-Ikiz-Run header (see runs.py); calls carrying it are
held to the PCs the user allowed for that chat, and list_pcs shows which ones those are.
"""
from mcp.server.fastmcp import FastMCP

from . import runs, tools
from .config import CFG

try:
    from mcp.server.transport_security import TransportSecuritySettings

    _security = {"transport_security": TransportSecuritySettings(enable_dns_rebinding_protection=False)}
except ImportError:
    _security = {}

NAME = CFG["name"]

mcp = FastMCP(
    "ikiz",
    instructions=(
        f"Bu sunucu evdeki tüm ikiz PC'lerine ulaşır (bu uç {NAME} PC'sinde çalışıyor). Önce list_pcs çağır: "
        "hangi PC'lerin açık olduğunu, donanımlarını ve modellere açık olup olmadıklarını gösterir. Her araçta "
        f"hedef PC'yi pc parametresiyle ver (boş = {NAME}). Yollar ve komutlar hedef PC'nin dosya sistemine "
        "aittir. Başka bir PC'de gerçek geliştirme işi için dosya dosya düzenlemek yerine o PC'de claude_run "
        "kullan: Claude Code o PC'deki proje klasöründe çalışır ve session_id ile mevcut sohbeti sürdürür. "
        "models_allowed=false olan PC kullanıcı tarafından kapatılmıştır; ona hiçbir araçla dokunma."
    ),
    stateless_http=True,
    json_response=True,
    **_security,
)

PC = "pc: target PC name from list_pcs; empty = the PC serving this MCP endpoint."


def _caller_run():
    """The headless run this MCP request comes from (X-Ikiz-Run header), None for any other client."""
    try:
        request = mcp.get_context().request_context.request
    except (LookupError, ValueError, AttributeError):
        return None
    secret = request.headers.get("x-ikiz-run", "") if request is not None else ""
    if not secret:
        return None
    run = runs.by_secret(secret)
    if not run:  # fail closed: an identity we no longer know must not turn into "no limits"
        raise PermissionError("Bu Claude çalışmasının kimliği tanınmadı (çalışma bitmiş ya da ikiz ajanı yeniden "
                              "başlamış); ikiz araçları kullanılamaz.")
    return run


async def _call(name, args):
    args = dict(args)
    return await tools.call(args.pop("pc", ""), name, args, run=_caller_run())


def _doc(text):
    def deco(fn):
        fn.__doc__ = f"{text}\n{PC}"
        return fn
    return deco


@mcp.tool()
async def list_pcs() -> list:
    """All PCs reachable from here: name, online, models_allowed, ip, os, cpu, ram_gb, gpus and whether the
    Claude Code CLI is found/logged in. Call this first; only use PCs that are online with models_allowed true.
    Inside a chat started by ikiz each PC also has this_chat (may this chat use it) and usable."""
    return await tools.list_pcs(run=_caller_run())


@mcp.tool()
@_doc("""Run a shell command and return exit_code, stdout, stderr. shell: "powershell" (default) or "cmd".
cwd defaults to the user's home folder. For commands that run longer than a few minutes use start_job.""")
async def run_command(command: str, cwd: str | None = None, timeout_sec: int = 120, shell: str = "powershell",
                      pc: str = "") -> dict:
    return await _call("run_command", locals())


@mcp.tool()
@_doc("CPU, RAM, GPU (utilization, VRAM, temperature, power), disks, network and top processes.")
async def pc_status(pc: str = "") -> dict:
    return await _call("pc_status", locals())


@mcp.tool()
@_doc("""Read a file. UTF-8 text comes back in `text`; binary data comes back base64-encoded in `base64`.
Use offset/max_bytes to page through large files (`truncated` says more follows).""")
async def read_file(path: str, offset: int = 0, max_bytes: int = 200_000, pc: str = "") -> dict:
    return await _call("read_file", locals())


@mcp.tool()
@_doc("Write (or append) UTF-8 text to a file, creating parent folders. Content is written as given.")
async def write_file(path: str, content: str, append: bool = False, pc: str = "") -> dict:
    return await _call("write_file", locals())


@mcp.tool()
@_doc("""Replace an exact string in a text file. `old` must occur exactly once unless replace_all is true.
Keeps the file's encoding/BOM and CRLF/LF line endings (LF in old/new is matched against CRLF files).""")
async def edit_file(path: str, old: str, new: str, replace_all: bool = False, pc: str = "") -> dict:
    return await _call("edit_file", locals())


@mcp.tool()
@_doc("""Regex search (Python syntax) over text files under `path` (a folder or one file). glob filters file
names, e.g. "*.py" or "src/**/*.ts". Skips .git, node_modules, .venv, binaries and files over 2 MB.
Returns [{file, line, text}], at most max_results.""")
async def search_files(pattern: str, path: str, glob: str = "", max_results: int = 200, pc: str = "") -> list:
    return await _call("search_files", locals())


@mcp.tool()
@_doc("""Find files under `path` whose relative path matches glob (e.g. "*.json", "**/test_*.py").
Skips .git, node_modules and .venv. Returns full paths, at most max_results.""")
async def find_files(glob: str, path: str, max_results: int = 500, pc: str = "") -> list:
    return await _call("find_files", locals())


@mcp.tool()
@_doc("List a folder (defaults to the ikiz shared folder): entries with name, dir, size, mtime.")
async def list_dir(path: str = "", pc: str = "") -> dict:
    return await _call("list_dir", locals())


@mcp.tool()
@_doc("""Copy a file or folder from `pc` to another PC (to_pc, by name) over the LAN. Lands in that PC's shared
folder unless dest_dir is given. Runs in the background; returns a transfer id for transfer_status.""")
async def send_file(path: str, to_pc: str, dest_dir: str | None = None, pc: str = "") -> dict:
    return await _call("send_file", locals())


@mcp.tool()
@_doc("Progress of transfers started with send_file on that PC (all of them when no id is given).")
async def transfer_status(transfer_id: str = "", pc: str = "") -> dict | list:
    return await _call("transfer_status", locals())


@mcp.tool()
@_doc("""Start a long-running command in the background (dev server, build, training) and return its job_id.
Output is kept (last ~1 MB); read it with job_status, end it with stop_job. Jobs end if the ikiz agent
restarts.""")
async def start_job(command: str, cwd: str | None = None, shell: str = "powershell", pc: str = "") -> dict:
    return await _call("start_job", locals())


@mcp.tool()
@_doc("""State (running/done/stopped), exit_code, seconds and the last `tail` characters of a job's output.
Without job_id: list all jobs on that PC.""")
async def job_status(job_id: str = "", tail: int = 4000, pc: str = "") -> dict | list:
    return await _call("job_status", locals())


@mcp.tool()
@_doc("Stop a background job (kills its whole process tree) and return its final status.")
async def stop_job(job_id: str, pc: str = "") -> dict:
    return await _call("stop_job", locals())


@mcp.tool()
@_doc("Claude Code sessions: live ones (busy/idle, folder, last reply) and recent ones.")
async def claude_sessions(pc: str = "") -> dict:
    return await _call("claude_sessions", locals())


@mcp.tool()
@_doc("""Project folders that have Claude Code chats, newest first: cwd, name, exists, branch and sessions
(id, name, live, status). Use a cwd and a session id from here with claude_run.""")
async def claude_projects(pc: str = "") -> list:
    return await _call("claude_projects", locals())


@mcp.tool()
@_doc("""Run Claude Code headless on that PC in folder `cwd` with `prompt`. session_id continues an existing
chat (from claude_projects); empty starts a new one. fork=true branches the chat instead (needed when it is
open and busy in the app there). mode: permission mode. model: "opus", "sonnet", "haiku", "fable" or a full model
id (the run's model_used/model_label say which model really answered); effort: reasoning effort (low, medium,
high, xhigh, max; only on PCs whose Claude Code supports it). max_turns / max_budget_usd > 0 cap this run.
Left empty, these and the chat's other settings (output style, light mode, extra folders, own instruction) are
what the user saved for that chat (else for its project, else that PC's default) - what you pass is not saved.
A model the PC does not accept fails the run with a clear message.
Sending prompt "/compact" with session_id compacts that chat's context. wait_sec>0 waits up to
that long and returns the run with its items; otherwise returns at once - poll claude_run_status.
pcs: which PCs the new run may use besides its own PC. Omit it (or "") = the PCs the user chose for that
chat/project; [] (empty list) = no other PC, only the run's own; "all" = all PCs; or a list of PC names.
Called from inside a chat, the new run never gets more PCs than this chat has.
If that chat already has a run going (or earlier waiting messages), the call does NOT fail: it returns
{queued: true, queue_id, position, held, note} at once and the message is started on that PC as the next run when
the current one ends, in order (wait_sec is ignored then, there is no run id yet; poll claude_sessions or
claude_run_status of the busy run). A queue is "held" after its previous run ended in an error or was stopped:
then nothing starts until the user presses Başlat in the panel. A model's message is never written into a run that
is already working; it always waits for the next run.""")
async def claude_run(cwd: str, prompt: str, session_id: str = "", mode: str = "", model: str = "",
                     fork: bool = False, wait_sec: int = 0, pcs: list[str] | str | None = None,
                     pc: str = "", effort: str = "", max_turns: int = 0, max_budget_usd: float = 0) -> dict:
    args = dict(locals())
    for k in ("max_turns", "max_budget_usd"):  # unset limits are not sent (a PC with an older ikiz lacks them)
        if not args[k]:
            del args[k]
    return await _call("claude_run", args)


@mcp.tool()
@_doc("""State, result, cost and new items of a claude_run run. Pass since=<previous `next`> to get only
new items. cost_usd is this run's own cost and cost_session_usd the whole chat's running total; both are
API-price estimates, a subscription is not billed per run.""")
async def claude_run_status(run_id: str, since: int = 0, pc: str = "") -> dict:
    return await _call("claude_run_status", locals())


@mcp.tool()
@_doc("Stop a claude_run run: a hard stop that kills its whole process tree, background work and sub-agents included.")
async def claude_run_stop(run_id: str, pc: str = "") -> dict:
    return await _call("claude_run_stop", locals())


@mcp.tool()
@_doc("Show a notification in the ikiz panel of that PC (e.g. when a long job finishes).")
async def notify(title: str, message: str = "", pc: str = "") -> str:
    return await _call("notify", locals())


# ---- local LLMs (llama.cpp on the home PCs, see llm_tools.py) ----------------------

@mcp.tool()
async def local_llm_status() -> dict:
    """Local LLMs on the home PCs: `running` (model, PC, ctx, ready) and `startable` (catalog models already
    downloaded somewhere, with their profiles: PC1 alone / PC2 alone / PC1+PC2). Use before local_llm_ask."""
    from . import llm_tools
    return await llm_tools.status(run=_caller_run())


@mcp.tool()
async def local_llm_ask(prompt: str, model: str = "", pc: str = "", system: str = "", thinking: str = "",
                        max_tokens: int = 0, chat_id: str = "", start_if_needed: bool = False, profile: str = "",
                        ctx: int = 0, wait_sec: int = 240) -> dict:
    """Give a task to a local model running on a home PC and get its answer (private, free, no internet; good for
    drafts, bulk text work, second opinions, uncensored models). Uses the running model (filter with model / pc).
    thinking: off | low | medium | high (models without thinking ignore it). chat_id continues an earlier
    conversation (returned by the previous call); every exchange is saved in the panel's LLM chat history.
    If nothing runs you get ok=false with what can be started; then either ask the user or call again with
    start_if_needed=true and model=<id from startable> (loading takes 20 s - 2 min; wait_sec caps the wait).
    Never stop a model the user is using without asking."""
    from . import llm_tools
    return await llm_tools.ask(prompt, model, pc, system, thinking, max_tokens, start_if_needed, profile, ctx,
                               chat_id, wait_sec, run=_caller_run())


@mcp.tool()
async def local_llm_start(model: str, profile: str = "", ctx: int = 0, wait_sec: int = 240) -> dict:
    """Start a downloaded catalog model (ids from local_llm_status → startable). profile: e.g. "pc1", "pc2",
    "pc1+pc2" (default: the first usable one); ctx: context size (default: the profile's). Fails if that PC already
    runs a model. Returns state ready, or loading when wait_sec ran out."""
    from . import llm_tools
    return await llm_tools.start(model, profile, ctx, wait_sec, run=_caller_run())


@mcp.tool()
async def local_llm_stop(pc: str) -> dict:
    """Stop the local model running on that PC (its RPC helpers on other PCs stop too). Ask the user first."""
    from . import llm_tools
    return await llm_tools.stop(pc, run=_caller_run())
