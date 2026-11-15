"""HTTP endpoints for Claude projects, transcripts and headless runs on this PC."""
import asyncio
import os

from fastapi import APIRouter

from . import chat_pcs, claude, runs

router = APIRouter()


@router.get("/api/claude/cli")
async def claude_cli(refresh: bool = False):
    return await asyncio.to_thread(runs.cli, refresh)


@router.post("/api/claude/login")
async def claude_login():
    return await asyncio.to_thread(runs.login)


def _agent(s, rec, override):
    """Is this chat a sub-agent ("lane") chat? The user's override first, then ikiz's own record of who started the
    chat (a model through claude_run = sub-agent, the panel = the user's own), else what the transcript says
    (claude.auto_agent). `parent`: the chat whose run started it, when ikiz knows."""
    if override is not None:
        agent, by = override, "manual"
    elif rec:
        agent, by = rec["origin"] == "model", "ikiz"
    else:
        agent, by = bool(s.get("agent_auto")), "transcript"
    return {"agent": agent, "agent_by": by, "agent_manual": override,
            "parent": rec.get("parent") if rec and agent else None}


def _with_pcs(projects):
    """Adds each project's default PC selection and each chat's saved one (what the panel shows)."""
    sessions, defaults = chat_pcs.snapshot()
    set_sessions, set_defaults = chat_pcs.settings_snapshot()
    hidden = chat_pcs.archived()
    hidden_projects = chat_pcs.archived_projects()
    origins, overrides = chat_pcs.agent_snapshot()
    out = []
    for p in projects:
        key = os.path.normcase(os.path.normpath(p["cwd"])) if p.get("cwd") else ""
        p = dict(p, pcs=defaults.get(key, chat_pcs.ALL) if key else chat_pcs.ALL, pcs_saved=key in defaults,
                 settings=set_defaults.get(key, {}), archived=key in hidden_projects)
        # a chat's settings: its own where saved, else what the project default gives (per setting)
        p["sessions"] = [dict(s, pcs=sessions.get(s["id"], p["pcs"]), pcs_saved=s["id"] in sessions,
                              settings={**p["settings"], **set_sessions.get(s["id"], {})},
                              settings_saved=sorted(set_sessions.get(s["id"], {})), archived=s["id"] in hidden,
                              **_agent(s, origins.get(s["id"]), overrides.get(s["id"])))
                         for s in p.get("sessions", [])]
        out.append(p)
    return out


@router.get("/api/claude/projects")
async def claude_projects():
    return await asyncio.to_thread(lambda: _with_pcs(claude.projects()))


@router.get("/api/claude/transcript")
async def claude_transcript(id: str, max_bytes: int = 1_500_000, limit: int = 80):
    return await asyncio.to_thread(claude.transcript, id, max_bytes, limit)


@router.get("/api/claude/pcs")
async def claude_pcs_get(session_id: str = "", cwd: str = ""):
    """Which PCs a chat (session_id) or a new chat in a project (cwd) may use."""
    return await asyncio.to_thread(chat_pcs.get, session_id or None, cwd or None)


@router.post("/api/claude/pcs")
async def claude_pcs_set(body: dict):
    """{pcs: "all" | [names], session_id?} saves that chat's selection; {pcs, cwd} without session_id saves the
    project default (new chats start with it)."""
    if "pcs" not in body:
        raise ValueError("pcs gerekli (\"all\" ya da PC adları listesi)")
    sid, cwd = str(body.get("session_id") or "").strip(), str(body.get("cwd") or "").strip()
    if sid:
        await asyncio.to_thread(chat_pcs.set_session, sid, body["pcs"], cwd or None)
    elif cwd:
        await asyncio.to_thread(chat_pcs.set_project, cwd, body["pcs"])
    else:
        raise ValueError("session_id ya da cwd gerekli")
    return await asyncio.to_thread(chat_pcs.get, sid or None, cwd or None)


@router.get("/api/claude/settings")
async def claude_settings_get(session_id: str = "", cwd: str = ""):
    """Effective model / effort / mode of a chat (or of a new chat in project `cwd`) and where each comes from."""
    return await asyncio.to_thread(chat_pcs.get_settings, session_id or None, cwd or None)


@router.post("/api/claude/settings")
async def claude_settings_set(body: dict):
    """{<setting>?: value, reset?: [settings], session_id?, cwd?}: saves the given settings (chat_pcs.SETTINGS:
    model, effort, mode, fast, style, light, dirs, instructions, max_turns, budget, worktree) for that chat, or as the
    project's default when there is no session_id. "" = the CLI's / PC's default on purpose; reset forgets a value
    (a chat then follows its project's default again)."""
    sid, cwd = str(body.get("session_id") or "").strip(), str(body.get("cwd") or "").strip()
    values = {k: body[k] for k in chat_pcs.SETTINGS if k in body}
    reset = body.get("reset") or []
    if not isinstance(reset, list):
        raise ValueError("reset bir ayar adları listesi olmalı")
    if not values and not reset:
        raise ValueError(f"Ayar gerekli: {', '.join(chat_pcs.SETTINGS)}")
    await asyncio.to_thread(chat_pcs.set_settings, values, sid or None, cwd or None, reset)
    return await asyncio.to_thread(chat_pcs.get_settings, sid or None, cwd or None)


@router.post("/api/claude/rename")
async def claude_rename(body: dict):
    """{session_id, title}: renames a chat on this PC (Claude Code's /rename; no API call)."""
    return await asyncio.to_thread(runs.rename, body.get("session_id"), body.get("title"))


@router.post("/api/claude/fork")
async def claude_fork(body: dict):
    """{session_id, title?}: copies a chat into a new chat on this PC (--fork-session; no API call)."""
    return await asyncio.to_thread(runs.fork_chat, body.get("session_id"), body.get("title"))


@router.post("/api/claude/archive")
async def claude_archive(body: dict):
    """{session_id, archived: bool, cwd?}: hides (or shows again) a chat in the panel. Without session_id,
    {cwd, archived}: hides (or shows again) the whole project folder. ikiz-only: nothing on disk changes and the
    Claude app's own archive is not touched."""
    sid, cwd = str(body.get("session_id") or "").strip(), str(body.get("cwd") or "").strip()
    on = bool(body.get("archived", True))
    if not sid:
        if not cwd:
            raise ValueError("session_id ya da cwd gerekli")
        await asyncio.to_thread(chat_pcs.set_project_archived, cwd, on)
        return {"cwd": cwd, "archived": on}
    await asyncio.to_thread(chat_pcs.set_archived, sid, on, cwd or None)
    return {"session_id": sid, "archived": on}


@router.post("/api/claude/agent")
async def claude_agent(body: dict):
    """{session_id, agent: true|false|null, cwd?}: overrides whether a chat counts as a sub-agent chat (listed under
    "Alt ajan sohbetleri"); null goes back to the automatic decision."""
    sid = str(body.get("session_id") or "").strip()
    if not sid:
        raise ValueError("session_id gerekli")
    v = body.get("agent")
    if v is not None and not isinstance(v, bool):
        raise ValueError("agent true, false ya da null olmalı")
    await asyncio.to_thread(chat_pcs.set_agent, sid, v, str(body.get("cwd") or "").strip() or None)
    return {"session_id": sid, "agent_manual": v}


@router.post("/api/claude/run")
async def claude_run(body: dict):
    # pcs / model / effort / mode / the other settings given = this run's choice (and remembered for the chat); missing (null) = the
    # chat's saved one, else its project's; "" = the default on purpose
    return await asyncio.to_thread(
        runs.start, body.get("cwd"), body.get("prompt"), session_id=body.get("session_id") or None,
        mode=body.get("mode"), model=body.get("model"), effort=body.get("effort"), fork=bool(body.get("fork")),
        origin=body.get("origin") or "panel", pcs=body.get("pcs"),
        settings={k: body[k] for k in runs.EXTRA if k in body},
    )


@router.post("/api/claude/send")
async def claude_send(body: dict):
    """Same body as /api/claude/run (+ queue_only), but never refuses a busy chat: {outcome: "started", run} when the
    chat was idle, {outcome: "delivered", run_id, sent_id} when the running Claude takes messages while it works
    (streaming input; panel runs only), else {outcome: "queued", queue_id, position, held, reason, why}: stored on
    this PC and started when the running one ends."""
    return await asyncio.to_thread(
        runs.send, body.get("cwd"), body.get("prompt"), session_id=body.get("session_id") or None,
        queue_only=bool(body.get("queue_only")), mode=body.get("mode"), model=body.get("model"),
        effort=body.get("effort"), fork=bool(body.get("fork")), origin=body.get("origin") or "panel", pcs=body.get("pcs"),
        settings={k: body[k] for k in runs.EXTRA if k in body},
    )


@router.get("/api/claude/queue")
async def claude_queue(session_id: str = ""):
    """Waiting messages per chat: {session_id: {held, reason, detail, items: [{id, prompt, queued, ...}]}}."""
    return await asyncio.to_thread(runs.queue_list, session_id or None)


@router.post("/api/claude/queue/release")
async def claude_queue_release(body: dict):
    """{session_id}: starts a held queue ("Başlat")."""
    return await asyncio.to_thread(runs.queue_release, body.get("session_id"))


@router.post("/api/claude/queue/{queue_id}/edit")
async def claude_queue_edit(queue_id: str, body: dict):
    return await asyncio.to_thread(runs.queue_edit, queue_id, body.get("prompt"))


@router.post("/api/claude/queue/{queue_id}/remove")
async def claude_queue_remove(queue_id: str):
    return await asyncio.to_thread(runs.queue_remove, queue_id)


@router.get("/api/claude/runs")
async def claude_runs():
    return runs.list_runs()


@router.get("/api/claude/runs/{run_id}")
async def claude_run_get(run_id: str, since: int = 0):
    return runs.get(run_id, since)


@router.post("/api/claude/runs/{run_id}/stop")
async def claude_run_stop(run_id: str):
    """Hard stop: kills the process tree (background work included)."""
    return await asyncio.to_thread(runs.stop, run_id)


@router.post("/api/claude/runs/{run_id}/interrupt")
async def claude_run_interrupt(run_id: str):
    """Soft stop: cuts the current step only; the process and its background work stay (streaming runs only)."""
    return await asyncio.to_thread(runs.interrupt, run_id)
