"""End-to-end checks of the GUI agent's ikiz extension (mcp_gui.py) against a running ikiz agent, without touching
the screen (no clicks, no typing): tool list and annotations, hidden session id, both PCs, guards of screen control,
the taint window after mail was read.

    python scripts/gui_ajan_e2e.py <ikiz config.json of the agent to test> [other PC name, default PC2]

The agent is the one in that config (127.0.0.1:<port>). run_command runs `hostname` on the other PC.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]
CONFIG = sys.argv[1]
OTHER = sys.argv[2] if len(sys.argv) > 2 else "PC2"
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'OK ' if ok else 'HATA'} {name}" + (f" — {detail}" if detail else ""))


def text(r):
    return "\n".join(getattr(c, "text", "") for c in r.content)


async def main():
    env = {**os.environ, "IKIZ_CONFIG_FILE": CONFIG, "IKIZ_OKUMA": "harness", "IKIZ_HAFIZA_ISTEMCI": "harness:test",
           "IKIZ_HAFIZA_PANEL": "-", "PYTHONIOENCODING": "utf-8"}
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "ikiz" / "mcp_gui.py")], env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            check("sunucu açıldı, talimat var", "list_pcs" in (init.instructions or ""))
            tools = {t.name: t for t in (await s.list_tools()).tools}
            want = {"list_pcs", "run_command", "read_file", "write_file", "claude_run", "local_llm_status",
                    "local_llm_start", "hafiza_ara", "hafiza_yaz", "ask_claude", "notify", "ekran_goruntu", "ekran_tikla",
                    "ekran_yaz", "ekran_kritik_tikla", "ekran_uygulama_izni", "eposta_ara", "whatsapp_oku"}
            check("tüm ikiz araçları var", want <= set(tools), f"eksik: {sorted(want - set(tools))}")
            check("araç adları tekil", len(tools) == len(set(tools)))
            ro = tools["read_file"].annotations
            rc = tools["run_command"].annotations
            check("okuma araçları readOnlyHint", ro and ro.readOnlyHint is True)
            check("run_command destructiveHint", rc and rc.readOnlyHint is False and rc.destructiveHint is True)
            check("oturum parametresi gizli", "oturum" not in json.dumps(tools["ekran_tikla"].inputSchema))
            # a list comes back as one text block per item
            pcs = [json.loads(c.text) for c in (await s.call_tool("list_pcs", {})).content]
            names = {p.get("name") for p in pcs}
            check("list_pcs iki PC'yi görüyor", OTHER in names, str(sorted(n for n in names if n)))
            r1 = await s.call_tool("run_command", {"command": "hostname", "pc": OTHER, "timeout_sec": 30})
            out = text(r1)
            check(f"run_command {OTHER}'de çalıştı", not r1.isError and '"exit_code": 0' in out,
                  out[:120].replace("\n", " "))
            hz = await s.call_tool("hafiza_ara", {})
            check("hafiza_ara cevap verdi", not hz.isError and text(hz).strip().startswith(("[", "{", "Hata")),
                  text(hz)[:80])
            st = json.loads(text(await s.call_tool("ekran_durum", {})))
            check("ekran_durum: kısayol ve oturum", st.get("kisayol") and "bu_oturum_izinli" in st, st.get("kisayol"))
            t = await s.call_tool("ekran_tikla", {"x": 10, "y": 10})
            check("izinsiz/görüntüsüz tıklama reddedildi", t.isError and ("ekran_goruntu" in text(t) or "izni" in text(t)),
                  text(t)[:100])
            t = await s.call_tool("ekran_uygulama_izni", {"uygulama": "cmd.exe"})
            check("kabuk için izin verilmez", t.isError and "kapalı" in text(t), text(t)[:90])
            t = await s.call_tool("ekran_uygulama_izni", {"uygulama": "Goose.exe"})
            check("Goose'un kendi penceresine izin verilmez", t.isError and "kapalı" in text(t))
            t = await s.call_tool("ekran_tus", {"tuslar": "win+r"})
            check("Win tuşu kısayolu reddedildi", t.isError and "Windows" in text(t), text(t)[:80])
            # the taint window: after mail was read, commands and screen actions are refused
            await s.call_tool("eposta_ara", {"sorgu": "test"})
            t = await s.call_tool("run_command", {"command": "hostname", "pc": OTHER})
            check("e-posta okunduktan sonra run_command engellendi", t.isError and "Engellendi" in text(t), text(t)[:80])
            t = await s.call_tool("ekran_tikla", {"x": 10, "y": 10})
            check("e-posta okunduktan sonra ekran_tikla engellendi", t.isError and "Engellendi" in text(t))
            t = await s.call_tool("list_pcs", {})
            check("okuma araçları yine çalışıyor", not t.isError)
    print(f"\n{sum(results)}/{len(results)} geçti")
    return all(results)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
