"""MCP server mounted at /mcp. Register both PCs' agents in Claude Code (ikiz-pc1, ikiz-pc2) and
every Claude session, on either PC, can operate both machines."""
import base64
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from . import claude, files
from .config import CFG, peer_by_name
from .events import bus
from .system import lan_ip, run_command as _run, sampler

try:
    from mcp.server.transport_security import TransportSecuritySettings

    _security = {"transport_security": TransportSecuritySettings(enable_dns_rebinding_protection=False)}
except ImportError:
    _security = {}

NAME = CFG["name"]

mcp = FastMCP(
    f"ikiz-{NAME.lower()}",
    instructions=(
        f"Bu araçlar {NAME} adlı Windows PC'de ({lan_ip()}) çalışır. Diğer PC için ikiz-<ad> sunucusunun "
        "aynı adlı araçlarını kullan. Yollar bu PC'nin dosya sistemine aittir."
    ),
    stateless_http=True,
    json_response=True,
    **_security,
)


@mcp.tool()
async def run_command(command: str, cwd: str | None = None, timeout_sec: int = 120, shell: str = "powershell") -> dict:
    """Run a shell command on this PC and return exit code, stdout and stderr.
    shell: "powershell" (default) or "cmd". cwd defaults to the user's home folder."""
    return await _run(command, cwd=cwd, timeout=timeout_sec, shell=shell)


@mcp.tool()
def pc_status() -> dict:
    """CPU, RAM, GPU (utilization, VRAM, temperature, power), disks, network and top processes of this PC."""
    st = dict(sampler.status)
    st.pop("per_cpu", None)
    return st


@mcp.tool()
def read_file(path: str, offset: int = 0, max_bytes: int = 200_000) -> dict:
    """Read a file on this PC. Text is returned as UTF-8; binary files come back base64-encoded."""
    p = Path(os.path.expanduser(path))
    size = p.stat().st_size
    with open(p, "rb") as f:
        f.seek(offset)
        data = f.read(max_bytes)
    try:
        return {"path": str(p), "size": size, "offset": offset, "text": data.decode("utf-8"),
                "truncated": offset + len(data) < size}
    except UnicodeDecodeError:
        return {"path": str(p), "size": size, "offset": offset, "base64": base64.b64encode(data).decode(),
                "truncated": offset + len(data) < size}


@mcp.tool()
def write_file(path: str, content: str, append: bool = False) -> dict:
    """Write (or append) UTF-8 text to a file on this PC, creating parent folders."""
    p = Path(os.path.expanduser(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a" if append else "w", encoding="utf-8", newline="") as f:
        f.write(content)
    return {"path": str(p), "size": p.stat().st_size}


@mcp.tool()
def list_dir(path: str = "") -> dict:
    """List a folder on this PC (defaults to the shared folder)."""
    return files.listdir(path)


@mcp.tool()
def send_file(path: str, to_pc: str, dest_dir: str | None = None) -> dict:
    """Copy a file or folder from this PC to another PC (by name, e.g. "PC1") over the LAN.
    Lands in that PC's shared folder unless dest_dir is given. Runs in the background; returns a transfer id."""
    return files.send(path, peer_by_name(to_pc), dest_dir)


@mcp.tool()
def transfer_status(transfer_id: str = "") -> dict | list:
    """Progress of transfers started with send_file (all of them when no id is given)."""
    if transfer_id:
        return files.transfers[transfer_id]
    return list(files.transfers.values())


@mcp.tool()
def claude_sessions() -> dict:
    """Claude Code sessions on this PC: live ones (busy/idle, folder, last reply) and recent ones."""
    return {"live": claude.live_sessions(), "recent": claude.recent_sessions(10)}


@mcp.tool()
def notify(title: str, message: str = "") -> str:
    """Show a notification in the ikiz panel (e.g. when a long job finishes)."""
    bus.emit("agent", title, message, "info")
    return "ok"
