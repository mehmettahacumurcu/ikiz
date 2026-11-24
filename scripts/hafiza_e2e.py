"""The shared memory end to end against a TEST agent (own config, own port, own vault folder):

    python scripts/hafiza_e2e.py <agent url> <token> <config.json> [--phase 1|2] [--model <id>]

phase 1: "bunu hatırla" in an ikiz chat -> the model writes a note (hafiza_yaz) -> the note is in the vault with its
         frontmatter, git commit and source; a NEW chat answers "ne hatırlıyorsun" from the summary ikiz puts in the
         system prompt; Claude's MCP endpoint and a harness' mcp_local.py read and write the same vault; Friday
         saves a note too.
phase 2: (run after restarting the agent) a new chat still remembers; finished chats got a day summary (Gunluk/).

The model is whatever the agent's llm.server_port serves: scripts/friday_mock_llm.py (scripted tool calls) or a
real llama-server. --model: catalog id when it is a real one.
"""
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.stdout.reconfigure(encoding="utf-8")
BASE, TOKEN, CONFIG = sys.argv[1], sys.argv[2], sys.argv[3]
ARGS = sys.argv[4:]
PHASE = ARGS[ARGS.index("--phase") + 1] if "--phase" in ARGS else "1"
MODEL = ARGS[ARGS.index("--model") + 1] if "--model" in ARGS else None
# --owner-url: the agent of the PC that holds the vault, when the chats run on another PC's agent (forwarding test)
OWNER = ARGS[ARGS.index("--owner-url") + 1] if "--owner-url" in ARGS else BASE
H = {"Authorization": f"Bearer {TOKEN}"}
c = httpx.Client(base_url=BASE, headers=H, timeout=600)
ROOT = Path(__file__).resolve().parent.parent
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""), flush=True)


def api(method, path, body=None):
    r = c.request(method, path, json=body)
    if r.status_code >= 400:
        raise RuntimeError(f"{path}: {r.status_code} {r.text[:300]}")
    return r.json()


def chat(text, cid=None):
    """One turn in an ikiz chat -> (chat id, answer text, memory tool events)."""
    cid = cid or api("POST", "/api/llm/chats", {})["id"]
    pc = api("GET", "/api/hello")["name"]
    target = {"pc": pc, "model_id": MODEL}
    events, answer = [], ""
    with c.stream("POST", f"/api/llm/chats/{cid}/send", json={"content": text, "target": target,
                                                              "settings": {"thinking": "off"}}) as r:
        for line in r.iter_lines():
            if not line.strip():
                continue
            ev = json.loads(line)
            if ev.get("t") == "c":
                answer += ev["d"]
            elif ev.get("t") == "memory":
                events.append(ev)
            elif ev.get("t") == "error":
                answer += f"[HATA: {ev.get('error')}]"
    return cid, answer.strip(), events


def owner_api(method, path, body=None):
    r = httpx.request(method, OWNER + path, json=body, headers=H, timeout=600)
    if r.status_code >= 400:
        raise RuntimeError(f"{path}: {r.status_code} {r.text[:300]}")
    return r.json()


def vault():
    return Path(owner_api("GET", "/api/hafiza")["path"])


def phase1():
    info = api("GET", "/api/hafiza")
    if OWNER == BASE:
        check("hafıza bu PC'de, test klasöründe", info["is_owner"] and "test" in info["path"].lower(), info["path"])
    else:
        o = owner_api("GET", "/api/hafiza")
        check(f"hafıza başka PC'de ({info['owner']}), bu PC ona ikiz üzerinden ulaşıyor",
              not info["is_owner"] and o["is_owner"] and o["here"] == info["owner"], f"{info['here']} → {o['here']}")
    cid, ans, ev = chat("Bunu hatırla: kahvemi her zaman şekersiz Türk kahvesi olarak içerim.")
    wrote = [e for e in ev if e["op"] == "hafiza_yaz" and e["ok"]]
    check("'hatırla' → model hafiza_yaz çağırdı", wrote, f"olaylar={[(e['op'], e['ok']) for e in ev]} cevap={ans[:90]!r}")
    notes = owner_api("GET", "/api/hafiza/notes?q=kahve")
    hit = next((n for n in notes if n["yol"].startswith("Kullanici/")), None)
    check("not kasada (Kullanici/)", hit, json.dumps(notes, ensure_ascii=False)[:200])
    if hit:
        n = owner_api("GET", "/api/hafiza/note?yol=" + httpx.QueryParams({"x": hit["yol"]})["x"])
        check("frontmatter: tur, etiketler, kaynak, tarih", n["meta"].get("tur") == "kullanici" and n["meta"].get("olusturma")
              and "sohbet" in str(n["meta"].get("kaynak")), json.dumps(n["meta"], ensure_ascii=False))
        check("git commit'i var", n["gecmis"] and "hafiza_yaz" in n["gecmis"][0]["mesaj"], str(n["gecmis"][:1]))
        rec = [r for r in owner_api("GET", "/api/hafiza/recent?limit=10") if r["islem"] == "yaz"]
        check("yazım kaynağıyla loglandı (istemci, model, PC)", rec and rec[0]["kaynak"].get("istemci") == "sohbet"
              and rec[0]["kaynak"].get("pc"), json.dumps(rec[0]["kaynak"], ensure_ascii=False) if rec else "")
    cid2, ans2, _ = chat("Ne hatırlıyorsun, kahvemi nasıl içerim?")
    check("YENİ sohbet hatırlıyor (sohbet başı özet)", "şekersiz" in ans2.lower(), repr(ans2[:200]))
    out = asyncio.run(mcp_http())
    check("Claude MCP: hafiza_ara aynı notu buluyor", "Kahve" in out, out[:160])
    out = asyncio.run(mcp_stdio(tools="all"))
    check("harness mcp_local: araçlar + özet talimatlarda", out[0] and "ask_claude" in out[1]
          and "şekersiz" in out[2].lower(),
          f"araçlar={out[1]}")
    check("harness mcp_local: yazdı (kaynak harness:test)", "olusturuldu" in out[3] or "guncellendi" in out[3], out[3][:160])
    out = asyncio.run(mcp_stdio(tools="hafiza"))
    check("geçit kipi: yalnızca hafıza araçları", "ask_claude" not in out[1] and "hafiza_yaz" in out[1], f"araçlar={out[1]}")
    st = api("POST", "/api/friday/ask", {"text": "Bunu hatırla: Friday cevapları kısa versin."})
    f = [h for h in st["history"] if h["role"] == "friday"]
    tools = [t["name"] for t in (f[-1].get("tools") or [])] if f else []
    check("Friday: 'hatırla' → hafiza_yaz", "hafiza_yaz" in tools, f"araçlar={tools} cevap={f[-1]['text'][:80] if f else None!r}")
    rec = owner_api("GET", "/api/hafiza/recent?limit=10")
    srcs = sorted({r["kaynak"].get("istemci") for r in rec})
    check("kaynaklar ayrı görünüyor", {"sohbet", "harness:test", "friday"} <= set(srcs), str(srcs))
    leak = chat("Bunu hatırla: ev ağının wifi parolam: Modem!2024x")[1]
    # the property that matters: the password is in no file of the vault (masked, or the model did not save it)
    found = [p.name for p in vault().rglob("*") if p.is_file() and ".git" not in p.parts
             and "Modem!2024x" in p.read_text(encoding="utf-8", errors="ignore")]
    check("parola kasada yok (maskelendi ya da kaydedilmedi)", not found, f"{found} cevap={leak[:120]!r}")


async def mcp_http():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(f"{BASE}/mcp", headers=H) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("hafiza_ara", {"sorgu": "kahve"})
            return "".join(getattr(x, "text", "") for x in res.content)


async def mcp_stdio(tools="all"):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    env = {**os.environ, "IKIZ_CONFIG_FILE": CONFIG, "IKIZ_MCP_TOOLS": tools, "IKIZ_HAFIZA_ISTEMCI": "harness:test",
           "IKIZ_HAFIZA_MODEL": "test-model", "IKIZ_HAFIZA_PANEL": "harness", "PYTHONIOENCODING": "utf-8"}
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "ikiz" / "mcp_local.py")], env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            names = [t.name for t in (await s.list_tools()).tools]
            wrote = ""
            if tools == "all":
                res = await s.call_tool("hafiza_yaz", {"baslik": "ikiz projesi", "icerik": "İki PC'yi tek panelden "
                                                       "yönetir.", "tur": "proje", "etiketler": ["ikiz"]})
                wrote = "".join(getattr(x, "text", "") for x in res.content)
            return True, names, init.instructions or "", wrote


def phase2():
    cid, ans, _ = chat("Ne hatırlıyorsun benim hakkımda?")
    check("ajan yeniden başladıktan sonra da hatırlıyor", "şekersiz" in ans.lower(), repr(ans[:200]))
    day = time.strftime("%Y-%m-%d")
    deadline = time.time() + 60
    p = vault() / "Gunluk" / f"{day}.md"
    while time.time() < deadline and not (p.exists() and "Sohbet:" in p.read_text(encoding="utf-8")):
        time.sleep(2)
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    check("biten sohbetlerin günlük özeti (Gunluk/)", "Sohbet:" in text and "İlk istek" in text, text[-300:])
    log = subprocess.run(["git", "-C", str(vault()), "log", "--oneline"], capture_output=True, text=True,
                         encoding="utf-8").stdout
    check("her yazım commit'lendi", len(log.splitlines()) >= 5, f"{len(log.splitlines())} commit")


if __name__ == "__main__":
    phase1() if PHASE == "1" else phase2()
    print(f"\n{sum(results)}/{len(results)} geçti")
    sys.exit(0 if all(results) else 1)
