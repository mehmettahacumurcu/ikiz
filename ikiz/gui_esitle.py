"""Claude Code -> the GUI agent (Goose Desktop): the user's MCP servers and skills, without their secrets.

Read (never written): ~/.claude.json (mcpServers, also per project), the plugins under ~/.claude/plugins (each
.claude-plugin/plugin.json folder: its .mcp.json and skills/), the skills under ~/.claude/skills.

  - MCP servers: a local stdio server is added to Goose as an extension "cc-<name>". Secrets are never copied: an
    env value written as ${VAR} becomes Goose's env_keys [VAR] (Goose reads it from the environment or its keyring);
    a literal token, key or password in env, args or headers leaves the server out ("aktarılamadı: sır"). A remote
    server without headers is an OAuth server: left out ("aktarılamadı: OAuth"), Goose can sign in to it itself.
    ikiz's own MCP is not copied: the GUI agent has every ikiz tool through mcp_gui.py.
  - Skills: Goose already reads ~/.claude/skills (recursively). Plugin skills are copied into Goose's config skills
    folder (<home>/config/skills/claude-eklenti/<plugin>/<skill>). Skills that only work with the Claude app's own
    tools (computer-use, Claude in Chrome, artifacts, the docs connector...) are shadowed there by a stub with the
    same name: Goose takes the first skill of a name, and its config folder comes before ~/.claude/skills. The
    computer-use stub points to ikiz's ekran-kontrolu skill. ikiz's own skills (ikiz/gui_skills) go to .../ikiz.
The report (what was carried over, what was not and why) is saved next to the config and shown in the panel.
"""
import json
import os
import re
import shutil
import time
from pathlib import Path

HERE = Path(__file__).parent
IKIZ_SKILLS = HERE / "gui_skills"
MANAGED_DIRS = ("ikiz", "claude-eklenti", "claude-golge")  # inside <config>/skills, rewritten on every sync
SECRET_KEY = re.compile(r"(?i)(token|secret|passw|pwd|api[_-]?key|apikey|auth|credential|cookie|session|private|"
                        r"\bpat\b|bearer|client[_-]?secret|access[_-]?key)")
SECRET_VALUE = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[abprs]-[\w-]{10,}|"
                          r"AIza[\w-]{30,}|AKIA[0-9A-Z]{16}|eyJ[\w-]{10,}\.[\w-]{10,}|glpat-[\w-]{20,}|"
                          r"\b[A-Fa-f0-9]{40,}\b|\b[A-Za-z0-9+/_-]{48,}={0,2}(?![\w./\\:-]))")
SECRET_ARG = re.compile(r"(?i)^--?(token|api[-_]?key|secret|password|pass|auth|key|bearer)(=.+)?$")
ENV_REF = re.compile(r"^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$")
# skills that need the Claude app's own tools; name -> what to use here instead
CLAUDE_ONLY = {
    "computer-use": "ikiz'in ekran-kontrolu skill'i ve ekran_* araçları",
    "built-in-browser": "Claude uygulamasının tarayıcı paneli; burada yok",
    "chrome-browser": "Claude in Chrome eklentisi; burada yok",
    "docs": "Claude'un docs bağlayıcısı; burada yok (Markdown dosyası yaz ya da docx skill'ini kullan)",
    "morning": "Claude artifact'ları ve bağlayıcıları; burada yok",
    "import-memory": "Claude'un hafıza aracı; burada ikiz hafızası: hafiza_yaz",
}
CLAUDE_TOOL_REF = re.compile(r"mcp__(computer-use|claude-in-chrome|Claude_Browser|remote-devices|memory|ccd_)")
APP_BUILTINS = ("Claude uygulamasının yerleşik araçları (computer-use / Windows ekran kontrolü, Claude in Chrome, "
                "tarayıcı paneli, zamanlanmış görevler)")


def claude_home():
    return Path(os.environ.get("IKIZ_CLAUDE_HOME") or Path.home())


def _read_json(p):
    try:
        with open(p, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _frontmatter(md_path):
    try:
        text = Path(md_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}, ""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    meta = {}
    if m:
        for line in m.group(1).splitlines():
            k, sep, v = line.partition(":")
            if sep and not line.startswith((" ", "\t")):
                meta[k.strip()] = v.strip().strip("'\"")
    return meta, text


# ---- MCP servers -------------------------------------------------------------------------------------------------

def _ikiz_url(url, port):
    u = (url or "").lower()
    return ("127.0.0.1" in u or "localhost" in u) and (f":{port}/mcp" in u or f":{port}/peer/" in u)


def classify(name, srv, ikiz_port=7777):
    """(goose extension dict or None, status, reason) for one Claude Code MCP server entry."""
    srv = srv if isinstance(srv, dict) else {}
    url = srv.get("url") or ""
    kind = (srv.get("type") or ("stdio" if srv.get("command") else "http" if url else "")).lower()
    if name.lower() == "ikiz" or _ikiz_url(url, ikiz_port):
        return None, "yerleşik", "ikiz'in kendi MCP'si: GUI ajanında tüm ikiz araçları zaten var (ikiz uzantısı)"
    if kind == "stdio":
        cmd = srv.get("command") or ""
        args = [str(a) for a in (srv.get("args") or [])]
        for i, a in enumerate(args):
            if SECRET_VALUE.search(a) or (SECRET_ARG.match(a) and ("=" in a or i + 1 < len(args))):
                return None, "aktarılamadı", "sır: komut satırında anahtar/token var; Goose'ta kendin ekle"
        envs, env_keys = {}, []
        for k, v in (srv.get("env") or {}).items():
            v = str(v)
            ref = ENV_REF.match(v.strip())
            if ref:
                env_keys.append(ref.group(1))
                if ref.group(1) != k:
                    envs[k] = "${" + ref.group(1) + "}"
            elif SECRET_KEY.search(k) or SECRET_VALUE.search(v):
                return None, "aktarılamadı", f"sır: {k} ortam değişkeni düz metin; Goose'ta kendin ekle ya da " \
                                             f"Claude'da ${{{k}}} biçimine çevir"
            else:
                envs[k] = v
        found = cmd if os.path.isabs(cmd) and os.path.exists(cmd) else shutil.which(cmd)
        if not found:
            return None, "aktarılamadı", f"komut bu PC'de yok: {cmd}"
        ext = {"enabled": True, "type": "stdio", "name": f"cc-{name}", "description": f"Claude Code'dan: {name}",
               "cmd": cmd, "args": args, "envs": envs, "env_keys": env_keys, "timeout": 300, "bundled": None}
        if srv.get("cwd"):
            ext["cwd"] = srv["cwd"]
        why = "yerel stdio sunucusu" + (f"; sırlar ortamdan: {', '.join(env_keys)}" if env_keys else "")
        return ext, "aktarıldı", why
    if kind == "sse":
        return None, "aktarılamadı", "SSE taşıması: Goose desteklemiyor"
    if kind in ("http", "streamable_http", "streamable-http"):
        if not url:
            return None, "aktarılamadı", "adres yok: Claude bağlayıcısı (Claude hesabından bağlanıyor)"
        headers = srv.get("headers") or {}
        local = re.match(r"(?i)^https?://(127\.0\.0\.1|localhost|\[::1\])[:/]", url)
        if headers:
            return None, "aktarılamadı", "sır: istek başlığında anahtar var; Goose'ta kendin ekle"
        if not local:
            return None, "aktarılamadı", "OAuth: uzak sunucu, girişi Claude yapıyor; Goose'ta eklenip giriş yapılabilir"
        return ({"enabled": True, "type": "streamable_http", "name": f"cc-{name}", "description": f"Claude Code'dan: {name}",
                 "uri": url, "envs": {}, "env_keys": [], "headers": {}, "timeout": 300, "bundled": None},
                "aktarıldı", "yerel HTTP sunucusu")
    return None, "aktarılamadı", f"bilinmeyen tür: {kind or '-'}"


def _plugins(root):
    """[(plugin name, folder)] of the plugins Claude Code has on this PC."""
    out, seen = [], set()
    base = root / ".claude" / "plugins"
    if not base.is_dir():
        return out
    for pj in base.rglob(".claude-plugin/plugin.json"):
        if len(pj.relative_to(base).parts) > 8:
            continue
        folder = pj.parent.parent
        meta = _read_json(pj) or {}
        name = str(meta.get("name") or folder.name)
        key = (name, str(folder))
        if key not in seen:
            seen.add(key)
            out.append((name, folder))
    return sorted(out)


def mcp_servers(root=None):
    """[(name, config, source)] from ~/.claude.json (user and project scope) and the plugins' .mcp.json."""
    root = root or claude_home()
    out = []
    d = _read_json(root / ".claude.json") or {}
    for n, s in (d.get("mcpServers") or {}).items():
        out.append((n, s, "~/.claude.json"))
    for proj, pd in (d.get("projects") or {}).items():
        for n, s in ((pd or {}).get("mcpServers") or {}).items():
            out.append((n, s, f"proje {proj}"))
    for pname, folder in _plugins(root):
        m = _read_json(folder / ".mcp.json") or {}
        for n, s in (m.get("mcpServers", m) or {}).items():
            if isinstance(s, dict):
                out.append((n, s, f"eklenti {pname}"))
    return out


# ---- skills ------------------------------------------------------------------------------------------------------

def _stub(name, why, redirect=None, where="ikiz GUI ajanında"):
    body = (f"# {name} (bu ortamda yok)\n\nBu skill Claude uygulamasının kendi araçlarına bağlı: {why}.\n")
    if redirect:
        body += f"\nBunun yerine **{redirect}** skill'ini yükle ve onun adımlarını izle.\n"
    desc = f"({where} kullanılamaz) {why}" + (f" — yerine {redirect}" if redirect else "")
    return f"---\nname: {name}\ndescription: {json.dumps(desc, ensure_ascii=False)}\n---\n\n{body}"


def claude_only_skills(root=None):
    """{name: why} of the user's Claude Code skills (~/.claude/skills) that need the Claude app's own tools: the
    same rule as sync() uses for the GUI agent (CLAUDE_ONLY, or the skill text names one of those tools)."""
    base = (root or claude_home()) / ".claude" / "skills"
    out = {}
    if base.is_dir():
        for md in sorted(base.rglob("SKILL.md")):
            meta, text = _frontmatter(md)
            name = meta.get("name") or md.parent.name
            only = CLAUDE_ONLY.get(name) or ("Claude'a özel araçlar" if CLAUDE_TOOL_REF.search(text) else None)
            if only:
                out.setdefault(name, only)
    return out


def shadow_skills(skills_dir, root=None):
    """For a chat harness that reads ~/.claude/skills itself (Goose CLI: its config skills folder comes first, the
    first skill of a name wins): a stub per Claude-only skill in <skills_dir>/claude-golge. Returns the names."""
    dest_root = Path(skills_dir) / "claude-golge"
    shutil.rmtree(dest_root, ignore_errors=True)
    only = claude_only_skills(root)
    for name, why in only.items():
        if name == "computer-use":
            why = "ekran kontrolü bu sohbet uygulamasında yok (yalnızca ikiz GUI ajanı ve Friday)"
        dest = dest_root / re.sub(r"[^\w.-]", "_", name)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "SKILL.md").write_text(_stub(name, why, where="bu sohbet uygulamasında"), encoding="utf-8")
    return sorted(only)


def _copy_skill(src, dest):
    shutil.copytree(src, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))


def _installed_plugins(root):
    """{plugin name: folder} of the plugin versions Claude Code actually loads (installed_plugins.json); the plugin
    cache keeps older versions too, so _plugins() alone may find a stale copy first."""
    d = _read_json(root / ".claude" / "plugins" / "installed_plugins.json") or {}
    out = {}
    for key, rows in (d.get("plugins") or {}).items():
        for row in rows if isinstance(rows, list) else []:
            p = Path(str((row or {}).get("installPath") or ""))
            if p.is_dir():
                out[key.split("@")[0]] = p
    for name, folder in _plugins(root):  # anything installed_plugins.json does not list
        out.setdefault(name, folder)
    return out


def find_skills(names, root=None):
    """The chat harnesses get only the skills the user picked (config llm.harness_skills): "plugin:skill" or a bare
    skill name, from ~/.claude/skills or an installed plugin. Returns ({skill name: folder}, [names not found or
    Claude-only])."""
    root = root or claude_home()
    found, missing = {}, []
    plugins = _installed_plugins(root)
    for raw in names or []:
        raw = str(raw).strip()
        plugin, _, skill = raw.rpartition(":")
        bases = [plugins[plugin] / "skills"] if plugin else [root / ".claude" / "skills"] + [f / "skills" for f in plugins.values()]
        hit = None
        for base in bases:
            if not base.is_dir():
                continue
            for md in sorted(base.rglob("SKILL.md")):
                meta, text = _frontmatter(md)
                if (meta.get("name") or md.parent.name) == skill:
                    hit = (md.parent, text)
                    break
            if hit:
                break
        if not hit or CLAUDE_ONLY.get(skill) or CLAUDE_TOOL_REF.search(hit[1]):
            missing.append(raw)
            continue
        found[skill] = hit[0]
    return found, missing


def copy_skills(dest, names, root=None):
    """Replaces `dest` with a copy of the picked skills (one folder each); returns (copied names, missing)."""
    dest = Path(dest)
    shutil.rmtree(dest, ignore_errors=True)
    found, missing = find_skills(names, root)
    for name, src in found.items():
        _copy_skill(src, dest / re.sub(r"[^\w.-]", "_", name))
    return sorted(found), missing


def sync(config_dir, ikiz_port=7777, root=None):
    """Writes Goose's skills under config_dir/skills and returns (extensions, report)."""
    root = root or claude_home()
    skills = Path(config_dir) / "skills"
    skills.mkdir(parents=True, exist_ok=True)
    for d in MANAGED_DIRS:
        shutil.rmtree(skills / d, ignore_errors=True)
    report = {"zaman": time.time(), "mcp": [], "skill": [], "kaynak": str(root)}
    exts, done = {}, {}
    for name, srv, source in mcp_servers(root):
        if name in done:  # the same server from several plugins: one row
            done[name]["kaynak"] += f", {source.replace('eklenti ', '')}"
            continue
        ext, state, why = classify(name, srv, ikiz_port)
        row = {"ad": name, "kaynak": source, "durum": state, "neden": why}
        if ext:
            exts[ext["name"]] = ext
            row["goose_adi"] = ext["name"]
        report["mcp"].append(row)
        done[name] = row
    report["mcp"].append({"ad": "Claude uygulaması", "kaynak": "Claude Desktop", "durum": "aktarılamadı",
                          "neden": f"{APP_BUILTINS}: uygulamanın içinde çalışır. Ekran kontrolü için ikiz ekran_* "
                                   "araçları ve ekran-kontrolu skill'i var"})

    names = set()
    # ikiz's own skills first
    if IKIZ_SKILLS.is_dir():
        for d in sorted(p for p in IKIZ_SKILLS.iterdir() if (p / "SKILL.md").is_file()):
            meta, _ = _frontmatter(d / "SKILL.md")
            _copy_skill(d, skills / "ikiz" / d.name)
            names.add(meta.get("name") or d.name)
            report["skill"].append({"ad": meta.get("name") or d.name, "kaynak": "ikiz", "durum": "ikiz",
                                    "neden": meta.get("description", "")[:160]})
    # the user's Claude Code skills: Goose reads ~/.claude/skills itself; Claude-only ones get a stub first
    base = root / ".claude" / "skills"
    if base.is_dir():
        for md in sorted(base.rglob("SKILL.md")):
            meta, text = _frontmatter(md)
            name = meta.get("name") or md.parent.name
            if name in names:
                continue
            names.add(name)
            only = CLAUDE_ONLY.get(name) or ("Claude'a özel araçlar" if CLAUDE_TOOL_REF.search(text) else None)
            if only:
                redirect = "ekran-kontrolu" if name == "computer-use" else None
                dest = skills / "claude-golge" / re.sub(r"[^\w.-]", "_", name)
                dest.mkdir(parents=True, exist_ok=True)
                (dest / "SKILL.md").write_text(_stub(name, only, redirect), encoding="utf-8")
                report["skill"].append({"ad": name, "kaynak": "~/.claude/skills", "durum": "gizlendi",
                                        "neden": f"Claude'a özel: {only}"})
            else:
                report["skill"].append({"ad": name, "kaynak": "~/.claude/skills", "durum": "doğrudan",
                                        "neden": "Goose ~/.claude/skills klasörünü kendisi okur"})
    # plugin skills: copied
    for pname, folder in _plugins(root):
        sdir = folder / "skills"
        if not sdir.is_dir():
            continue
        for md in sorted(sdir.rglob("SKILL.md")):
            meta, text = _frontmatter(md)
            name = meta.get("name") or md.parent.name
            if name in names:
                report["skill"].append({"ad": name, "kaynak": f"eklenti {pname}", "durum": "atlandı",
                                        "neden": "aynı adla bir skill zaten var"})
                continue
            names.add(name)
            if CLAUDE_TOOL_REF.search(text):
                report["skill"].append({"ad": name, "kaynak": f"eklenti {pname}", "durum": "atlandı",
                                        "neden": "Claude'a özel araçlar kullanıyor"})
                continue
            _copy_skill(md.parent, skills / "claude-eklenti" / re.sub(r"[^\w.-]", "_", pname) / md.parent.name)
            report["skill"].append({"ad": name, "kaynak": f"eklenti {pname}", "durum": "aktarıldı",
                                    "neden": "kopyalandı"})
    return exts, report


REPORT_NAME = "ikiz-esitleme.json"


def save_report(config_dir, report):
    p = Path(config_dir) / REPORT_NAME
    p.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


def load_report(config_dir):
    return _read_json(Path(config_dir) / REPORT_NAME)
