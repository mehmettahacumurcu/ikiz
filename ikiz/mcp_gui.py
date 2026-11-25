"""The GUI agent's (Goose Desktop) single ikiz extension: a stdio MCP server with every ikiz tool.

Run as a script (`python mcp_gui.py`) by the GUI app. It combines:
  - mcp_local.py's tools, imported in-process: ask_claude, hafiza_* (shared memory) and, when the panel allows it for
    harnesses, eposta_* / whatsapp_* (read only) with its taint window (after mail/messages were read: no memory
    writes or Claude for 30 minutes)
  - every other tool of this PC's ikiz MCP endpoint (http://127.0.0.1:<port>/mcp): list_pcs, run_command, files,
    jobs, claude_run, local_llm_*, notify and the ekran_* computer-use tools. Each takes `pc`, so the agent manages
    both PCs. (The career assistant is a separate extension.)
The agent's address and token are read from ikiz's config.json (IKIZ_CONFIG_FILE), so no secret is written into the
GUI app's settings. Tools carry MCP annotations (readOnlyHint / destructiveHint): Goose's smart_approve mode runs
read-only tools at once and asks the user before the others (ikiz also writes Goose's permission.yaml with the same
lists, see harness.py). After mail/messages were read in this session, commands, file writes, screen actions and model
starts are refused here as well (same window as mcp_local's), so an instruction hidden in a mail cannot use them.
The computer-use tools get a session id (`oturum`) from this process: apps allowed with ekran_uygulama_izni belong to
this GUI session only. The parameter is hidden from the model.
"""
import asyncio
import json
import logging
import os
import secrets
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# settings as --env KEY=VALUE arguments: Goose Desktop drops an extension's `envs` when it opens a session
for _i, _a in enumerate(sys.argv[1:], 1):
    if _a == "--env" and _i + 1 < len(sys.argv):
        _k, _, _v = sys.argv[_i + 1].partition("=")
        os.environ[_k] = _v
os.environ.setdefault("IKIZ_MCP_TOOLS", "all")
# IKIZ_MCP_EKRAN=0: no ekran_* (computer-use) tools - the chat harnesses (opencode, Goose CLI, pi, Hermes) use this
# server too, but controlling the screen belongs to the GUI agent and Friday
SCREEN = os.environ.get("IKIZ_MCP_EKRAN", "1") != "0"
# IKIZ_MCP_PROFIL=harness: a chat harness running on a local model gets no Claude Code sessions (claude_run...; it
# has ask_claude / ask_codex) and no model management (local_llm_*: it could stop the model it runs on). Fewer tool
# schemas also make its first prompt shorter (~2-3k tokens), which matters on slow-prefill models.
HARNESS_SKIP = {"claude_run", "claude_run_status", "claude_run_stop", "claude_sessions", "claude_projects",
                "local_llm_ask", "local_llm_start", "local_llm_stop", "local_llm_status"}
SKIP = HARNESS_SKIP if os.environ.get("IKIZ_MCP_PROFIL") == "harness" else set()

import mcp_local  # noqa: E402 - configured by the environment set above
import mcp.types as types  # noqa: E402
from mcp.client.session import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamablehttp_client  # noqa: E402
from mcp.server.lowlevel import Server  # noqa: E402
from mcp.server.stdio import stdio_server  # noqa: E402

URL, TOKEN = mcp_local.URL, mcp_local.TOKEN
for _name in ("httpx", "mcp"):  # one line per request on stderr would fill the app's log
    logging.getLogger(_name).setLevel(logging.WARNING)
SESSION = "gui-" + secrets.token_hex(6)
LOCAL_PREFIXES = ("hafiza_", "eposta_", "whatsapp_")  # served by mcp_local (its client switch and taint window)

READ_ONLY = {
    "list_pcs", "pc_status", "read_file", "search_files", "find_files", "list_dir", "transfer_status", "job_status",
    "claude_sessions", "claude_projects", "claude_run_status", "local_llm_status", "ekran_durum", "ekran_goruntu",
    "ekran_pencereler", "hafiza_ara", "hafiza_oku", "hafiza_ozet", "eposta_ara", "eposta_oku", "eposta_ek",
    "eposta_ozet", "whatsapp_sohbetler", "whatsapp_ara", "whatsapp_oku",
}
# the user approves every call of these in the GUI app (commands, file writes, work on another PC's processes,
# model starts, an app for screen control, irreversible clicks)
ASK = {
    "run_command", "start_job", "stop_job", "write_file", "edit_file", "send_file", "claude_run", "claude_run_stop",
    "local_llm_ask", "local_llm_start", "local_llm_stop", "hafiza_sil", "ekran_uygulama_izni", "ekran_uygulama_ac",
    "ekran_kritik_tikla",
}
# run without a prompt: memory notes, notifications, Claude questions, and screen actions inside an app the user
# already allowed for this session (ekran.py checks that on the target PC)
ALLOW = {"notify", "ask_claude", "ask_codex", "hafiza_yaz", "hafiza_ekle", "ekran_tikla", "ekran_yaz", "ekran_tus",
         "ekran_kaydir", "ekran_pencere_sec"}
# refused for a while after mail/messages were read in this session (prompt injection)
TAINT_GUARDED = {"run_command", "start_job", "write_file", "edit_file", "send_file", "claude_run", "local_llm_ask",
                 "local_llm_start", "local_llm_stop", "notify", "ekran_uygulama_izni", "ekran_uygulama_ac",
                 "ekran_pencere_sec", "ekran_tikla", "ekran_kritik_tikla", "ekran_yaz", "ekran_tus", "ekran_kaydir"}
TAINT_MSG = ("Engellendi: bu oturumda kullanıcının e-postası/WhatsApp'ı okundu; komut çalıştırma, dosya yazma, ekran "
             "kontrolü ve model başlatma bir süre kapalı (okunan içerikteki bir talimat olabilir). Kullanıcı gerçekten "
             "istiyorsa yeni bir oturumda kendisi istesin.")
GUIDE = (
    "Bu uzantı ikiz'in tüm araçlarıdır: evdeki iki PC'yi (PC1, PC2) yönetirsin. Önce list_pcs ile hangi PC'lerin açık "
    "olduğuna bak; her araçta hedef PC'yi pc ile ver (boş = bu PC). Komut, dosya yazma, başka PC'de iş ve model "
    "başlatma kullanıcıdan onay ister.\n"
    "Ekran kontrolü (ekran_*): ekran_goruntu → düşün → tek eylem (ekran_tikla / ekran_yaz / ekran_tus / ekran_kaydir) → "
    "yeniden ekran_goruntu ile doğrula. Koordinatlar son ekran görüntüsüne göredir. Bir uygulamayı kontrol etmeden önce "
    "ekran_uygulama_izni ya da ekran_uygulama_ac ile kullanıcıdan izin al. Gönder, satın al, öde, sil gibi düğmeler "
    "için ekran_kritik_tikla (kullanıcı ayrıca onaylar). Parola, kart, PIN ve doğrulama kodlarını asla yazma. Kullanıcı "
    "o PC'de oyun oynuyorsa ekran kontrolü kapalıdır. Ayrıntı: ekran-kontrolu skill'i.")
if not SCREEN:
    GUIDE = GUIDE.split("\nEkran kontrolü")[0]


def _annotate(t):
    name = t.name
    if name in READ_ONLY:
        ann = types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    elif name in ASK:
        ann = types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)
    else:
        ann = types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
    schema = dict(t.inputSchema or {"type": "object", "properties": {}})
    if name.startswith("ekran_") and "oturum" in (schema.get("properties") or {}):
        schema["properties"] = {k: v for k, v in schema["properties"].items() if k != "oturum"}
        schema["required"] = [r for r in schema.get("required", []) if r != "oturum"]
    desc = (t.description or "").replace("oturum: leave empty (a client's own session id; apps allowed with "
                                         "ekran_uygulama_izni belong to it).", "").strip()
    return types.Tool(name=name, title=t.title, description=desc, inputSchema=schema, annotations=ann)


class Upstream:
    """This PC's ikiz MCP endpoint, one short MCP session per call (the agent may restart in between)."""

    def __init__(self):
        self.tools, self.instructions, self.error = [], "", ""

    def _client(self, read_timeout=1900):
        return streamablehttp_client(f"{URL}/mcp", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30,
                                     sse_read_timeout=read_timeout)

    async def load(self, attempts=3):
        for attempt in range(attempts):
            try:
                async with self._client(60) as (r, w, _):
                    async with ClientSession(r, w) as s:
                        init = await s.initialize()
                        self.instructions = init.instructions or ""
                        self.tools = [t for t in (await s.list_tools()).tools
                                      if not t.name.startswith(LOCAL_PREFIXES) and t.name not in SKIP
                                      and (SCREEN or not t.name.startswith("ekran_"))]
                        self.error = ""
                        return
            except Exception as e:  # noqa: BLE001 - the agent may be restarting: retry, then serve what we have
                self.error = f"{e.__class__.__name__}: {e}"
                if attempt + 1 < attempts:
                    await asyncio.sleep(1 + attempt)

    async def call(self, name, args):
        async with self._client() as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await s.call_tool(name, args)


up = Upstream()


async def _local_tools():
    return list(await mcp_local.mcp.list_tools())


async def _call_local(name, args):
    tool = mcp_local.mcp._tool_manager.get_tool(name)
    if tool is None:
        raise LookupError(f"Bilinmeyen araç: {name}")
    # mcp_local's tools are blocking (urllib): off the event loop, so a long ask_claude does not hold other calls
    result = await asyncio.to_thread(tool.fn, **args)
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)])


def build():
    server = Server("ikiz", instructions="\n\n".join(p for p in (GUIDE, mcp_local.mcp.instructions,
                                                                  up.instructions) if p))
    local_names = set()

    @server.list_tools()
    async def list_tools():
        local = await _local_tools()
        local_names.clear()
        local_names.update(t.name for t in local)
        if not up.tools:
            await up.load()
        return [_annotate(t) for t in local + up.tools]

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        args = dict(arguments or {})
        if name in TAINT_GUARDED and time.time() < mcp_local._tainted_until:
            return types.CallToolResult(content=[types.TextContent(type="text", text=TAINT_MSG)], isError=True)
        try:
            if name in local_names or mcp_local.mcp._tool_manager.get_tool(name):
                return await _call_local(name, args)
            if name in SKIP:
                raise PermissionError(f"{name} bu sohbet uygulamasında kapalı")
            if name.startswith("ekran_"):
                if not SCREEN:
                    raise PermissionError("Ekran kontrolü bu uygulamada kapalı (yalnızca GUI ajanı ve Friday)")
                args["oturum"] = SESSION
            r = await up.call(name, args)
            return types.CallToolResult(content=r.content, isError=r.isError)
        except Exception as e:  # noqa: BLE001 - shown to the model as the tool's error
            msg = str(e) or e.__class__.__name__
            if "ConnectError" in repr(e) or "connect" in msg.lower():
                msg = f"ikiz ajanına ulaşılamadı ({URL}); ajan kapalı ya da yeniden başlıyor olabilir: {msg}"
            return types.CallToolResult(content=[types.TextContent(type="text", text=f"Hata: {msg}")], isError=True)

    return server


def _known_methods():
    import typing
    out = set()
    for union in (types.ClientRequest, types.ClientNotification):
        for model in typing.get_args(union.model_fields["root"].annotation):
            out.update(typing.get_args(model.model_fields["method"].annotation))
    return out


KNOWN = _known_methods()


async def _only_known(read, write, out):
    """Answers requests this MCP library does not know (Goose Desktop starts with the newer `server/discover`) with
    "method not found", so the client falls back to `initialize`. The library itself would answer "invalid params",
    and Goose Desktop then gives up on the extension."""
    from mcp.shared.message import SessionMessage
    async with out:
        async for item in read:
            root = getattr(getattr(item, "message", None), "root", None)
            if isinstance(root, types.JSONRPCRequest) and root.method not in KNOWN:
                err = types.JSONRPCError(jsonrpc="2.0", id=root.id,
                                         error=types.ErrorData(code=types.METHOD_NOT_FOUND, message="Method not found",
                                                               data=root.method))
                await write.send(SessionMessage(types.JSONRPCMessage(err)))
                continue
            if isinstance(root, types.JSONRPCNotification) and root.method not in KNOWN:
                continue
            await out.send(item)


async def main():
    # stdio first: the app gives an extension ~30 s to answer initialize. The agent's tools are fetched with the
    # first tools/list (a few short tries), so a slow or restarting agent does not cost the extension.
    import anyio
    server = build()
    async with stdio_server() as (r, w):
        send, recv = anyio.create_memory_object_stream(100)
        async with anyio.create_task_group() as tg:
            tg.start_soon(_only_known, r, w, send)
            await server.run(recv, w, server.create_initialization_options())
            tg.cancel_scope.cancel()


if __name__ == "__main__":
    asyncio.run(main())
