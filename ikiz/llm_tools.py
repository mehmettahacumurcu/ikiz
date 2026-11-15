"""Local LLMs as tools for Claude (the ikiz MCP server): see what runs where, ask a local model, start / stop one.

Works across PCs from any agent: each PC's /api/llm is asked over HTTP (this PC's own one too), and a question goes
straight to the llama-server of the PC that runs the model (llm_chat.complete). Calls from a headless run are held
to the PCs that chat may use; a PC the user closed to models (models_allowed false) is never used.
"""
import asyncio
import time

import httpx

from . import chat_pcs, llm, llm_chat
from .config import CFG


def _agents():
    me = {"name": CFG["name"], "url": f"http://127.0.0.1:{CFG['port']}", "self": True}
    return [me] + [{**p, "self": False} for p in CFG["peers"] if p.get("url")]


def _headers(p):
    return {"Authorization": f"Bearer {p.get('token') or CFG['token']}", "X-Ikiz-Target": p["name"]}


def _allowed(run, pc):
    return not run or chat_pcs.allows(run["pcs"], pc, CFG["name"])


async def _agent(pc, method, path, body=None, timeout=20):
    p = next((a for a in _agents() if a["name"].lower() == str(pc).lower()), None)
    if not p:
        raise LookupError(f"Bilinmeyen ya da adresi bulunamamış PC: {pc}")
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.request(method, f"{p['url']}{path}", json=body, headers=_headers(p))
    try:
        data = r.json()
    except ValueError:
        data = {"error": r.text[:300]}
    if r.status_code >= 400:
        raise RuntimeError(f"{p['name']}: {data.get('error') or r.status_code}")
    return data


async def _statuses(run=None):
    """{pc name: /api/llm status or {"error"}} for every PC this caller may use."""
    async def one(a):
        if not _allowed(run, a["name"]):
            return a["name"], {"error": "bu sohbete kapalı"}
        try:
            return a["name"], await _agent(a["name"], "GET", "/api/llm", timeout=8)
        except (httpx.HTTPError, RuntimeError, LookupError) as e:
            return a["name"], {"error": f"ulaşılamadı ({e.__class__.__name__})"}

    return dict(await asyncio.gather(*(one(a) for a in _agents())))


def _running(sts):
    out = []
    for pc, s in sts.items():
        sv = s.get("server") or {}
        if sv.get("running") and s.get("models_allowed", True):
            out.append({"pc": pc, "model": sv.get("model_id"), "name": sv.get("model_name"), "ctx": sv.get("ctx"),
                        "profile": sv.get("profile_label"), "ready": bool(sv.get("healthy")), "port": sv.get("port"),
                        "rpc": sv.get("rpc") or []})
    return out


async def status(run=None):
    """What runs where, and which catalog models could be started on which PCs (downloaded there)."""
    sts = await _statuses(run)
    cats = {}
    for pc, s in sts.items():
        if "error" not in s and s.get("models_allowed", True):
            try:
                cats[pc] = await _agent(pc, "GET", "/api/llm/catalog", timeout=15)
            except (httpx.HTTPError, RuntimeError) as e:
                cats[pc] = {"error": str(e)}
    models = []
    for m in llm.catalog_data()["models"]:
        profs = []
        for p in m["profiles"]:
            host = cats.get(p["host"]) or {}
            loc = next((x.get("local") for x in host.get("models", []) if x["id"] == m["id"]), None)
            usable = all(n in cats and "error" not in cats[n] for n in [p["host"], *(p.get("rpc") or [])])
            profs.append({"profile": p["id"], "where": p.get("label"), "downloaded": bool(loc and loc["state"] == "ready"),
                          "pcs_online": usable, "ctx_max": p.get("ctx_max"), "ctx_default": p.get("ctx_default"),
                          "speed": p.get("speed")})
        if any(x["downloaded"] for x in profs):
            models.append({"model": m["id"], "name": m["name"], "tags": m.get("tags"), "abliterated": m.get("abliterated"),
                           "thinking": (m.get("thinking") or {}).get("type"), "profiles": profs})
    pcs = [{"pc": pc, "online": "error" not in s, "models_allowed": s.get("models_allowed"),
            "engine": (s.get("engine") or {}).get("version"), "note": s.get("error")} for pc, s in sts.items()]
    return {"running": _running(sts), "startable": models, "pcs": pcs,
            "note": "startable: yalnızca en az bir PC'de indirilmiş katalog modelleri. Başka model indirmek "
                    "kullanıcının panelden (LLM → Modeller) yapacağı bir iştir."}


def _pick_profile(m, sts, cats, profile=""):
    for p in m["profiles"]:
        if profile and p["id"] != profile:
            continue
        pcs = [p["host"], *(p.get("rpc") or [])]
        if not all(n in sts and "error" not in sts[n] and sts[n].get("models_allowed", True) for n in pcs):
            continue
        loc = next((x.get("local") for x in (cats.get(p["host"]) or {}).get("models", []) if x["id"] == m["id"]), None)
        if loc and loc["state"] == "ready":
            return p
    return None


async def start(model, profile="", ctx=0, wait_sec=240, run=None):
    """Starts catalog model `model` with the first usable profile (or `profile`); waits up to wait_sec for it."""
    m = llm.find_model(model)
    sts = await _statuses(run)
    cats = {}
    for p in m["profiles"]:
        if p["host"] in sts and "error" not in sts[p["host"]] and p["host"] not in cats:
            try:
                cats[p["host"]] = await _agent(p["host"], "GET", "/api/llm/catalog", timeout=15)
            except (httpx.HTTPError, RuntimeError):
                pass
    prof = _pick_profile(m, sts, cats, profile)
    if not prof:
        where = ", ".join(f"{p['id']} ({p.get('label')})" for p in m["profiles"])
        raise RuntimeError(f"{m['name']} şu an başlatılamıyor: hiçbir profilinin PC'leri açık ve dosyası indirilmiş "
                           f"değil (profiller: {where}). İndirme kullanıcının panelden yapacağı bir iştir.")
    for pc in [prof["host"], *(prof.get("rpc") or [])]:
        if not _allowed(run, pc):
            raise PermissionError(f"Bu sohbetin {pc} PC'sini kullanma izni yok")
        if not (sts.get(pc) or {}).get("models_allowed", True):
            raise PermissionError(f"{pc} modellere kapalı: kullanıcı bu PC'yi panelden kapatmış")
        sv = (sts.get(pc) or {}).get("server") or {}
        if sv.get("running"):
            raise RuntimeError(f"{pc}'de zaten {sv.get('model_name') or sv.get('model_id')} çalışıyor. Önce "
                               f"local_llm_stop(pc='{pc}') ile durdur ya da onu kullan (kullanıcıya sormadan "
                               "çalışan bir modeli durdurma).")
    await _agent(prof["host"], "POST", "/api/llm/start",
                 {"model_id": m["id"], "profile_id": prof["id"], "ctx": int(ctx or 0) or None}, timeout=120)
    return await _wait(prof["host"], m, prof, wait_sec)


async def _wait(pc, m, prof, wait_sec):
    deadline = time.time() + max(0, int(wait_sec or 0))
    while True:
        s = await _agent(pc, "GET", "/api/llm", timeout=10)
        sv = s.get("server") or {}
        if sv.get("healthy"):
            return {"state": "ready", "pc": pc, "model": m["id"], "name": m["name"], "profile": prof.get("label"),
                    "ctx": sv.get("ctx")}
        if not sv.get("running"):
            raise RuntimeError(f"{m['name']} {pc}'de açılamadı: {(sv.get('error') or s.get('server_log') or '')[-600:]}")
        if time.time() >= deadline:
            return {"state": "loading", "pc": pc, "model": m["id"], "name": m["name"],
                    "note": "Model hâlâ yükleniyor; birazdan local_llm_status ile bak ya da local_llm_ask'i tekrar çağır."}
        await asyncio.sleep(3)


async def _models_allowed(pc):
    """The user's switch on that PC (Claude → Ajan erişimi): a PC closed to models is never touched by these tools."""
    s = await _agent(pc, "GET", "/api/llm", timeout=10)
    if not s.get("models_allowed", True):
        raise PermissionError(f"{pc} modellere kapalı: kullanıcı bu PC'yi panelden kapatmış")
    return s


async def stop(pc, run=None):
    if not _allowed(run, pc):
        raise PermissionError(f"Bu sohbetin {pc} PC'sini kullanma izni yok")
    s = await _models_allowed(pc)
    for name in (s.get("server") or {}).get("rpc") or []:  # stopping it also closes these PCs' GPU sharing
        await _models_allowed(name)
    r = await _agent(pc, "POST", "/api/llm/stop", timeout=30)
    return {"stopped": not r.get("running"), "pc": pc}


async def ask(prompt, model="", pc="", system="", thinking="", max_tokens=0, start_if_needed=False, profile="",
              ctx=0, chat_id="", wait_sec=240, run=None):
    if not (prompt or "").strip():
        raise ValueError("prompt boş")
    sts = await _statuses(run)
    running = [r for r in _running(sts) if (not model or r["model"] == model) and (not pc or r["pc"].lower() == pc.lower())]
    target = next((r for r in running if r["ready"]), None)
    if not target and running:
        r = running[0]
        m = llm.find_model(r["model"])
        st = await _wait(r["pc"], m, {"label": r["profile"]}, wait_sec)
        if st["state"] != "ready":
            return {"ok": False, **st}
        target = {**r, "ready": True}
    if not target:
        if not start_if_needed:
            st = await status(run)
            return {"ok": False, "error": "Çalışan yerel model yok" + (f" ({model})" if model else "") + ".",
                    "running": st["running"], "startable": [{"model": x["model"], "name": x["name"],
                                                             "profiles": [p for p in x["profiles"] if p["downloaded"]]}
                                                            for x in st["startable"]],
                    "how": "Kullanıcı panelden (LLM → Modeller → Başlat) başlatabilir ya da local_llm_ask'i "
                           "start_if_needed=true ve model=<startable içinden> ile tekrar çağır (yüklemesi 20 sn - 2 dk "
                           "sürer). Modeli kendin başlatmadan önce kullanıcı istemiyorsa sor."}
        if not model:
            raise ValueError("start_if_needed=true için model ver (local_llm_status → startable)")
        st = await start(model, profile, ctx, wait_sec, run)
        if st["state"] != "ready":
            return {"ok": False, **st}
        s = await _agent(st["pc"], "GET", "/api/llm", timeout=10)
        target = {"pc": st["pc"], "model": st["model"], "port": (s.get("server") or {}).get("port")}
    settings = {"thinking": thinking or None}
    if max_tokens:
        settings["max_tokens"] = int(max_tokens)
    out = await llm_chat.ask_once(prompt, {"pc": target["pc"], "port": target["port"], "model_id": target["model"]},
                                  system, settings, chat_id or None)
    if len(out["reasoning"]) > 3000:
        out["reasoning"] = out["reasoning"][:1500] + "\n…\n" + out["reasoning"][-1500:]
    return {"ok": True, **out, "saved_on": CFG["name"],
            "note": "Konuşma panelde LLM → Sohbet altında kayıtlı; devam etmek için chat_id ver."}
