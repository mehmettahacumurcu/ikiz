"use strict";
/* LLM view: local models on the home PCs (llama.cpp). Loaded before app.js; uses its helpers ($, esc, api, post,
   toast, md, S...) only at call time. Tabs: Sohbet (chats + history), Modeller (catalog), İstekler (request log of a
   PC's model), Kurulum (engine per PC), Mesajlaşma (the Hermes messaging gateway, gateway.js). Live figures of the
   running models sit above the tabs. */

const L = {
  tab: "sohbet", cat: {}, catAt: 0, chats: [], chatsAt: 0, cur: null, curPc: null, stream: null,
  filter: "all", q: "", sel: {}, catBusy: false,
  harness: {}, hsess: [], open: null, // harness lists per PC, harness sessions, where/what "Başlat" opens
};
// "Başlat" opens the model in an outside harness (opencode, Goose...) on a PC, or in the panel's own chat
function llmOpenPref() {
  if (!L.open) {
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem("ikiz-llm-open") || "null"); } catch { /* no storage */ }
    // default: PC1 (where the user sits), else the PC serving this panel
    L.open = { harness: saved?.harness || "", pc: saved?.pc || (mach("PC1") ? "PC1" : llmSelf()?.name),
      dirs: saved?.dirs || {}, log: !!saved?.log };
  }
  if (!mach(L.open.pc)) L.open.pc = llmSelf()?.name;
  return L.open;
}
function llmSaveOpenPref() { try { localStorage.setItem("ikiz-llm-open", JSON.stringify(L.open)); } catch { /* ignore */ } }

async function llmLoadHarness() {
  await Promise.all(S.machines.map(async (m) => {
    if (L.harness[m.name]) return;
    try { L.harness[m.name] = await api(m, "/api/llm/harness", { timeout: 8000 }); } catch { /* old agent / offline */ }
  }));
  const pref = llmOpenPref();
  if (!pref.harness) pref.harness = L.harness[pref.pc]?.default || "opencode"; // the last choice, kept by that PC
}
const GBy = 1024 ** 3;
const llmSelf = () => S.machines.find((m) => m.self) || S.machines[0];
const llmOn = (m) => S.online[m.name] !== false && S.llm[m.name];
const kctx = (n) => (n >= 1024 ? `${Math.round(n / 1024)}k` : String(n));
const gb = (b) => `${(b / GBy).toFixed(1)} GB`;

/* ---------- data ---------- */
async function llmLoadCatalogs(force) {
  if (L.catBusy || (!force && Date.now() - L.catAt < 15000)) return;
  L.catBusy = true;
  try {
    await Promise.all(S.machines.map(async (m) => {
      try { L.cat[m.name] = await api(m, "/api/llm/catalog", { timeout: 8000 }); } catch { /* offline or old agent */ }
    }));
    L.catAt = Date.now();
  } finally { L.catBusy = false; }
}

async function llmLoadChats() {
  const lists = await Promise.all(S.machines.map(async (m) => {
    try { return (await api(m, "/api/llm/chats", { timeout: 6000 })).map((c) => ({ ...c, pc: m.name })); } catch { return []; }
  }));
  L.chats = lists.flat().sort((a, b) => b.updated - a.updated);
  L.chatsAt = Date.now();
  // the harnesses' own sessions (their CLIs list them; slower, so not waited for; each PC shows up when it answers)
  L.hsessBy = L.hsessBy || {};
  for (const m of S.machines) {
    if (S.online[m.name] === false) continue;
    api(m, "/api/llm/harness/sessions", { timeout: 20000 }).then((l) => {
      L.hsessBy[m.name] = l.map((s) => ({ ...s, pc: m.name }));
      L.hsess = Object.values(L.hsessBy).flat().sort((a, b) => b.updated - a.updated);
      llmRenderList();
    }, () => {});
  }
}

// one list of catalog models (same ids on every PC) + the per-PC custom ones
function llmModels() {
  const byId = new Map();
  for (const m of S.machines) {
    for (const x of L.cat[m.name]?.models || []) {
      if (!byId.has(x.id)) byId.set(x.id, { ...x, localBy: {}, dlBy: {} });
      byId.get(x.id).localBy[m.name] = x.local;
    }
  }
  return [...byId.values()];
}
const llmModel = (id) => llmModels().find((x) => x.id === id);
const thinkLevels = () => Object.values(L.cat).find((c) => c?.thinking_levels)?.thinking_levels || [];

// running llama-servers: [{pc, port, model_id, model_name, ctx, healthy, profile, rpc}]
function llmRunning() {
  return S.machines.flatMap((m) => {
    const sv = S.llm[m.name]?.server;
    return sv && sv.running ? [{ pc: m.name, ...sv }] : [];
  });
}

/* ---------- mount / tabs ---------- */
function mountLlm(args = []) {
  if (["sohbet", "modeller", "istekler", "kurulum", "mesajlasma"].includes(args[0])) L.tab = args[0];
  $("#view").className = "llmv";
  $("#view").innerHTML = `
    <div class="llm-top">
      <div class="llm-tabs">
        <button data-tab="sohbet">Sohbet</button><button data-tab="modeller">Modeller</button><button data-tab="istekler">İstekler</button><button data-tab="kurulum">Kurulum</button><button data-tab="mesajlasma">Mesajlaşma</button>
      </div>
      <div class="llm-run" id="llm-run"></div>
    </div>
    <div id="llm-live"></div>
    <div id="llm-body"></div>`;
  LV.next = {}; // fresh figures at once
  $$(".llm-tabs button").forEach((b) => (b.onclick = () => llmTab(b.dataset.tab)));
  llmTab(L.tab);
  llmLoadCatalogs(true).then(() => { if (S.view === "llm") llmRender(); });
}

function llmTab(t) {
  L.tab = t;
  if (location.hash !== `#llm/${t}`) history.replaceState(null, "", `#llm/${t}`);
  $$(".llm-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === t));
  const body = $("#llm-body");
  body.className = `llm-${t}`;
  delete body.dataset.html;
  if (t === "sohbet") llmMountChat();
  else if (t === "istekler") llmMountRequests();
  else body.innerHTML = "";
  llmRender();
}

// app.js calls this after each /api/llm poll
function updateLlm() {
  if (S.view !== "llm" || !$("#llm-body")) return;
  for (const m of S.machines) {
    const d = S.llm[m.name]?.downloads || {};
    if (Object.values(d).some((x) => x.state === "done") && L.lastDone?.[m.name] !== JSON.stringify(d)) {
      L.lastDone = { ...(L.lastDone || {}), [m.name]: JSON.stringify(d) };
      llmLoadCatalogs(true);
    }
  }
  llmLoadCatalogs(false);
  llmRender();
}

function llmRender() {
  llmRenderRunning();
  llmRenderLive();
  if (L.tab === "kurulum") llmRenderSetup();
  else if (L.tab === "mesajlasma") llmRenderGateway();
  else if (L.tab === "modeller") llmRenderModels();
  else if (L.tab === "istekler") llmLoadRequests(false);
  else llmRenderChatChrome();
}

function llmRenderRunning() {
  const el = $("#llm-run");
  if (!el) return;
  const run = llmRunning();
  el.innerHTML = run.length ? run.map((r) => {
    const m = mach(r.pc);
    return `<span class="llm-chip ${m?.cls || ""}"><span class="dot ${r.healthy ? "on" : ""}"></span>${esc(r.model_name || r.model_id)}
      <small>${esc(r.profile_label || r.pc)} · ${kctx(r.ctx)}${r.healthy ? "" : " · yükleniyor…"}</small></span>`;
  }).join("") : `<span class="faint">Çalışan model yok</span>`;
}

/* ---------- Kurulum ---------- */
const TOOL_ORDER = ["llama", "llama-inkling", "opencode", "goose", "goose-desktop", "pi", "hermes", "hermes-wa", "codex",
  "node", "uv"];

function llmToolRow(pc, t) {
  const j = t.job || {};
  let st;
  if (j.state === "running") {
    const pctv = j.total ? (j.done / j.total) * 100 : 0;
    st = `<div class="llm-dl">${j.total ? bar(pctv) : ""}<span class="small">${esc(j.source || "")}${j.speed ? ` · ${j.speed} MB/s` : ""} · ${esc((j.detail || "").slice(0, 90))}</span></div>`;
  } else if (t.ok) st = `<span class="ok small">kurulu · ${esc(t.version)}</span>${j.source && j.state === "done" ? `<span class="faint small"> · ${esc(j.source)}</span>` : ""}`;
  else if (j.state === "error") st = `<span class="errtxt small" title="${esc(j.error || "")}">hata: ${esc((j.error || "").slice(0, 80))}</span>`;
  else st = `<span class="faint small">${t.installed ? `eski sürüm (${esc(t.installed)})` : "kurulu değil"}${t.size ? ` · ~${Math.round(t.size / 1e6)} MB` : ""}</span>`;
  const btn = t.ok ? "" : `<button class="sm" data-tool="${esc(t.id)}" ${j.state === "running" ? "disabled" : ""}>Kur</button>`;
  return `<div class="llm-tool"><span>${esc(t.name)}</span><span class="small muted">${esc(t.version)}</span><span>${st}</span><span>${btn}</span></div>`;
}

function llmRenderSetup() {
  const body = $("#llm-body");
  const html = `<div class="grid2">${S.machines.map((m) => {
    const l = S.llm[m.name];
    if (!l || !S.online[m.name]) return offlineCard(m);
    const e = l.engine, sv = l.server, rpc = l.rpc, tools = l.tools || {};
    const busy = TOOL_ORDER.some((id) => tools[id]?.job?.state === "running");
    const missing = TOOL_ORDER.filter((id) => tools[id] && !tools[id].ok).length;
    return `<div class="card ${m.cls} llm-pc" data-pc="${esc(m.name)}">
      <div class="pc-head"><span class="tag">${esc(m.name)}</span>
        <span class="sub">${e.installed ? `llama.cpp ${esc(e.version || "?")}` : "llama.cpp kurulu değil"}</span></div>
      ${e.blocked || e.sac_warning ? `<div class="banner ${e.blocked ? "err" : ""}"><span>${esc(e.sac_warning || e.blocked)}</span></div>` : ""}
      ${l.external ? `<div class="banner"><span>${l.external.port} portunda ikiz dışında bir llama-server çalışıyor
        (${esc((l.external.models || []).join(", ") || "model ?")}). ikiz bu PC'de model başlatmadan önce onu kapat.</span></div>` : ""}
      <div class="kv">
        <span>Motor</span><span class="mono">${esc(e.dir)}</span>
        <span>Modeller</span><span class="mono">${esc(l.disk.path)} · ${l.disk.free_gb ?? "?"} GB boş</span>
        <span>Model sunucusu</span><span>${sv.running ? (sv.healthy ? `<b class="ok">hazır</b>` : "yükleniyor…") + ` · ${esc(sv.model_name || "")} · port ${sv.port}` : "kapalı"}</span>
        <span>GPU paylaşımı</span><span>${rpc.running ? `<b class="ok">açık</b> · port ${rpc.port}${rpc.used_by ? ` · ${esc(rpc.used_by)} kullanıyor` : ""}` : "kapalı"}</span>
      </div>
      <h3>Araçlar <span class="faint small">(ikiz\\tools içinde, sürümü sabit)</span></h3>
      <div class="llm-tools">${TOOL_ORDER.filter((id) => tools[id]).map((id) => llmToolRow(m.name, tools[id])).join("")}</div>
      <div class="row" style="margin-top:10px">
        <button class="primary sm" data-act="setup" ${busy || !missing ? "disabled" : ""} title="Eksik araçları önce bu PC'deki ya da ağdaki başka bir ikiz PC'deki kopyadan, yoksa resmi kaynaktan kurar">${missing ? `Hepsini kur (${missing} eksik)` : "Hepsi kurulu"}</button>
        <button class="sm" data-act="restore" title="Bu PC'de çalışacak modellerden başka bir PC'de olup burada olmayanları LAN'dan kopyalar">Bu PC'nin modellerini LAN'dan getir</button>
        <span class="spacer"></span>
        <button class="sm" data-act="rpc" ${!e.has_rpc || sv.running ? "disabled" : ""}>${rpc.running ? "Paylaşımı kapat" : "GPU'yu paylaş"}</button>
        ${sv.running ? `<button class="danger sm" data-act="stop">Modeli durdur</button>` : ""}
      </div>
      ${sv.error ? `<div class="inline-err" style="margin-top:8px">${esc(sv.error)}</div>` : ""}
      <details><summary>Kayıtlar</summary><div class="log">${esc(l.server_log || "(llama-server kaydı yok)")}</div>
        <div class="log">${esc(l.rpc_log || "(rpc-server kaydı yok)")}</div></details>
    </div>`;
  }).join("")}</div>
  <p class="faint">Araçlar ikiz klasörünün içindeki <code>tools</code> klasöründe yaşar; PATH'e ya da kullanıcı profiline bir şey kurulmaz,
  sohbet uygulamalarının ayarları ve oturumları da oradadır. "Kur" önce bu PC'deki aynı sürümü (ör. <code>C:\\llm\\apps</code>), sonra ağdaki
  başka bir ikiz PC'yi dener (1 Gbps), ikisi de yoksa resmi kaynaktan indirir. Sürümler <code>ikiz\\tools_manifest.json</code> içinde sabit.
  Model indirirken de önce LAN'daki kopyaya bakılır.</p>`;
  if (body.dataset.html !== html) {
    const open = new Set($$(".llm-pc details[open]", body).map((d) => d.closest(".llm-pc").dataset.pc));
    body.dataset.html = html;
    body.innerHTML = html;
    $$(".llm-pc", body).forEach((c) => { if (open.has(c.dataset.pc)) $("details", c).open = true; });
    $$(".llm-pc [data-act]", body).forEach((b) => (b.onclick = () => llmSetupAct(b.closest(".llm-pc").dataset.pc, b.dataset.act)));
    $$(".llm-pc [data-tool]", body).forEach((b) => (b.onclick = () => llmInstallTools(b.closest(".llm-pc").dataset.pc, [b.dataset.tool])));
  }
}

async function llmInstallTools(pc, ids) {
  const m = mach(pc);
  try {
    const r = await post(m, "/api/llm/tools/install", { ids });
    toast("Kurulum başladı", `${pc}: ${r.order.join(", ")}`, "info", m);
    L.harness[pc] = null; // re-read installed harnesses afterwards
  } catch (e) { toast("Kurulum", e.message, "error", m); }
  pollView();
}

async function llmSetupAct(pc, act) {
  const m = mach(pc), l = S.llm[pc];
  try {
    if (act === "setup") {
      // every tool the list shows as missing (the agent's own default is a shorter list)
      const tools = TOOL_ORDER.filter((id) => l.tools?.[id] && !l.tools[id].ok);
      const r = await post(m, "/api/llm/setup", tools.length ? { tools } : {});
      toast("Kurulum başladı", `${pc}: ${(r.installing || []).join(", ")}`, "info", m);
      L.harness[pc] = null;
    } else if (act === "restore") {
      const r = await post(m, "/api/llm/models/restore", {});
      toast("Modeller", r.started.length ? `${pc}'ye LAN'dan kopyalanıyor: ${r.started.join(", ")}` : "LAN'dan getirilecek eksik model yok", r.started.length ? "info" : "warn", m);
    } else if (act === "rpc") {
      await post(m, `/api/llm/rpc/${l.rpc.running ? "stop" : "start"}`);
    } else if (act === "stop") {
      await post(m, "/api/llm/stop");
    }
  } catch (e) { toast("LLM", e.message, "error", m); }
  pollView();
}

/* ---------- Modeller ---------- */
const FILTERS = [["all", "Tümü"], ["ready", "İndirilmiş"], ["thinking", "Düşünen"], ["kod", "Kod"], ["abliterated", "Abliterated"], ["vision", "Görsel"], ["büyük", "Büyük"]];

function llmProfileState(x, p) {
  const host = mach(p.host);
  const loc = x.localBy[p.host];
  const st = S.llm[p.host];
  const dl = st?.downloads?.[x.id];
  const sv = st?.server;
  const running = sv?.running && sv.model_id === x.id && sv.profile === p.id;
  return { host, loc, dl, sv, running, online: !!(host && S.online[p.host] && st) };
}

function llmRenderModels() {
  const body = $("#llm-body");
  if (!body.querySelector(".llm-cat")) {
    body.innerHTML = `<div class="llm-filter row">
        ${FILTERS.map(([k, t]) => `<button class="pchip ${L.filter === k ? "on" : ""}" data-f="${k}">${t}</button>`).join("")}
        <span class="spacer"></span><input id="llm-q" placeholder="Model ara…" value="${esc(L.q)}">
      </div>
      <div class="llm-open row card">
        <span class="small">Başlat'a basınca sohbet</span>
        <select id="llm-open-h" title="Model hazır olunca hangi uygulama açılsın"></select>
        <span class="small">ile</span>
        <select id="llm-open-pc" title="Uygulama hangi PC'de açılsın">${S.machines.map((m) => `<option>${esc(m.name)}</option>`).join("")}</select>
        <span class="small">PC'sinde,</span>
        <button class="sm llm-dirbtn" id="llm-open-dir" title="Sohbet uygulamasının çalışacağı klasör (o PC'de); dosya araçları burada çalışır"></button>
        <span class="small">klasöründe açılsın</span>
        <label class="small" title="Modele gelen istekleri (sistem talimatı, araçlar, mesajlar, cevap) tam metniyle sakla; LLM → İstekler'de görünür. Model çalışırken de açılıp kapatılabilir."><input type="checkbox" id="llm-open-log"> istekleri kaydet</label>
        <span class="llm-open-hint" id="llm-open-hint"></span>
        <div class="llm-dirnote small" id="llm-open-dirnote"></div>
      </div><div class="llm-cat"></div>`;
    $$("[data-f]", body).forEach((b) => (b.onclick = () => { L.filter = b.dataset.f; body.innerHTML = ""; llmRenderModels(); }));
    $("#llm-q").oninput = (e) => { L.q = e.target.value; llmRenderModels(); };
    $("#llm-open-h").onchange = (e) => {
      const pref = llmOpenPref();
      pref.harness = e.target.value; llmSaveOpenPref(); llmRenderOpenBar();
      post(mach(pref.pc), "/api/llm/harness/default", { harness: pref.harness }).catch(() => {}); // remembered on the PC too
    };
    $("#llm-open-pc").onchange = (e) => { llmOpenPref().pc = e.target.value; llmSaveOpenPref(); llmRenderOpenBar(); };
    $("#llm-open-log").checked = !!llmOpenPref().log;
    $("#llm-open-log").onchange = (e) => { llmOpenPref().log = e.target.checked; llmSaveOpenPref(); };
    $("#llm-open-dir").onclick = async () => {
      const pref = llmOpenPref(), dir = await llmPickDir(pref.pc, llmPrefDir(pref.pc));
      if (dir === null) return;
      pref.dirs = { ...(pref.dirs || {}), [pref.pc]: dir };
      llmSaveOpenPref(); llmRenderOpenBar();
    };
    llmLoadHarness().then(llmRenderOpenBar);
  }
  llmRenderOpenBar();
  let models = llmModels();
  if (!models.length) { $(".llm-cat", body).innerHTML = `<div class="empty">Katalog yükleniyor…</div>`; return; }
  const q = L.q.trim().toLowerCase();
  models = models.filter((x) => {
    if (q && !`${x.name} ${x.family || ""} ${(x.tags || []).join(" ")}`.toLowerCase().includes(q)) return false;
    if (L.filter === "ready") return Object.values(x.localBy).some((s) => s?.state === "ready");
    if (L.filter === "thinking") return x.thinking && !["none"].includes(x.thinking.type);
    if (L.filter === "abliterated") return x.abliterated;
    if (L.filter === "vision") return !!x.vision;
    if (L.filter !== "all") return (x.tags || []).includes(L.filter);
    return true;
  });
  const html = models.map(llmModelCard).join("") || `<div class="empty">Bu filtreye uyan model yok.</div>`;
  const cat = $(".llm-cat", body);
  if (cat.dataset.html === html) return;
  // keep the user's context choices across re-renders
  $$("select.ctxsel, select.thsel", cat).forEach((s) => (L.sel[s.dataset.k] = s.value));
  cat.dataset.html = html;
  cat.innerHTML = html;
  $$("select.ctxsel, select.thsel", cat).forEach((s) => { if (L.sel[s.dataset.k]) s.value = L.sel[s.dataset.k]; s.onchange = () => (L.sel[s.dataset.k] = s.value); });
  $$("[data-do]", cat).forEach((b) => (b.onclick = () => llmModelAct(b.dataset.do, b.dataset.id, b.dataset.p)));
}

function llmRenderOpenBar() {
  const hs = $("#llm-open-h"); if (!hs) return;
  const pref = llmOpenPref();
  // an install cleared this PC's list (null): read it again, else the picker stays empty
  if (L.harness[pref.pc] === null && !L.hLoading) {
    L.hLoading = true;
    llmLoadHarness().finally(() => { L.hLoading = false; if (L.harness[pref.pc]) llmRenderOpenBar(); });
  }
  const list = L.harness[pref.pc]?.harnesses || [];
  const tools = S.llm[pref.pc]?.tools || {};
  const ready = (h) => (tools[h.id] ? tools[h.id].ok && (h.id !== "pi" || tools.node?.ok) : h.installed);
  const opts = list.map((h) => `<option value="${h.id}">${esc(h.name)}${ready(h) ? "" : " (kurulu değil)"}</option>`).join("")
    + `<option value="panel">ikiz paneli (yedek)</option>`;
  if (hs.dataset.h !== opts) { hs.dataset.h = opts; hs.innerHTML = opts; }
  if (list.length && pref.harness !== "panel" && !list.some((h) => h.id === pref.harness)) pref.harness = list[0].id;
  hs.value = pref.harness;
  $("#llm-open-pc").value = pref.pc;
  const h = list.find((x) => x.id === pref.harness);
  const job = h && tools[h.id]?.job;
  let hint = pref.harness === "panel" ? "sohbet ikiz'in Sohbet sekmesinde" : h ? h.about : "";
  let btn = "";
  if (h && !ready(h)) {
    if (job?.state === "running") hint = `kuruluyor: ${job.source || ""} ${job.total ? Math.round((job.done / job.total) * 100) + "%" : ""} · ${job.detail || ""}`;
    else btn = `<button class="primary sm" id="llm-open-install" title="Önce bu PC'deki ya da ağdaki kopya, yoksa resmi kaynak">${esc(h.name)}'i ${esc(pref.pc)}'ye kur</button>`;
    if (job?.state === "error") hint = `kurulamadı: ${job.error || ""}`;
  }
  // the GUI agent: what was carried over from Claude Code, screen control (gui.js)
  if (h?.gui && ready(h)) btn += `<button class="sm" id="llm-open-gui" title="Claude Code'dan aktarılan MCP ve skill'ler, ekran kontrolü ve acil durdurma">Aktarılanlar · ekran kontrolü</button>`;
  const el = $("#llm-open-hint");
  const htmlHint = `${btn}<span class="faint small">· ${esc(hint)}</span>`;
  if (el.dataset.h !== htmlHint) {
    el.dataset.h = htmlHint; el.innerHTML = htmlHint;
    const ib = $("#llm-open-install"); if (ib) ib.onclick = () => llmInstallTools(pref.pc, [h.id]);
    const gb = $("#llm-open-gui"); if (gb) gb.onclick = () => guiOpen(pref.pc);
  }
  if (job?.state === "done" && !h.installed) L.harness[pref.pc] = null, llmLoadHarness().then(llmRenderOpenBar);
  llmRenderDirBar(pref);
}

/* ---------- working folder (where the harness runs and its file tools work) ---------- */
// C:\Users\user\projeler\site -> ~\projeler\site; long paths keep their last parts
function llmShortPath(p) {
  let s = p.replace(/^[A-Za-z]:[\\/]Users[\\/][^\\/]+/i, "~").replace(/\//g, "\\");
  const parts = s.split("\\");
  if (s.length > 42 && parts.length > 3) s = `${parts[0]}\\…\\${parts.slice(-2).join("\\")}`;
  return s;
}
const llmPrefDir = (pc) => llmOpenPref().dirs?.[pc] || "";
const llmDirName = (p) => (p ? p.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p : "llm-sohbet");

// folder facts from that PC (exists / git), cached briefly
async function llmFolderInfo(pc, path) {
  const k = `${pc}|${path}`, c = (L.finfo ||= {})[k];
  if (c && Date.now() - c.at < 30000) return c.v;
  const v = await api(mach(pc), `/api/llm/harness/folder?path=${encodeURIComponent(path || "")}`, { timeout: 8000 });
  L.finfo[k] = { at: Date.now(), v };
  return v;
}

// the note under the open bar: which folder, and that the model can change files there
function llmDirWarn(info) {
  if (!info) return "";
  if (!info.exists) return `<span class="errtxt">Bu klasör o PC'de yok; başka bir klasör seç.</span>`;
  if (info.default) return `<span class="faint">Varsayılan sohbet klasörü. Model dosya araçlarını burada kullanır.</span>`;
  return `<span class="warn-t">⚠ Yerel model bu klasörde dosya okuyup yazabilir, silebilir ve komut çalıştırabilir.</span> `
    + (info.git ? `<span class="faint">Git deposu: değişiklikleri <span class="mono">git diff</span> ile görüp geri alabilirsin.</span>`
      : `<span class="warn-t">Git deposu değil: yapılan değişiklikleri geri almanın kolay yolu yok, önemli dosyaların yedeği olsun.</span>`);
}

async function llmRenderDirBar(pref) {
  const btn = $("#llm-open-dir"), note = $("#llm-open-dirnote");
  if (!btn) return;
  const dir = llmPrefDir(pref.pc), panel = pref.harness === "panel";
  btn.hidden = panel;
  btn.textContent = `📁 ${llmDirName(dir)}`;
  btn.title = `${dir || "varsayılan sohbet klasörü (~\\llm-sohbet)"} · değiştirmek için tıkla`;
  if (panel) { note.innerHTML = ""; return; }
  let info = null;
  try { info = await llmFolderInfo(pref.pc, dir); } catch { /* old agent */ }
  const html = llmDirWarn(info);
  if (note.dataset.h !== html) { note.dataset.h = html; note.innerHTML = html; }
}

// a folder picker on another PC's file system: recent folders, drives, browse, type a path.
// Resolves to the chosen path ("" = default chat folder) or null when cancelled.
function llmPickDir(pc, current) {
  const m = mach(pc);
  return new Promise((resolve) => {
    const d = document.createElement("dialog");
    d.className = "llm-dirdlg";
    d.innerHTML = `<h2>${esc(pc)} PC'sinde çalışma klasörü</h2>
      <p class="small">Sohbet uygulaması bu klasörde açılır; yerel model buradaki dosyaları okuyup değiştirebilir ve komut çalıştırabilir.</p>
      <div class="llm-dd-sec">Son kullanılanlar</div><div class="llm-dd-recent"><div class="faint small">Yükleniyor…</div></div>
      <div class="llm-dd-sec">Gözat</div>
      <div class="row llm-dd-roots"></div>
      <div class="row llm-dd-path"><button class="sm dd-up" title="Üst klasör">↑</button><input class="mono dd-in" spellcheck="false" placeholder="C:\\projeler\\site"><button class="sm dd-go">Git</button></div>
      <div class="llm-dd-list"></div>
      <div class="llm-dd-info small"></div>
      <menu class="row"><button class="ghost dd-def">Varsayılan (llm-sohbet)</button><span class="spacer"></span><button class="dd-cancel">Vazgeç</button><button class="primary dd-ok">Bu klasörü seç</button></menu>`;
    document.body.appendChild(d);
    let cur = null, parent = null;
    const done = (v) => { d.close(); d.remove(); resolve(v); };
    const showInfo = async (p) => {
      let info = null;
      try { info = await llmFolderInfo(pc, p); } catch { /* ignore */ }
      $(".llm-dd-info", d).innerHTML = llmDirWarn(info);
      $(".dd-ok", d).disabled = !info?.exists;
    };
    const open = async (p) => {
      const list = $(".llm-dd-list", d);
      try {
        const r = await api(m, `/api/files/list?path=${encodeURIComponent(p || "")}`);
        cur = r.path; parent = r.parent;
        $(".dd-in", d).value = r.path;
        const dirs = r.entries.filter((e) => e.dir && !e.name.startsWith("$"));
        list.innerHTML = dirs.length ? dirs.map((e, i) => `<div class="frow dir" data-i="${i}"><span>📁</span><span class="n">${esc(e.name)}</span></div>`).join("")
          : `<div class="empty small">Alt klasör yok</div>`;
        $$(".frow", list).forEach((row) => (row.onclick = () => open(cur.replace(/[\\/]$/, "") + "\\" + dirs[row.dataset.i].name)));
        showInfo(cur);
      } catch (e) { list.innerHTML = `<div class="empty small">${esc(e.message)}</div>`; }
    };
    $(".dd-up", d).onclick = () => parent && open(parent);
    $(".dd-go", d).onclick = () => open($(".dd-in", d).value.trim());
    $(".dd-in", d).onkeydown = (e) => e.key === "Enter" && open(e.target.value.trim());
    $(".dd-def", d).onclick = () => done("");
    $(".dd-cancel", d).onclick = () => done(null);
    d.oncancel = (e) => { e.preventDefault(); done(null); };
    $(".dd-ok", d).onclick = () => cur && done(cur);
    api(m, "/api/files/roots").then((roots) => {
      $(".llm-dd-roots", d).innerHTML = roots.map((r) => `<button class="sm" data-p="${esc(r.path)}">${esc(r.label)}</button>`).join("");
      $$(".llm-dd-roots button", d).forEach((b) => (b.onclick = () => open(b.dataset.p)));
    }).catch(() => {});
    api(m, "/api/llm/harness/dirs", { timeout: 8000 }).then((r) => {
      const rec = r.recent || [];
      $(".llm-dd-recent", d).innerHTML = rec.length ? rec.map((x, i) => `<div class="frow dir ${x.exists ? "" : "gone"}" data-i="${i}" title="${esc(x.path)}">
          <span>📁</span><span class="n mono">${esc(x.path)}</span>${x.git ? `<span class="chip">git</span>` : ""}${x.exists ? "" : `<span class="chip warn">yok</span>`}</div>`).join("")
        : `<div class="faint small">Henüz yok. Varsayılan: <span class="mono">${esc(r.default)}</span></div>`;
      $$(".llm-dd-recent .frow", d).forEach((row) => (row.onclick = () => rec[row.dataset.i].exists && open(rec[row.dataset.i].path)));
      if (!current) open(r.default);
    }).catch(() => { if (!current) open(""); });
    if (current) open(current);
    d.showModal();
  });
}

// thinking levels a model supports (its mechanism decides whether "off" exists)
function llmThinkOptions(x) {
  const kind = x?.thinking?.type || "none";
  if (kind === "none") return [];
  if (x.thinking.levels) return x.thinking.levels; // the model's own scale (e.g. Inkling: none … max)
  let lv = thinkLevels();
  if ((kind === "effort" || kind === "system") && !x.thinking.map?.off && !x.thinking.off) lv = lv.filter((l) => l.id !== "off");
  return lv;
}

function llmCtxChoices(x, p) {
  const top = Math.min(p.ctx_max || 0, x.ctx_train || 1e9);
  const steps = [4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576].filter((c) => c <= top);
  if (top && !steps.includes(top) && p.ctx_max === top) steps.push(top); // e.g. 400k on PC2 (Inkling)
  return steps.length ? steps : [top];
}

function llmModelCard(x) {
  const th = x.thinking?.type;
  const tags = [
    x.arch && `<span class="chip">${esc(x.arch)}</span>`, x.quant && `<span class="chip">${esc(x.quant)}</span>`,
    x.size_gb && `<span class="chip">${x.size_gb} GB</span>`,
    th && th !== "none" && `<span class="chip llm-th" title="Düşünme: ${esc(th)}">düşünen</span>`,
    x.abliterated && `<span class="chip warn" title="Reddetme davranışı kaldırılmış (abliterated) sürüm">abliterated</span>`,
    x.vision && `<span class="chip llm-vis" title="Resim görebilir (görsel dosyası: ${esc(x.vision.local || x.vision.path)}, ${gb(x.vision.size)})">görsel</span>`,
    x.custom && `<span class="chip">diskte bulundu</span>`,
    ...(x.tags || []).filter((t) => !["thinking"].includes(t)).map((t) => `<span class="chip">${esc(t)}</span>`),
  ].filter(Boolean).join("");
  return `<div class="card llm-model">
    <div class="row"><b class="llm-name">${esc(x.name)}</b>${tags}</div>
    ${x.notes ? `<div class="faint small" style="margin-top:4px">${esc(x.notes)}</div>` : ""}
    <div class="llm-profiles">${x.profiles.map((p) => llmProfileRow(x, p)).join("")}</div>
  </div>`;
}

function llmProfileRow(x, p) {
  const s = llmProfileState(x, p);
  const k = `${x.id}|${p.id}`;
  const ctxs = llmCtxChoices(x, p);
  const def = p.ctx_default && ctxs.includes(p.ctx_default) ? p.ctx_default : ctxs[ctxs.length - 1];
  const where = [p.host, ...(p.rpc || [])].map((n) => `<span class="badge ${mach(n)?.cls || ""}">${esc(n)}</span>`).join(p.rpc?.length ? "+" : "");
  const size = s.loc?.size || (x.files || []).reduce((a, f) => a + (f.size || 0), 0);
  let state, acts = "";
  if (!s.host) state = `<span class="faint">${esc(p.host)} tanımlı değil</span>`;
  else if (!s.online) state = `<span class="faint">${esc(p.host)} kapalı</span>`;
  else if (s.dl?.state === "running") {
    const pc = s.dl.total ? (s.dl.done / s.dl.total) * 100 : 0;
    state = `<div class="llm-dl">${bar(pc)}<span class="small">${gb(s.dl.done)} / ${gb(s.dl.total)} · ${s.dl.speed} MB/s</span></div>`;
    acts = `<button class="sm" data-do="cancel" data-id="${esc(x.id)}" data-p="${esc(p.id)}">İptal</button>`;
  } else if (s.loc?.state === "ready") {
    const visMissing = x.vision && s.loc.vision === "missing";
    state = `<span class="ok small">${esc(p.host)}'de indirilmiş</span>${visMissing ? `<span class="faint small"> · görsel dosyası yok</span>` : ""}`;
    if (s.running) {
      const thl = llmThinkOptions(x).find((l) => l.id === s.sv.thinking);
      state = `<span class="ok small">${s.sv.healthy ? "çalışıyor" : "yükleniyor…"} · ${kctx(s.sv.ctx)}${thl ? ` · düşünme: ${esc(thl.label)}` : ""}</span>`;
      const hn = (L.harness[llmOpenPref().pc]?.harnesses || []).find((h) => h.id === llmOpenPref().harness)?.name;
      acts = `${hn ? `<button class="primary sm" data-do="open" data-id="${esc(x.id)}" data-p="${esc(p.id)}" title="${esc(llmOpenPref().pc)} PC'sinde aç">${esc(hn)} aç</button>` : ""}
        <button class="${hn ? "" : "primary "}sm" data-do="chat" data-id="${esc(x.id)}" data-p="${esc(p.id)}">Panelde sohbet</button>
        <button class="danger sm" data-do="stop" data-id="${esc(x.id)}" data-p="${esc(p.id)}">Durdur</button>`;
    } else {
      const thl = llmThinkOptions(x), thDef = x.thinking?.default;
      acts = `${thl.length ? `<select class="thsel" data-k="th|${esc(k)}" title="Düşünme seviyesi (sunucu bununla başlar)">${thl.map((l) => `<option value="${l.id}" ${l.id === thDef ? "selected" : ""}>düşünme: ${esc(l.label)}</option>`).join("")}</select>` : ""}
        <select class="ctxsel" data-k="${esc(k)}" title="Context window">${ctxs.map((c) => `<option value="${c}" ${c === def ? "selected" : ""}>${kctx(c)} context</option>`).join("")}</select>
        <button class="primary sm" data-do="start" data-id="${esc(x.id)}" data-p="${esc(p.id)}">Başlat</button>`;
    }
    if (visMissing && !s.running) acts += `<button class="sm" data-do="vision" data-id="${esc(x.id)}" data-p="${esc(p.id)}" title="Resim görebilmesi için görsel dosyasını (mmproj) indirir; bir sonraki başlatmada kullanılır">Görsel dosyasını indir (${gb(x.vision.size)})</button>`;
  } else {
    const free = S.llm[p.host]?.disk?.free_gb;
    const err = s.dl?.state === "error" ? `<span class="errtxt small" title="${esc(s.dl.error)}">indirme hatası · </span>` : "";
    const part = s.loc?.state === "partial" || s.dl?.state === "cancelled" ? "Devam et" : "İndir";
    state = `${err}<span class="faint small">${esc(p.host)}'de yok · ${gb(size)} · ${free ?? "?"} GB boş</span>`;
    acts = x.custom ? "" : `<button class="sm" data-do="download" data-id="${esc(x.id)}" data-p="${esc(p.id)}">${part}</button>`;
  }
  return `<div class="llm-prof">
    <div class="llm-where">${where}<span class="small">${esc(p.label || p.id)}</span>${p.experimental ? `<span class="chip warn" title="${esc(p.experimental)}">deneysel</span>` : ""}</div>
    <div class="small muted">${kctx(ctxs[0])}–${kctx(ctxs[ctxs.length - 1])} context${p.speed ? ` · ${esc(p.speed)}` : ""}</div>
    ${p.note ? `<div class="small faint">${esc(p.note)}</div>` : ""}
    <div class="llm-state">${state}</div>
    <div class="llm-acts">${acts}${s.loc?.state === "ready" && !s.running && !x.custom ? `<button class="ghost sm" title="${esc(p.host)}'den sil" data-do="delete" data-id="${esc(x.id)}" data-p="${esc(p.id)}">Sil</button>` : ""}</div>
  </div>`;
}

async function llmModelAct(act, id, pid) {
  const x = llmModel(id), p = x.profiles.find((q) => q.id === pid), m = mach(p.host);
  try {
    if (act === "vision") {
      if (!confirm(`${x.name} için görsel dosyası (${x.vision.local || x.vision.path}) Hugging Face'ten ${p.host} PC'sine indirilecek.
Kaynak: huggingface.co/${x.repo}
Boyut: ${gb(x.vision.size)}
Devam?`)) return;
      await post(m, "/api/llm/download", { model_id: id });
    } else if (act === "download") {
      const size = (x.files || []).reduce((a, f) => a + (f.size || 0), 0) + (x.vision?.size || 0);
      if (!confirm(`${x.name} (${x.quant || ""}) Hugging Face'ten ${p.host} PC'sine indirilecek.\nKaynak: huggingface.co/${x.repo}\nBoyut: ${gb(size)} · ${S.llm[p.host]?.disk?.path}: ${S.llm[p.host]?.disk?.free_gb} GB boş\nDevam?`)) return;
      await post(m, "/api/llm/download", { model_id: id });
    } else if (act === "cancel") {
      await post(m, "/api/llm/download/cancel", { model_id: id });
    } else if (act === "delete") {
      if (!confirm(`${x.name} dosyaları ${p.host} PC'sinden kalıcı olarak silinecek (${gb(x.localBy[p.host]?.size || 0)}). Emin misin?`)) return;
      await post(m, "/api/llm/models/delete", { model_id: id });
      await llmLoadCatalogs(true);
    } else if (act === "start") {
      await llmStart(x, p, +(L.sel[`${id}|${pid}`] || p.ctx_default || 0), L.sel[`th|${id}|${pid}`] || x.thinking?.default || null);
    } else if (act === "open") {
      await llmOpenHarness(id, p.host);
    } else if (act === "stop") {
      await post(m, "/api/llm/stop");
    } else if (act === "chat") {
      llmOpenNewChat({ pc: p.host, model_id: id });
    }
  } catch (e) { toast("LLM", e.message, "error", m); }
  pollView();
}

async function llmStart(x, p, ctx, thinking, open) {
  const m = mach(p.host);
  // one model per PC; a PC lending its GPU can't run its own model either
  for (const r of llmRunning()) {
    if (r.pc === p.host || (p.rpc || []).includes(r.pc)) {
      if (!confirm(`${r.pc}'de ${r.model_name || r.model_id} çalışıyor; durdurulup ${x.name} başlatılsın mı?`)) return;
      await post(mach(r.pc), "/api/llm/stop");
    }
  }
  for (const n of p.rpc || []) {
    const st = S.llm[n];
    if (st?.rpc?.running && st.rpc.used_by && st.rpc.used_by !== p.host) throw new Error(`${n}'in GPU'su ${st.rpc.used_by} tarafından kullanılıyor`);
  }
  const pref = llmOpenPref(), harness = open?.harness || pref.harness, hpc = open?.hpc || pref.pc;
  const where = harness === "panel" ? "" : ` · hazır olunca ${hpc}'de ${harness} açılacak`;
  toast("Model başlatılıyor", `${x.name} · ${p.label} · ${kctx(ctx)} context${where}`, "info", m);
  S.llm[p.host] = { ...S.llm[p.host], server: await post(m, "/api/llm/start", { model_id: x.id, profile_id: p.id, ctx, thinking, log_requests: !!pref.log }) };
  LV.next[p.host] = 0;
  if (harness === "panel") return llmOpenNewChat({ pc: p.host, model_id: x.id });
  pollView();
  // wait until the model answers, then open the harness pointed at it
  const deadline = Date.now() + 8 * 60 * 1000;
  while (Date.now() < deadline) {
    await sleep(2500);
    let sv;
    try { sv = (await api(m, "/api/llm", { timeout: 8000 })).server; } catch { continue; }
    S.llm[p.host] = { ...S.llm[p.host], server: sv };
    if (!sv.running || sv.model_id !== x.id) return toast("Model açılamadı", sv.error || "llama-server kapandı (Kurulum → Kayıtlar)", "error", m);
    if (sv.healthy) return llmOpenHarness(x.id, p.host, open);
  }
  toast("Model hâlâ yükleniyor", "Hazır olunca Modeller'den 'aç' düğmesine bas", "warn", m);
}

// open = {harness, hpc, dir, session}: continue a harness session; default: the open bar's harness, PC and folder
async function llmOpenHarness(modelId, modelPc, open = {}) {
  const pref = llmOpenPref(), harness = open.harness || pref.harness, hpc = open.hpc || pref.pc;
  const hm = mach(hpc), sv = S.llm[modelPc]?.server;
  if (harness === "panel") return llmOpenNewChat({ pc: modelPc, model_id: modelId });
  if (!sv?.running) throw new Error(`${modelPc}'de çalışan model yok`);
  try {
    const dir = open.dir ?? (open.session ? "" : llmPrefDir(hpc)); // a session reopens in its own folder
    const r = await post(hm, "/api/llm/harness/launch", { harness, pc: modelPc, port: sv.port, model_id: modelId, ctx: sv.ctx,
      profile: sv.profile, session: open.session, dir });
    llmHarnessToast(r, open.title ? `${r.model} · oturum: ${open.title}` : r.model);
    if (open.session) { L.hsessBy = {}; setTimeout(llmLoadChats, 4000); }
  } catch (e) { toast("Sohbet uygulaması açılamadı", e.message, "error", hm); }
}

// "Devam et" on a harness session: same harness, same PC, same folder; the running model when it is the session's,
// else offer to start the session's model (its last profile and context when ikiz knows them)
async function llmContinueSession(s) {
  if (s.dir && s.dir_exists === false) return toast("Oturum", `Bu oturumun klasörü ${s.pc} PC'sinde yok: ${s.dir}`, "error", mach(s.pc));
  const open = { harness: s.harness, hpc: s.pc, session: s.id, dir: s.dir || "", title: s.title };
  const run = llmRunning().filter((r) => r.healthy);
  const same = run.find((r) => r.model_id === s.model_id);
  if (same) return llmOpenHarness(same.model_id, same.pc, open);
  const x = s.model_id && llmModel(s.model_id);
  const ready = (q) => x.localBy[q.host]?.state === "ready" && S.online[q.host] !== false && [q.host, ...(q.rpc || [])].every((n) => mach(n));
  const p = x && ([x.profiles.find((q) => q.id === s.profile), x.profiles.find((q) => q.host === s.model_pc),
    x.profiles.find((q) => q.host === s.pc), ...x.profiles].find((q) => q && ready(q)));
  if (p) {
    const ctxs = llmCtxChoices(x, p);
    const ctx = ctxs.includes(s.ctx) ? s.ctx : (p.ctx_default && ctxs.includes(p.ctx_default) ? p.ctx_default : ctxs[ctxs.length - 1]);
    const now = run.length ? `\nŞu an çalışan: ${run.map((r) => `${r.model_name || r.model_id} (${r.pc})`).join(", ")}.` : "";
    if (confirm(`Bu oturum en son ${x.name} ile çalıştı; o model şu an çalışmıyor.${now}\n\n${x.name} · ${p.label} · ${kctx(ctx)} context başlatılıp oturum ${s.pc} PC'sinde ${s.harness} ile ${s.dir ? `${s.dir} klasöründe` : "varsayılan klasörde"} açılsın mı?`)) {
      try { await llmStart(x, p, ctx, x.thinking?.default || null, open); } catch (e) { toast("LLM", e.message, "error"); }
      return pollView();
    }
    if (!run.length) return;
  }
  const t = llmTargetInfo() || run[0];
  if (!t?.healthy) return toast("Oturum", `Çalışan model yok${s.model_id ? ` ve bu oturumun modeli (${s.model_id}) indirilmiş değil` : ""}. Modeller sekmesinden bir model başlat.`, "warn");
  if (s.model_id && !confirm(`Bu oturum en son ${s.model_id} ile çalıştı. Çalışan ${t.model_name || t.model_id} (${t.pc}) ile devam edilsin mi?`)) return;
  return llmOpenHarness(t.model_id, t.pc, open);
}

// A harness opened by a background agent may stay behind other windows: say on which PC and under which title.
function llmHarnessToast(r, detail) {
  if (r.ok === false) {  // the harness quit right after starting (e.g. a session it cannot resume): show its own error
    const tail = (r.tail || []).slice(-12).join("\n");
    return toast(`${r.harness} açılamadı`, `${r.pc} PC'sinde ${r.error}. Pencere hata mesajıyla açık duruyor.${tail ? `\n\n${tail}` : ""}`,
      "error", mach(r.pc), { sticky: true });
  }
  if (r.gui && r.synced) detail += ` · Claude Code'dan ${r.synced.mcp} MCP, ${r.synced.skill} skill${r.vision ? " · görsel açık" : ""}${r.restarted ? " · açık olan pencere yeni modelle yeniden açıldı" : ""}`;
  const win = r.window ? `'${r.window}' penceresi` : "yeni pencere";
  if (r.front) return toast(`${r.harness} açıldı`, `${r.pc} PC'sinde ${win} öne getirildi · ${detail}`, "success", mach(r.pc));
  toast(`${r.harness} açıldı — görev çubuğuna bak`, `${r.pc} PC'sinde ${win} açıldı ama öne gelemedi; görev çubuğunda yanıp sönüyor · ${detail}`, "warn", mach(r.pc));
}

/* ---------- Sohbet ---------- */
function llmMountChat() {
  const body = $("#llm-body");
  body.innerHTML = `<div class="llm-chat">
    <div class="card llm-side">
      <div class="row"><button class="primary sm" id="lc-new">+ Yeni sohbet</button>
        <button class="sm" id="lc-debate" title="Yerel model ile Claude bir konuda karşılıklı konuşur, sen izlersin">Claude ile tartışma</button></div>
      <input id="lc-q" placeholder="Sohbetlerde ara…">
      <div class="llm-list" id="lc-list"></div>
    </div>
    <div class="card llm-main">
      <div class="llm-head" id="lc-head"></div>
      <div class="chat-wrap"><div class="chat-log" id="lc-log"><div></div></div></div>
      <div class="composer">
        <details class="llm-set" id="lc-set"><summary>Ayarlar</summary>
          <label class="small">Sistem mesajı<textarea id="lc-sys" rows="2" placeholder="(boş)"></textarea></label>
          <div class="row"><label class="inline small">Sıcaklık <input id="lc-temp" type="number" step="0.05" min="0" max="2" style="width:70px" placeholder="model"></label>
            <label class="inline small">En çok token <input id="lc-max" type="number" min="16" style="width:90px" placeholder="sınırsız"></label>
            <label class="inline small">Düşünme bütçesi <input id="lc-budget" type="number" min="0" style="width:90px" placeholder="seviyeye göre"></label></div>
          <div class="row"><label class="inline small" title="Açıkken yerel modele ask_claude aracı verilir; emin olmadığında Claude'a kendisi danışır (tur başına en çok 2)">Claude'a danışma
              <select id="lc-consult"><option value="off">Kapalı</option><option value="auto">Model gerekince sorar</option></select></label>
            <label class="inline small" title="Yerel modelin danıştığı, '… sor' düğmesinin ve tartışmanın karşı tarafı">Danışılan
              <select id="lc-who"><option value="claude">Claude</option><option value="codex">Codex</option></select></label>
            <label class="inline small">Claude modeli <select id="lc-cmodel"></select></label></div>
        </details>
        <div id="lc-att" class="llm-att" hidden></div>
        <textarea id="lc-in" placeholder="Mesaj yaz… (Enter gönderir, Shift+Enter yeni satır; resim: yapıştır, sürükle ya da 🖼)"></textarea>
        <input type="file" id="lc-file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden>
        <div class="row">
          <select id="lc-model" title="Hangi çalışan modelle konuşulacak"></select>
          <select id="lc-think" title="Düşünme seviyesi"></select>
          <select id="lc-ctx" title="Context window (değiştirmek modeli yeniden başlatır)"></select>
          <span class="spacer"></span><span class="faint small" id="lc-usage"></span>
          <button class="danger" id="lc-stop" hidden>Durdur</button>
          <button id="lc-img" title="Resim ekle (yapıştırmak ya da sohbete sürüklemek de olur)">🖼 Resim</button>
          <button id="lc-claude" title="Yazdığını (boşsa sohbetin tamamını) Claude'a sorar; Claude sohbeti görür, cevabı buraya eklenir">Claude'a sor</button>
          <button class="primary" id="lc-send">Gönder</button>
        </div>
      </div>
    </div></div>`;
  $("#lc-new").onclick = () => llmOpenNewChat();
  $("#lc-q").oninput = llmRenderList;
  $("#lc-send").onclick = llmSend;
  $("#lc-stop").onclick = () => L.stream?.abort();
  $("#lc-img").onclick = () => $("#lc-file").click();
  $("#lc-file").onchange = (e) => { llmAddImages([...e.target.files]); e.target.value = ""; };
  $("#lc-in").onpaste = (e) => {
    const files = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
    if (files.length) { e.preventDefault(); llmAddImages(files); }
  };
  const drop = $("#lc-log").closest(".card") || $("#lc-log");
  drop.ondragover = (e) => { if ([...(e.dataTransfer?.types || [])].includes("Files")) { e.preventDefault(); drop.classList.add("llm-drop"); } };
  drop.ondragleave = () => drop.classList.remove("llm-drop");
  drop.ondrop = (e) => {
    drop.classList.remove("llm-drop");
    const files = [...(e.dataTransfer?.files || [])].filter((f) => f.type.startsWith("image/"));
    if (files.length) { e.preventDefault(); llmAddImages(files); }
  };
  llmRenderAtt();
  $("#lc-in").onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); llmSend(); } };
  $("#lc-model").onchange = () => { L.target = llmParseTarget($("#lc-model").value); llmRenderChatChrome(); };
  $("#lc-think").onchange = () => (L.think = $("#lc-think").value);
  $("#lc-ctx").onchange = llmChangeCtx;
  $("#lc-claude").onclick = llmAskClaude;
  $("#lc-debate").onclick = llmDebateForm;
  for (const id of ["lc-sys", "lc-temp", "lc-max", "lc-budget", "lc-consult", "lc-cmodel", "lc-who"]) $(`#${id}`).onchange = llmSaveSettings;
  $("#lc-who").addEventListener("change", llmWhoLabels);
  llmLoadChats().then(llmRenderList);
  llmLoadClaude();
  if (L.cur) llmRenderConv(); else llmRenderEmpty();
}

const llmParseTarget = (v) => { if (!v) return null; const [pc, model_id] = v.split("|"); return { pc, model_id }; };

function llmTargetInfo() {
  const run = llmRunning();
  let t = L.target && run.find((r) => r.pc === L.target.pc && r.model_id === L.target.model_id);
  if (!t && run.length === 1) t = run[0];
  if (!t && L.cur) {
    const last = [...L.cur.messages].reverse().find((x) => x.model);
    t = last && run.find((r) => r.model_id === last.model);
  }
  return t || run.find((r) => r.healthy) || run[0] || null;
}

function llmRenderChatChrome() {
  if (L.tab !== "sohbet" || !$("#lc-model")) return;
  const run = llmRunning();
  const t = llmTargetInfo();
  if (t) L.target = { pc: t.pc, model_id: t.model_id };
  const ms = $("#lc-model");
  const opts = run.length ? run.map((r) => `<option value="${esc(r.pc)}|${esc(r.model_id)}">${esc(r.model_name || r.model_id)} · ${esc(r.profile_label || r.pc)}${r.healthy ? "" : " (yükleniyor)"}</option>`).join("")
    : `<option value="">Çalışan model yok: Modeller'den başlat</option>`;
  if (ms.dataset.h !== opts) { ms.dataset.h = opts; ms.innerHTML = opts; }
  if (t) ms.value = `${t.pc}|${t.model_id}`;
  const x = t && llmModel(t.model_id);
  // thinking levels the model's mechanism supports
  const lv = llmThinkOptions(x);
  const th = $("#lc-think");
  const thH = lv.length ? lv.map((l) => `<option value="${l.id}">Düşünme: ${esc(l.label)}</option>`).join("") : `<option value="">Düşünme yok</option>`;
  if (th.dataset.h !== thH) {
    th.dataset.h = thH; th.innerHTML = thH;
    const want = L.cur?.settings?.thinking || x?.thinking?.default || L.think || "medium";
    th.value = lv.some((l) => l.id === want) ? want : (lv[0]?.id || "");
    L.think = th.value;
  }
  th.disabled = !lv.length;
  // context: choices of the running profile; changing restarts the model
  const cs = $("#lc-ctx");
  const p = x && x.profiles.find((q) => q.id === t.profile);
  const ctxs = p ? llmCtxChoices(x, p) : [];
  const cH = ctxs.length ? ctxs.map((c) => `<option value="${c}">${kctx(c)} context</option>`).join("") : `<option value="">context –</option>`;
  if (cs.dataset.h !== cH) { cs.dataset.h = cH; cs.innerHTML = cH; }
  if (t?.ctx && document.activeElement !== cs) cs.value = String(t.ctx);
  cs.disabled = !p;
  llmRenderUsage(t);
  $("#lc-send").disabled = !t || !t.healthy || !!L.stream;
  $("#lc-send").title = !t ? "Önce bir model başlat" : !t.healthy ? "Model yükleniyor" : "";
  const ib = $("#lc-img");
  if (ib) {
    const seeing = t && t.vision;
    ib.classList.toggle("faint", !seeing);
    ib.title = seeing ? "Resim ekle (yapıştırmak ya da sohbete sürüklemek de olur)"
      : t && llmModel(t.model_id)?.vision ? "Bu model resim görebilir ama görsel dosyası olmadan başlatılmış: Modeller'den görsel dosyasını indir ve modeli yeniden başlat"
      : "Çalışan model resim göremiyor: resim eklersen modele yalnızca adı söylenir (görsel etiketli bir model başlat)";
  }
  if (Date.now() - L.chatsAt > 15000) llmLoadChats().then(llmRenderList);
}

function llmRenderUsage(t) {
  const el = $("#lc-usage");
  if (!el) return;
  const last = L.cur && [...L.cur.messages].reverse().find((x) => x.stats);
  const used = last ? (last.stats.prompt_tokens || 0) + (last.stats.tokens || 0) : 0;
  el.textContent = t && used ? `context: ${used.toLocaleString("tr")} / ${t.ctx.toLocaleString("tr")} token (%${Math.round((used / t.ctx) * 100)})` : "";
  el.className = `small ${t && used / t.ctx > 0.9 ? "errtxt" : t && used / t.ctx > 0.75 ? "warntxt" : "faint"}`;
}

async function llmChangeCtx() {
  const t = llmTargetInfo(), ctx = +$("#lc-ctx").value;
  if (!t || !ctx || ctx === t.ctx) return;
  const x = llmModel(t.model_id), p = x?.profiles.find((q) => q.id === t.profile);
  if (!p || !confirm(`${x.name} ${kctx(ctx)} context ile yeniden başlatılacak (yükleme birkaç saniye-dakika sürer). Devam?`)) { $("#lc-ctx").value = String(t.ctx); return; }
  try {
    const m = mach(p.host);
    await post(m, "/api/llm/stop");
    S.llm[p.host] = { ...S.llm[p.host], server: await post(m, "/api/llm/start", { model_id: x.id, profile_id: p.id, ctx }) };
  } catch (e) { toast("LLM", e.message, "error"); }
  pollView();
}

function llmRenderList() {
  const el = $("#lc-list");
  if (!el) return;
  const q = ($("#lc-q")?.value || "").trim().toLowerCase();
  const list = L.chats.filter((c) => !q || c.title.toLowerCase().includes(q));
  el.innerHTML = list.length ? list.map((c) => `<a class="crow ${L.cur?.id === c.id ? "sel" : ""}" data-id="${esc(c.id)}" data-pc="${esc(c.pc)}">
      <div class="row"><span class="ctitle">${esc(c.title)}</span><span class="spacer"></span>
        <button class="ghost sm llm-del" title="Sohbeti sil">✕</button></div>
      <div class="row small faint">${S.machines.length > 1 ? badge(mach(c.pc) || { name: c.pc, cls: "" }) : ""}<span>${esc(c.model || "")}</span>
        <span class="spacer"></span><span>${ago(c.updated)}</span></div></a>`).join("")
    : `<div class="empty">${L.chats.length ? "Eşleşen sohbet yok" : "Henüz panel sohbeti yok"}</div>`;
  const hs = L.hsess.filter((s) => !q || `${s.title || ""} ${s.dir || ""}`.toLowerCase().includes(q));
  if (hs.length) {
    el.innerHTML += `<div class="llm-list-h">Sohbet uygulamalarındaki oturumlar</div>` + hs.map((s) => `<a class="crow hrow" data-h="${esc(s.harness)}" data-id="${esc(s.id)}" data-pc="${esc(s.pc)}">
      <div class="row"><span class="ctitle">${esc(s.title)}</span><span class="spacer"></span>
        <button class="sm llm-cont" title="Aynı uygulamada, aynı klasörde sürdür">Devam et</button>
        <button class="ghost sm llm-del" title="Oturumu sil">✕</button></div>
      <div class="row small faint llm-sdir" title="${esc(s.dir || "")}">📁 <span class="mono">${esc(s.dir ? llmShortPath(s.dir) : "klasör bilinmiyor")}</span>${s.dir_exists === false ? `<span class="chip warn">yok</span>` : ""}</div>
      <div class="row small faint"><span class="chip">${esc(s.harness)}</span>${S.machines.length > 1 ? badge(mach(s.pc) || { name: s.pc, cls: "" }) : ""}
        ${s.model_id ? `<span class="llm-smodel">${esc(llmModel(s.model_id)?.name || s.model_id)}</span>` : ""}
        <span class="spacer"></span><span>${ago(s.updated)}</span></div></a>`).join("");
  }
  $$(".crow.hrow", el).forEach((a) => {
    a.onclick = async (e) => {
      const s = L.hsess.find((x) => x.id === a.dataset.id);
      if (e.target.closest(".llm-del")) {
        e.stopPropagation();
        if (!confirm(`${s.harness} oturumu "${s.title}" silinsin mi? Geri alınamaz.`)) return;
        let r;
        try { r = await api(mach(s.pc), `/api/llm/harness/sessions/${encodeURIComponent(s.harness)}/${encodeURIComponent(s.id)}`, { method: "DELETE" }); }
        catch (err) { return toast("Oturum", err.message, "error"); }
        if (r?.confirm_in_window) return toast("Onay bekleniyor", `${s.pc} PC'sinde açılan ${s.harness} penceresinde silmeyi onayla; liste birazdan yenilenir.`, "warn", mach(s.pc));
        L.hsess = L.hsess.filter((x) => x.id !== s.id);
        if (L.hsessBy?.[s.pc]) L.hsessBy[s.pc] = L.hsessBy[s.pc].filter((x) => x.id !== s.id);
        return llmRenderList();
      }
      return llmContinueSession(s);
    };
  });
  $$(".crow:not(.hrow)", el).forEach((a) => {
    a.onclick = (e) => { if (!e.target.closest(".llm-del")) llmOpenChat(a.dataset.pc, a.dataset.id); };
    $(".llm-del", a).onclick = async (e) => {
      e.stopPropagation();
      const c = L.chats.find((x) => x.id === a.dataset.id);
      if (!confirm(`"${c.title}" sohbeti silinsin mi? Geri alınamaz.`)) return;
      try { await api(mach(a.dataset.pc), `/api/llm/chats/${a.dataset.id}`, { method: "DELETE" }); } catch (err) { return toast("Sohbet", err.message, "error"); }
      if (L.cur?.id === a.dataset.id) { L.cur = null; llmRenderEmpty(); }
      L.chats = L.chats.filter((x) => x.id !== a.dataset.id);
      llmRenderList();
    };
  });
}

function llmRenderEmpty() {
  const head = $("#lc-head"); if (!head) return;
  head.innerHTML = `<div class="ctitle">Yeni sohbet</div>`;
  const run = llmRunning();
  $("#lc-log").firstElementChild.innerHTML = `<div class="pj-hint empty">${run.length
    ? "Bir mesaj yazınca yeni bir sohbet başlar. Sohbetler bu paneli sunan PC'de saklanır."
    : `Çalışan model yok. <a href="#" id="lc-go">Modeller</a> sekmesinden bir model başlat.`}</div>`;
  const go = $("#lc-go"); if (go) go.onclick = (e) => { e.preventDefault(); llmTab("modeller"); };
  llmFillSettings({});
  llmRenderChatChrome();
}

function llmOpenNewChat(target) {
  L.cur = null; L.curPc = null;
  if (target) L.target = target;
  if (L.tab !== "sohbet") llmTab("sohbet"); else llmRenderEmpty();
  llmRenderList();
  setTimeout(() => $("#lc-in")?.focus(), 50);
}

async function llmOpenChat(pc, id) {
  if (L.stream) return toast("Sohbet", "Önce süren cevabı bitir ya da durdur", "warn");
  try { L.cur = await api(mach(pc), `/api/llm/chats/${id}`); L.curPc = pc; } catch (e) { return toast("Sohbet", e.message, "error"); }
  const th = $("#lc-think"); if (th) th.dataset.h = ""; // re-pick the level saved with this chat
  llmRenderList();
  llmRenderConv();
}

function llmFillSettings(s) {
  if (!$("#lc-sys")) return;
  $("#lc-sys").value = s.system || "";
  $("#lc-temp").value = s.sampling?.temperature ?? "";
  $("#lc-max").value = s.max_tokens || "";
  $("#lc-budget").value = s.budget ?? "";
  $("#lc-consult").value = s.consult || "off";
  $("#lc-who").value = s.consultant === "codex" ? "codex" : "claude";
  llmWhoLabels();
  llmFillClaudeModels($("#lc-cmodel"), s.claude_model);
}

function llmSettings() {
  const num = (id) => ($(`#${id}`).value === "" ? null : +$(`#${id}`).value);
  const s = { thinking: $("#lc-think").value || null, system: $("#lc-sys").value.trim(), max_tokens: num("lc-max"), budget: num("lc-budget"),
    consult: $("#lc-consult").value, claude_model: $("#lc-cmodel").value || "sonnet", consultant: $("#lc-who")?.value || "claude" };
  if (num("lc-temp") != null) s.sampling = { temperature: num("lc-temp") };
  return s;
}

async function llmSaveSettings() {
  if (!L.cur) return;
  try { await api(mach(L.curPc), `/api/llm/chats/${L.cur.id}`, { method: "PATCH", json: { settings: llmSettings() } }); } catch { /* saved with the next message anyway */ }
}

/* Codex (pinned Codex CLI on the PC serving this panel, the user's own sign-in) */
const llmWho = () => ($("#lc-who")?.value === "codex" ? "codex" : "claude");
const WHO = { claude: { name: "Claude", dat: "Claude'a" }, codex: { name: "Codex", dat: "Codex'e" } };
async function llmLoadCodex() {
  if (L.codex && Date.now() - L.codex.at < 60000) return L.codex;
  try { L.codex = { ...(await api(llmSelf(), "/api/llm/codex", { timeout: 15000 })), at: Date.now() }; }
  catch (e) { L.codex = { available: false, reason: e.status === 404 ? "Bu ikiz sürümü Codex'i bilmiyor (güncelle)" : e.message, at: Date.now() }; }
  return L.codex;
}
async function llmLoadConsultant(who) { return who === "codex" ? llmLoadCodex() : llmLoadClaude(); }
function llmWhoLabels() {
  const w = WHO[llmWho()], b = $("#lc-claude");
  if (b) { b.textContent = `${w.dat} sor`; b.title = `Yazdığını (boşsa sohbetin tamamını) ${w.dat} sorar; sohbeti görür, cevabı buraya eklenir`; }
  const d = $("#lc-debate");
  if (d) { d.textContent = `${w.name} ile tartışma`; d.title = `Yerel model ile ${w.name} bir konuda karşılıklı konuşur, sen izlersin`; }
}

/* Claude (headless Claude Code on the PC serving this panel) */
async function llmLoadClaude() {
  if (L.claude && Date.now() - L.claude.at < 60000) return L.claude;
  try { L.claude = { ...(await api(llmSelf(), "/api/llm/claude", { timeout: 15000 })), at: Date.now() }; }
  catch (e) { L.claude = { available: false, reason: e.message, models: [], at: Date.now() }; }
  if ($("#lc-cmodel")) llmFillClaudeModels($("#lc-cmodel"), L.cur?.settings?.claude_model);
  return L.claude;
}

function llmFillClaudeModels(sel, want) {
  if (!sel) return;
  const ms = L.claude?.models?.length ? L.claude.models : [{ id: "sonnet", label: "Sonnet" }];
  sel.innerHTML = ms.map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`).join("");
  sel.value = ms.some((m) => m.id === want) ? want : (ms.some((m) => m.id === "sonnet") ? "sonnet" : ms[0].id);
}

function llmRenderConv() {
  const c = L.cur; if (!c) return llmRenderEmpty();
  $("#lc-head").innerHTML = `<div class="row"><span class="ctitle" title="Yeniden adlandırmak için tıkla">${esc(c.title)}</span>
    <span class="spacer"></span>${S.machines.length > 1 ? `<span class="faint small">kayıt: ${esc(L.curPc)}</span>` : ""}</div>`;
  $("#lc-head .ctitle").onclick = async () => {
    const t = prompt("Sohbet adı", c.title);
    if (!t || t === c.title) return;
    try { await api(mach(L.curPc), `/api/llm/chats/${c.id}`, { method: "PATCH", json: { title: t } }); c.title = t; llmRenderConv(); llmLoadChats().then(llmRenderList); }
    catch (e) { toast("Sohbet", e.message, "error"); }
  };
  llmFillSettings(c.settings || {});
  const lastLocal = [...c.messages].reverse().find((m) => !["claude", "codex"].includes(m.author) && m.role === "assistant");
  $("#lc-log").firstElementChild.innerHTML = c.messages.map((m) => llmMsgHtml(m, m === lastLocal && m === c.messages[c.messages.length - 1] && !c.debate)).join("")
    || `<div class="pj-hint empty">Boş sohbet</div>`;
  llmBindMsgActs();
  llmLoadChatImages();
  const log = $("#lc-log"); log.scrollTop = log.scrollHeight;
  llmRenderChatChrome();
}

/* ---------- images in the chat ---------- */
// attached images are shrunk in the browser (longest side 1536 px, JPEG) before they are sent; the agent keeps them
// as files beside the chat and the model gets them as image parts when its server has the vision projector
const IMG_MAX_SIDE = 1536, IMG_MAX_COUNT = 6;
function llmShrinkImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file), img = new Image();
    img.onload = () => {
      const k = Math.min(1, IMG_MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
      const c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
      const g = c.getContext("2d");
      g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height);  // transparent PNGs: white, not black
      g.drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      resolve(c.toDataURL("image/jpeg", 0.88));
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error(`${file.name || "Resim"} açılamadı`)); };
    img.src = url;
  });
}

async function llmAddImages(files) {
  L.att = L.att || [];
  for (const f of files) {
    if (!f.type.startsWith("image/")) continue;
    if (L.att.length >= IMG_MAX_COUNT) { toast("Resim", `Bir mesajda en çok ${IMG_MAX_COUNT} resim`, "warn"); break; }
    try { L.att.push({ name: f.name || "resim", data: await llmShrinkImage(f) }); }
    catch (e) { toast("Resim", e.message, "error"); }
  }
  llmRenderAtt();
  $("#lc-in")?.focus();
}

function llmRenderAtt() {
  const box = $("#lc-att");
  if (!box) return;
  const att = L.att || [];
  box.hidden = !att.length;
  box.innerHTML = att.map((a, i) => `<span class="llm-att-i" title="${esc(a.name)}"><img src="${a.data}" alt=""><button class="x" data-i="${i}" title="Kaldır">✕</button></span>`).join("");
  $$(".x", box).forEach((b) => (b.onclick = () => { L.att.splice(+b.dataset.i, 1); llmRenderAtt(); }));
}

// stored images come from the agent that keeps the chat; an <img> cannot send the token, so they are fetched
async function llmLoadChatImages() {
  const c = L.cur, m = c && mach(L.curPc);
  if (!m) return;
  L.imgCache = L.imgCache || {};
  for (const el of $$("img[data-chatimg]:not([src])")) {
    const key = `${L.curPc}/${c.id}/${el.dataset.chatimg}`;
    if (!L.imgCache[key]) {
      L.imgCache[key] = fetch(`${m.base}/api/llm/chats/${c.id}/files/${encodeURIComponent(el.dataset.chatimg)}`,
        { headers: { Authorization: `Bearer ${S.token}` } })
        .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(r.statusText)))).then((b) => URL.createObjectURL(b))
        .catch(() => { delete L.imgCache[key]; return ""; });
    }
    const url = await L.imgCache[key];
    if (url) { el.src = url; el.onclick = () => window.open(url, "_blank"); }
  }
}

const llmCost = (c) => (c ? ` · ~$${c < 0.01 ? c.toFixed(4) : c.toFixed(3)} (tahmini API fiyatı)` : "");

function llmConsultHtml(c) {
  return `<details class="llm-consult"><summary>Claude'a danıştı: ${esc(c.question)}</summary>
    ${c.answer ? `<div class="md">${md(c.answer)}</div>` : `<div class="errtxt small">${esc(c.error || "cevap yok")}</div>`}
    ${c.seconds ? `<div class="faint small">${esc(c.model || "")} · ${c.seconds} sn${llmCost(c.cost_usd)}</div>` : ""}</details>`;
}

function llmMsgHtml(m, last) {
  if (m.author === "claude" || m.author === "codex") {
    const meta = [m.claude_model && esc(m.claude_model), m.seconds && `${m.seconds} sn`, m.round && `tur ${m.round}`,
      m.stopped && "durduruldu"].filter(Boolean).join(" · ") + llmCost(m.cost_usd);
    return `<div class="llm-msg claude" data-id="${esc(m.id)}">
      <div class="llm-who">${m.author === "codex" ? "Codex" : "Claude"}${m.via === "mcp" ? " · MCP aracından yerel modele" : ""}</div>
      <div class="msg asst md">${md(m.content || "")}</div>
      ${m.error ? `<div class="msg err">${esc(m.error)}</div>` : ""}
      <div class="llm-meta faint small">${meta}<span class="spacer"></span><button class="ghost sm" data-ma="copy">Kopyala</button></div></div>`;
  }
  if (m.role === "user") {
    if (m.debate) return `<div class="llm-topic" data-id="${esc(m.id)}">${esc(m.content)}</div>`;
    const imgs = (m.images || []).map((im) => `<img class="llm-img" data-chatimg="${esc(im.file)}" alt="${esc(im.name || "")}" title="${esc(im.name || "")}">`).join("")
      + (m._imgs || []).map((d) => `<img class="llm-img" src="${d}" alt="">`).join("");
    return `<div class="msg user" data-id="${esc(m.id)}">${m.to === "claude" || m.to === "codex" ? `<div class="llm-to">→ ${m.to === "codex" ? "Codex" : "Claude"}</div>` : ""}${imgs ? `<div class="llm-imgs">${imgs}</div>` : ""}${esc(m.content)}</div>`;
  }
  const st = m.stats || {};
  const meta = [m.model_name && esc(m.model_name), m.pc && esc(m.pc), st.tps && `${st.tps} t/s`, st.tokens && `${st.tokens} token`,
    st.seconds && `${st.seconds} sn`, m.thinking && `düşünme: ${esc(m.thinking)}`, st.reasoning_cut && "düşünme bütçede kesildi",
    m.round && `tur ${m.round}`, m.stopped && "durduruldu", st.finish === "length" && "uzunluk sınırında kesildi", llmKvNote(st)].filter(Boolean).join(" · ");
  return `<div class="llm-msg" data-id="${esc(m.id)}">
    ${m.round ? `<div class="llm-who local">${esc(m.model_name || "Yerel model")}</div>` : ""}
    ${m.reasoning ? `<details class="llm-think"><summary>Düşünme <span class="faint">(${m.reasoning.length.toLocaleString("tr")} karakter)</span></summary><div class="llm-think-t">${esc(m.reasoning)}</div></details>` : ""}
    ${(m.consults || []).map(llmConsultHtml).join("")}
    <div class="msg asst md">${md(m.content || "")}</div>
    ${m.error ? `<div class="msg err">${esc(m.error)}</div>` : ""}
    <div class="llm-meta faint small">${meta}<span class="spacer"></span>
      <button class="ghost sm" data-ma="copy">Kopyala</button>${last ? `<button class="ghost sm" data-ma="regen">Yeniden üret</button>` : ""}</div>
  </div>`;
}

function llmBindMsgActs() {
  $$("#lc-log [data-ma]").forEach((b) => (b.onclick = async () => {
    const id = b.closest(".llm-msg").dataset.id, m = L.cur.messages.find((x) => x.id === id);
    if (b.dataset.ma === "copy") return copyText(m.content, b);
    if (L.stream) return;
    try { L.cur = await post(mach(L.curPc), `/api/llm/chats/${L.cur.id}/truncate`, { msg_id: id }); } catch (e) { return toast("Sohbet", e.message, "error"); }
    llmRenderConv();
    llmSend(true);
  }));
}

/* ---------- streaming helpers ---------- */
async function llmStream(store, path, body, onEvent) {
  const res = await fetch(`${store.base}${path}`, {
    method: "POST", signal: L.stream.signal,
    headers: { Authorization: `Bearer ${S.token}`, "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => null))?.error || res.statusText);
  const reader = res.body.getReader(), dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
      if (line.trim()) onEvent(JSON.parse(line));
    }
  }
}

// a message being written: local model (reasoning + consults + content) or Claude
function llmLive(author, who) {
  const el = document.createElement("div");
  const cloud = author === "claude" || author === "codex";
  el.className = `llm-msg ${cloud ? "claude" : ""}`;
  el.innerHTML = `${who ? `<div class="llm-who ${cloud ? "" : "local"}">${esc(who)}</div>` : ""}
    <details class="llm-think" open hidden><summary>Düşünüyor…</summary><div class="llm-think-t"></div></details>
    <div class="llm-consults"></div>
    <div class="msg asst md"><span class="faint">${cloud ? `${author === "codex" ? "Codex" : "Claude"} yazıyor…` : "…"}</span></div><div class="llm-meta faint small"></div>`;
  const root = $("#lc-log").firstElementChild;
  $(".pj-hint", root)?.remove();
  root.append(el);
  const log = $("#lc-log");
  const live = { el, reasoning: "", content: "", t0: Date.now(), raf: 0 };
  const thinkEl = $(".llm-think", el);
  thinkEl.ontoggle = () => (thinkEl.dataset.user = "1");
  live.paint = () => {
    if (live.raf) return;
    live.raf = requestAnimationFrame(() => {
      live.raf = 0;
      const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 120;
      if (live.reasoning) { thinkEl.hidden = false; $(".llm-think-t", el).textContent = live.reasoning; }
      if (live.content) {
        $(".msg.asst", el).innerHTML = md(live.content);
        if (thinkEl.open && !thinkEl.dataset.user) { thinkEl.open = false; $("summary", thinkEl).textContent = "Düşünme"; }
      }
      $(".llm-meta", el).textContent = live.meta || `${((Date.now() - live.t0) / 1000).toFixed(0)} sn…`;
      if (atEnd) log.scrollTop = log.scrollHeight;
    });
  };
  live.consult = (q) => {
    const d = document.createElement("details");
    d.className = "llm-consult"; d.open = true;
    d.innerHTML = `<summary>Claude'a danışıyor: ${esc(q)}</summary><div class="md faint">Claude yazıyor…</div>`;
    $(".llm-consults", el).append(d);
    return d;
  };
  live.event = (ev) => {
    if (ev.t === "r") live.reasoning += ev.d;
    else if (ev.t === "c") live.content += ev.d;
    else if (ev.t === "consult") live.lastConsult = live.consult(ev.q);
    else if (ev.t === "claude" && live.lastConsult) { live.lastConsult.outerHTML = llmConsultHtml(ev); live.lastConsult = null; }
    else if (ev.t === "done") {
      const s = ev.stats || {};
      live.meta = s.tps ? [`${s.tps} t/s · ${s.tokens} token · ${s.seconds} sn`, llmKvNote(s)].filter(Boolean).join(" · ") : s.seconds ? `${s.model || ""} · ${s.seconds} sn${llmCost(s.cost_usd)}` : "";
    }
    live.paint();
  };
  return live;
}

// what the model PC's saved KV cache did for this answer (kv_cache): only the notable cases are shown
function llmKvNote(st) {
  if (st.kv === "restored") return `önbellekten ${st.kv_tokens ? ktok(st.kv_tokens) + " token " : ""}yüklendi${st.kv_ms != null ? ` (${(st.kv_ms / 1000).toFixed(1)} sn)` : ""}`;
  if (st.kv === "mismatch") return "önbellek uyumsuz, baştan okundu";
  return "";
}

function llmBusy(on) {
  $("#lc-stop").hidden = !on; $("#lc-send").hidden = on; $("#lc-claude").hidden = on;
}

async function llmEnsureConv(extra = {}) {
  if (L.cur) return mach(L.curPc);
  const store = llmSelf();
  L.cur = await post(store, "/api/llm/chats", { settings: llmSettings(), ...extra });
  L.curPc = store.name;
  return store;
}

async function llmFinish(store, err, m) {
  L.stream = null;
  llmBusy(false);
  if (err) toast("LLM", err, "error", m);
  // the agent saved the real messages: reload them
  try { L.cur = await api(store, `/api/llm/chats/${L.cur.id}`); } catch { /* keep the local copy */ }
  llmRenderConv();
  llmLoadChats().then(llmRenderList);
}

async function llmSend(regen = false) {
  const t = llmTargetInfo();
  const text = regen === true ? "" : $("#lc-in").value.trim();
  const imgs = regen === true ? [] : (L.att || []).slice();
  if (L.stream || (!text && !imgs.length && regen !== true)) return;
  if (!t?.healthy) return toast("Sohbet", t ? "Model hâlâ yükleniyor" : "Önce Modeller sekmesinden bir model başlat", "warn");
  let store;
  try { store = await llmEnsureConv(); } catch (e) { return toast("Sohbet", e.message, "error"); }
  const settings = llmSettings();
  if (text || imgs.length) {
    L.cur.messages.push({ id: "tmp", role: "user", content: text, _imgs: imgs.map((a) => a.data) });
    $("#lc-in").value = ""; L.att = []; llmRenderAtt(); llmRenderConv();
  }
  const live = llmLive("local", "");
  L.stream = new AbortController();
  llmBusy(true);
  let err = null;
  try {
    await llmStream(store, `/api/llm/chats/${L.cur.id}/send`, { content: text, target: { pc: t.pc, port: t.port, model_id: t.model_id, vision: !!t.vision }, settings,
      images: imgs.map((a) => ({ name: a.name, data: a.data })) },
      (ev) => { if (ev.t === "error") err = ev.error; else if (ev.t === "start") L.cur.title = ev.title || L.cur.title; else live.event(ev); });
  } catch (e) { if (e.name !== "AbortError") err = e.message; }
  await llmFinish(store, err, mach(t.pc));
}

// the user asks Claude in this chat (Claude sees the conversation); no local model needed
async function llmAskClaude() {
  if (L.stream) return;
  const who = llmWho(), w = WHO[who];
  const c = await llmLoadConsultant(who);
  if (!c.available) return toast(w.name, c.reason || `${w.name} bu PC'de kullanılamıyor`, "error");
  const q = $("#lc-in").value.trim();
  if (!q && !L.cur?.messages?.length) return toast(w.name, `${w.dat} sormak için bir şey yaz`, "warn");
  let store;
  try { store = await llmEnsureConv(); } catch (e) { return toast("Sohbet", e.message, "error"); }
  if (q) { L.cur.messages.push({ id: "tmp", role: "user", content: q, to: who }); $("#lc-in").value = ""; llmRenderConv(); }
  const live = llmLive(who, w.name);
  L.stream = new AbortController();
  llmBusy(true);
  let err = null;
  try {
    await llmStream(store, `/api/llm/chats/${L.cur.id}/claude`, { question: q, claude_model: $("#lc-cmodel").value, who },
      (ev) => { if (ev.t === "error") err = ev.error; else if (ev.t !== "start") live.event(ev); });
  } catch (e) { if (e.name !== "AbortError") err = e.message; }
  await llmFinish(store, err);
}

/* ---------- debate: Claude and a local model talk, the user watches ---------- */
async function llmDebateForm() {
  if (L.stream) return toast("Tartışma", "Önce süren cevabı bitir ya da durdur", "warn");
  L.cur = null; L.curPc = null;
  llmRenderList();
  const who = llmWho(), w = WHO[who];
  const c = await llmLoadConsultant(who);
  const t = llmTargetInfo();
  $("#lc-head").innerHTML = `<div class="ctitle">${w.name} ile tartışma <span class="faint small">(karşı taraf: sohbet ayarlarındaki "Danışılan")</span></div>`;
  $("#lc-log").firstElementChild.innerHTML = `<div class="llm-debate-form card">
    ${!t?.healthy ? `<div class="banner"><span>Önce Modeller sekmesinden bir yerel model başlat (şu an ${t ? "yükleniyor" : "çalışan model yok"}).</span></div>` : ""}
    ${!c.available ? `<div class="banner err"><span>${esc(c.reason || `${w.name} bu PC'de kullanılamıyor`)}</span></div>` : ""}
    <label class="small">Konu<textarea id="db-topic" rows="3" placeholder="Örn. Yapay zekâ insanların işlerini elinden alacak mı?"></textarea></label>
    <div class="row">
      <label class="inline small">Tur <select id="db-rounds">${[1, 2, 3, 4, 5, 6, 8, 10].map((n) => `<option ${n === 3 ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      <label class="inline small">Başlayan <select id="db-first"><option value="local">${esc(t?.model_name || "Yerel model")}</option><option value="claude">${w.name}</option></select></label>
      <label class="inline small" ${who === "codex" ? "hidden" : ""}>Claude modeli <select id="db-cmodel"></select></label>
    </div>
    <div class="row">
      <label class="inline small" style="flex:1">Yerel modelin rolü <input id="db-lrole" placeholder="(isteğe bağlı) örn. karşı çık" style="flex:1"></label>
      <label class="inline small" style="flex:1">${w.name}'${who === "codex" ? "in" : "un"} rolü <input id="db-crole" placeholder="(isteğe bağlı) örn. savun" style="flex:1"></label>
    </div>
    <div class="faint small">Bir tur = iki tarafın birer mesajı. Her ${w.name} mesajı ${w.name} kotandan harcar. Durdur ile istediğin an kesebilirsin; söylenenler kaydedilir.</div>
    <div class="row"><span class="spacer"></span><button class="primary" id="db-go" ${!t?.healthy || !c.available ? "disabled" : ""}>Tartışmayı başlat</button></div>
  </div>`;
  llmFillClaudeModels($("#db-cmodel"), "sonnet");
  $("#db-go").onclick = llmDebate;
  setTimeout(() => $("#db-topic")?.focus(), 50);
}

async function llmDebate() {
  const t = llmTargetInfo();
  const topic = $("#db-topic").value.trim();
  if (!topic) return toast("Tartışma", "Konu yaz", "warn");
  if (!t?.healthy) return toast("Tartışma", "Yerel model hazır değil", "warn");
  const body = { topic, rounds: +$("#db-rounds").value, first: $("#db-first").value, claude_model: $("#db-cmodel").value, who: llmWho(),
    local_role: $("#db-lrole").value.trim(), claude_role: $("#db-crole").value.trim(),
    target: { pc: t.pc, port: t.port, model_id: t.model_id }, settings: { thinking: $("#lc-think").value || null } };
  let store;
  try { store = await llmEnsureConv(); } catch (e) { return toast("Tartışma", e.message, "error"); }
  L.cur.messages.push({ id: "tmp", role: "user", debate: true, content: `Tartışma konusu: ${topic}` });
  llmRenderConv();
  L.stream = new AbortController();
  llmBusy(true);
  let err = null, live = null;
  try {
    await llmStream(store, `/api/llm/chats/${L.cur.id}/debate`, body, (ev) => {
      if (ev.t === "error") err = ev.error;
      else if (ev.t === "turn") live = llmLive(ev.by || ev.who, `${ev.name} · tur ${ev.round}`);
      else if (ev.t === "end") toast("Tartışma bitti", ev.cost_usd ? `Claude: ~$${ev.cost_usd} (tahmini API fiyatı)` : "", "success");
      else if (ev.t !== "start" && live) live.event(ev);
    });
  } catch (e) { if (e.name !== "AbortError") err = e.message; }
  await llmFinish(store, err);
}

/* ---------- live figures: what each PC's model is doing (state, tokens/s, context) ---------- */
// /api/llm/live is asked ~once a second while a model works, every few seconds while it idles, rarely when a PC has
// none; only while the LLM or overview view is on screen.
const LV = { data: {}, next: {}, busy: {}, hist: {} };
const LIVE_SPAN = 180 * 1000; // sparkline: last 3 minutes

async function llmLiveTick() {
  if (typeof S === "undefined" || !S.machines || document.hidden || !["llm", "genel"].includes(S.view)) return;
  const now = Date.now();
  await Promise.all(S.machines.map(async (m) => {
    if (S.online[m.name] === false || LV.busy[m.name] || (LV.next[m.name] || 0) > now) return;
    LV.busy[m.name] = true;
    try {
      const d = await api(m, "/api/llm/live", { timeout: 4000 });
      LV.data[m.name] = d;
      const active = ["gen", "prompt", "loading"].includes(d.state);
      LV.next[m.name] = Date.now() + (active ? 900 : d.running ? 2500 : 10000);
      const h = (LV.hist[m.name] ||= []);
      if (d.running) h.push({ t: now, v: d.state === "gen" ? d.tg_tps || 0 : 0 });
      while (h.length && h[0].t < now - LIVE_SPAN) h.shift();
    } catch (e) {
      LV.next[m.name] = Date.now() + (e.status === 404 ? 60000 : 8000); // 404: an agent without this feature
      if (e.status === 404) LV.data[m.name] = null;
    } finally { LV.busy[m.name] = false; }
  }));
  llmRenderLive();
}
setInterval(llmLiveTick, 1000);

const LIVE_STATE = { gen: "üretiyor", prompt: "prompt işliyor", idle: "boşta", loading: "yükleniyor", off: "kapalı" };
const tps = (v) => (v == null ? "–" : v >= 100 ? Math.round(v) : v.toFixed(1));
const ktok = (n) => (n == null ? "–" : n >= 10000 ? `${(n / 1000).toFixed(1)}k` : String(n));
const llmPlace = (d) => [d.pc, ...(d.rpc || [])].map((n) => `<span class="badge ${mach(n)?.cls || ""}">${esc(n)}</span>`).join("+");
// the model whose GPU-sharing helper `pc` is (an RPC profile on another PC)
const llmHelperOf = (pc) => Object.values(LV.data).find((d) => d?.running && d.pc !== pc && (d.rpc || []).includes(pc));

function llmLiveState(d) {
  const st = LIVE_STATE[d.state] || d.state || "";
  if (d.state === "gen") return `<b class="ok">${st}${d.tg_tps != null ? ` ${tps(d.tg_tps)} t/s` : ""}</b> · ${ktok(d.decoded)} token`;
  if (d.state === "prompt") {
    const q = d.inflight?.[0];
    const done = d.prompt_done ? ` · ${ktok(d.prompt_done)} token${d.pp_tps ? ` · ${tps(d.pp_tps)} t/s` : ""}` : "";
    return `<b class="warn-t">${st}${done}</b>${q ? ` <span class="faint">${esc(q.client)} · ${q.secs} sn</span>` : ""}`;
  }
  const l = d.last;
  return `<span class="faint">${st}${l?.tg_tps ? ` · son: ${tps(l.tg_tps)} t/s üretim, ${tps(l.pp_tps)} t/s prompt` : ""}</span>`;
}

// one line for the overview card of `pc` ("" when nothing runs there)
function llmLiveLine(pc) {
  const d = LV.data[pc];
  let html = "";
  if (d?.running) html = `🧠 <b>${esc(d.model_name || d.model_id)}</b> ${llmPlace(d)} · ${llmLiveState(d)}`;
  else {
    const h = llmHelperOf(pc);
    if (h) html = `🧠 GPU'su ${esc(h.pc)}'deki <b>${esc(h.model_name || h.model_id)}</b> için paylaşılıyor · ${llmLiveState(h)}`;
  }
  return `<div class="llm-live-line" data-pc="${esc(pc)}">${html}</div>`;
}

function llmSpark(pc) {
  const h = LV.hist[pc] || [];
  if (h.length < 2) return "";
  const now = Date.now(), top = Math.max(...h.map((p) => p.v)), max = Math.max(10, top);
  const pts = h.map((p) => `${(((p.t - (now - LIVE_SPAN)) / LIVE_SPAN) * 300).toFixed(1)},${(40 - (p.v / max) * 38).toFixed(1)}`).join(" ");
  return `<svg class="llm-spark" viewBox="0 0 300 40" preserveAspectRatio="none" aria-label="son 3 dakikada üretim hızı">
    <polyline points="${pts}" fill="none" stroke="currentColor" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>
    <div class="faint small llm-spark-k">son 3 dk · ${top > 0 ? `en yüksek ${tps(top)} t/s` : "üretim yok"}</div>`;
}

function llmGpuLine(pc) {
  const g = S.status?.[pc]?.gpus?.[0];
  if (!g) return `<span class="faint">${esc(pc)}: GPU bilgisi yok</span>`;
  return `${badge(mach(pc) || { name: pc, cls: "" })} ${esc(g.name.replace(/NVIDIA GeForce /, ""))} · %${Math.round(g.util)} · ${(g.mem_used / 1024).toFixed(1)}/${(g.mem_total / 1024).toFixed(0)} GB`;
}

function llmLiveCard(d) {
  const used = d.ctx_used, pctv = used && d.ctx ? Math.min(100, (used / d.ctx) * 100) : 0;
  const l = d.last || {};
  return `<div class="card llm-live-card ${mach(d.pc)?.cls || ""}">
    <div class="row llm-lc-h"><span class="dot ${d.healthy ? "on" : ""}"></span><b>${esc(d.model_name || d.model_id)}</b>${llmPlace(d)}
      <span class="small faint">${esc(d.profile_label || "")}</span><span class="spacer"></span>${llmLiveState(d)}</div>
    <div class="llm-lc-grid">
      <div><div class="k">Üretim</div><div class="v">${tps(d.state === "gen" ? d.tg_tps : l.tg_tps)}<small> t/s</small></div><div class="s">${d.state === "gen" ? "şu an" : `son cevap${l.t ? ` · ${l.client ? esc(l.client) : "proxy dışı"} · ${new Date(l.t * 1000).toLocaleTimeString("tr-TR")}` : ""}`}</div></div>
      ${d.state === "prompt" ? `<div><div class="k">Prompt işleme</div><div class="v">${tps(d.pp_tps)}<small> t/s</small></div><div class="s">şu an · ${ktok(d.prompt_done)} token işlendi${d.cached ? ` (${ktok(d.cached)} önbellekten)` : ""}</div></div>`
        : `<div><div class="k">Prompt işleme</div><div class="v">${tps(l.pp_tps)}<small> t/s</small></div><div class="s">son cevap${l.prompt_n != null ? ` · ${ktok(l.prompt_n)} token` : ""}${l.cache_n ? ` (+${ktok(l.cache_n)} önbellek)` : ""}</div></div>`}
      <div><div class="k">Üretilen</div><div class="v">${ktok(d.state === "gen" ? d.decoded : l.predicted_n)}<small> token</small></div><div class="s">${d.state === "gen" ? "bu cevapta" : "son cevapta"}</div></div>
      <div><div class="k">Context</div><div class="v">${ktok(used)}<small> / ${kctx(d.ctx || 0)}</small></div>${bar(pctv, 80, 95)}</div>
    </div>
    ${llmSpark(d.pc)}
    <div class="row small llm-lc-f">${[d.pc, ...(d.rpc || [])].map(llmGpuLine).join(`<span class="faint">·</span>`)}
      <span class="spacer"></span>
      ${(d.inflight || []).map((q) => `<span class="chip">${esc(q.client)}</span>`).join("")}
      <label class="small llm-lc-log" title="Bu modele gelen istekleri (sistem talimatı, araçlar, mesajlar, cevap) tam metniyle sakla"><input type="checkbox" data-logpc="${esc(d.pc)}" ${d.log ? "checked" : ""}> istek kaydı</label>
      <a href="#llm/istekler" class="small" data-reqpc="${esc(d.pc)}">istekler →</a></div>
  </div>`;
}

function llmRenderLive() {
  for (const el of $$(".llm-live-line")) {
    const html = llmLiveLine(el.dataset.pc).replace(/^<div[^>]*>|<\/div>$/g, "");
    if (el.dataset.h !== html) { el.dataset.h = html; el.innerHTML = html; }
  }
  const box = $("#llm-live");
  if (!box) return;
  const html = Object.values(LV.data).filter((d) => d?.running).map(llmLiveCard).join("");
  if (box.dataset.h === html) return;
  box.dataset.h = html;
  box.innerHTML = html;
  $$("[data-logpc]", box).forEach((c) => (c.onchange = async () => {
    try { await post(mach(c.dataset.logpc), "/api/llm/requests/log", { on: c.checked }); LV.next[c.dataset.logpc] = 0; }
    catch (e) { c.checked = !c.checked; toast("İstek kaydı", e.message, "error"); }
  }));
  $$("[data-reqpc]", box).forEach((a) => (a.onclick = (e) => { e.preventDefault(); L.reqPc = a.dataset.reqpc; llmTab("istekler"); }));
}

/* ---------- İstekler: the request log of a PC's model ---------- */
function llmMountRequests() {
  const body = $("#llm-body");
  const pcs = S.machines.filter((m) => S.online[m.name] !== false);
  if (!L.reqPc || !mach(L.reqPc)) L.reqPc = (Object.values(LV.data).find((d) => d?.running) || {}).pc || llmSelf()?.name;
  body.innerHTML = `<div class="row llm-req-top card">
      <span class="small">Model sunucusu:</span><select id="rq-pc">${pcs.map((m) => `<option ${m.name === L.reqPc ? "selected" : ""}>${esc(m.name)}</option>`).join("")}</select>
      <label class="small"><input type="checkbox" id="rq-log"> istekleri kaydet</label>
      <span class="small faint" id="rq-info"></span><span class="spacer"></span>
      <button class="sm" id="rq-ref">Yenile</button><button class="ghost sm" id="rq-clear">Kayıtları sil</button></div>
    <div class="row card llm-kv" id="rq-kv"><span class="small faint">Sohbet önbelleği yükleniyor…</span></div>
    <div class="llm-req">
      <div class="card llm-req-list" id="rq-list"><div class="empty">Yükleniyor…</div></div>
      <div class="card llm-req-detail" id="rq-detail"><div class="empty">Soldan bir istek seç.</div></div>
    </div>`;
  $("#rq-pc").onchange = (e) => { L.reqPc = e.target.value; L.reqSel = null; llmLoadRequests(true); llmLoadKv(); $("#rq-detail").innerHTML = `<div class="empty">Soldan bir istek seç.</div>`; };
  $("#rq-ref").onclick = () => { llmLoadRequests(true); llmLoadKv(); };
  $("#rq-log").onchange = async (e) => {
    try { await post(mach(L.reqPc), "/api/llm/requests/log", { on: e.target.checked }); LV.next[L.reqPc] = 0; }
    catch (err) { e.target.checked = !e.target.checked; toast("İstek kaydı", err.message, "error"); }
    llmLoadRequests(true);
  };
  $("#rq-clear").onclick = async () => {
    if (!confirm(`${L.reqPc} PC'sindeki istek kayıtları silinsin mi?`)) return;
    try { await api(mach(L.reqPc), "/api/llm/requests", { method: "DELETE" }); } catch (e) { return toast("İstekler", e.message, "error"); }
    L.reqSel = null; $("#rq-detail").innerHTML = `<div class="empty">Soldan bir istek seç.</div>`;
    llmLoadRequests(true);
  };
  llmLoadRequests(true);
  llmLoadKv();
}

/* the PC's saved KV caches of conversations (kv_cache): a conversation is not read from the start again */
async function llmLoadKv() {
  const box = $("#rq-kv");
  if (!box) return;
  const pc = L.reqPc;
  let k;
  try { k = await api(mach(pc), "/api/llm/kv", { timeout: 8000 }); }
  catch (e) { box.innerHTML = `<span class="small faint">Sohbet önbelleği: ${esc(e.status === 404 ? `${pc}'deki ikiz bu özelliği bilmiyor (güncelle)` : e.message)}</span>`; return; }
  const gb = (b) => (b / 1073741824).toFixed(b >= 10737418240 ? 0 : 1);
  const use = !k.on ? "kapalı" : k.active ? "çalışan model kullanıyor" : k.running ? "çalışan model kullanmıyor (modeli yeniden başlatınca açılır)" : "model başlayınca kullanılır";
  box.innerHTML = `<span class="small"><b>Sohbet önbelleği (KV)</b> · ${gb(k.bytes)} GB · ${k.count} sohbet${k.running && k.count ? ` (${k.matching} tanesi bu modele uygun)` : ""} · ${esc(use)}</span>
    <span class="small faint" title="Sınır aşılınca ya da diskte ${k.min_free_gb} GB'dan az yer kalınca en eski kullanılanlar silinir. Klasör: ${esc(k.dir)}">sınır
      <input type="number" id="kv-cap" min="1" max="2000" step="1" value="${Math.round(k.cap_gb)}" style="width:4.5em"> GB${k.free_bytes != null ? ` · diskte ${gb(k.free_bytes)} GB boş` : ""}</span>
    <label class="small"><input type="checkbox" id="kv-on" ${k.on ? "checked" : ""}> açık</label>
    <span class="spacer"></span><button class="ghost sm" id="kv-clear" ${k.count ? "" : "disabled"}>Önbelleği temizle</button>`;
  const set = async (body) => {
    try { await post(mach(pc), "/api/llm/kv/settings", body); } catch (e) { toast("Sohbet önbelleği", e.message, "error"); }
    llmLoadKv();
  };
  $("#kv-cap").onchange = (e) => set({ cap_gb: Number(e.target.value) });
  $("#kv-on").onchange = (e) => set({ on: e.target.checked });
  $("#kv-clear").onclick = async () => {
    if (!confirm(`${pc} PC'sindeki sohbet önbelleği silinsin mi? (${gb(k.bytes)} GB; sohbetler silinmez, yalnızca bir sonraki cevapta baştan okunurlar)`)) return;
    try { await post(mach(pc), "/api/llm/kv/clear", {}); } catch (e) { toast("Sohbet önbelleği", e.message, "error"); }
    llmLoadKv();
  };
}

async function llmLoadRequests(force) {
  const list = $("#rq-list");
  if (!list || (!force && Date.now() - (L.reqAt || 0) < 4000)) return;
  L.reqAt = Date.now();
  let r;
  try { r = await api(mach(L.reqPc), "/api/llm/requests?limit=150", { timeout: 8000 }); }
  catch (e) { list.innerHTML = `<div class="empty">${esc(e.status === 404 ? `${L.reqPc}'deki ikiz bu özelliği bilmiyor (güncelle)` : e.message)}</div>`; return; }
  const live = LV.data[L.reqPc];
  $("#rq-log").checked = !!r.log;
  $("#rq-log").disabled = !live?.running;
  $("#rq-info").textContent = `${live?.running ? "" : "çalışan model yok · "}${r.count} kayıt · ${(r.bytes / 1048576).toFixed(1)} MB (en fazla ${r.max_files} istek / ${r.max_mb} MB, eskiler silinir)`;
  const html = r.items.length ? r.items.map((x) => `<a class="crow rq ${L.reqSel === x.id ? "sel" : ""}" data-id="${esc(x.id)}">
      <div class="row"><span class="chip">${esc(x.client)}</span><span class="small faint">${new Date(x.t * 1000).toLocaleTimeString("tr-TR")}</span><span class="spacer"></span>
        <span class="small ${x.status === 200 ? "faint" : "errtxt"}">${x.status === 200 ? "" : x.status}</span></div>
      <div class="small">${ktok(x.prompt_n)}${x.cache_n ? `+${ktok(x.cache_n)}` : ""} → ${ktok(x.predicted_n)} token · ${x.tools} araç · ${x.messages} mesaj</div>
      <div class="small faint rq-reply">${esc(x.tool_calls?.length ? `araç: ${x.tool_calls.join(", ")}` : x.reply || "")}</div></a>`).join("")
    : `<div class="empty">${r.log ? "Henüz istek yok. Bir sohbet uygulamasından modele yaz." : "Kayıt kapalı. Üstten \"istekleri kaydet\"i aç ya da modeli başlatırken seç."}</div>`;
  if (list.dataset.h === html) return;
  list.dataset.h = html;
  list.innerHTML = html;
  $$(".crow.rq", list).forEach((a) => (a.onclick = () => llmShowRequest(a.dataset.id)));
}

const approxTok = (s) => Math.round((s || "").length / 3.6);
function llmMsgHtml(m) {
  const c = typeof m.content === "string" ? m.content : Array.isArray(m.content) ? m.content.map((x) => x.text || `[${x.type}]`).join("\n") : m.content == null ? "" : JSON.stringify(m.content);
  const calls = (m.tool_calls || []).map((t) => `<div class="mono small rq-call">→ ${esc(t.function?.name || t.name || "")}(${esc(typeof t.function?.arguments === "string" ? t.function.arguments : JSON.stringify(t.function?.arguments || t.arguments || {}))})</div>`).join("");
  const long = c.length > 1500;
  const role = { user: "kullanıcı", assistant: "model", tool: "araç sonucu" }[m.role] || m.role;
  return `<div class="rq-msg rq-${esc(m.role)}"><div class="small faint">${esc(role)}${m.name ? ` · ${esc(m.name)}` : ""}${m.tool_call_id ? ` · ${esc(m.tool_call_id)}` : ""} · ~${approxTok(c)} token</div>
    ${m.reasoning_content ? `<details><summary class="small faint">düşünme</summary><pre>${esc(m.reasoning_content)}</pre></details>` : ""}
    ${long ? `<details><summary><pre class="rq-pre">${esc(c.slice(0, 400))}…</pre></summary><pre>${esc(c)}</pre></details>` : c ? `<pre>${esc(c)}</pre>` : ""}${calls}</div>`;
}

async function llmShowRequest(id) {
  L.reqSel = id;
  $$(".crow.rq").forEach((a) => a.classList.toggle("sel", a.dataset.id === id));
  const box = $("#rq-detail");
  let e;
  try { e = await api(mach(L.reqPc), `/api/llm/requests/${encodeURIComponent(id)}`); } catch (err) { box.innerHTML = `<div class="empty">${esc(err.message)}</div>`; return; }
  const st = e.stats || {}, res = e.response || {};
  const toolsTok = approxTok(JSON.stringify(e.tools || []));
  box.innerHTML = `<div class="row"><b>${esc(e.client)}</b><span class="faint small">${new Date(e.t * 1000).toLocaleString("tr-TR")} · ${esc(e.model || "")} · /v1/${esc(e.path)}</span></div>
    <div class="row small llm-rq-stats">
      <span>prompt: <b>${ktok(st.prompt_n)}</b>${st.cache_n ? ` + ${ktok(st.cache_n)} önbellekten` : ""} token · ${tps(st.pp_tps)} t/s</span>
      <span>cevap: <b>${ktok(st.predicted_n)}</b> token · ${tps(st.tg_tps)} t/s</span><span>süre: ${(st.ms / 1000).toFixed(1)} sn</span>
      ${res.finish ? `<span>bitiş: ${esc(res.finish)}</span>` : ""}</div>
    <details ${e.system?.length < 4000 ? "open" : ""}><summary><b>Sistem talimatı</b> <span class="faint small">${(e.system || "").length} karakter · ~${approxTok(e.system)} token</span></summary><pre>${esc(e.system || "(yok)")}</pre></details>
    <details><summary><b>Araçlar (${(e.tools || []).length})</b> <span class="faint small">~${toolsTok} token</span> <span class="small">${esc((e.tools || []).map((t) => t.name).join(", "))}</span></summary>
      ${(e.tools || []).map((t) => `<details class="rq-tool"><summary class="mono">${esc(t.name)} <span class="faint">${esc((t.description || "").slice(0, 140))}</span></summary><pre>${esc(t.description || "")}\n\n${esc(JSON.stringify(t.parameters || {}, null, 2))}</pre></details>`).join("")}</details>
    <h3>Mesajlar (${(e.messages || []).length})</h3>
    ${(e.messages || []).map(llmMsgHtml).join("")}
    <h3>Cevap</h3>
    ${llmMsgHtml({ role: "assistant", content: res.content, reasoning_content: res.reasoning, tool_calls: (res.tool_calls || []).map((t) => ({ function: t })) })}
    <details><summary class="small faint">Diğer parametreler</summary><pre>${esc(JSON.stringify(e.params || {}, null, 2))}</pre></details>`;
}
