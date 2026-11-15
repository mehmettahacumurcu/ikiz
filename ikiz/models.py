"""Which model each model alias really is on this PC's Claude Code, and what else this CLI can do per chat.

Learned without spending quota: `claude -p "/context"` is a local command (no API call, cost 0, verified on
2.1.321) whose init event names the model the alias resolves to and whose reply states the context window;
`/output-style` lists the output styles; a `--settings {"fastMode":true}` run reports whether fast mode could
serve. Each probe is one hidden ~2 s process, run once per CLI version in a background thread (the default model
again when ~/.claude/settings.json changes, at most every 6 h); a probe that ever costs anything stops probing for
that version. Real runs also teach the mapping (their init event), so a PC whose CLI cannot be probed still
learns it. Results live in the chat settings state file under "models", keyed by CLI version.
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import chat_pcs, claude
from .system import NO_WINDOW

ALIASES = ["opus", "sonnet", "haiku", "fable", "opusplan", "opus[1m]", "sonnet[1m]", "fable[1m]"]
FAMILY = {"opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku", "fable": "Fable", "mythos": "Mythos"}
DEFAULT_TTL = 6 * 3600
_lock = threading.Lock()
_busy = set()  # CLI versions being probed right now
_tried = {}  # version -> last probe start (never more than one round a minute)


def label(model_id):
    """Human name of a model id: claude-fable-5-2 -> Fable 5.2, claude-opus-4-8[1m] -> Opus 4.8 (1M),
    claude-sonnet-4-5-20250929 -> Sonnet 4.5, claude-3-5-haiku -> Haiku 3.5; anything else is returned as is."""
    s = str(model_id or "").strip()
    one_m = s.lower().endswith("[1m]")
    base = re.sub(r"\[1m\]$", "", s, flags=re.I)
    m = re.match(r"^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$", base, re.I)
    if m and m.group(1).lower() in FAMILY:
        name = f"{FAMILY[m.group(1).lower()]} {m.group(2)}" + (f".{m.group(3)}" if m.group(3) else "")
    else:
        m = re.match(r"^claude-(\d)-(\d)-([a-z]+)(?:-\d{8})?$", base, re.I)
        if not (m and m.group(3).lower() in FAMILY):
            return s
        name = f"{FAMILY[m.group(3).lower()]} {m.group(1)}.{m.group(2)}"
    return name + (" (1M)" if one_m else "")


def _window(text):
    """'**Tokens:** 19.5k / 1m (2%)' -> 1000000."""
    m = re.search(r"Tokens:\**\s*[\d.,]+\s*[km]?\s*/\s*([\d.,]+)\s*([km]?)", text or "", re.I)
    if not m:
        return None
    n = float(m.group(1).replace(",", "."))
    return int(n * {"k": 1_000, "m": 1_000_000}.get(m.group(2).lower(), 1))


def _styles(text):
    """Output style names from `/output-style` ('- default (current)', '- Concise: ...')."""
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"^\s*-\s+([^:()]+?)\s*(?:\(current\))?\s*(?::\s*(.*))?$", line)
        if m and len(m.group(1)) <= 60:
            out.append({"id": m.group(1).strip(), "desc": (m.group(2) or "").strip()[:200]})
    return out


def _probe(argv_prefix, env, args, prompt="/context"):
    """One local-command run: (init event, result event, stderr). Asks the API for nothing."""
    cwd = Path(tempfile.gettempdir()) / "ikiz-probe"
    cwd.mkdir(exist_ok=True)
    argv = argv_prefix + ["-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                          "--strict-mcp-config"] + args
    r = subprocess.run(argv, input=prompt.encode("utf-8"), capture_output=True, timeout=60, cwd=str(cwd),
                       creationflags=NO_WINDOW, env=env)
    init = res = None
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "system" and ev.get("subtype") == "init":
            init = ev
        elif isinstance(ev, dict) and ev.get("type") == "result":
            res = ev
    return init, res, r.stderr.decode("utf-8", "replace")


def _free(res):
    return bool(res) and not res.get("num_turns") and not (res.get("total_cost_usd") or 0)


def _settings_mtime():
    try:
        return (claude.CLAUDE_DIR / "settings.json").stat().st_mtime
    except OSError:
        return 0


def _store():
    return chat_pcs.state("models")


def _save_version(version, entry):
    with _lock:
        data = _store()
        data[version] = entry
        for old in sorted(data, key=lambda v: data[v].get("ts") or 0)[:-4]:  # keep the last few CLI versions
            if old != version:
                del data[old]
        chat_pcs.put_state("models", data)


def _run_probes(version, argv_prefix, env, help_text):
    entry = dict(_store().get(version) or {})
    entry["aliases"] = dict(entry.get("aliases") or {})
    full = not entry.get("probed")
    try:
        # the default model, whether the hidden --max-turns flag exists and whether fast mode could serve
        extra = ["--settings", json.dumps({"fastMode": True})] if "--settings" in help_text else []
        init, res, err = _probe(argv_prefix, env, ["--max-turns", "99"] + extra)
        if not init and "--max-turns" in err:
            entry["max_turns"] = False
            init, res, err = _probe(argv_prefix, env, extra)
        elif init:
            entry["max_turns"] = True
        if not init or not _free(res):
            entry["probe_failed"] = err.strip()[-200:] if not init else "yerel komut ücretli göründü; deneme durduruldu"
            entry["probed"] = True
            return entry
        entry["default"] = {"id": init.get("model"), "window": _window(res.get("result")), "ts": time.time(), "how": "probe"}
        entry["settings_mtime"] = _settings_mtime()
        entry["commands"] = sorted({"rename", "compact", "context", "output-style"} & set(init.get("slash_commands") or []))
        if extra:
            entry["fast"] = {"reason": res.get("fast_mode_disabled_reason"), "state": res.get("fast_mode_state")}
        if not full:
            return entry
        init, res, _ = _probe(argv_prefix, env, [], "/output-style")
        if init and _free(res):
            entry["styles"] = _styles(res.get("result"))
        for alias in ALIASES:
            init, res, _ = _probe(argv_prefix, env, ["--model", alias])
            if not init or not _free(res):
                break
            entry["aliases"][alias] = {"id": init.get("model"), "window": _window(res.get("result")), "ts": time.time(),
                                       "how": "probe"}
        entry["probed"] = True
    except (OSError, subprocess.SubprocessError) as e:
        entry["probe_failed"] = str(e)[:200]
        entry["probed"] = True
    finally:
        entry["ts"] = time.time()
    return entry


def needs_probe(version):
    entry = _store().get(version) or {}
    if not entry.get("probed"):
        return True
    if entry.get("probe_failed"):
        return False
    d = entry.get("default") or {}
    return time.time() - (d.get("ts") or 0) > DEFAULT_TTL or entry.get("settings_mtime") != _settings_mtime()


def ensure(version, argv_prefix, env, help_text):
    """Starts the background probe for this CLI version when nothing (or a stale default) is known."""
    if not version or "--no-session-persistence" not in help_text or "--strict-mcp-config" not in help_text:
        return
    if not needs_probe(version):
        return
    with _lock:
        if version in _busy or time.time() - _tried.get(version, 0) < 60:
            return
        _busy.add(version)
        _tried[version] = time.time()

    def work():
        try:
            _save_version(version, _run_probes(version, argv_prefix, env, help_text))
        finally:
            with _lock:
                _busy.discard(version)
    threading.Thread(target=work, daemon=True, name=f"model-probe-{version}").start()


def learn(version, alias, model_id, window=None):
    """A real run said which model `alias` ("" = no --model given) is on this CLI version."""
    if not version or not model_id or str(model_id).startswith("<"):
        return
    with _lock:
        data = _store()
        entry = data.setdefault(version, {"aliases": {}, "ts": time.time()})
        slot = entry.setdefault("aliases", {}).get(alias) if alias else entry.get("default")
        cur = slot or {}
        if cur.get("id") == model_id and (window is None or cur.get("window") == window):
            return
        new = {"id": model_id, "window": window or (cur.get("window") if cur.get("id") == model_id else None),
               "ts": time.time(), "how": "run"}
        if alias:
            entry["aliases"][alias] = new
        else:
            entry["default"] = new
        chat_pcs.put_state("models", data)


def _desktop_models():
    """Model ids the Claude desktop app's Code tab used on this PC (its own per-session records; read only)."""
    out = set()
    local = os.environ.get("LOCALAPPDATA", "")
    bases = [Path(local, "Claude-Data"), Path(os.environ.get("APPDATA", ""), "Claude")]
    pkgs = Path(local, "Packages")
    if local and pkgs.is_dir():
        bases += [p / "LocalCache" / sub for p in pkgs.glob("Claude_*") for sub in ("Local/Claude-Data", "Roaming/Claude")]
    for base in bases:
        if not base.is_dir():
            continue
        for f in list(base.glob("*/claude-code-sessions/*/*/local_*.json"))[:500]:
            try:
                m = json.loads(f.read_text(encoding="utf-8")).get("model")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(m, str) and m.startswith("claude-") and len(m) <= 80:
                out.add(m)
    return out


_desk_cache = {"ts": 0.0, "ids": set()}


def _older_seen():
    if time.time() - _desk_cache["ts"] > 3600:
        _desk_cache["ids"] = _desktop_models()
        _desk_cache["ts"] = time.time()
    return set(_desk_cache["ids"]) | set(chat_pcs.windows())  # + models that answered ikiz runs here


def family_version(model_id):
    """("fable", (5, 2)) for claude-fable-5-2[1m]; None when the id is not a known family's."""
    base = re.sub(r"\[1m\]$", "", str(model_id or ""), flags=re.I)
    m = re.match(r"^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$", base, re.I)
    if m and m.group(1).lower() in FAMILY:
        return m.group(1).lower(), (int(m.group(2)), int(m.group(3) or 0))
    m = re.match(r"^claude-(\d)-(\d)-([a-z]+)(?:-\d{8})?$", base, re.I)
    if m and m.group(3).lower() in FAMILY:
        return m.group(3).lower(), (int(m.group(1)), int(m.group(2)))
    return None


# ---- what the other PCs' Claude Code resolve the aliases to (a PC with an older CLI still offers the newest) ----
PEER_TTL = 120
_peer_cache = {"ts": 0.0, "data": {}, "busy": False}


def _fetch_peers():
    """{pc name: {"version", "models": [{alias, id, window}]}} from every reachable peer's /api/claude/cli, looked
    up by name at call time (addresses change); a peer that does not answer contributes nothing."""
    import httpx

    from .config import CFG, peer_by_name
    out = {}
    for peer in list(CFG.get("peers") or []):
        try:
            pr = peer_by_name(peer["name"])
            r = httpx.get(f"{pr['url']}/api/claude/cli", timeout=4,
                          headers={"Authorization": f"Bearer {pr.get('token') or CFG['token']}", "X-Ikiz-Target": pr["name"]})
            d = r.json() if r.status_code == 200 else {}
        except (KeyError, httpx.HTTPError, ValueError):
            continue
        own = [{"alias": m.get("alias"), "id": m.get("resolved"), "window": m.get("window")}
               for m in d.get("models") or [] if isinstance(m, dict) and m.get("alias") and m.get("confirmed")
               and m.get("how") in ("probe", "run") and str(m.get("resolved") or "").startswith("claude-")]
        if own:
            out[pr["name"]] = {"version": d.get("version"), "models": own}
    return out


def peer_models():
    """The peers' alias resolutions, cached ~2 min and refreshed in the background (never blocks a caller)."""
    c = _peer_cache
    if time.time() - c["ts"] > PEER_TTL and not c["busy"]:
        c["busy"] = True

        def work():
            try:
                c["data"] = _fetch_peers()
            finally:
                c["ts"], c["busy"] = time.time(), False
        threading.Thread(target=work, daemon=True, name="peer-models").start()
    return c["data"]


def describe(version, offered_aliases, home="", peers=None):
    """What cli() adds: models [{id, alias, label, resolved, window, confirmed, group, how, note, stale, peer}],
    the resolved default, output styles, fast mode, whether --max-turns exists and the probe's state.

    Per family the newest model anything in the house knows (this CLI's alias, a peer's alias, a model that ran
    here) is offered in the current group; an alias of this CLI that resolves to an older one is marked stale.
    "confirmed": this PC's CLI resolved it, or it answered a run here. Older generations go to group "older"."""
    entry = _store().get(version) or {}
    known = entry.get("aliases") or {}
    ran = chat_pcs.windows()  # model ids that answered runs on this PC (with their context windows)
    out, ids = [], set()

    def add(alias, lab, k):
        item = {"id": alias, "alias": alias, "resolved": k.get("id"), "window": k.get("window"),
                "confirmed": bool(k.get("id")), "label": lab, "group": "current", "how": k.get("how"),
                "note": None, "stale": None, "peer": None}
        out.append(item)
        if k.get("id"):
            ids.add(k["id"])
        return item

    by_alias = {}
    for alias in offered_aliases:
        k = known.get(alias) or {}
        rid = k.get("id")
        if rid and not str(rid).startswith("claude-"):
            continue  # this CLI passes the name through unchanged: it does not know the alias
        by_alias[alias] = add(alias, label(rid) if rid else FAMILY.get(alias, alias), k)
    plan, opus = known.get("opusplan") or {}, (known.get("opus") or {}).get("id")
    if plan.get("id") and opus and str(plan["id"]).startswith("claude-"):  # Opus while planning, else Sonnet
        add("opusplan", f"Plan: {label(opus)}, uygulama: {label(plan['id'])}", plan)
    for alias in ("opus[1m]", "sonnet[1m]", "fable[1m]"):  # only when it is a different model or window
        k, base = known.get(alias) or {}, known.get(alias[:-4]) or {}
        if str(k.get("id") or "").startswith("claude-") and (k["id"] != base.get("id") or k.get("window") != base.get("window")):
            add(alias, label(k["id"]) + ("" if k["id"].lower().endswith("[1m]") else " (1M)"), k)

    # the newest model per family: this CLI's own aliases, the peers' aliases, models that ran here
    best = {}  # family -> (version tuple, id, source dict)
    def offer(mid, src):
        fv = family_version(mid)
        if fv and "[1m]" not in mid.lower() and (fv[0] not in best or fv[1] > best[fv[0]][0]):
            best[fv[0]] = (fv[1], mid, src)
    for alias in FAMILY:
        if (known.get(alias) or {}).get("id"):
            offer(known[alias]["id"], {"own": True})
    for pc, d in (peers or {}).items():
        for m in d.get("models") or []:
            if m.get("alias") in FAMILY:
                offer(m["id"], {"pc": pc, "version": d.get("version"), "window": m.get("window")})
    for mid in ran:
        offer(mid, {"ran": True})
    for fam, (_, mid, src) in best.items():
        mine = by_alias.get(fam)
        if mid in ids or src.get("own"):
            continue  # this CLI's alias already is the newest
        if fam not in offered_aliases and not mine and not src.get("ran") and src.get("pc") is None:
            continue
        here = mid in ran
        item = add(mid, label(mid), {"id": mid, "window": ran.get(mid) or src.get("window"), "how": "run" if here else "peer"})
        item.update(alias=None, confirmed=here, peer=src.get("pc"), peer_version=src.get("version"))
        if mine and mine["resolved"]:  # this CLI's alias lags behind
            mine["stale"] = {"newer": mid, "version": version}
    # earlier generations seen on this PC; only once the current ones are known (they would show up as "earlier")
    for mid in sorted(_older_seen() - ids, reverse=True) if ids else []:
        out.append({"id": mid, "alias": None, "resolved": mid, "window": ran.get(mid), "confirmed": mid in ran,
                    "label": label(mid), "group": "older", "how": "run" if mid in ran else "seen",
                    "note": None, "stale": None, "peer": None})
    d = entry.get("default") or {}
    return {
        "models": out,
        "default_resolved": ({"id": d["id"], "label": label(d["id"]), "window": d.get("window"), "how": d.get("how") or "probe"}
                             if d.get("id") else None),
        "styles": entry.get("styles"), "fast": entry.get("fast"), "max_turns_ok": entry.get("max_turns"),
        "commands": entry.get("commands"),
        "probe": {"done": bool(entry.get("probed")), "failed": entry.get("probe_failed"), "running": version in _busy},
    }
