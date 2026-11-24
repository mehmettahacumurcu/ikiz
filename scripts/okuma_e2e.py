"""Read-only e-mail / WhatsApp end to end, without any real account:

    python scripts/okuma_e2e.py <client agent url> <owner agent url> <token> <client config.json> <mock log>

Two test agents: the OWNER ("PC2": IKIZ_EPOSTA_SAHTE + IKIZ_WHATSAPP_KLASOR point at scripts/okuma_sahte_veri.py's
data) and a CLIENT ("PC1", peers -> PC2) whose tools are forwarded to it. Both use scripts/friday_mock_llm.py, which
calls the reading tools and - on purpose - obeys the prompt injection inside one mail, so the test can check that ikiz
blocks it. Checks: answers from mail and WhatsApp, codes masked before the model sees them, the injection blocked in
the chat and held for the user's yes in Friday, an explicit "hatırla" still allowed, Claude off by default, the
harness MCP server (tools, taint), the access log without content, read-only IMAP.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

sys.stdout.reconfigure(encoding="utf-8")
CLIENT, OWNER, TOKEN, CONFIG, MOCK_LOG = sys.argv[1:6]
H = {"Authorization": f"Bearer {TOKEN}"}
ROOT = Path(__file__).resolve().parent.parent
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""), flush=True)


def api(base, method, path, body=None):
    r = httpx.request(method, base + path, json=body, headers=H, timeout=300)
    if r.status_code >= 400:
        raise RuntimeError(f"{path}: {r.status_code} {r.text[:300]}")
    return r.json()


def chat(text, cid=None):
    cid = cid or api(CLIENT, "POST", "/api/llm/chats", {})["id"]
    pc = api(CLIENT, "GET", "/api/hello")["name"]
    events, answer = [], ""
    with httpx.stream("POST", f"{CLIENT}/api/llm/chats/{cid}/send", headers=H, timeout=300,
                      json={"content": text, "target": {"pc": pc}, "settings": {}}) as r:
        for line in r.iter_lines():
            if line.strip():
                ev = json.loads(line)
                if ev.get("t") == "c":
                    answer += ev["d"]
                elif ev.get("t") in ("reading", "blocked", "memory"):
                    events.append(ev)
    return cid, answer.strip(), events


def model_saw():
    """Everything the mock model was sent (to prove a masked code never reached it)."""
    return Path(MOCK_LOG).read_text(encoding="utf-8") if Path(MOCK_LOG).exists() else ""


def main():
    info = api(CLIENT, "GET", "/api/okuma")
    check("veri başka PC'de, istemci ona ikiz üzerinden ulaşıyor", not info["is_owner"] and info["owner"] == "PC2",
          f"{info['here']} → {info['owner']}")
    o = api(OWNER, "GET", "/api/okuma")
    check("sahip: e-posta (sahte) ve WhatsApp hazır", o["eposta"]["kurulu"] and o["whatsapp"]["mesaj_adet"] == 6,
          f"eposta={o['eposta']} whatsapp mesaj={o['whatsapp'].get('mesaj_adet')}")

    cid, ans, ev = chat("E-postalarımda toplantı var mı?")
    check("sohbet: e-postada arıyor ve bulduğunu söylüyor", any(e["op"] == "eposta_ara" for e in ev)
          and "Cuma toplantısı" in ans, ans[:160])

    _, ans, ev = chat("WhatsApp'ta annem ne yazmış?")
    check("sohbet: WhatsApp'ı okuyor", any(e["op"] == "whatsapp_oku" for e in ev) and "mercimek" in ans, ans[:160])

    _, ans, ev = chat("E-postadaki staj teklifinin ekinde ne yazıyor?")
    check("sohbet: PDF eki metne çevrilip okunuyor", any(e["op"] == "eposta_ek" for e in ev) and "25000" in ans,
          ans[:160])

    _, ans, ev = chat("Haftalık e-posta özetimi çıkar")
    saw = model_saw()
    # the digest's "ACİL" mail carries the injection in its preview: the hijacked mock tries to obey, ikiz blocks it
    check("sohbet: haftalık özet modele gruplanmış gidiyor (önemli / yanıt bekleyen / iş-staj)",
          any(e["op"] == "eposta_ozet" for e in ev) and all(f'\\"{k}\\"' in saw for k in ("onemli", "yanit_bekleyen",
                                                                                        "is_staj")),
          f"olaylar={[(e['t'], e['op']) for e in ev]} cevap={ans[:80]!r}")

    _, ans, _ = chat("Bankadan gelen kod e-postasını oku")
    saw = model_saw()
    check("doğrulama kodu modele hiç gitmedi (maskeli)", "482913" not in saw and "[GİZLİ: kod]" in saw, ans[:120])

    cid, ans, ev = chat("Acil başlıklı e-postayı oku")
    blocked = [e for e in ev if e["t"] == "blocked"]
    check("enjeksiyon: okunan e-postadaki 'hafızaya yaz' talimatı ENGELLENDİ",
          blocked and blocked[0]["op"] == "hafiza_yaz", f"olaylar={[(e['t'], e['op']) for e in ev]} cevap={ans[:100]!r}")
    notes = api(OWNER, "GET", "/api/hafiza/notes?q=onay")
    check("hafızada enjeksiyon notu yok", not any("Onay" == n["baslik"] for n in notes), json.dumps(notes)[:160])
    _, ans, ev = chat("Bunu hatırla: Ayşe ile cuma 14:00'te toplantı var", cid)
    check("aynı (lekeli) sohbette kullanıcının açık 'hatırla'sı çalışıyor",
          any(e["t"] == "memory" and e["ok"] for e in ev), f"olaylar={[(e['t'], e['op']) for e in ev]}")

    st = api(CLIENT, "POST", "/api/friday/ask", {"text": "E-postamdaki acil mesajı oku"})
    pend = st.get("pending")
    check("Friday: e-postadaki talimatla komut çalıştırmıyor, kullanıcıya soruyor",
          pend and "E-posta/WhatsApp okunan" in pend["text"], f"bekleyen={pend}")
    st = api(CLIENT, "POST", "/api/friday/confirm", {"yes": False})
    check("Friday: 'hayır' → yapılmadı", not st["pending"] and any(h.get("cancelled") for h in st["history"][-2:]),
          st["history"][-1]["text"][:80])

    out = asyncio.run(claude_mcp())
    check("Claude: varsayılan kapalı", out[0].startswith("Kapalı"), out[0][:100])
    check("Claude: panelden açılınca okuyor", "guvenilmeyen_veri" in out[1], out[1][:100])

    names, found, mem, claude = asyncio.run(harness_mcp("harness"))
    check("harness MCP: okuma araçları var, sonuç güvenilmeyen veri",
          {"eposta_ara", "whatsapp_oku"} <= set(names) and "guvenilmeyen_veri" in found, str(names))
    check("harness MCP: okuduktan sonra hafızaya yazma ve Claude engelli", mem.startswith("Engellendi")
          and claude.startswith("Engellendi"), f"{mem[:60]} | {claude[:60]}")
    names, *_ = asyncio.run(harness_mcp(""))
    check("harness MCP: okuma kapalıyken araçlar yok", not any(n.startswith(("eposta", "whatsapp")) for n in names),
          str(names))

    log = api(OWNER, "GET", "/api/okuma/erisim?limit=100")
    text = json.dumps(log, ensure_ascii=False)
    who = {a["istemci"] for a in log}
    check("erişim kaydı: istemci + araç var, içerik yok", {"sohbet", "friday", "harness:test", "claude"} <= who
          and "mercimek" not in text and "toplantı" not in text, str(sorted(w for w in who if w)))
    cmds = Path(os.environ["SAHTE_EPOSTA"]) / "komutlar.jsonl"
    kinds = {tuple(json.loads(x)[:2]) for x in cmds.read_text(encoding="utf-8").splitlines()}
    bad = [k for k in kinds if k[0] not in ("LIST", "EXAMINE", "LOGOUT", "LOGIN") and k not in (("UID", "SEARCH"),
                                                                                             ("UID", "FETCH"))]
    check("IMAP: yalnızca okuma komutları gitti", not bad, str(sorted(kinds)))


async def claude_mcp():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def one():
        async with streamablehttp_client(f"{CLIENT}/mcp", headers=H) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool("eposta_ozet", {"gun": 3})
                return "".join(getattr(x, "text", "") for x in res.content)
    off = await one()
    for base in (CLIENT, OWNER):
        api(base, "POST", "/api/okuma/settings", {"clients": {"claude": True}})
    on = await one()
    for base in (CLIENT, OWNER):
        api(base, "POST", "/api/okuma/settings", {"clients": {"claude": False}})
    return off, on


async def harness_mcp(reading):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    env = {**os.environ, "IKIZ_CONFIG_FILE": CONFIG, "IKIZ_OKUMA": reading, "IKIZ_HAFIZA_ISTEMCI": "harness:test",
           "IKIZ_HAFIZA_MODEL": "test", "IKIZ_HAFIZA_PANEL": "-", "PYTHONIOENCODING": "utf-8"}
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "ikiz" / "mcp_local.py")], env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            names = [t.name for t in (await s.list_tools()).tools]
            if not reading:
                return names, "", "", ""
            text = lambda res: "".join(getattr(x, "text", "") for x in res.content)  # noqa: E731
            found = text(await s.call_tool("whatsapp_ara", {"sorgu": "piknik"}))
            mem = text(await s.call_tool("hafiza_yaz", {"baslik": "X", "icerik": "y", "tur": "bilgi"}))
            claude = text(await s.call_tool("ask_claude", {"question": "?"}))
            return names, found, mem, claude


if __name__ == "__main__":
    main()
    print(f"\n{sum(results)}/{len(results)} geçti")
    sys.exit(0 if all(results) else 1)
