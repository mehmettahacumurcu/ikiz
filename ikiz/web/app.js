"use strict";

/* ---------- helpers ---------- */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const fmtBytes = (b, d = 1) => {
  if (b == null) return "–";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(i < 2 ? 0 : d)} ${u[i]}`;
};
const fmtDur = (s) => {
  s = Math.max(0, Math.floor(s));
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d}g ${h}sa` : h ? `${h}sa ${m}dk` : m ? `${m}dk` : `${s}sn`;
};
const ago = (ts) => (ts ? fmtDur(Date.now() / 1000 - ts) + " önce" : "");
const pct = (v) => (v == null ? "–" : Math.round(v));
const barCls = (v, warn = 75, crit = 90) => (v >= crit ? "crit" : v >= warn ? "hot" : "");
const bar = (v, warn, crit) => `<div class="bar ${barCls(v, warn, crit)}"><i style="width:${Math.min(100, v || 0)}%"></i></div>`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const S = {
  token: null, machines: [], status: {}, online: {}, claude: {}, events: [], seen: {},
  deskflow: {}, audio: {}, llm: {}, models: {}, transfers: {}, files: {}, setup: null,
  term: {}, termOn: null, view: "genel", unread: 0, access: {}, runsList: {},
};
// machines are always looked up by name at call time: their base URL changes when DHCP moves a PC
const mach = (name) => S.machines.find((m) => m.name === name);
const PC_CLS = ["pc-a", "pc-b", "pc-c", "pc-d"];

async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); } catch {
    const t = document.createElement("textarea");
    t.value = text; document.body.append(t); t.select(); document.execCommand("copy"); t.remove();
  }
  if (btn) { const old = btn.textContent; btn.textContent = "Kopyalandı"; setTimeout(() => (btn.textContent = old), 1500); }
}

async function api(m, path, opts = {}) {
  const headers = { Authorization: `Bearer ${S.token}`, ...(opts.headers || {}) };
  let body = opts.body;
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opts.json); }
  let res;
  // opts.timeout (ms): a PC whose address just changed must not hang a poll for the TCP timeout
  const signal = opts.timeout && window.AbortSignal?.timeout ? AbortSignal.timeout(opts.timeout) : undefined;
  try { res = await fetch(m.base + path, { method: opts.method || (body ? "POST" : "GET"), headers, body, signal }); }
  catch { throw new TypeError(`${m.name || "Ajan"}'a ulaşılamıyor`); }
  const data = await res.json().catch(() => null);
  if (!res.ok) { const e = new Error(data?.error || res.statusText); e.status = res.status; throw e; }
  return data;
}
const post = (m, path, json = {}) => api(m, path, { method: "POST", json });
const other = (m) => S.machines.filter((x) => x !== m);
const badge = (m) => `<span class="badge ${m.cls}">${esc(m.name)}</span>`;

function every(ms, fn) {
  const run = async () => { try { await fn(); } catch (e) { console.warn(e); } setTimeout(run, ms); };
  run();
}

/* ---------- toasts & notifications ---------- */
function toast(title, body = "", level = "info", m = null) {
  const el = document.createElement("div");
  el.className = `toast ${level}`;
  el.innerHTML = `<div class="row">${m ? badge(m) : ""}<b>${esc(title)}</b></div>${body ? `<div class="b">${esc(body)}</div>` : ""}`;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), level === "error" ? 9000 : 5000);
}
const canNotify = () => "Notification" in window && window.isSecureContext;
function desktopNotify(title, body) {
  if (canNotify() && Notification.permission === "granted" && document.hidden) new Notification(title, { body, icon: $("link[rel=icon]").href });
}
function renderNotifBtn() {
  const b = $("#notif-btn");
  if (!canNotify()) { b.textContent = "🔔 Masaüstü bildirimi bu adreste yok"; b.disabled = true; b.title = "Tarayıcılar http://<ip> adresinde bildirime izin vermez; panelin kendi bildirimleri çalışır. localhost'tan açınca olur."; return; }
  b.textContent = Notification.permission === "granted" ? "🔔 Bildirimler açık" : "🔔 Bildirimleri aç";
  b.disabled = Notification.permission === "granted";
}
$("#notif-btn").onclick = async () => { await Notification.requestPermission(); renderNotifBtn(); };

/* ---------- boot ---------- */
function askToken() {
  return new Promise((resolve) => {
    const d = $("#token-dialog");
    d.showModal();
    d.onclose = () => resolve($("#token-input").value.trim());
  });
}

async function boot() {
  S.token = localStorage.getItem("ikiz-token");
  let peers;
  for (let attempt = 0; attempt < 4 && !peers; attempt++) {
    if (!S.token) {
      try { S.token = (await (await fetch("/api/local-token")).json()).token; } catch { /* not local */ }
    }
    if (!S.token) S.token = await askToken();
    try { peers = await api({ base: "" }, "/api/peers"); } catch (e) {
      if (e.status === 401) { S.token = null; localStorage.removeItem("ikiz-token"); continue; }
      throw e;
    }
  }
  localStorage.setItem("ikiz-token", S.token);
  peers.sort((a, b) => a.name.localeCompare(b.name, "tr", { numeric: true }));
  S.machines = peers.map((p, i) => ({ ...p, base: baseOf(p), cls: PC_CLS[i % PC_CLS.length] }));
  S.machines.forEach((m) => (S.term[m.name] = { lines: [], hist: [], hi: 0, cwd: "" }));
  S.termOn = (S.machines.find((m) => m.self) || S.machines[0]).name;

  renderNotifBtn();
  window.addEventListener("hashchange", () => go(location.hash.slice(1)));
  go(location.hash.slice(1) || "genel");

  every(2000, pollStatus);
  every(3000, pollEvents);
  every(5000, pollClaude);
  every(3000, pollView);
  every(5000, pollProjects);
  every(10000, refreshPeers);
}

// a peer whose address isn't known yet must never fall back to this page's own origin
const baseOf = (p) => (p.self ? location.origin : p.url || "http://0.0.0.0:9");

async function refreshPeers() {
  const peers = await api({ base: "" }, "/api/peers");
  if (peers.some((p) => !S.machines.find((m) => m.name === p.name))) return location.reload();
  for (const p of peers) {
    const m = S.machines.find((x) => x.name === p.name);
    if (m.url !== p.url) { m.url = p.url; m.base = baseOf(p); renderPills(); }
  }
}

/* ---------- polling ---------- */
async function eachMachine(fn) {
  await Promise.all(S.machines.map(async (m) => {
    try { await fn(m); } catch (e) { if (e instanceof TypeError) S.online[m.name] = false; }
  }));
}

async function pollStatus() {
  await eachMachine(async (m) => {
    try { S.status[m.name] = await api(m, "/api/status"); S.online[m.name] = true; }
    catch (e) { S.online[m.name] = false; throw e; }
  });
  renderPills();
  if (S.view === "genel") renderGenel();
}

async function pollEvents() {
  await eachMachine(async (m) => {
    const since = S.seen[m.name];
    const r = await api(m, `/api/events?since=${since ?? 0}`);
    if (since != null && r.seq < since) { S.seen[m.name] = 0; return; } // agent restarted
    for (const ev of r.events) {
      ev.m = m;
      S.events.push(ev);
      if (since != null) {
        toast(ev.title, ev.body, ev.level, m);
        desktopNotify(`${m.name}: ${ev.title}`, ev.body);
        if (S.view !== "bildirimler") S.unread++;
      }
    }
    S.seen[m.name] = r.seq;
  });
  await renderPairs();
  S.events = S.events.slice(-400);
  $("#event-count").textContent = S.unread || "";
  if (S.view === "bildirimler") renderEvents();
}

async function renderPairs() {
  const self = S.machines.find((m) => m.self);
  const pending = await api(self, "/api/pairs").catch(() => []);
  $("#pair-banner").innerHTML = pending.map((p) => `<div class="pair">
    <span><b>${esc(p.name)}</b> (${esc(p.ip)}) bu PC'yle eşleşmek istiyor. Onaylarsan o PC token'ı alır ve evdeki PC'leri tam kontrol edebilir.</span>
    <span class="spacer"></span><button class="primary" data-pair="${esc(p.id)}" data-d="approve">Onayla</button>
    <button class="danger" data-pair="${esc(p.id)}" data-d="reject">Reddet</button></div>`).join("");
  $$("[data-pair]").forEach((b) => (b.onclick = async () => {
    await post(self, `/api/pairs/${b.dataset.pair}/${b.dataset.d}`);
    toast(b.dataset.d === "approve" ? "Eşleştirme onaylandı" : "Eşleştirme reddedildi", "", b.dataset.d === "approve" ? "success" : "warn", self);
    renderPairs();
  }));
}

async function pollClaude() {
  const recent = S.view === "claude" ? 12 : 0;
  await eachMachine(async (m) => {
    const tasks = [api(m, `/api/claude?recent=${recent}`).then((c) => (S.claude[m.name] = c))];
    // older agents lack these endpoints: a 404 must not hide the sessions above
    if (S.view !== "projeler") tasks.push(api(m, "/api/claude/runs").then((r) => (S.runsList[m.name] = r), () => {}));
    if (S.view === "claude") tasks.push(api(m, "/api/access").then((a) => (S.access[m.name] = { ...a, saveErr: S.access[m.name]?.saveErr }),
      (e) => { if (!(e instanceof TypeError)) S.access[m.name] = { error: e.status === 404 ? "bu sürümde yok, ikiz'i güncelle" : e.message }; }));
    await Promise.all(tasks);
  });
  const busy = Object.values(S.claude).flatMap((c) => c.live).filter((s) => s.status === "busy").length;
  $("#claude-count").textContent = busy || "";
  pjBadge();
  if (S.view === "claude") renderClaude();
  if (S.view === "genel") renderGenel();
}

async function pollView() {
  const v = S.view;
  if (v === "klavye") { await eachMachine(async (m) => (S.deskflow[m.name] = await api(m, "/api/deskflow"))); renderKlavye(); }
  if (v === "ses") { await eachMachine(async (m) => (S.audio[m.name] = await api(m, "/api/audio"))); renderSes(); }
  if (v === "llm") { await eachMachine(async (m) => (S.llm[m.name] = await api(m, "/api/llm"))); updateLlm(); }
  if (v === "dosyalar") { await eachMachine(async (m) => (S.transfers[m.name] = await api(m, "/api/files/transfers"))); renderTransfers(); }
  if (v === "kurulum") await refreshSetupUrl();
}

/* ---------- routing ---------- */
const VIEWS = {
  genel: ["Genel bakış", renderGenel], projeler: ["Projeler", mountProjeler], claude: ["Claude oturumları", renderClaude],
  dosyalar: ["Dosyalar", mountFiles], terminal: ["Terminal", mountTerminal],
  klavye: ["Klavye / Mouse (Deskflow)", renderKlavye], ses: ["Ses paylaşımı", renderSes],
  llm: ["LLM", mountLlm], bildirimler: ["Bildirimler", renderEvents], kurulum: ["Kurulum", mountSetup],
};
// views kept in the code but switched off for now (their menu link is hidden in index.html too)
const HIDDEN_VIEWS = new Set(["projeler"]);
// hash = view[/arg...], e.g. #projeler/PC2/D%3A%5Coyun/<session id>
function go(hash) {
  const parts = String(hash || "").split("/").map((x) => { try { return decodeURIComponent(x); } catch { return x; } });
  let view = parts.shift();
  if (!VIEWS[view] || HIDDEN_VIEWS.has(view)) view = "genel";
  if (view === "projeler" && S.view === "projeler" && $("#view .pj")) return pjRoute(parts);
  S.view = view;
  $$("#menu a").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
  $("#view-title").textContent = VIEWS[view][0];
  $("#view").innerHTML = "";
  $("#view").className = "";
  if (view === "bildirimler") { S.unread = 0; $("#event-count").textContent = ""; }
  VIEWS[view][1](parts);
  pollView();
  if (view === "claude") pollClaude();
}

function renderPills() {
  $("#machine-pills").innerHTML = S.machines.map((m) => {
    const on = S.online[m.name];
    return `<div class="pill ${m.cls}"><span class="dot ${on ? "on" : on === false ? "off" : ""}"></span><b>${esc(m.name)}</b>
      <small>${m.url ? esc(m.url.replace(/^https?:\/\//, "").replace(/:\d+$/, "")) : "aranıyor…"}</small></div>`;
  }).join("");
}

/* ---------- genel ---------- */
function offlineCard(m) {
  return `<div class="card ${m.cls}"><div class="pc-head"><span class="tag">${esc(m.name)}</span><span class="sub">${esc(m.url)}</span></div>
    <div class="empty">${!m.url ? "Bu PC ağda aranıyor. ikiz o PC'de kurulup çalışınca kendiliğinden bağlanır."
      : S.online[m.name] === false ? "Ajana ulaşılamıyor. PC kapalı olabilir ya da ikiz çalışmıyor." : "Bağlanıyor…"}</div></div>`;
}

function renderGenel() {
  $("#view").innerHTML = `<div class="grid2">${S.machines.map((m) => {
    const s = S.status[m.name];
    if (!s || !S.online[m.name]) return offlineCard(m);
    const g = s.gpus[0];
    const live = S.claude[m.name]?.live || [];
    const busy = live.filter((x) => x.status === "busy").length;
    return `<div class="card ${m.cls}">
      <div class="pc-head"><span class="tag">${esc(m.name)}</span><span class="sub">${esc(s.host)} · ${esc(s.ip)}</span>
        <span class="right">açık: ${fmtDur(s.uptime)}<br>${esc(s.os)}</span></div>
      <div class="grid3">
        <div class="metric"><div class="k">CPU</div><div class="v">${pct(s.cpu_pct)}<small>%</small></div>${bar(s.cpu_pct)}<div class="s">${esc(s.cpu)}</div></div>
        <div class="metric"><div class="k">RAM</div><div class="v">${fmtBytes(s.ram_used)}<small>/ ${fmtBytes(s.ram_total, 0)}</small></div>${bar(s.ram_pct, 80, 92)}<div class="s">%${pct(s.ram_pct)}</div></div>
        ${g ? `<div class="metric"><div class="k">GPU</div><div class="v">${pct(g.util)}<small>%</small></div>${bar(g.util, 101, 101)}<div class="s">${esc(g.name)}</div></div>
        <div class="metric"><div class="k">VRAM</div><div class="v">${(g.mem_used / 1024).toFixed(1)}<small>/ ${(g.mem_total / 1024).toFixed(0)} GB</small></div>${bar((g.mem_used / g.mem_total) * 100, 85, 95)}<div class="s">%${pct((g.mem_used / g.mem_total) * 100)}</div></div>
        <div class="metric"><div class="k">GPU sıcaklık</div><div class="v">${pct(g.temp)}<small>°C</small></div>${bar(g.temp, 75, 83)}<div class="s">${pct(g.power)} W / ${pct(g.power_limit)} W · fan %${pct(g.fan)}</div></div>` : ""}
        <div class="metric"><div class="k">Ağ</div><div class="v" style="font-size:16px">↓ ${fmtBytes(s.net_rx)}/s</div><div class="s">↑ ${fmtBytes(s.net_tx)}/s</div></div>
        <div class="metric"><div class="k">Claude</div><div class="v">${live.length}<small>oturum</small></div><div class="s">${busy ? `${busy} tanesi çalışıyor` : "hepsi beklemede"}</div></div>
      </div>
      <div class="cores">${(s.per_cpu || []).map((c) => `<i style="height:${Math.max(2, c)}%"></i>`).join("")}</div>
      <h3>Diskler</h3>
      ${s.disks.map((d) => `<div class="disk"><b>${esc(d.mount.replace(/\\$/, ""))}</b>${bar(d.pct, 85, 95)}<span class="faint">${fmtBytes(d.free)} boş / ${fmtBytes(d.total, 0)}</span></div>`).join("")}
      <h3>En çok CPU kullananlar</h3>
      <table><tr><th>İşlem</th><th class="num">CPU</th><th class="num">RAM</th></tr>
      ${(s.procs || []).map((p) => `<tr><td>${esc(p.name)} <span class="faint">${p.pid}</span></td><td class="num">${p.cpu.toFixed(1)}%</td><td class="num">${fmtBytes(p.mem)}</td></tr>`).join("")}</table>
    </div>`;
  }).join("")}</div>`;
}

/* ---------- claude ---------- */
const stateLabel = { busy: "çalışıyor", idle: "bekliyor" };
function sessionRow(s, m) {
  const st = s.status || (s.live ? "other" : "");
  const cls = st === "busy" || st === "idle" ? st : "other";
  const open = s.url ? `<a href="${esc(s.url)}" target="_blank" rel="noopener"><button class="sm">claude.ai'da aç ↗</button></a>`
    : s.live ? `<span class="faint" title="Bu oturumda Remote Control kapalı">RC kapalı</span>` : "";
  return `<div class="session ${m.cls}">
    <span>${s.live ? `<span class="state ${cls}">${esc(stateLabel[st] || st)}</span>` : badge(m)}</span>
    <span class="row"><span class="title">${esc(s.name || "İsimsiz oturum")}</span>${s.live ? badge(m) : ""}
      ${s.pr ? `<a href="${esc(s.pr)}" target="_blank" rel="noopener" class="faint">PR ↗</a>` : ""}</span>
    <span class="row">${open}</span>
    <div class="meta">${esc(s.cwd || "")} · ${ago(s.since)}</div>
    ${s.last_reply ? `<div class="reply">${esc(s.last_reply)}</div>` : ""}
  </div>`;
}

function renderClaude() {
  const live = [], recent = [];
  for (const m of S.machines) {
    for (const s of S.claude[m.name]?.live || []) live.push([s, m]);
    for (const s of S.claude[m.name]?.recent || []) recent.push([s, m]);
  }
  const order = { busy: 0, idle: 1 };
  live.sort((a, b) => (order[a[0].status] ?? 2) - (order[b[0].status] ?? 2) || b[0].since - a[0].since);
  recent.sort((a, b) => b[0].since - a[0].since);
  const accRows = S.machines.map((m) => {
    const regs = S.claude[m.name]?.mcp;
    const old = (regs || []).filter((r) => /^ikiz-/.test(r));
    const mcp = regs == null ? `<span class="faint">MCP: bilinmiyor</span>`
      : regs.includes("ikiz") ? `<span style="color:var(--ok)">✓ MCP: ikiz</span>`
      : `<span style="color:var(--warn)">MCP: ikiz kayıtlı değil</span> <a href="#kurulum">kur →</a>`;
    const a = S.access[m.name];
    const sw = S.online[m.name] === false ? `<span class="faint">PC'ye ulaşılamıyor</span>`
      : !a ? `<span class="faint">…</span>`
      : a.error ? `<span style="color:var(--warn)">${esc(a.error)}</span>`
      : `<label class="switch"><input type="checkbox" data-acc="${esc(m.name)}" ${a.models_allowed ? "checked" : ""} ${a.busy ? "disabled" : ""}><i></i>Modeller bu PC'yi kullanabilsin</label>`;
    return `<div class="acc-row">${badge(m)}${sw}<span class="spacer"></span>${mcp}
      ${old.length ? `<span class="faint" title="Eski kurulumdan kalan kayıtlar; kur.ps1 yeniden çalışınca silinir">eski kayıt: ${esc(old.join(", "))}</span>` : ""}
      ${a?.saveErr ? `<div class="inline-err" style="flex-basis:100%">${esc(a.saveErr)}</div>` : ""}</div>`;
  }).join("");
  $("#view").innerHTML = `
    <div class="grid2" style="margin-bottom:16px">
      <div class="card"><h2>Ajan erişimi</h2>
        <p class="muted" style="margin-top:0">Claude oturumları tek <code>ikiz</code> MCP sunucusuyla evdeki bütün PC'lere ulaşır: komut çalıştırır, dosya okuyup yazar, dosya gönderir, başka PC'de Claude çalıştırır. Kapalı olan PC'ye modeller dokunamaz.</p>${accRows}</div>
      <div class="card"><h2>Remote Control</h2>
        <p class="muted" style="margin-top:0">"claude.ai'da aç" bağlantısı, oturumu telefondan ya da başka bir PC'nin tarayıcısından sürdürmeni sağlar. Bağlantı çıkmayan oturumlarda Remote Control kapalıdır. Claude uygulamasında Ayarlar → Claude Code → <i>Connect new sessions to Remote Control</i> açık olursa yeni oturumlar otomatik bağlanır.</p></div>
    </div>
    <div class="card"><h2>Açık oturumlar <span class="faint">${live.length}</span></h2>
      ${live.length ? live.map(([s, m]) => sessionRow(s, m)).join("") : `<div class="empty">Şu an açık Claude oturumu yok</div>`}</div>
    <div class="card" style="margin-top:16px"><h2>Son oturumlar</h2>
      ${recent.length ? recent.slice(0, 16).map(([s, m]) => sessionRow(s, m)).join("") : `<div class="empty">Yükleniyor…</div>`}</div>`;
  $$("[data-acc]").forEach((cb) => (cb.onchange = async () => {
    const name = cb.dataset.acc, want = cb.checked;
    S.access[name] = { ...S.access[name], busy: true, saveErr: null };
    renderClaude();
    try { S.access[name] = await post(mach(name), "/api/access", { models_allowed: want }); }
    catch (e) { S.access[name] = { ...S.access[name], busy: false, saveErr: `Kaydedilemedi: ${e.message}` }; }
    if (S.view === "claude") renderClaude();
  }));
}

/* ---------- files ---------- */
function mountFiles() {
  $("#view").innerHTML = `<div class="grid2">${S.machines.map((m, i) => `
    <div class="card ${m.cls} fpane" data-i="${i}">
      <div class="pc-head" style="margin-bottom:8px"><span class="tag">${esc(m.name)}</span><span class="sub fstatus"></span></div>
      <div class="roots"></div>
      <div class="path"><button class="sm up" title="Üst klasör">↑</button><input class="pin" spellcheck="false"><button class="sm refresh">Yenile</button></div>
      <div class="flist"><div class="empty">Yükleniyor…</div></div>
      <div class="faint" style="font-size:12px;margin-top:6px">Dosyaları bu alana sürükle = bu PC'ye yükle · satırı diğer panele sürükle = o PC'ye gönder</div>
    </div>`).join("")}</div>
    <div class="card" style="margin-top:16px"><h2>Aktarımlar</h2><div id="transfers"><div class="empty">Henüz aktarım yok</div></div></div>`;
  S.machines.forEach((m, i) => {
    const pane = $(`.fpane[data-i="${i}"]`);
    const st = S.files[m.name] || (S.files[m.name] = { path: "" });
    api(m, "/api/files/roots").then((roots) => {
      $(".roots", pane).innerHTML = roots.map((r) => `<button class="sm" data-p="${esc(r.path)}">${esc(r.label)}</button>`).join("");
      $$(".roots button", pane).forEach((b) => (b.onclick = () => openDir(m, pane, b.dataset.p)));
    }).catch(() => {});
    $(".up", pane).onclick = () => st.parent && openDir(m, pane, st.parent);
    $(".refresh", pane).onclick = () => openDir(m, pane, st.path);
    $(".pin", pane).onkeydown = (e) => e.key === "Enter" && openDir(m, pane, e.target.value);
    wireDrop(m, pane);
    openDir(m, pane, st.path);
    if (S.filesFocus === m.name) { S.filesFocus = null; pane.scrollIntoView({ block: "start" }); }
  });
}

async function openDir(m, pane, path) {
  const st = S.files[m.name];
  const list = $(".flist", pane);
  try {
    const r = await api(m, `/api/files/list?path=${encodeURIComponent(path || "")}`);
    Object.assign(st, { path: r.path, parent: r.parent });
    $(".pin", pane).value = r.path;
    const others = other(m);
    list.innerHTML = r.entries.length ? r.entries.map((e, idx) => `
      <div class="frow ${e.dir ? "dir" : ""}" draggable="true" data-idx="${idx}">
        <span>${e.dir ? "📁" : "📄"}</span><span class="n" title="${esc(e.name)}">${esc(e.name)}</span>
        <span class="sz">${e.dir ? "" : fmtBytes(e.size)}</span>
        <span class="acts">
          ${e.dir ? "" : `<a href="${m.base}/api/files/download?path=${encodeURIComponent(r.path + "\\" + e.name)}&token=${encodeURIComponent(S.token)}"><button class="sm">İndir</button></a>`}
          ${others.map((o) => `<button class="sm send" data-to="${esc(o.name)}">→ ${esc(o.name)}</button>`).join("")}
        </span></div>`).join("") : `<div class="empty">Klasör boş</div>`;
    $$(".frow", list).forEach((row) => {
      const e = r.entries[row.dataset.idx];
      const full = r.path.replace(/\\$/, "") + "\\" + e.name;
      if (e.dir) $(".n", row).onclick = () => openDir(m, pane, full);
      $$(".send", row).forEach((b) => (b.onclick = () => sendItem(m, full, b.dataset.to, null)));
      row.ondragstart = (ev) => ev.dataTransfer.setData("application/x-ikiz", JSON.stringify({ from: m.name, path: full }));
    });
  } catch (e) {
    list.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

async function sendItem(m, path, toName, destDir) {
  try {
    const t = await post(m, "/api/files/send", { path, peer: toName, dest_dir: destDir });
    toast(`${t.name} → ${toName}`, `${t.files} dosya, ${fmtBytes(t.total)} gönderiliyor`, "info", m);
    pollView();
  } catch (e) { toast("Gönderilemedi", e.message, "error", m); }
}

function wireDrop(m, pane) {
  const list = $(".flist", pane);
  list.ondragover = (e) => { e.preventDefault(); list.classList.add("drop"); };
  list.ondragleave = () => list.classList.remove("drop");
  list.ondrop = async (e) => {
    e.preventDefault();
    list.classList.remove("drop");
    const dest = S.files[m.name].path;
    const internal = e.dataTransfer.getData("application/x-ikiz");
    if (internal) {
      const { from, path } = JSON.parse(internal);
      if (from !== m.name) await sendItem(S.machines.find((x) => x.name === from), path, m.name, dest);
      return;
    }
    for (const f of e.dataTransfer.files) await upload(m, pane, f, dest);
    openDir(m, pane, dest);
  };
}

function upload(m, pane, file, dir) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    const status = $(".fstatus", pane);
    xhr.open("PUT", `${m.base}/api/files/upload?path=${encodeURIComponent(dir.replace(/\\$/, "") + "\\" + file.name)}`);
    xhr.setRequestHeader("Authorization", `Bearer ${S.token}`);
    xhr.upload.onprogress = (e) => (status.textContent = `${file.name} yükleniyor %${Math.round((e.loaded / e.total) * 100)}`);
    xhr.onloadend = () => {
      status.textContent = xhr.status === 200 ? `${file.name} yüklendi` : `${file.name} yüklenemedi (${xhr.status})`;
      resolve();
    };
    xhr.send(file);
  });
}

function renderTransfers() {
  const box = $("#transfers");
  if (!box) return;
  const rows = S.machines.flatMap((m) => (S.transfers[m.name] || []).map((t) => [t, m])).sort((a, b) => b[0].started - a[0].started);
  if (!rows.length) return;
  box.innerHTML = rows.map(([t, m]) => {
    const p = t.total ? (t.sent / t.total) * 100 : 100;
    return `<div class="transfer ${m.cls}"><span>${badge(m)} → <b>${esc(t.to)}</b> · ${esc(t.name)} <span class="faint">${t.done_files}/${t.files} dosya · ${fmtBytes(t.sent)} / ${fmtBytes(t.total)}</span>
      ${t.error ? `<div style="color:var(--err)">${esc(t.error)}</div>` : ""}</span>
      ${bar(p, 101, 101)}<span class="${t.state === "done" ? "" : "faint"}">${t.state === "done" ? "✓ bitti" : t.state === "error" ? "hata" : `%${Math.round(p)}`}</span></div>`;
  }).join("");
}

/* ---------- terminal ---------- */
function mountTerminal() {
  $("#view").innerHTML = `
    <div class="row" style="margin-bottom:10px" id="term-tabs"></div>
    <div class="term" id="term-out"></div>
    <div class="term-input">
      <input id="term-cwd" class="mono" style="flex:0 0 260px" placeholder="klasör (boşsa kullanıcı klasörü)" spellcheck="false">
      <input id="term-cmd" placeholder="PowerShell komutu yaz, Enter'a bas (cd de çalışır)" spellcheck="false" autocomplete="off">
      <button class="primary" id="term-run">Çalıştır</button>
    </div>`;
  const draw = () => {
    const m = S.machines.find((x) => x.name === S.termOn);
    const t = S.term[m.name];
    $("#term-tabs").innerHTML = S.machines.map((x) => `<button class="${x.name === m.name ? "primary " : ""}${x.cls}" data-n="${esc(x.name)}">${esc(x.name)}</button>`).join("");
    $$("#term-tabs button").forEach((b) => (b.onclick = () => { S.termOn = b.dataset.n; draw(); }));
    $("#view").className = m.cls;
    $("#term-out").innerHTML = t.lines.join("") || `<div class="info">${esc(m.name)} üzerinde PowerShell. Her komut ayrı çalışır; klasör alttaki sol kutuda tutulur.</div>`;
    $("#term-out").scrollTop = 1e9;
    $("#term-cwd").value = t.cwd;
    $("#term-cmd").focus();
  };
  const run = async () => {
    const m = S.machines.find((x) => x.name === S.termOn);
    const t = S.term[m.name];
    const cmd = $("#term-cmd").value.trim();
    if (!cmd) return;
    t.cwd = $("#term-cwd").value.trim();
    t.hist.push(cmd); t.hi = t.hist.length;
    $("#term-cmd").value = "";
    const cd = cmd.match(/^(cd|Set-Location)\s+(.+)$/i);
    const real = cd ? `Set-Location ${cd[2]}; (Get-Location).Path` : cmd;
    t.lines.push(`<div class="cmd">${esc(t.cwd || "~")}&gt; ${esc(cmd)}</div>`);
    const idx = t.lines.push(`<pre class="info">çalışıyor…</pre>`) - 1;
    draw();
    try {
      const r = await post(m, "/api/run", { command: real, cwd: t.cwd || null, timeout: 300 });
      if (cd && r.exit_code === 0) t.cwd = r.stdout.trim();
      t.lines[idx] = (r.stdout ? `<pre>${esc(r.stdout.replace(/\s+$/, ""))}</pre>` : "")
        + (r.stderr ? `<pre class="err">${esc(r.stderr.replace(/\s+$/, ""))}</pre>` : "")
        + `<pre class="info">çıkış ${r.exit_code}${r.timed_out ? " (zaman aşımı)" : ""} · ${r.seconds} sn</pre>`;
    } catch (e) { t.lines[idx] = `<pre class="err">${esc(e.message)}</pre>`; }
    if (S.view === "terminal") draw();
  };
  $("#term-run").onclick = run;
  $("#term-cmd").onkeydown = (e) => {
    const t = S.term[S.termOn];
    if (e.key === "Enter") run();
    else if (e.key === "ArrowUp" && t.hi > 0) { t.hi--; e.target.value = t.hist[t.hi]; e.preventDefault(); }
    else if (e.key === "ArrowDown") { t.hi = Math.min(t.hist.length, t.hi + 1); e.target.value = t.hist[t.hi] || ""; }
  };
  draw();
}

/* ---------- deskflow ---------- */
function renderKlavye() {
  const ready = S.machines.filter((m) => S.online[m.name] && S.deskflow[m.name]?.installed);
  const allLinked = ready.length > 1 && ready.every((m) => S.deskflow[m.name].connected_to.length);
  $("#view").innerHTML = `<div class="row" style="margin-bottom:14px">
      <button class="primary" id="df-connect" ${ready.length < 2 || S.dfBusy ? "disabled" : ""}>${S.dfBusy ? "Bağlanıyor…" : allLinked ? "Yeniden bağlan" : "Bağlan"}</button>
      <span class="faint">Önce sunucu PC'yi, sonra istemcileri başlatır.</span></div>
    <div class="grid2">${S.machines.map((m) => {
    const d = S.deskflow[m.name];
    if (!S.online[m.name]) return offlineCard(m);
    if (!d) return `<div class="card ${m.cls}"><div class="empty">Yükleniyor…</div></div>`;
    const mode = d.role || d.mode;
    const role = mode === "server" ? "Sunucu (klavye/mouse bu PC'de)" : mode === "client" ? `İstemci → ${esc(d.remote_host || "")}` : "–";
    const state = d.connected_to.length ? ["idle", "bağlı"] : d.core ? ["busy", "çalışıyor, bağlantı bekleniyor"]
      : d.gui ? ["busy", "açık ama bağlantı başlamadı"] : ["other", "kapalı"];
    return `<div class="card ${m.cls}">
      <div class="pc-head"><span class="tag">${esc(m.name)}</span>
        <span class="state ${state[0]}">${state[1]}</span></div>
      <div class="kv"><span>Kurulu</span><span>${d.installed ? "evet" : "hayır"}</span>
        <span>Rol</span><span>${role}</span>
        <span>Bağlı olduğu</span><span class="mono">${esc(d.connected_to.join(", ") || "–")}</span>
        <span>İşlemler</span><span class="mono">${esc(d.processes.join(", ") || "–")}</span>
        ${d.service_core ? `<span>Mod</span><span>Servis (bağlantıyı Deskflow servisi tutar, kendiliğinden yeniden bağlanır)</span>` : ""}</div>
      <div class="row" style="margin-top:14px">
        <button class="primary" data-a="start" ${d.core || !d.installed ? "disabled" : ""}>Başlat</button>
        <button data-a="restart" ${d.installed ? "" : "disabled"}>Yeniden başlat</button>
        <button class="danger" data-a="stop" ${d.running && !(d.service_core && !d.gui) ? "" : "disabled"}>Durdur</button></div>
    </div>`;
  }).join("")}</div>
  <p class="faint" style="margin-top:14px">Deskflow arka plan servisi hep açıktır; buradaki düğmeler yalnızca Deskflow penceresini ve bağlantıyı yönetir.</p>`;
  $("#df-connect").onclick = () => connectDeskflow(ready, allLinked);
  S.machines.forEach((m, i) => {
    $$(`.grid2 > .card:nth-child(${i + 1}) [data-a]`).forEach((b) => (b.onclick = async () => {
      b.disabled = true;
      try { S.deskflow[m.name] = await post(m, `/api/deskflow/${b.dataset.a}`); } catch (e) { toast("Deskflow", e.message, "error", m); }
      await sleep(1500); pollView();
    }));
  });
}

// one click: servers first (clients retry on their own, but this way the first try already lands)
async function connectDeskflow(ready, again) {
  S.dfBusy = true; renderKlavye();
  const isServer = (m) => (S.deskflow[m.name].role || S.deskflow[m.name].mode) === "server";
  const action = again ? "restart" : "start";
  const run = (m) => post(m, `/api/deskflow/${action}`)
    .then((d) => (S.deskflow[m.name] = d))
    .catch((e) => toast("Deskflow", e.message, "error", m));
  const linked = () => ready.every((m) => S.deskflow[m.name]?.connected_to.length);
  try {
    await Promise.all(ready.filter(isServer).map(run));
    await Promise.all(ready.filter((m) => !isServer(m)).map(run));
    // the client tries the server's IPv6 addresses before IPv4, so the link can take ~10 s to show up
    for (let i = 0; i < 10 && !linked(); i++) {
      await sleep(1500);
      await eachMachine(async (m) => (S.deskflow[m.name] = await api(m, "/api/deskflow")));
    }
  } finally {
    S.dfBusy = false;
    if (S.view === "klavye") renderKlavye();
  }
  toast("Deskflow", linked() ? "Klavye/mouse bağlandı" : "Bağlantı kurulamadı; PC kartlarındaki duruma bak", linked() ? "info" : "error");
}

/* ---------- audio ---------- */
// Görüşme köprüsü: the PC you sit at plays the far PC's sound, and its microphone becomes a
// microphone on the far PC. Each direction is a stream started on the sending PC.
const SES = { me: null, far: null };
try { Object.assign(SES, JSON.parse(localStorage.getItem("ikiz-ses") || "{}")); } catch { /* storage blocked */ }
const sesSave = () => { try { localStorage.setItem("ikiz-ses", JSON.stringify({ me: SES.me, far: SES.far })); } catch { /* storage blocked */ } };
const sesOnline = () => S.machines.filter((m) => S.audio[m.name]);
const sesNew = (m) => "mic_sending" in (S.audio[m.name] || {}); // older agents: loopback only, no device lists

function renderSes() {
  if (!$("#view .ses")) mountSes();
  updateSes();
}

function mountSes() {
  $("#view").innerHTML = `<div class="ses">
    <div class="card"><h2>Görüşme köprüsü</h2>
      <p class="muted" style="margin-top:0">Uzaktaki PC'de çalan her şey başında oturduğun PC'nin kulaklığına gelir; buradaki mikrofonun da uzaktaki PC'de
        sanal bir mikrofon olur (Discord, Teams, tarayıcı onu normal mikrofon gibi seçer).</p>
      <div class="row" style="margin-bottom:12px">
        <label class="inline">Başında oturduğum PC <select id="ses-me"></select></label>
        <label class="inline">Uzaktaki PC <select id="ses-far"></select></label>
        <span class="spacer"></span><button class="primary" id="ses-bridge">Köprüyü aç</button>
      </div>
      <div id="ses-lines"></div>
      <div class="row" style="margin:4px 0 8px">
        <label class="inline">Giden mikrofon seviyesi <input type="range" id="ses-gain" min="20" max="800" step="10" style="width:220px"></label>
        <span id="ses-gain-val" class="muted"></span><span class="faint">göstergeyi izleyerek ayarla; kırmızıya vuruyorsa fazla</span>
      </div>
      <div id="ses-hint"></div>
      <div id="ses-errors"></div>
    </div>
    <h3>Cihazlar</h3>
    <div class="grid2" id="ses-devs"></div>
  </div>`;
  $("#ses-me").onchange = () => { SES.me = $("#ses-me").value; if (SES.far === SES.me) SES.far = null; sesSave(); updateSes(); };
  $("#ses-far").onchange = () => { SES.far = $("#ses-far").value; sesSave(); updateSes(); };
  $("#ses-bridge").onclick = sesBridge;
  $("#ses-gain").oninput = () => ($("#ses-gain-val").textContent = `%${$("#ses-gain").value}`);
  $("#ses-gain").onchange = async () => {
    const [me] = sesPick();
    if (!me) return;
    try { S.audio[me.name].devices = await post(me, "/api/audio/settings", { mic_gain: +$("#ses-gain").value }); }
    catch (e) { toast("Mikrofon seviyesi", e.message, "error", me); }
  };
  // levels change faster than the 3 s view poll: refresh the two bridge PCs every second while this view is open
  const loop = (SES.loop = (SES.loop || 0) + 1);
  const tick = async () => {
    if (loop !== SES.loop || !$("#view .ses")) return;
    await Promise.all(sesPick().filter(Boolean).map(async (m) => {
      try { S.audio[m.name] = await api(m, "/api/audio", { timeout: 2500 }); } catch { /* the 3 s poll reports it */ }
    }));
    updateSes();
    setTimeout(tick, 1000);
  };
  setTimeout(tick, 1000);
}

function sesPick() {
  const on = sesOnline();
  const me = mach(SES.me) && on.includes(mach(SES.me)) ? mach(SES.me) : on.find((m) => m.self) || on[0];
  const far = mach(SES.far) && mach(SES.far) !== me && on.includes(mach(SES.far)) ? mach(SES.far) : on.find((m) => m !== me);
  return [me, far];
}

const sesSelect = (sel, names, value) => {
  const sig = JSON.stringify(names);
  if (sel.dataset.sig !== sig) {
    sel.innerHTML = names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    sel.dataset.sig = sig;
  }
  if (document.activeElement !== sel) sel.value = value;
};

// one direction: sender state on the source PC, receiver state on the target PC
function sesLine(kind, src, dst) {
  const a = S.audio[src.name] || {}, b = S.audio[dst.name] || {};
  const st = kind === "mic" ? a.mic_sending : a.sending, rt = kind === "mic" ? b.mic_receiving : b.receiving;
  const mine = st && st.to === dst.name;
  const flowing = mine && st.connected !== false && rt && rt.from === src.name;
  const what = kind === "mic" ? `${badge(src)} mikrofonu <span class="arrow">→</span> ${badge(dst)} sanal mikrofon`
    : `${badge(src)} sesi <span class="arrow">→</span> ${badge(dst)} kulaklık/hoparlör`;
  let status;
  if (!mine) status = st ? `<span class="state other">${esc(st.to)}'e gidiyor</span>` : `<span class="state other">kapalı</span>`;
  else if (st.gave_up) status = `<span class="state other">durdu</span>`;
  else if (!flowing) status = `<span class="state busy">bağlanıyor…</span>`;
  else status = `<span class="state idle">akıyor · ${fmtDur(Date.now() / 1000 - (st.since_connect || st.since))}</span>`;
  const level = flowing ? Math.round(100 * Math.max(rt.level || 0, kind === "mic" ? st.level || 0 : 0)) : 0;
  const details = [];
  if (mine && st.devices?.length) details.push(`${kind === "mic" ? "mikrofon" : "yakalanan"}: ${st.devices.join(", ")}`);
  if (flowing) {
    details.push(`çalınan: ${rt.device}`);
    if (rt.latency_ms != null) details.push(`gecikme ~${rt.latency_ms} ms (tampon ${rt.buffer_ms} ms)`);
    if (rt.underruns) details.push(`${rt.underruns} kesinti`);
  }
  if (mine && !flowing && st.error) details.push(`<span style="color:var(--err)">${esc(st.error)}</span>`);
  // an older agent on the receiving side would play the mic on its speakers (and feed it back)
  const can = S.audio[src.name]?.available !== false && (kind !== "mic" || (sesNew(src) && sesNew(dst)));
  return `<div class="direction ses-dir ${flowing ? "live" : ""}">
    <div class="ses-main">
      <div class="row">${what}<span class="spacer"></span>${status}
        ${mine ? `<button class="sm danger" data-ses-stop="${kind}">Durdur</button>`
          : `<button class="sm" data-ses-start="${kind}" ${can ? "" : "disabled title=\"Bu PC'deki ikiz sürümünde yok, güncelle\""}>Başlat</button>`}</div>
      ${flowing ? `<div class="ses-meter" title="ses seviyesi">${bar(level, 80, 97)}</div>` : ""}
      <div class="faint ses-det">${details.map((d) => (d.startsWith("<") ? d : esc(d))).join(" · ")}</div>
    </div></div>`;
}

function updateSes() {
  if (!$("#view .ses")) return;
  const on = sesOnline();
  const [me, far] = sesPick();
  sesSelect($("#ses-me"), on.map((m) => m.name), me?.name);
  sesSelect($("#ses-far"), on.filter((m) => m !== me).map((m) => m.name), far?.name);
  if (!me || !far) {
    $("#ses-lines").innerHTML = `<div class="empty">Köprü için iki açık PC gerekli.</div>`;
    $("#ses-bridge").disabled = true;
  } else {
    const a = S.audio[far.name], b = S.audio[me.name];
    const anyOn = a?.sending?.to === me.name || b?.mic_sending?.to === far.name;
    $("#ses-bridge").disabled = false;
    $("#ses-bridge").textContent = anyOn ? "Köprüyü kapat" : "Köprüyü aç";
    $("#ses-bridge").className = anyOn ? "danger" : "primary";
    $("#ses-lines").innerHTML = sesLine("loopback", far, me) + sesLine("mic", me, far);
    const gain = S.audio[me.name]?.devices?.settings?.mic_gain;
    $("#ses-gain").disabled = gain == null;
    if (gain != null && document.activeElement !== $("#ses-gain")) {
      $("#ses-gain").value = gain;
      $("#ses-gain-val").textContent = `%${gain}`;
    }
    const fd = a?.devices || {};
    const lacking = [me, far].find((m) => S.audio[m.name]?.missing?.length);
    $("#ses-hint").innerHTML = lacking ? `<div class="inline-err">${badge(lacking)} ${esc(S.audio[lacking.name].error)}</div>`
      : !sesNew(far) ? `<div class="inline-err">${badge(far)} eski ikiz sürümünde: mikrofon köprüsü için onu güncelle.</div>`
      : fd.sink ? `<p class="muted">${badge(far)} üzerindeki uygulamalarda mikrofon olarak <b>${esc(fd.sink_app_name || fd.sink)}</b> seç${fd.sink_app_name ? "" : " (bu çıkışa çalınan ses)"}.</p>`
      : `<div class="inline-err">${badge(far)} üzerinde sanal mikrofon kablosu yok. Aşağıdan ${esc(far.name)} için VB-CABLE'ı kur ya da bir çıkış seç.</div>`;
    $$("[data-ses-start]", $("#ses-lines")).forEach((btn) => (btn.onclick = () => sesStart(btn.dataset.sesStart, btn)));
    $$("[data-ses-stop]", $("#ses-lines")).forEach((btn) => (btn.onclick = () => sesStop(btn.dataset.sesStop, btn)));
  }
  $("#ses-errors").innerHTML = on.map((m) => S.audio[m.name]?.error ? `<div class="faint">${badge(m)} ${esc(S.audio[m.name].error)}</div>` : "").join("");
  sesDevices(on);
}

async function sesStart(kind, btn) {
  const [me, far] = sesPick();
  const [src, dst] = kind === "mic" ? [me, far] : [far, me];
  if (btn) btn.disabled = true;
  // loopback goes through the original endpoint so older agents can still send
  try { await post(src, kind === "mic" ? "/api/audio/mic/start" : "/api/audio/send", { peer: dst.name }); }
  catch (e) { toast(kind === "mic" ? "Mikrofon" : "Ses", e.message, "error", src); }
}

async function sesStop(kind, btn) {
  const [me, far] = sesPick();
  const src = kind === "mic" ? me : far;
  if (btn) btn.disabled = true;
  await post(src, kind === "mic" ? "/api/audio/mic/stop" : "/api/audio/stop").catch((e) => toast("Ses", e.message, "error", src));
}

async function sesBridge() {
  const [me, far] = sesPick();
  const b = $("#ses-bridge");
  b.disabled = true;
  if (b.textContent === "Köprüyü kapat") {
    await Promise.all([
      S.audio[far.name]?.sending?.to === me.name && sesStop("loopback"),
      S.audio[me.name]?.mic_sending?.to === far.name && sesStop("mic"),
    ]);
  } else {
    const micOk = sesNew(me) && sesNew(far);
    if (!micOk) toast("Mikrofon köprüsü açılmadı", `${(sesNew(me) ? far : me).name} eski ikiz sürümünde; yalnızca ses aktarılıyor`, "warn");
    await Promise.all([sesStart("loopback"), micOk && sesStart("mic")]);
  }
  pollView();
}

// per-PC device choices; the selects are rebuilt only when the device list changes
function sesDevices(on) {
  const box = $("#ses-devs");
  on.forEach((m) => {
    let c = $(`.ses-dev[data-pc="${CSS.escape(m.name)}"]`, box);
    if (!c) {
      c = document.createElement("div");
      c.className = `card ${m.cls} ses-dev`;
      c.dataset.pc = m.name;
      c.innerHTML = `<div class="pc-head"><span class="tag">${esc(m.name)}</span><span class="sub sd-sub"></span></div><div class="sd-body"></div>`;
      box.append(c);
    }
    const d = S.audio[m.name].devices || {};
    if (S.audio[m.name].missing?.length) {
      $(".sd-body", c).innerHTML = `<div class="inline-err">${esc(S.audio[m.name].error || "Ses bağımlılıkları eksik")}</div>`;
      return;
    }
    if (!sesNew(m) || !d.outputs) {
      $(".sd-body", c).innerHTML = `<div class="faint">${sesNew(m) ? "Ses motoru başlıyor…"
        : `Bu PC'deki ikiz sürümü cihaz seçimini bilmiyor. Hoparlör: ${esc(d.output || "–")}`}</div>`;
      return;
    }
    if (!$(".sd-sources", c)) {
      $(".sd-body", c).innerHTML = `
        <div class="set-f"><span class="faint">Gönderilen ses: yakalanan çıkışlar</span>
          <label class="inline"><input type="checkbox" class="sd-auto"> otomatik (varsayılan hoparlör; Sonar varsa tüm kanalları)</label>
          <div class="sd-sources ses-checks"></div></div>
        <div class="set-f"><span class="faint">Gelen ses şuradan çalsın</span><select class="sd-play"></select></div>
        <div class="set-f"><span class="faint">Gönderilen mikrofon</span><select class="sd-mic"></select></div>
        <div class="set-f"><span class="faint">Gelen mikrofon şuraya çalınsın (sanal kablo)</span><select class="sd-sink"></select></div>
        <div class="row"><label class="inline">Tampon <input type="number" class="sd-buf" min="10" max="130" step="10" style="width:70px"> ms</label>
          <span class="faint">düşük = az gecikme, çok düşük = cızırtı</span></div>
        <div class="row sd-cable"></div>`;
      const save = async (patch) => {
        try { S.audio[m.name].devices = await post(m, "/api/audio/settings", patch); toast("Ses ayarı kaydedildi", "", "success", m); }
        catch (e) { toast("Ses ayarı", e.message, "error", m); }
        updateSes();
      };
      $(".sd-auto", c).onchange = (e) => save({ sources: e.target.checked ? [] : S.audio[m.name].devices.sources });
      $(".sd-play", c).onchange = (e) => save({ play_device: e.target.value });
      $(".sd-mic", c).onchange = (e) => save({ mic_device: e.target.value });
      $(".sd-sink", c).onchange = (e) => save({ mic_sink: e.target.value });
      $(".sd-buf", c).onchange = (e) => save({ buffer_ms: +e.target.value });
      $(".sd-sources", c).onchange = () => save({ sources: $$(".sd-sources input:checked", c).map((x) => x.value) });
    }
    const set = d.settings || {};
    const auto = !(set.sources || []).length;
    $(".sd-auto", c).checked = auto;
    const sig = JSON.stringify([d.outputs, d.sources, auto, d.sink]);
    const srcBox = $(".sd-sources", c);
    if (srcBox.dataset.sig !== sig && !srcBox.contains(document.activeElement)) {
      srcBox.dataset.sig = sig;
      srcBox.innerHTML = d.outputs.map((n) => `<label class="inline"><input type="checkbox" value="${esc(n)}" ${d.sources.includes(n) ? "checked" : ""}
        ${auto || n === d.sink ? "disabled" : ""}> ${esc(n)}${n === d.sink ? " <span class=\"faint\">(sanal mikrofon, yakalanmaz)</span>" : ""}</label>`).join("");
    }
    sesSelect($(".sd-play", c), ["", ...d.outputs], set.play_device || "");
    $(".sd-play option", c).textContent = `Varsayılan (${d.default_output || "yok"})`;
    sesSelect($(".sd-mic", c), ["", ...d.inputs], set.mic_device || "");
    $(".sd-mic option", c).textContent = `Varsayılan (${d.default_input || "yok"})`;
    sesSelect($(".sd-sink", c), ["", ...d.outputs], set.mic_sink || "");
    $(".sd-sink option", c).textContent = `Otomatik (${d.sink || "sanal kablo bulunamadı"})`;
    if (document.activeElement !== $(".sd-buf", c)) $(".sd-buf", c).value = set.buffer_ms || 40;
    $(".sd-sub", c).textContent = d.sink ? `sanal mikrofon: ${d.sink_app_name || d.sink}` : "sanal mikrofon yok";
    const cab = S.audio[m.name].cable || {};
    $(".sd-cable", c).innerHTML = d.vbcable ? `<span class="faint">VB-CABLE kurulu</span>`
      : `<button class="sm sd-inst" ${cab.state === "running" ? "disabled" : ""}>VB-CABLE'ı indir ve kur</button>
         <span class="faint">${esc(cab.detail || "vb-audio.com, ~1,3 MB, ücretsiz (bağış yazılımı); kurulumda bu PC'de Windows izin penceresi çıkar")}</span>`;
    const ib = $(".sd-inst", c);
    if (ib) ib.onclick = async () => {
      if (!confirm(`${m.name} üzerine VB-CABLE sanal ses kablosu sürücüsü indirilip kurulsun mu?\n\nKaynak: vb-audio.com (VBCABLE_Driver_Pack46.zip, ~1,3 MB)\n${m.name} ekranında Windows yönetici izni isteyecek; gerekirse PC yeniden başlatılmalı.`)) return;
      try { S.audio[m.name].cable = await post(m, "/api/audio/cable/install"); } catch (e) { toast("VB-CABLE", e.message, "error", m); }
      updateSes();
    };
  });
  $$(".ses-dev", box).forEach((c) => { if (!on.some((m) => m.name === c.dataset.pc)) c.remove(); });
}

/* ---------- llm ---------- */
function mountLlm() {
  $("#view").innerHTML = `<div class="grid2">${S.machines.map((m, i) => `
    <div class="card ${m.cls} llm" data-i="${i}">
      <div class="pc-head"><span class="tag">${esc(m.name)}</span><span class="sub lstate"></span></div>
      <div class="linstall"></div>
      <h3>GPU paylaşımı (rpc-server)</h3>
      <div class="row"><span class="rpcstate muted">–</span><span class="spacer"></span><button class="rpc sm">…</button></div>
      <h3>Model sunucusu (llama-server)</h3>
      <div class="row" style="margin-bottom:8px"><select class="model" style="flex:1"><option value="">model seç…</option></select></div>
      <div class="row">
        <label class="inline">ctx <input class="ctx" type="number" style="width:90px"></label>
        <label class="inline">GPU katman <input class="ngl" type="number" style="width:70px"></label>
        ${other(m).map((o) => `<label class="inline"><input type="checkbox" class="userpc" value="${esc(o.name)}"> ${esc(o.name)} GPU'su da</label>`).join("")}
      </div>
      <div class="row" style="margin-top:10px"><button class="primary sstart">Başlat</button><button class="danger sstop">Durdur</button>
        <span class="spacer"></span><span class="sstate muted"></span></div>
      <div class="endpoint faint mono" style="margin-top:8px"></div>
      <div class="others faint" style="margin-top:8px"></div>
      <details><summary>Kayıtlar</summary><div class="log slog"></div><div class="log rlog"></div></details>
    </div>`).join("")}</div>
    <div class="card" style="margin-top:16px"><h2>Hızlı test</h2>
      <div class="row"><select id="chat-on">${S.machines.map((m) => `<option>${esc(m.name)}</option>`).join("")}</select>
        <input id="chat-in" style="flex:1" placeholder="Modele bir şey sor…"><button class="primary" id="chat-go">Gönder</button></div>
      <div class="chat-out" id="chat-out"><span class="faint">Model sunucusu çalışan bir PC seç.</span></div></div>
    <p class="faint">Büyük model birden çok PC'nin GPU'suna bölünecekse: önce diğer PC'lerde <b>GPU paylaşımını</b> aç, sonra modeli çalıştıracağın PC'de o PC'lerin kutusunu işaretleyip başlat. Modeller <code>~/models</code>, paylaşım klasöründeki <code>models</code> ya da config'teki <code>llm.model_dirs</code> altından okunur.</p>`;

  S.machines.forEach((m, i) => {
    const c = $(`.llm[data-i="${i}"]`);
    api(m, "/api/llm/models").then((ms) => {
      S.models[m.name] = ms;
      $(".model", c).innerHTML = `<option value="">${ms.length ? "model seç…" : "GGUF model bulunamadı"}</option>` +
        ms.map((x) => `<option value="${esc(x.path)}">${esc(x.name)} (${x.gb} GB)</option>`).join("");
      const cur = S.llm[m.name]?.model;
      if (cur) $(".model", c).value = cur;
    }).catch(() => {});
    $(".rpc", c).onclick = async () => {
      const on = S.llm[m.name]?.rpc.running;
      try { S.llm[m.name] = await post(m, `/api/llm/rpc/${on ? "stop" : "start"}`); updateLlm(); } catch (e) { toast("rpc-server", e.message, "error", m); }
    };
    $(".sstart", c).onclick = async () => {
      const body = { model: $(".model", c).value || null, ctx: +$(".ctx", c).value || null, ngl: $(".ngl", c).value === "" ? null : +$(".ngl", c).value,
        rpc_peers: $$(".userpc:checked", c).map((x) => x.value) };
      try { S.llm[m.name] = await post(m, "/api/llm/server/start", body); updateLlm(); } catch (e) { toast("llama-server", e.message, "error", m); }
    };
    $(".sstop", c).onclick = async () => { S.llm[m.name] = await post(m, "/api/llm/server/stop"); updateLlm(); };
  });
  $("#chat-go").onclick = chatTest;
  $("#chat-in").onkeydown = (e) => e.key === "Enter" && chatTest();
}

function updateLlm() {
  S.machines.forEach((m, i) => {
    const c = $(`.llm[data-i="${i}"]`), l = S.llm[m.name];
    if (!c || !l) return;
    $(".lstate", c).textContent = l.installed ? "llama.cpp hazır" : "llama.cpp kurulu değil";
    const inst = l.install || {};
    $(".linstall", c).innerHTML = l.installed && inst.state !== "running" ? (inst.state === "done" ? `<div class="faint">${esc(inst.detail)}</div>` : "")
      : `<div class="row"><button class="primary sm inst" ${inst.state === "running" ? "disabled" : ""}>llama.cpp'yi indir ve kur (CUDA)</button><span class="faint">${esc(inst.detail || "Resmi GitHub sürümü, tools/llama içine")}</span></div>`;
    const ib = $(".inst", c);
    if (ib) ib.onclick = async () => { await post(m, "/api/llm/install"); pollView(); };
    $(".rpcstate", c).innerHTML = l.rpc.running ? `<span style="color:var(--ok)">açık</span> · port ${l.rpc.port} (diğer PC'ler bu GPU'yu kullanabilir)` : "kapalı";
    $(".rpc", c).textContent = l.rpc.running ? "Kapat" : "Aç";
    $(".rpc", c).disabled = !l.has_rpc;
    if (document.activeElement !== $(".ctx", c) && !$(".ctx", c).value) $(".ctx", c).value = l.ctx;
    if (document.activeElement !== $(".ngl", c) && $(".ngl", c).value === "") $(".ngl", c).value = l.ngl;
    const sv = l.server;
    $(".sstate", c).innerHTML = sv.healthy ? `<span style="color:var(--ok)">hazır</span>` : sv.running ? "yükleniyor…" : "kapalı";
    $(".sstart", c).disabled = !l.installed || sv.running;
    $(".sstop", c).disabled = !sv.running;
    $(".endpoint", c).textContent = sv.running ? `OpenAI uyumlu uç: ${m.url.replace(/:\d+$/, "")}:${sv.port}/v1` : "";
    const ext = [l.ollama && `Ollama: ${l.ollama.join(", ") || "model yok"}`, l.lmstudio && `LM Studio: ${l.lmstudio.join(", ") || "model yok"}`].filter(Boolean);
    $(".others", c).textContent = ext.join(" · ");
    $(".slog", c).textContent = sv.log || "(llama-server kaydı yok)";
    $(".rlog", c).textContent = l.rpc.log || "(rpc-server kaydı yok)";
  });
}

async function chatTest() {
  const m = S.machines.find((x) => x.name === $("#chat-on").value);
  const q = $("#chat-in").value.trim();
  if (!q) return;
  $("#chat-out").innerHTML = `<span class="faint">düşünüyor…</span>`;
  try {
    const r = await post(m, "/api/llm/chat", { messages: [{ role: "user", content: q }] });
    const tps = r.timings?.predicted_per_second;
    $("#chat-out").innerHTML = `${esc(r.choices[0].message.content)}<div class="faint" style="margin-top:8px">${r.seconds} sn${tps ? ` · ${tps.toFixed(1)} token/sn` : ""}</div>`;
  } catch (e) { $("#chat-out").innerHTML = `<span style="color:var(--err)">${esc(e.message)}</span>`; }
}

/* ---------- events ---------- */
function renderEvents() {
  const evs = [...S.events].sort((a, b) => b.ts - a.ts);
  $("#view").innerHTML = `<div class="card">
    <div class="row" style="margin-bottom:6px"><span class="muted">Son ${evs.length} olay (tüm PC'ler)</span><span class="spacer"></span><button class="sm" id="ev-clear">Temizle</button></div>
    ${evs.length ? evs.map((e) => `<div class="event"><span class="lv ${e.level}"></span>${badge(e.m)}<span><b>${esc(e.title)}</b></span>
      <span class="faint">${new Date(e.ts * 1000).toLocaleTimeString("tr-TR")}</span>${e.body ? `<div class="body">${esc(e.body)}</div>` : ""}</div>`).join("")
      : `<div class="empty">Henüz bildirim yok</div>`}</div>`;
  $("#ev-clear").onclick = () => { S.events = []; renderEvents(); };
}

/* ---------- setup ---------- */
const KUR_NAME = /^[A-Za-z0-9_-]{1,32}$/;
async function mountSetup() {
  const self = S.machines.find((m) => m.self);
  let info;
  try { info = await api(self, "/api/setup"); } catch (e) { $("#view").innerHTML = `<div class="card"><div class="inline-err">Kurulum bilgisi alınamadı: ${esc(e.message)}</div></div>`; return; }
  S.setup = info;
  const regs = info.mcp || [];
  const old = regs.filter((r) => /^ikiz-/.test(r));
  $("#view").innerHTML = `
    <div class="grid2">
      <div class="card"><h2>Bu PC: ${badge(self)}</h2>
        <div class="kv"><span>Adres</span><span class="mono setup-url">${esc(info.url)}</span>
          <span>Paylaşım klasörü</span><span class="mono">${esc(info.shared_dir)}</span>
          <span>Token</span><span class="mono">${esc(info.token.slice(0, 6))}… <button class="sm" id="tok-copy">Kopyala</button></span>
          <span>Claude MCP</span><span>${regs.includes("ikiz") ? `<span style="color:var(--ok)">✓ ikiz</span>` : `<span style="color:var(--warn)">ikiz kayıtlı değil</span>`}
            ${old.length ? `<span class="faint">· eski kayıt: ${esc(old.join(", "))}</span>` : ""}</span></div></div>
      <div class="card"><h2>Telefondan / başka cihazdan</h2>
        <p class="muted" style="margin-top:0">Aynı ağdaysan tarayıcıda <code class="setup-url">${esc(info.url)}</code> adresini aç ve token'ı bir kez gir. Modem bu adresi zaman zaman değiştirebilir; açılmazsa adresi buradan yeniden bak.</p></div>
    </div>
    <div class="card" style="margin-top:16px"><h2>Yeni PC ekle</h2>
      <p class="muted" style="margin-top:0">Yeni PC'de <b>yönetici olarak</b> PowerShell aç ve aşağıdaki tek satırı çalıştır. ikiz'i bu PC'den indirir, kurar, Claude'a <code>ikiz</code> MCP sunucusunu ekler ve bu PC'yle eşleşmek ister.</p>
      <div class="row" style="margin-bottom:6px"><label class="inline">Yeni PC'nin adı <input id="kur-ad" maxlength="32" placeholder="ör. LAPTOP" spellcheck="false" autocomplete="off" style="width:180px"></label>
        <span class="faint" id="kur-hint">Boş bırakırsan o PC'nin Windows adı kullanılır.</span></div>
      <div class="codebox"><span id="kur-cmd"></span><button class="sm" id="kur-copy">Kopyala</button></div>
      <p class="faint" style="margin-top:0">Komut çalışınca bu panelin üstünde "… eşleşmek istiyor" bandı çıkar; <b>Onayla</b>'ya basınca token o PC'ye kendiliğinden geçer ve diğer PC'ler onu ağda kendiliğinden bulur.</p>
      <p class="faint" style="margin-top:0">Satırdaki adres bu PC'nin şu anki adresidir (<span class="mono setup-url">${esc(info.url)}</span>). Modem adresleri değiştirebildiği için satırı her seferinde bu sayfadan yeni kopyala.</p>
    </div>`;
  const ad = $("#kur-ad");
  ad.value = S.kurAd || "";
  ad.oninput = () => { S.kurAd = ad.value.trim(); drawKurCmd(); };
  drawKurCmd();
  $("#kur-copy").onclick = (e) => { if (!e.target.disabled) copyText($("#kur-cmd").textContent, e.target); };
  $("#tok-copy").onclick = (e) => copyText(info.token, e.target);
}

function drawKurCmd() {
  const cmd = $("#kur-cmd");
  if (!cmd || !S.setup) return;
  const name = S.kurAd || "";
  const bad = name && !KUR_NAME.test(name);
  $("#kur-hint").innerHTML = bad ? `<span style="color:var(--err)">Ad yalnızca harf, rakam, - ve _ içerebilir (en çok 32).</span>` : "Boş bırakırsan o PC'nin Windows adı kullanılır.";
  $("#kur-copy").disabled = bad;
  cmd.textContent = bad ? "…" : `irm "${S.setup.url}/kur${name ? `?ad=${encodeURIComponent(name)}` : ""}" | iex`;
}

// the address can change under us (DHCP): keep the shown one-liner current
async function refreshSetupUrl() {
  if (!$("#kur-cmd")) return;
  const info = await api(S.machines.find((m) => m.self), "/api/setup");
  if (info.url === S.setup?.url) return;
  S.setup = info;
  $$(".setup-url").forEach((e) => (e.textContent = info.url));
  drawKurCmd();
}

/* ---------- markdown (safe subset: everything is escaped first) ---------- */
function mdInline(src) {
  const keep = [];
  const hold = (h) => `\u0000${keep.push(h) - 1}\u0000`;
  let s = esc(src);
  s = s.replace(/`([^`\n]+)`/g, (_, c) => hold(`<code>${c}</code>`));
  s = s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, t, u) => hold(`<a href="${u}" target="_blank" rel="noopener noreferrer">${t}</a>`));
  s = s.replace(/https?:\/\/(?:[^\s&<>]|&amp;)+/g, (u) => {
    const tail = u.match(/[.,;:!?)]+$/)?.[0] || "";
    u = u.slice(0, u.length - tail.length);
    return hold(`<a href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`) + tail;
  });
  s = s.replace(/\*\*(?=\S)([^\n]*?\S)\*\*/g, "<strong>$1</strong>").replace(/__(?=\S)([^\n]*?\S)__/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*\w])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![*\w])/g, "$1<em>$2</em>");
  for (let i = 0; i < 3 && s.includes("\u0000"); i++) s = s.replace(/\u0000(\d+)\u0000/g, (_, n) => keep[n]);
  return s;
}

function md(text) {
  const lines = String(text ?? "").replace(/\u0000/g, "").replace(/\r\n?/g, "\n").split("\n");
  const out = [];
  const isList = (l) => /^\s*([-*+]|\d+[.)])\s+/.test(l);
  const isBlock = (l) => /^\s*(```|~~~|#{1,6}\s|>|\|)/.test(l) || isList(l);
  let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    const fence = l.match(/^\s*(```+|~~~+)\s*([\w+#.-]*)/);
    if (fence) {
      const buf = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence[1]); i++) buf.push(lines[i]);
      i++;
      out.push(`<pre class="code">${fence[2] ? `<span class="lang">${esc(fence[2])}</span>` : ""}<code>${esc(buf.join("\n"))}</code></pre>`);
    } else if (!l.trim()) {
      i++;
    } else if (/^\s*#{1,6}\s/.test(l)) {
      const [, h, t] = l.match(/^\s*(#{1,6})\s+(.*)$/);
      out.push(`<div class="mh mh${Math.min(h.length, 3)}">${mdInline(t)}</div>`);
      i++;
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) {
      out.push("<hr>"); i++;
    } else if (isList(l)) {
      const ordered = /^\s*\d/.test(l);
      const items = [];
      while (i < lines.length && (isList(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
        const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
        if (m) items.push({ depth: Math.min(4, Math.floor(m[1].length / 2)), text: m[3] });
        else items[items.length - 1].text += " " + lines[i].trim();
        i++;
      }
      out.push(`<${ordered ? "ol" : "ul"}>${items.map((x) => `<li${x.depth ? ` class="d${x.depth}"` : ""}>${mdInline(x.text)}</li>`).join("")}</${ordered ? "ol" : "ul"}>`);
    } else if (/^\s*>/.test(l)) {
      const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ""));
      out.push(`<blockquote>${buf.map(mdInline).join("<br>")}</blockquote>`);
    } else if (/^\s*\|/.test(l)) {
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(lines[i++]);
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const sep = /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{0,}:?\s*\|?\s*$/;
      const head = rows.length > 1 && sep.test(rows[1]) ? rows[0] : null;
      const body = rows.filter((r, n) => !(head && n < 2));
      out.push(`<div class="tbl"><table>${head ? `<tr>${cells(head).map((c) => `<th>${mdInline(c)}</th>`).join("")}</tr>` : ""}${body.map((r) => `<tr>${cells(r).map((c) => `<td>${mdInline(c)}</td>`).join("")}</tr>`).join("")}</table></div>`);
    } else {
      const buf = [];
      while (i < lines.length && lines[i].trim() && (!buf.length || !isBlock(lines[i]))) buf.push(lines[i++]);
      out.push(`<p>${buf.map(mdInline).join("<br>")}</p>`);
    }
  }
  return out.join("");
}

/* ---------- projeler ---------- */
const SCRATCH = "~klasorsuz";
const MODE_TR = {
  auto: "Otomatik (Claude karar verir)", acceptEdits: "Dosya düzenlemelerine izin ver", bypassPermissions: "Bütün izinleri atla",
  manual: "Elle onay (izin isteyen adım reddedilir)", default: "Varsayılan (izin isteyen adım reddedilir)",
  dontAsk: "Sorma (izinli olmayanı reddet)", plan: "Sadece plan yap, dokunma",
};
// everything here is keyed by PC *name*; machine objects (and their current base URL) are resolved per call
const P = {
  projects: {}, perr: {}, cli: {}, cliAt: {}, loginMsg: {}, pc: "", q: "",
  sel: { pc: "", key: "", sid: "" }, tr: null, runs: {}, drafts: {}, modes: {}, errs: {}, sending: false,
  sig: {}, stale: false, owner: {}, pcsSel: {}, pcsMsg: {},
  set: {}, setMsg: null, pop: false, custom: {}, win: {}, // chat settings: unsaved/just-sent values per chat, open panel, ...
  defOpen: false, defMsg: null, titleDraft: {}, acting: false, showArch: false, // project defaults box, chat actions
  merged: [], allMid: null, forceAll: false, curMp: null, curAg: null, // projects merged across PCs; the one open in "Tümü" mode
  showHidden: false, projMsg: {}, // hidden projects shown in the list; error of the last hide/show click
  queue: {}, qedit: null, sendNote: {}, stopping: false, // waiting messages per PC (from the agent), the one being edited, last send outcome
};
try { P.drafts = JSON.parse(localStorage.getItem("ikiz-drafts") || "{}"); } catch { /* storage blocked */ }
// "Alt ajan sohbetleri" open/closed per project (browser only; storage may be blocked)
function agentOpen(pc, key) { try { return !!JSON.parse(localStorage.getItem("ikiz-agent-open") || "{}")[`${pc}|${key}`]; } catch { return false; } }
function setAgentOpen(pc, key, on) {
  try {
    const m = JSON.parse(localStorage.getItem("ikiz-agent-open") || "{}");
    if (on) m[`${pc}|${key}`] = 1; else delete m[`${pc}|${key}`];
    localStorage.setItem("ikiz-agent-open", JSON.stringify(m));
  } catch { /* storage blocked: stays open for this visit only */ }
  P.agentOpenNow = { ...(P.agentOpenNow || {}), [`${pc}|${key}`]: on };
}
const isAgentOpen = (pc, key) => (P.agentOpenNow && `${pc}|${key}` in P.agentOpenNow ? P.agentOpenNow[`${pc}|${key}`] : agentOpen(pc, key));
function saveDrafts() { try { localStorage.setItem("ikiz-drafts", JSON.stringify(P.drafts)); } catch { /* ignore */ } }
const chatKey = (pc, sid, cwd) => (sid && sid !== "yeni" ? `${pc}|${sid}` : `${pc}|yeni|${cwd}`);
const curKey = () => chatKey(P.sel.pc, P.sel.sid, P.sel.key);
const pjHash = (...parts) => "#" + ["projeler", ...parts].filter(Boolean).map(encodeURIComponent).join("/");
const nearBottom = (el) => el.scrollHeight - el.scrollTop - el.clientHeight < 80;
const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString("tr-TR") : "");
function patch(sel, html) { // replace innerHTML only when it really changed (keeps hover, focus, selection)
  const el = $(sel);
  if (el && P.sig[sel] !== html) { el.innerHTML = html; P.sig[sel] = html; }
}

// Copied/imported chats: the same session id can be on several PCs (e.g. PC2's chats copied to PC1, whose
// folders exist only on PC2). Show each such chat once: on the PC where its folder exists, else the newest copy.
function pjOwners() {
  const by = {};
  for (const m of S.machines) {
    const list = P.projects[m.name];
    if (!list || S.online[m.name] === false) continue;
    for (const p of list) for (const s of p.sessions) (by[s.id] ||= []).push({ pc: m.name, exists: p.exists ? 1 : 0, since: s.since || 0, self: m.self ? 1 : 0 });
  }
  const owner = {};
  for (const [id, xs] of Object.entries(by)) {
    if (xs.length < 2) continue;
    xs.sort((a, b) => b.exists - a.exists || b.since - a.since || b.self - a.self);
    owner[id] = xs[0].pc;
  }
  return owner;
}

function pjGroups(pc) {
  const list = P.projects[pc];
  if (!list || S.online[pc] === false) return [];
  const out = [], scratch = [];
  for (const p of list) {
    const ss = p.sessions.filter((s) => !P.owner[s.id] || P.owner[s.id] === pc).map((s) => ({ ...s, _exists: p.exists }));
    if (!ss.length) continue; // every chat of this folder is shown on another PC
    if (p.scratch) scratch.push(...ss);
    else out.push({ ...p, pc, key: p.cwd, sessions: ss, last: ss[0].since });
  }
  if (scratch.length) {
    scratch.sort((a, b) => b.since - a.since);
    out.push({ pc, key: SCRATCH, cwd: "", name: "Klasörsüz sohbetler", scratch: true, exists: true, branch: null, last: scratch[0].since, sessions: scratch });
  }
  return out;
}
const pjProject = (pc, key) => pjGroups(pc).find((p) => p.key === key);

/* One project on several PCs: same non-empty git remote (reported by the agent), or the folderless group.
   Never by folder name, never two folders of one PC (the second stays a project of its own). A PC whose agent
   sends no `remote` is never merged. Members are per-PC groups (pjGroups), newest first. */
function pjMerge(machines) {
  const gs = [];
  for (const m of machines) gs.push(...pjGroups(m.name));
  // union-find over "same remote" / "same root commit" / folderless; never two folders of one PC in a set
  const par = gs.map((_, i) => i), find = (i) => (par[i] === i ? i : (par[i] = find(par[i])));
  const pcsOf = {}, tag = {};
  gs.forEach((g, i) => { pcsOf[i] = new Set([g.pc]); });
  const link = (i, j) => {
    const a = find(i), b = find(j);
    if (a === b) return;
    if ([...pcsOf[a]].some((x) => pcsOf[b].has(x))) return; // would put two folders of one PC together
    par[b] = a;
    for (const x of pcsOf[b]) pcsOf[a].add(x);
  };
  gs.forEach((g, i) => {
    for (const t of g.scratch ? ["~klasorsuz"] : [g.remote && "r:" + g.remote, g.root && "c:" + g.root]) {
      if (!t) continue;
      if (tag[t] === undefined) tag[t] = i; else link(tag[t], i);
    }
  });
  const sets = {};
  gs.forEach((g, i) => (sets[find(i)] ||= []).push(g));
  const out = Object.values(sets).map((members) => {
    members.sort((a, b) => b.last - a.last);
    const g0 = members[0], one = members.length === 1;
    // stable id: the folderless group, else the smallest remote/root tag of the members, else the PC|folder
    const ids = members.flatMap((g) => (g.scratch ? ["~klasorsuz"] : [g.remote && "r:" + g.remote, g.root && "c:" + g.root])).filter(Boolean).sort();
    return { id: g0.scratch ? "~klasorsuz" : !one && ids.length ? ids[0] : `p:${g0.pc}|${g0.key}`, scratch: !!g0.scratch, members, last: g0.last, name: g0.name };
  });
  return out;
}
const pjMergedOf = (pc, key) => P.merged.find((mp) => mp.members.some((x) => x.pc === pc && x.key === key));
// which PC "+ Yeni sohbet" uses in the merged view, remembered per project (browser only)
function newPcGet(mid) { try { return JSON.parse(localStorage.getItem("ikiz-newpc") || "{}")[mid]; } catch { return undefined; } }
function newPcSet(mid, pc) {
  try { const m = JSON.parse(localStorage.getItem("ikiz-newpc") || "{}"); m[mid] = pc; localStorage.setItem("ikiz-newpc", JSON.stringify(m)); } catch { /* storage blocked */ }
}
const pjCardMember = (mp) => mp.members.find((x) => x.pc === newPcGet(mp.id)) || mp.members[0]; // remembered PC, else the newest
function pjSessionById(pc, id) { // a chat of that PC by id (any project), for "↳ parent title"
  for (const p of P.projects[pc] || []) { const s = p.sessions.find((x) => x.id === id); if (s) return s; }
  return null;
}
function pjSession() {
  const p = pjProject(P.sel.pc, P.sel.key);
  return p && p.sessions.find((s) => s.id === P.sel.sid);
}
function pjCwd() {
  const { key, sid } = P.sel;
  if (sid === "yeni") return key;
  return pjSession()?.cwd || P.tr?.data?.cwd || (key !== SCRATCH ? key : "");
}
const runMatches = (r) => r.pc === P.sel.pc && !!P.sel.sid && (r.chat === curKey() || (r.sid && r.sid === P.sel.sid));
const pjActiveRun = () => Object.values(P.runs).find((r) => runMatches(r) && r.run.state === "running");
const runningOn = (pc, sid) => Object.values(P.runs).some((r) => r.pc === pc && r.sid === sid && r.run.state === "running");

/* which PCs a chat may use: "all" or a list of names; the chat's own PC is always usable on top of it.
   Saved on the PC that hosts the project (POST /api/claude/pcs), per chat with a per-project default. */
const sameName = (a, b) => String(a).toLowerCase() === String(b).toLowerCase();
const pcsKey = (v) => (v === "all" ? "all" : JSON.stringify([...(v || [])].map((x) => x.toLowerCase()).sort()));
function chatPcs() {
  const k = curKey();
  if (P.pcsSel[k] !== undefined) return P.pcsSel[k];
  const s = pjSession();
  if (s && s.pcs !== undefined) return s.pcs;
  return pjProject(P.sel.pc, P.sel.key)?.pcs ?? "all";
}
function pcsLabel(v, home) {
  return v === "all" ? "hepsi" : [home, ...(v || []).filter((x) => !sameName(x, home))].join(", ");
}
function pcChips(scope, sel, home) {
  const all = sel === "all", list = all ? [] : sel || [], where = scope === "chat" ? "bu sohbette" : "yeni sohbetlerde";
  const names = [...S.machines.map((m) => m.name), ...list.filter((n) => !S.machines.some((m) => sameName(m.name, n)))];
  const chips = names.map((n) => {
    const m = S.machines.find((x) => sameName(x.name, n));
    const isHome = sameName(n, home), on = isHome || all || list.some((x) => sameName(x, n));
    const why = isHome ? "" : !m ? "tanınmıyor" : S.online[n] === false ? "çevrimdışı" : S.access[n]?.models_allowed === false ? "modellere kapalı" : "";
    const title = isHome ? (scope === "chat" ? `Bu sohbet ${n} PC'sinde çalışır; o PC her zaman kullanılabilir (kapatılamaz)` : `Bu proje ${n} PC'sinde; sohbetleri orada çalışır ve o PC her zaman kullanılabilir (kapatılamaz)`)
      : why === "modellere kapalı" ? `${n} modellere kapalı (Claude → Ajan erişimi); seçili olsa da kullanılamaz`
      : why ? `${n}: ${why}` : `${n} ${where} ${on ? "kullanılabilir (kapatmak için tıkla)" : "kapalı (açmak için tıkla)"}`;
    return `<button type="button" class="pchip ${m ? m.cls : ""}${on ? " on" : ""}${isHome ? " home" : ""}${why ? " na" : ""}" data-pcscope="${scope}" data-pcchip="${esc(n)}" ${isHome ? "disabled" : ""} title="${esc(title)}">${esc(n)}${isHome ? ` <small>· ${scope === "chat" ? "çalıştığı PC" : "projenin PC'si"}</small>` : why ? ` <small>${esc(why)}</small>` : ""}</button>`;
  });
  return `<button type="button" class="pchip all${all ? " on" : ""}" data-pcscope="${scope}" data-pcall title="Evdeki bütün PC'ler, sonradan eklenenler dahil">Hepsi</button>${chips.join("")}`;
}
function pcsToggle(cur, name, all, home) {
  if (all) return cur === "all" ? [] : "all";
  const others = S.machines.map((m) => m.name).filter((n) => !sameName(n, home));
  if (cur === "all") return others.filter((n) => !sameName(n, name));
  return cur.some((x) => sameName(x, name)) ? cur.filter((x) => !sameName(x, name)) : [...cur, name];
}
function pcsMsgHtml(k) {
  const msg = P.pcsMsg[k];
  return msg ? `<span class="${msg.err ? "errtxt" : "faint"} small">${esc(msg.text)}</span>` : "";
}
function pjDrawPcs() {
  const box = $(".pj-pcs");
  if (!box || !P.sel.sid) return;
  const k = curKey(), home = P.sel.pc, s = pjSession();
  const missing = P.sel.sid === "yeni" ? pjProject(home, P.sel.key)?.exists === false : s ? s._exists === false : false;
  if (missing) return patch(".pj-pcs", ""); // this chat cannot run here (its folder is on another PC or gone)
  patch(".pj-pcs", `<span class="faint small" title="Bu sohbetteki Claude ikiz araçlarıyla yalnızca bu PC'lere dokunabilir">Bu sohbetin kullanabileceği PC'ler</span>${pcChips("chat", chatPcs(), home)}${pcsMsgHtml("chat:" + k)}`);
}
async function pjPcsClick(scope, name, all) {
  const { pc, key, sid } = P.sel;
  const m = mach(pc);
  if (!m) return;
  if (scope === "chat") {
    const k = curKey(), next = pcsToggle(chatPcs(), name, all, pc);
    P.pcsSel[k] = next;
    if (sid === "yeni") { P.pcsMsg["chat:" + k] = { text: "ilk mesajla birlikte kaydedilir" }; pjDrawPcs(); return; }
    P.pcsMsg["chat:" + k] = { text: "kaydediliyor…" };
    pjDrawPcs();
    try {
      await post(m, "/api/claude/pcs", { session_id: sid, cwd: pjCwd(), pcs: next });
      const s = (P.projects[pc] || []).flatMap((p) => p.sessions).find((x) => x.id === sid);
      if (s) { s.pcs = next; s.pcs_saved = true; delete P.pcsSel[k]; }
      P.pcsMsg["chat:" + k] = { text: "kaydedildi" };
      setTimeout(() => { if (P.pcsMsg["chat:" + k]?.text === "kaydedildi") { delete P.pcsMsg["chat:" + k]; pjDrawPcs(); } }, 2500);
    } catch (e) {
      delete P.pcsSel[k];
      P.pcsMsg["chat:" + k] = { err: true, text: `Kaydedilemedi: ${e.message}` };
    }
    pjDrawPcs();
    return;
  }
  const p = (P.projects[pc] || []).find((x) => x.cwd === key);
  if (!p) return;
  const mk = `proj:${pc}|${key}`, next = pcsToggle(p.pcs ?? "all", name, all, pc);
  P.pcsMsg[mk] = { text: "kaydediliyor…" };
  pjDrawSide();
  try {
    await post(m, "/api/claude/pcs", { cwd: key, pcs: next });
    p.pcs = next; p.pcs_saved = true;
    for (const s of p.sessions) if (!s.pcs_saved) s.pcs = next;
    P.pcsMsg[mk] = { text: "kaydedildi; yeni sohbetler bununla başlar" };
  } catch (e) { P.pcsMsg[mk] = { err: true, text: `Kaydedilemedi: ${e.message}` }; }
  pjDrawSide();
  pjDrawSet();
}

function pjBadge() {
  const ids = new Set();
  for (const [pc, list] of Object.entries(S.runsList)) for (const r of list || []) if (r.state === "running") ids.add(`${pc}|${r.id}`);
  for (const r of Object.values(P.runs)) {
    const k = `${r.pc}|${r.id}`;
    if (r.run.state === "running") ids.add(k); else ids.delete(k);
  }
  $("#proj-count").textContent = ids.size || "";
}

function cliProblem(pc) {
  const c = P.cli[pc];
  if (!c || c.found === undefined) return null;
  return !c.found ? "notfound" : !c.logged_in ? "login" : null;
}
function cliBanner(pc, full) {
  const p = cliProblem(pc), m = mach(pc);
  if (!p || !m) return "";
  if (p === "notfound") {
    const err = P.cli[pc].error || "";
    const cfgErr = /config\.json/.test(err) ? ` <span class="faint">(${esc(err)})</span>` : "";  // a wrong claude.path is a different fix
    return `<div class="banner">${badge(m)}<span><b>Bu PC'de Claude Code kurulu değil.</b> <b>${esc(pc)}</b> PC'sinde Claude masaüstü uygulamasını aç ve <b>Code</b> sekmesini bir kez aç (Claude Code'u uygulama o sırada indirir); ya da Claude Code'u kur. Sonra "Yeniden kontrol et"e bas. Ardından bu PC'de bir kez giriş yapman gerekecek.${cfgErr}</span>
      <button class="sm primary" data-recheck="${esc(pc)}">Yeniden kontrol et</button></div>`;
  }
  const msg = P.loginMsg[pc];
  const text = full ? `<b>Bu PC'de Claude Code girişi yapılmamış.</b> Uzaktan çalıştırmak için bu PC'de bir kez giriş gerekir. "Giriş yap"a basınca <b>${esc(pc)}</b> ekranında bir pencere açılır; girişi orada, o PC'nin tarayıcısında tamamlarsın. Bir kez yapman yeterli.`
    : `<b>Claude Code girişi yok.</b> Uzaktan çalıştırmak için gerekli (bir kez).`;
  return `<div class="banner">${badge(m)}<span>${text}${msg ? `<br><span class="${msg.err ? "errtxt" : "faint"}">${esc(msg.text)}</span>` : ""}</span>
    ${msg && !msg.err ? `<button class="sm" data-recheck="${esc(pc)}">Yeniden kontrol et</button>` : `<button class="sm primary" data-login="${esc(pc)}">Giriş yap</button>`}</div>`;
}

async function pjLoadCli(pc, refresh = false) {
  const m = mach(pc);
  if (!m) return;
  try { P.cli[pc] = await api(m, `/api/claude/cli${refresh ? "?refresh=1" : ""}`); }
  catch (e) { if (!(e instanceof TypeError)) P.cli[pc] = { error: e.message }; }
  P.cliAt[pc] = Date.now();
  if (P.cli[pc]?.logged_in) {
    delete P.loginMsg[pc];
    for (const k of Object.keys(P.errs)) if (k.startsWith(`${pc}|`) && /log ?in|giriş|oturum/i.test(P.errs[k])) delete P.errs[k];
  }
  pjDraw();
}

async function pjLogin(pc) {
  try {
    await post(mach(pc), "/api/claude/login");
    P.loginMsg[pc] = { text: `${pc} ekranında giriş penceresi açıldı. Girişi orada bitir, sonra "Yeniden kontrol et"e bas.` };
  } catch (e) { P.loginMsg[pc] = { err: true, text: `Giriş penceresi açılamadı: ${e.message}` }; }
  pjDraw();
}

function mountProjeler(parts) {
  $("#view").innerHTML = `<div class="pj">
    <div class="card pj-side">
      <div class="pj-filter">
        <select id="pj-pc" title="PC'ye göre süz"><option value="">Tüm PC'ler</option>${S.machines.map((m) => `<option value="${esc(m.name)}">${esc(m.name)}</option>`).join("")}</select>
        <input id="pj-q" type="search" placeholder="Proje ya da sohbet ara…" spellcheck="false" autocomplete="off">
      </div>
      <div class="pj-banners"></div>
      <div class="pj-phead"></div>
      <div class="pj-defbox set-box" hidden></div>
      <div class="pj-list"></div>
    </div>
    <div class="card pj-main">
      <div class="pj-head"></div>
      <div class="chat-wrap"><div class="chat-log"><div class="tr-items"></div><div class="run-items"></div></div>
        <button class="sm jump" hidden>↓ Yeni mesajlar</button></div>
      <div class="pj-note"></div>
      <div class="composer">
        <div class="pj-queue"></div>
        <div class="pj-ctx"></div>
        <div class="pj-set set-box" hidden></div>
        <textarea id="pj-text" rows="2" placeholder="Claude'a ne yapmasını istiyorsun? (Ctrl+Enter gönderir)" spellcheck="false"></textarea>
        <div class="pj-sendhint small faint"></div>
        <div class="row pj-actions">
          <button type="button" class="sm ghost" id="pj-cfg" aria-expanded="false" title="Bu sohbetin ayarları"><span class="pj-sum"></span></button>
          <label class="inline pj-fork" hidden title="Sohbet başka yerde açıkken onu bozmadan kopyasında devam eder"><input type="checkbox" id="pj-fork"> Kopya olarak devam et</label>
          <span class="spacer"></span>
          <button class="danger" id="pj-stop">Durdur</button>
          <button class="sm ghost danger" id="pj-kill" hidden title="Claude'u ve başlattığı bütün arka plan işlerini kapatır">Her şeyi kapat</button>
          <button id="pj-queue" hidden title="Mesaj bu iş bitince ayrı bir çalıştırma olarak gönderilir">Kuyruğa al</button>
          <button class="primary" id="pj-send">Gönder</button>
        </div>
      </div>
    </div></div>`;
  P.sig = {};
  P.sel = { pc: null };
  $(".pj-set").innerHTML = setFormHtml("chat");
  $(".pj-defbox").innerHTML = setFormHtml("project");
  wireForm($(".pj-set"), "chat");
  wireForm($(".pj-defbox"), "project");
  $("#pj-pc").value = P.pc;
  $("#pj-q").value = P.q;
  $("#pj-pc").onchange = (e) => { P.pc = e.target.value; pjDraw(); };
  $("#pj-q").oninput = (e) => { P.q = e.target.value; pjDraw(); };
  const ta = $("#pj-text"), log = $(".chat-log");
  const grow = () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight + 2, Math.max(120, innerHeight * 0.35)) + "px"; };
  ta.oninput = () => { const st = nearBottom(log); P.drafts[curKey()] = ta.value; saveDrafts(); grow(); if (st) log.scrollTop = log.scrollHeight; };
  ta.onkeydown = (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); pjSend(); } };
  $("#pj-send").onclick = () => pjSend();
  $("#pj-queue").onclick = () => pjSend(null, true);
  $("#pj-stop").onclick = () => pjStop(false);
  $("#pj-kill").onclick = () => pjStop(true);
  wireQueue();
  $("#pj-cfg").onclick = () => { pjTogglePop(!P.pop); };
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && P.pop && $(".pj")) pjTogglePop(false); });
  // $(".pj"): a late scroll event can arrive after the view changed
  log.onscroll = () => { if ($(".pj") && nearBottom(log)) { $(".jump").hidden = true; if (P.stale) { P.stale = false; pjLoadTranscript(); } } };
  $(".jump").onclick = () => { $(".jump").hidden = true; log.scrollTop = log.scrollHeight; };
  $(".pj").onclick = (e) => {
    if (P.pop && !e.target.closest(".pj-set, #pj-cfg")) pjTogglePop(false); // a click anywhere else closes the settings
    const t = e.target.closest("button, a");
    if (!t) return;
    const d = t.dataset;
    if (d.all != null) { P.forceAll = true; setTimeout(() => { P.forceAll = false; }, 600); } // a merged card opens on "Tümü"
    if (d.compact != null) pjCompact();
    else if (d.pcscope) pjPcsClick(d.pcscope, d.pcchip, d.pcall != null);
    else if (d.login) pjLogin(d.login);
    else if (d.defbox != null) pjToggleDef();
    else if (d.arch != null) { P.showArch = !P.showArch; pjDrawSide(); }
    else if (d.agents != null) { const [a, b] = P.curAg || [P.sel.pc, P.sel.key]; setAgentOpen(a, b, !isAgentOpen(a, b)); pjDrawSide(); }
    else if (d.tab != null) pjTab(d.tab);
    else if (d.hidden != null) { P.showHidden = !P.showHidden; pjDrawSide(); }
    else if (d.hideproj != null) pjHideProject();
    else if (d.recheck) pjLoadCli(d.recheck, true);
    else if (d.older != null) pjLoadTranscript({ older: true });
    else if (d.retry != null) pjLoadTranscript();
    else if (d.dismiss != null) { delete P.errs[curKey()]; pjDrawHead(); }
    else if (d.files != null) {
      const [pc, cwd] = [P.sel.pc, pjProject(P.sel.pc, P.sel.key)?.cwd];
      S.files[pc] = { path: cwd }; S.filesFocus = pc; location.hash = "#dosyalar";
    } else if (d.go) location.hash = d.go;
  };
  $(".pj").onchange = (e) => {
    if (e.target.dataset.newpc == null || !P.curMp) return;
    const mp = P.curMp, x = mp.members.find((y) => y.pc === e.target.value);
    if (!x) return;
    newPcSet(mp.id, x.pc);
    P.allMid = mp.id;
    location.hash = pjHash(x.pc, x.key);
  };
  pjRoute(parts);
  pollProjects();
}

function pjTab(name) { // "" = Tümü, else a PC of the merged project
  const mp = P.curMp;
  if (!mp) return;
  if (!name) { P.allMid = mp.id; pjDraw(); return; }
  const x = mp.members.find((y) => y.pc === name);
  if (!x) return;
  P.allMid = null;
  const h = pjHash(x.pc, x.key);
  if (decodeURIComponent(location.hash) === decodeURIComponent(h)) pjDraw(); else location.hash = h;
}

function pjRoute([pc = "", key = "", sid = ""] = []) {
  P.owner = pjOwners();
  P.merged = pjMerge(S.machines);
  const mid = pjMergedOf(pc, key)?.id;
  if (P.forceAll && mid) P.allMid = mid; else if (P.allMid && mid !== P.allMid) P.allMid = null; // a link to one PC's project opens that PC's tab
  P.forceAll = false;
  const same = P.sel.pc === pc && P.sel.key === key && P.sel.sid === sid;
  P.sel = { pc, key, sid };
  const root = $(".pj");
  root.classList.toggle("has-chat", !!sid);
  root.classList.toggle("has-project", !!key);
  if (!same) pjOpenChat();
  pjDraw();
  if (key) $(".pj-list").scrollTop = 0;
}

function pjDraw() {
  if (!$(".pj")) return;
  P.owner = pjOwners();
  P.merged = pjMerge(S.machines);
  pjDrawSide();
  pjDrawHead();
  pjCleanSets();
  pjDrawSet();
  pjDrawCtx();
}

function pjDrawSide() {
  const shown = S.machines.filter((m) => !P.pc || m.name === P.pc);
  const banners = shown.filter((m) => !P.sel.key || m.name === P.sel.pc).map((m) => {
    if (S.online[m.name] === false) return `<div class="pcline">${badge(m)}<span class="faint">PC'ye ulaşılamıyor; açılınca projeleri burada görünür.</span></div>`;
    if (P.perr[m.name]) return `<div class="pcline">${badge(m)}<span class="errtxt">${esc(P.perr[m.name])}</span></div>`;
    if (!P.projects[m.name]) return `<div class="pcline">${badge(m)}<span class="faint">yükleniyor…</span></div>`;
    return P.sel.sid && m.name === P.sel.pc ? "" : cliBanner(m.name, false); // the open chat shows the full one
  }).join("");
  patch(".pj-banners", banners);
  $(".pj-filter").hidden = !!P.sel.key;
  const { pc, key, sid } = P.sel;
  if (!key) patch(".pj-phead", "");
  if (!key) {
    const q = P.q.trim().toLocaleLowerCase("tr");
    const hit = (p) => [p.name, p.cwd, p.branch, ...p.sessions.map((s) => s.name)].some((x) => String(x || "").toLocaleLowerCase("tr").includes(q));
    const all = pjMerge(shown).filter((mp) => !q || mp.members.some(hit)).sort((a, b) => b.last - a.last);
    // hidden stays per PC: a card shows the PCs that did not hide it; all hidden -> the hidden group
    const rows = all.filter((mp) => mp.members.some((p) => !p.archived)).map((mp) => (mp.members.every((p) => !p.archived) ? mp : { ...mp, members: mp.members.filter((p) => !p.archived) }));
    const hid = all.filter((mp) => mp.members.every((p) => p.archived));
    const loaded = shown.some((m) => P.projects[m.name]);
    const hidden = hid.length ? `<button type="button" class="sm ghost arch-toggle" data-hidden aria-expanded="${P.showHidden}">${P.showHidden ? "▾" : "▸"} Gizlenen projeler (${hid.length})</button>${P.showHidden ? hid.map((mp) => projCard(mp, true)).join("") : ""}` : "";
    patch(".pj-list", (rows.length ? rows.map((mp) => projCard(mp)).join("") : hid.length ? "" : `<div class="empty">${!loaded ? "Yükleniyor…" : q ? "Aramaya uyan proje yok" : "Claude sohbeti olan proje yok"}</div>`) + hidden);
    return;
  }
  const m = mach(pc), p = pjProject(pc, key);
  if (!p) {
    patch(".pj-phead", "");
    patch(".pj-list", `<a class="back" href="#projeler">← Projeler</a><div class="empty">${!P.projects[pc] || S.online[pc] === false ? (S.online[pc] === false ? `${esc(pc)} adlı PC'ye ulaşılamıyor` : "Yükleniyor…") : "Bu proje artık listede yok"}</div>`);
    return;
  }
  const mp = pjMergedOf(pc, key), multi = !!mp && mp.members.length > 1, isAll = multi && P.allMid === mp.id;
  P.curMp = multi ? mp : null;
  P.curAg = isAll ? ["*", mp.id] : [pc, key];
  const at = multi ? ` (${esc(pc)})` : ""; // the PC an action acts on, named on every action button of a merged project
  const canNew = !p.scratch && p.exists;
  const pairs = (isAll ? mp.members : [p]).flatMap((x) => x.sessions.map((s) => [x, s]));
  if (isAll) pairs.sort((a, b) => b[1].since - a[1].since);
  const live = pairs.filter(([, s]) => !s.archived || s.id === sid), arch = pairs.filter(([, s]) => s.archived && s.id !== sid);
  const mine = live.filter(([, s]) => !s.agent), subs = live.filter(([, s]) => s.agent);
  const subOpen = isAgentOpen(...P.curAg) || subs.some(([, s]) => s.id === sid); // the open chat must stay visible
  const row = ([x, s]) => chatRow(x, s, isAll);
  const subHtml = subs.length ? `<button type="button" class="sm ghost arch-toggle" data-agents aria-expanded="${subOpen}">${subOpen ? "▾" : "▸"} Alt ajan sohbetleri (${subs.length})</button>${subOpen ? subs.map(row).join("") : ""}` : "";
  const chats = mine.map(row).join("") + subHtml + (arch.length ? `<button type="button" class="sm ghost arch-toggle" data-arch aria-expanded="${P.showArch}">${P.showArch ? "▾" : "▸"} Arşivlenmiş sohbetler (${arch.length})</button>${P.showArch ? arch.map(row).join("") : ""}` : "");
  const tabs = multi ? `<div class="row pj-tabs" role="tablist"><button type="button" class="sm ghost tab${isAll ? " on" : ""}" data-tab="" role="tab" aria-selected="${isAll}">Tümü</button>${mp.members.map((x) => `<button type="button" class="sm ghost tab${!isAll && x.pc === pc ? " on" : ""} ${mach(x.pc)?.cls || ""}" data-tab="${esc(x.pc)}" role="tab" aria-selected="${!isAll && x.pc === pc}">${esc(x.pc)}</button>`).join("")}</div>` : "";
  const pcPick = isAll && !p.scratch ? `<label class="inline small faint pj-newpc">PC: <select data-newpc title="Aşağıdaki düğmeler bu PC'de çalışır">${mp.members.map((x) => `<option value="${esc(x.pc)}"${x.pc === pc ? " selected" : ""}>${esc(x.pc)}</option>`).join("")}</select></label>` : "";
  const memberLine = (x) => `<div class="pcl"><b class="pcl-n ${mach(x.pc)?.cls || ""}">${esc(x.pc)}</b>${x.scratch ? `<span class="faint small">${x.sessions.length} sohbet</span>` : `<span class="mono faint path" title="${esc(x.cwd)}">${esc(x.cwd)}</span>`}${x.branch ? `<span class="chip">⎇ ${esc(x.branch)}</span>` : ""}${x.archived ? `<span class="chip">gizli</span>` : ""}${!x.exists && !x.scratch ? `<span class="chip warn">klasör yok</span>` : ""}</div>`;
  const pending = sid === "yeni" ? `<a class="crow sel" href="${pjHash(pc, key, "yeni")}"><div class="ctitle">Yeni sohbet</div><div class="faint">${multi ? `${esc(pc)} PC'sinde ` : ""}ilk mesajı yazınca başlar</div></a>` : "";
  patch(".pj-phead", `<div class="phead ${m && !isAll ? m.cls : ""}">
      <a class="back" href="#projeler">← Projeler</a>
      <div class="row"><b class="pname">${esc(p.name)}</b>${isAll ? mp.members.map((x) => badge(mach(x.pc))).join("") : m ? badge(m) : ""}${!isAll && p.archived ? `<span class="chip">gizli</span>` : ""}${!isAll && p.branch ? `<span class="chip">⎇ ${esc(p.branch)}</span>` : ""}${!isAll && !p.exists ? `<span class="chip warn">klasör bu PC'de yok</span>` : ""}</div>
      ${tabs}
      ${isAll ? (p.scratch ? `<div class="faint">Claude uygulamasında klasör seçmeden açılan sohbetler.</div>` : "") + mp.members.map(memberLine).join("") : p.scratch ? `<div class="faint">Claude uygulamasında klasör seçmeden açılan sohbetler.</div>` : `<div class="mono faint path" title="${esc(p.cwd)}">${esc(p.cwd)}</div>`}
      <div class="row pj-acts" style="margin-top:8px">
        ${pcPick}
        ${canNew ? `<button class="primary sm" data-go="${esc(pjHash(pc, key, "yeni"))}">+ Yeni sohbet${at}</button>` : ""}
        ${p.scratch ? "" : `<button class="sm" data-files ${p.exists ? "" : "disabled"}>Dosyaları aç${at}</button>`}
        ${p.scratch || p.archived === undefined ? "" : `<button class="sm ghost" data-hideproj title="${p.archived ? "Proje proje listesinde yeniden görünür" : "Projeyi proje listesinden gizler; hiçbir şey silinmez ya da taşınmaz. Listenin altında 'Gizlenen projeler' ile görülür"}">${p.archived ? "Göster" : "Projeyi gizle"}${at}</button>`}
      </div>
      ${P.projMsg[`${pc}|${key}`] ? `<div class="small errtxt">${esc(P.projMsg[`${pc}|${key}`])}</div>` : ""}
      ${canNew ? `<button type="button" class="sm ghost defbtn${P.defOpen ? " on" : ""}" data-defbox aria-expanded="${P.defOpen}" title="Bu projede açılan yeni sohbetlerin model, izin, PC ve diğer ayarları"><span class="faint">Yeni sohbetlerin varsayılanı${at}:</span> <span class="defsum">${esc(setSummary("project"))}</span></button>` : ""}</div>`);
  if (!canNew && P.defOpen) $(".pj-defbox").hidden = true;
  patch(".pj-list", `${pending}${chats || `<div class="empty">Sohbet yok</div>`}`);
}

function projCard(mp, dim) { return mp.members.length === 1 ? projRow(mp.members[0], dim) : mergedRow(mp, dim); }

function mergedRow(mp, dim) {
  const ms = mp.members, ss = ms.flatMap((p) => p.sessions.map((s) => [p, s]));
  const subs = ss.filter(([, s]) => s.agent).length, mine = ss.length - subs;
  const running = ss.some(([p, s]) => runningOn(p.pc, s.id)), live = ss.some(([, s]) => s.live && s.status === "busy");
  const to = pjCardMember(mp);
  return `<a class="prow merged${dim ? " dim" : ""}" href="${pjHash(to.pc, to.key)}" data-all>
    <div class="row"><span class="pname">${esc(mp.name)}</span>${ms.map((p) => badge(mach(p.pc))).join("")}<span class="spacer"></span>
      ${running ? `<span class="state busy">uzaktan çalışıyor</span>` : live ? `<span class="state busy">uygulamada çalışıyor</span>` : ""}</div>
    <div class="row meta"><span>${mine} sohbet${subs ? ` · ${subs} alt ajan` : ""}</span><span>· ${esc(ago(mp.last))}</span></div>
    ${ms.map((p) => `<div class="pcl"><b class="pcl-n ${mach(p.pc).cls}">${esc(p.pc)}</b>${p.scratch ? `<span class="faint small">${p.sessions.length} sohbet</span>` : `<span class="mono faint path" title="${esc(p.cwd)}">${esc(p.cwd)}</span>`}${p.branch ? `<span class="chip">⎇ ${esc(p.branch)}</span>` : ""}${!p.exists && !p.scratch ? `<span class="chip warn">klasör yok</span>` : ""}</div>`).join("")}</a>`;
}

function projRow(p, dim) {
  const m = mach(p.pc);
  const subs = p.sessions.filter((s) => s.agent).length, mine = p.sessions.length - subs;
  const running = p.sessions.some((s) => runningOn(p.pc, s.id));
  const live = p.sessions.some((s) => s.live && s.status === "busy");
  return `<a class="prow ${m.cls}${dim ? " dim" : ""}" href="${pjHash(p.pc, p.key)}">
    <div class="row"><span class="pname">${esc(p.name)}</span>${badge(m)}<span class="spacer"></span>
      ${running ? `<span class="state busy">uzaktan çalışıyor</span>` : live ? `<span class="state busy">uygulamada çalışıyor</span>` : ""}</div>
    <div class="row meta">${p.branch ? `<span class="chip">⎇ ${esc(p.branch)}</span>` : ""}${!p.exists ? `<span class="chip warn">klasör yok</span>` : ""}
      <span>${mine} sohbet${subs ? ` · ${subs} alt ajan` : ""}</span><span>· ${esc(ago(p.last))}</span></div>
    ${p.scratch ? "" : `<div class="mono faint path" title="${esc(p.cwd)}">${esc(p.cwd)}</div>`}</a>`;
}

function chatRow(p, s, showPc) {
  const sel = P.sel.sid === s.id;
  const st = runningOn(p.pc, s.id) ? `<span class="state busy">uzaktan çalışıyor</span>`
    : s.live && s.status === "busy" ? `<span class="state busy">uygulamada çalışıyor</span>`
    : s.live ? `<span class="state idle">uygulamada açık</span>` : s.archived ? `<span class="chip">arşivde</span>` : "";
  const nq = P.queue[p.pc]?.[s.id]?.items.length;
  const par = s.agent && s.parent ? pjSessionById(p.pc, s.parent) : null;
  const preview = s.last_reply || s.last_prompt;
  return `<a class="crow ${sel ? "sel" : ""}" href="${pjHash(p.pc, p.key, s.id)}">
    <div class="row"><span class="ctitle">${esc(s.name || "İsimsiz sohbet")}</span><span class="spacer"></span>${nq ? `<span class="chip" title="Bu sohbette kuyrukta bekleyen mesaj var">${nq} kuyrukta</span>` : ""}${st}</div>
    ${s.agent && s.parent ? `<div class="cparent small faint" title="Bu sohbeti başlatan sohbet">↳ ${esc(par ? par.name : s.parent.slice(0, 8))}</div>` : ""}
    ${preview ? `<div class="creply">${esc(preview.replace(/[*`#>|]+/g, "").trim())}</div>` : ""}
    <div class="faint small">${showPc && mach(p.pc) ? badge(mach(p.pc)) + " " : ""}${esc(ago(s.since))}${s.size ? ` · ${fmtBytes(s.size)}` : ""}${p.scratch && !s._exists ? " · klasör yok" : ""}</div></a>`;
}

function pjDrawHead() {
  if (!$(".pj")) return;
  const { pc, key, sid } = P.sel;
  const m = mach(pc), s = pjSession(), p = pjProject(pc, key);
  $(".pj-main").className = `card pj-main ${m ? m.cls : ""}`;
  const run = pjActiveRun();
  const log = $(".chat-log"), stick = nearBottom(log);
  if (!sid) {
    patch(".pj-head", "");
    patch(".pj-note", "");
    $(".composer").hidden = true;
    return;
  }
  const title = sid === "yeni" ? "Yeni sohbet" : s?.name || P.tr?.data?.title || "İsimsiz sohbet";
  const state = run ? `<span class="state busy">uzaktan çalışıyor</span>` : s?.live && s.status === "busy" ? `<span class="state busy">uygulamada çalışıyor</span>`
    : s?.live ? `<span class="state idle">uygulamada açık</span>` : "";
  const cwd = pjCwd();
  patch(".pj-head", `<a class="back" href="${pjHash(pc, key)}">← ${esc(p?.name || "Sohbetler")}</a>
    <div class="row"><b class="ctitle">${esc(title)}</b>${m ? badge(m) : ""}${s?.agent ? `<span class="chip" title="Alt ajan sohbeti: listede 'Alt ajan sohbetleri' altında durur">alt ajan</span>` : ""}${state}${pjCtx()?.model ? `<span class="chip" title="Bu sohbette en son kullanılan model: ${esc(pjCtx().model)}">${esc(deriveModel(pjCtx().model))}</span>` : ""}</div>
    ${cwd ? `<div class="mono faint path" title="${esc(cwd)}">${esc(cwd)}</div>` : ""}`);
  const missing = sid === "yeni" ? p && !p.exists : s ? s._exists === false : false;
  const offline = S.online[pc] === false;
  const busyElsewhere = s?.live && s.status === "busy" && !run;
  const notes = [];
  if (!m) notes.push(`<div class="banner err"><span>${esc(pc)} adlı PC artık listede yok.</span></div>`);
  if (offline) notes.push(`<div class="banner err">${m ? badge(m) : ""}<span>Bu PC'ye şu an ulaşılamıyor. Açılınca (adresi değişse bile) kendiliğinden devam eder.</span></div>`);
  if (!offline) notes.push(cliBanner(pc, true));
  if (missing) notes.push(`<div class="banner err"><span>Bu sohbetin klasörü ${esc(pc)} adlı PC'de yok; burada çalıştırılamaz.</span></div>`);
  if (busyElsewhere) notes.push(`<div class="banner"><span>Bu sohbet şu an ${esc(pc)} üzerindeki Claude uygulamasında çalışıyor. Bitmesini bekle ya da "Kopya olarak devam et"i işaretleyip gönder.</span></div>`);
  if (P.errs[curKey()]) notes.push(`<div class="banner err"><span><b>Gönderilemedi:</b> ${esc(P.errs[curKey()])}</span><button class="sm ghost" data-dismiss title="Kapat">✕</button></div>`);
  patch(".pj-note", notes.join(""));
  $(".composer").hidden = false;
  $(".pj-fork").hidden = !(sid !== "yeni" && s?.live);
  const rr = run?.run, live = !!(rr && rr.stream && rr.can_send), qs = P.queue[pc]?.[sid];
  $("#pj-send").disabled = !m || P.sending || missing || offline;
  $("#pj-send").textContent = P.sending ? "Gönderiliyor…" : run ? (live ? "Gönder" : "Kuyruğa al") : qs ? "Kuyruğa ekle" : "Gönder";
  $("#pj-queue").hidden = !live;
  $("#pj-queue").disabled = $("#pj-send").disabled;
  // soft stop (cuts the current step, process and background work stay) only while Claude is in a step of a streaming run
  const soft = !!(rr && rr.stream && rr.can_send && rr.phase === "working");
  $("#pj-stop").hidden = !run;
  $("#pj-stop").disabled = !run || P.stopping;
  $("#pj-stop").textContent = soft || !rr?.bg ? "Durdur" : `Durdur · ${rr.bg} arka plan işi de kapanır`;
  $("#pj-stop").title = soft ? "Claude'un şu anki adımını durdurur. Claude ve arka plandaki işleri açık kalır; sonra yeni mesaj yazabilirsin."
    : "Claude'u ve başlattığı bütün arka plan işlerini kapatır.";
  $("#pj-kill").hidden = !soft;
  let hint = "";
  if (run) {
    hint = live ? `${pc} üzerinde Claude çalışıyor. "Gönder" mesajı çalışan Claude'a iletir (Claude bir sonraki araç adımında okur); "Kuyruğa al" mesajı bu iş bitince ayrı bir çalıştırma olarak gönderir.`
      : rr.stream_off ? `${rr.stream_off}; mesajın kuyruğa alınır ve iş bitince kendiliğinden gönderilir.`
      : rr.stream ? "Claude bu işi bitiriyor; mesajın kuyruğa alınır ve iş bitince gönderilir."
      : `Bu çalışma çalışırken yeni mesaj almıyor; mesajın ${pc} üzerinde kuyruğa alınır ve iş bitince kendiliğinden gönderilir.`;
  } else if (qs?.held) hint = "Kuyrukta bekleyen mesajlar var; yeni mesajın onların arkasına eklenir. Başlatmak için kuyruktaki Başlat'a bas.";
  const sn = P.sendNote[curKey()];
  if (sn && Date.now() - sn.at < 15000) hint = sn.text;
  patch(".pj-sendhint", esc(hint));
  pjDrawQueue();
  if (stick) log.scrollTop = log.scrollHeight; // banners above the composer shrink the log: keep the end in view
}

/* ---------- chat settings: model & thinking, permissions & PCs, advanced, chat actions ----------
   One form, mounted once per scope: "chat" (in the composer, .pj-set) and "project" (the project's defaults for
   new chats, .pj-defbox). What a send uses: the chat's saved value, else its project's default, else the CLI's /
   PC's own default. Saved on the PC that runs the chat (POST /api/claude/settings); what that PC's Claude Code
   can do comes from GET /api/claude/cli (models with their real names, efforts, modes, styles, features), so a PC
   with an older Claude Code simply hides what it cannot do. Polls only patch values: the box stays open, a field
   being edited keeps its text and the scroll does not move. */
const EFFORT_TR = { low: "Düşük", medium: "Orta", high: "Yüksek", xhigh: "Çok yüksek", max: "En yüksek" };
const MODE_SHORT = { auto: "Otomatik", acceptEdits: "Düzenleme izni", bypassPermissions: "İzinsiz", manual: "Elle onay", default: "Varsayılan izin", dontAsk: "Sorma", plan: "Sadece plan" };
const STYLE_TR = { default: "Varsayılan", Proactive: "Girişken", Concise: "Kısa ve öz", Explanatory: "Açıklayıcı", Learning: "Öğretici" };
const STYLE_DESC = { Proactive: "Hemen uygular, araya az girer, planlamak yerine iş yapar.", Concise: "Kısa yanıt verir: önce sonuç, gereksiz anlatım yok.",
  Explanatory: "Uygulama seçimlerini ve koddaki kalıpları açıklar.", Learning: "Ara ara durup küçük kod parçalarını senin yazmanı ister." };
const FAST_WHY = {
  extra_usage_disabled: "bu hesapta ek kullanım kapalı", model_not_allowed: "bu model için açık değil", not_first_party: "yalnızca doğrudan Anthropic API ile",
  disabled_by_env: "o PC'de kapatılmış", preference: "yönetici ayarıyla kapalı", free: "bu planda yok", network_error: "denetlenemedi (ağ hatası)",
  unknown: "şu an kullanılamıyor", pending: "denetleniyor", sdk_opt_in_required: "açılmamış",
};
const EXTRA_KEYS = ["fast", "style", "light", "dirs", "instructions", "max_turns", "budget", "worktree"];
const MODEL_OK = /^[\w.\-\[\]:/]{1,80}$/;
const FAM = { opus: "Opus", sonnet: "Sonnet", haiku: "Haiku", fable: "Fable", mythos: "Mythos" };
// "claude-fable-5-2" -> "Fable 5.2", "claude-opus-4-8[1m]" -> "Opus 4.8 (1M)" (same rule as models.label on the agent)
function deriveModel(id) {
  const s = String(id || ""), one = /\[1m\]$/i.test(s), b = s.replace(/\[1m\]$/i, "");
  let m = b.match(/^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/i), n = null;
  if (m && FAM[m[1].toLowerCase()]) n = `${FAM[m[1].toLowerCase()]} ${m[2]}${m[3] ? "." + m[3] : ""}`;
  else if ((m = b.match(/^claude-(\d)-(\d)-([a-z]+)(?:-\d{8})?$/i)) && FAM[m[3].toLowerCase()]) n = `${FAM[m[3].toLowerCase()]} ${m[1]}.${m[2]}`;
  return n ? n + (one ? " (1M)" : "") : s;
}
// a model the user picked (alias or id) as people say it: "Fable 5.2"; an alias not yet resolved on that PC: "Fable?"
function modelDisplay(c, v) {
  const m = (c?.models || []).find((x) => x.id === v);
  if (m) return m.confirmed || m.group === "older" ? m.label : `${m.label}?`;
  return deriveModel(v);
}
// "PC2" -> "PC2'de", "TEST" -> "TEST'te", "LAPTOP" -> "LAPTOP'ta" (Turkish locative after a PC name)
function pcDe(name) {
  const n = String(name || ""), low = n.toLocaleLowerCase("tr"), last = low.slice(-1);
  const DIG = { 0: "da", 1: "de", 2: "de", 3: "te", 4: "te", 5: "te", 6: "da", 7: "de", 8: "de", 9: "da" };
  if (DIG[last]) return `${n}'${DIG[last]}`;
  const v = (low.match(/[aeıioöuü](?=[^aeıioöuü]*$)/) || ["e"])[0];
  return `${n}'${"fstkçşhp".includes(last) ? "t" : "d"}${"aıou".includes(v) ? "a" : "e"}`;
}
function modelOptText(m, pc) {
  if (m.group === "older") return `${m.label}${m.label !== m.id ? ` · ${m.id}` : ""}`;
  if (m.stale) return `${m.label} · ${m.alias} (${pcDe(pc)}ki Claude Code ${m.stale.version || ""} bu takma adı eski sürüme çözüyor)`;
  if (m.peer && !m.confirmed) return `${m.label} · ${m.id} (${pcDe(pc)} henüz denenmedi)`;
  if (!m.confirmed) return `${m.label} · "${m.id}" (${pcDe(pc)} henüz doğrulanmadı)`;
  return `${m.label} · ${m.resolved}`;
}
const fmtWin = (n) => (n ? fmtTok(n).replace(" milyon", "M").replace(" bin", "K") : "");
function modelHint(c, v, pc) {
  const how = (x) => (x === "run" ? `${pcDe(pc)} bir çalışmada kullanıldı` : `${pcDe(pc)}ki Claude Code ${c.version || ""} ile doğrulandı`);
  const dr = c.default_resolved;
  if (!v) {
    if (dr) return `${dr.id}${dr.window ? ` · ${fmtWin(dr.window)} bağlam` : ""} · ${how(dr.how)}`;
    return c.model_probe?.running ? `${pc} PC'sinin varsayılan modeli öğreniliyor…` : `${pc} PC'sinin varsayılan modeli henüz öğrenilmedi; ilk çalışmada görünür.`;
  }
  const m = (c.models || []).find((x) => x.id === v);
  if (!m) return `Elle girilen kimlik${deriveModel(v) !== v ? ` (${deriveModel(v)})` : ""}; ${pcDe(pc)} denenmedi.`;
  if (m.group === "older") return `${m.id} · ${pcDe(pc)} daha önce kullanıldı; hesabın erişimi sürmüyor olabilir.`;
  if (m.stale) return `${pcDe(pc)}ki Claude Code ${m.stale.version || c.version || ""} "${m.alias}" takma adını eski sürüme (${m.resolved}) çözüyor; daha yenisi ${m.stale.newer}. Listedeki ${deriveModel(m.stale.newer)} seçeneğini kullan ya da ${pcDe(pc)}ki Claude masaüstü uygulamasını güncelle (takma ad o zaman düzelir).`;
  if (m.peer && !m.confirmed) return `${m.id}${m.window ? ` · ${fmtWin(m.window)} bağlam` : ""} · ${pcDe(m.peer)}ki Claude Code ${m.peer_version || ""} ile doğrulandı; ${pcDe(pc)} henüz denenmedi (tam kimlikle gönderilir).`;
  if (!m.confirmed) return `"${m.id}" takma adının hangi modele gittiği ${pcDe(pc)} henüz doğrulanmadı.`;
  return `${m.resolved}${m.window ? ` · ${fmtWin(m.window)} bağlam` : ""} · ${how(m.how)}${m.alias === "opusplan" ? " · planlarken Opus, uygularken Sonnet" : ""}`;
}
const isSet = (v) => (Array.isArray(v) ? v.length > 0 : v !== "" && v != null);
const pjProjRaw = () => (P.projects[P.sel.pc] || []).find((x) => x.cwd === P.sel.key);
function setGet(scope, k) {
  let v;
  if (scope === "project") v = pjProjRaw()?.settings?.[k];
  else {
    v = P.set[curKey()]?.[k];
    if (v === undefined) v = pjSession()?.settings?.[k];
    if (v === undefined) v = pjProject(P.sel.pc, P.sel.key)?.settings?.[k];
  }
  return v ?? (k === "dirs" ? [] : "");
}
const chatSet = (k) => setGet("chat", k);
function setSrc(k) { // where a chat's value comes from: "chat" / "project" / ""
  if (P.set[curKey()] && k in P.set[curKey()]) return "chat";
  if ((pjSession()?.settings_saved || []).includes(k)) return "chat";
  return pjProject(P.sel.pc, P.sel.key)?.settings && k in pjProject(P.sel.pc, P.sel.key).settings ? "project" : "";
}
function effMode(scope = "chat") {
  const c = P.cli[P.sel.pc] || {}, v = setGet(scope, "mode");
  return (c.modes || []).includes(v) ? v : c.default_mode || "";
}
function setSummary(scope) {
  const c = P.cli[P.sel.pc] || {}, ft = c.features || {}, g = (k) => setGet(scope, k), parts = [];
  const mv = g("model"), dr = c.default_resolved;
  parts.push(mv ? modelDisplay(c, mv) : dr ? dr.label : "Varsayılan model");
  if (c.efforts?.length && g("effort")) parts.push(EFFORT_TR[g("effort")] || g("effort"));
  const mode = scope === "chat" ? effMode() : g("mode");
  if (mode) parts.push(MODE_SHORT[mode] || mode);
  if (scope === "chat") { const pcs = chatPcs(); parts.push(pcs === "all" ? "Tüm PC'ler" : `${new Set([P.sel.pc, ...pcs].map((x) => String(x).toLowerCase())).size} PC`); }
  else { const pcs = pjProjRaw()?.pcs ?? "all"; parts.push(pcs === "all" ? "Tüm PC'ler" : `${new Set([P.sel.pc, ...pcs].map((x) => String(x).toLowerCase())).size} PC`); }
  if (ft.fast && g("fast") === "on") parts.push("Hızlı");
  if (ft.style && g("style")) parts.push(STYLE_TR[g("style")] || g("style"));
  if (ft.light && g("light") === "on") parts.push("Hafif");
  if (ft.max_turns && g("max_turns")) parts.push(`≤${g("max_turns")} tur`);
  if (ft.budget && g("budget")) parts.push(`≤$${g("budget")}`);
  if (ft.dirs && g("dirs").length) parts.push(`+${g("dirs").length} klasör`);
  if (ft.instructions && g("instructions")) parts.push("Talimat");
  if (ft.worktree && g("worktree") === "on" && (scope === "project" || P.sel.sid === "yeni")) parts.push("Worktree");
  return parts.filter(Boolean).join(" · ");
}
const setVal = (el, v) => { if (el && document.activeElement !== el && el.value !== v) el.value = v; }; // never fight the user's focus
function setOpts(el, html, key) { if (el && P.sig[key] !== html) { el.innerHTML = html; P.sig[key] = html; } }
function setFormHtml(scope) {
  const f = (k, label, ctrl, hint = "") => `<div class="set-f" data-f="${k}"><label>${label} <span class="src"></span></label>${ctrl}${hint}</div>`;
  const hint = (k) => `<div class="set-hint small faint" data-h="${k}"></div>`;
  return `<div class="set-sec"><div class="set-h">Model ve düşünme</div><div class="set-grid">
      ${f("model", "Model", `<select data-k="model"></select><input data-k="model_custom" type="text" placeholder="model kimliği, ör. claude-opus-4-8" spellcheck="false" autocomplete="off" hidden>`, hint("model"))}
      ${f("effort", "Akıl yürütme", `<select data-k="effort"></select>`)}
      ${f("fast", "Hızlı mod", `<select data-k="fast"><option value="">Kapalı</option><option value="on">Açık</option></select>`, hint("fast"))}
      ${f("style", "Çıktı stili", `<select data-k="style"></select>`, hint("style"))}
    </div></div>
    <div class="set-sec"><div class="set-h">İzinler ve PC'ler</div><div class="set-grid">${f("mode", "İzin modu", `<select data-k="mode"></select>`)}</div>
      <div class="${scope === "chat" ? "pj-pcs" : "pj-defpcs"}"></div></div>
    <details class="set-sec set-adv"><summary class="set-h">Gelişmiş<span class="adv-sum"></span></summary>
      <div class="set-grid">
        ${f("light", "Hafif mod", `<select data-k="light"><option value="">Kapalı</option><option value="on">Açık: eklentisiz, yalnızca ikiz</option></select>`, `<div class="set-hint small faint">Açıkken kişisel Claude Code ayarları, eklentiler ve ek MCP sunucuları yüklenmez; ikiz bağlı kalır, bağlam küçülür.</div>`)}
        ${f("max_turns", "Tur sınırı", `<input data-k="max_turns" type="number" min="1" max="1000" step="1" placeholder="sınırsız" inputmode="numeric">`)}
        ${f("budget", "Bütçe sınırı ($)", `<input data-k="budget" type="number" min="0.01" max="1000" step="0.01" placeholder="sınırsız" inputmode="decimal">`)}
        ${f("worktree", "Çalışma ağacı", `<select data-k="worktree"><option value="">Proje klasöründe</option><option value="on">Ayrı git worktree'de başlat</option></select>`, `<div class="set-hint small faint">Yalnızca yeni sohbetler için: sohbet projenin .claude\\worktrees altında kendi dalında çalışır.</div>`)}
      </div>
      ${f("dirs", "Ek klasörler", `<textarea data-k="dirs" rows="2" placeholder="Her satıra bir klasör (sohbetin çalıştığı PC'deki tam yol)" spellcheck="false"></textarea>`)}
      ${f("instructions", "Özel talimat", `<textarea data-k="instructions" rows="3" placeholder="Claude'a bu sohbette her mesajda verilecek talimat (ikiz'in kendi notunun ardına eklenir)"></textarea>`)}
    </details>
    ${scope === "chat" ? `<div class="set-sec set-chat"><div class="set-h">Sohbet</div>
      <div class="set-title"><input data-k="title" type="text" maxlength="100" placeholder="Sohbetin adı" spellcheck="false" autocomplete="off" aria-label="Sohbetin adı"><button type="button" class="sm" data-act="rename">Adı kaydet</button></div>
      <div class="set-agent"><label class="inline"><input type="checkbox" data-agent> Alt ajan sohbeti</label>
        <span class="small faint set-agent-h"></span><button type="button" class="sm ghost" data-act="agent-auto" hidden title="Elle verilen kararı kaldırır; ikiz kendisi karar verir">Otomatiğe dön</button></div>
      <div class="row set-acts"><button type="button" class="sm" data-act="fork" title="Konuşmanın tamamını, PC seçimini ve ayarlarını yeni bir sohbete kopyalar; bir şey göndermez">Kopyasını oluştur</button>
        <button type="button" class="sm" data-act="archive"></button>
        <button type="button" class="sm ghost" data-act="reset" title="Bu sohbette kaydedilmiş model ve diğer ayarları siler; sohbet yeniden proje varsayılanlarını kullanır (PC seçimi değişmez)">Proje varsayılanlarına dön</button></div></div>` : ""}
    <div class="small set-msg"></div>
    <div class="small faint">${scope === "chat" ? "Seçimler bu sohbet için kaydedilir. Yeni sohbetler proje varsayılanlarıyla başlar." : "Bu projede yeni açılan sohbetler, ve kendi ayarı olmayan sohbetler, bu ayarları kullanır."}</div>`;
}
function wireForm(el, scope) {
  for (const f of $$("[data-f]", el)) $("select, input, textarea", f)?.setAttribute("aria-label", $("label", f).firstChild.textContent.trim());
  el.addEventListener("change", (e) => {
    const k = e.target.dataset?.k;
    if (!k || k === "title") return;
    let v = e.target.value;
    const ck = `${scope}|${scope === "chat" ? curKey() : P.sel.pc + "|" + P.sel.key}`;
    if (k === "model" && v === "__custom") { P.custom[ck] = true; pjDrawForm(scope); $("[data-k=model_custom]", el).focus(); return; }
    if (k === "model") delete P.custom[ck];
    if (k === "model_custom") {
      v = v.trim();
      if (!v || v === setGet(scope, "model")) return;
      if (!MODEL_OK.test(v)) { pjSetMsg(scope, { err: true, text: "Geçersiz model kimliği (harf, rakam ve . - _ [ ] : / kullanılabilir)" }); return; }
      pjSave(scope, "model", v);
      return;
    }
    if (k === "dirs") v = v.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
    else if (k === "max_turns" || k === "budget") v = v.trim().replace(",", ".");
    pjSave(scope, k, v);
  });
  el.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.target.matches("input[data-k]")) return;
    e.preventDefault();
    if (e.target.dataset.k === "title") pjRename(); else e.target.blur();
  });
  el.addEventListener("click", (e) => {
    const a = e.target.closest("[data-act]")?.dataset.act;
    if (a === "rename") pjRename();
    else if (a === "fork") pjFork();
    else if (a === "archive") pjArchive();
    else if (a === "reset") pjResetChat();
    else if (a === "agent-auto") pjSetAgent(null);
  });
  el.addEventListener("change", (e) => { if (e.target.matches("[data-agent]")) pjSetAgent(e.target.checked); });
}
function pjSetMsg(scope, msg) {
  if (scope === "chat") P.setMsg = msg; else P.defMsg = msg;
  pjDrawForm(scope);
}
function pjTogglePop(on) {
  P.pop = on;
  const log = $(".chat-log"), stick = nearBottom(log);
  $(".pj-set").hidden = !on;
  $("#pj-cfg").setAttribute("aria-expanded", on ? "true" : "false");
  $("#pj-cfg").classList.toggle("on", on);
  if (stick) log.scrollTop = log.scrollHeight;
}
function pjDrawSet() { pjDrawForm("chat"); pjDrawForm("project"); }
function pjDrawForm(scope) {
  const el = scope === "chat" ? $(".pj-set") : $(".pj-defbox");
  if (!el || !P.sel.pc) return;
  if (scope === "chat") {
    if (!P.sel.sid) return;
    $(".pj-sum").textContent = setSummary("chat");
    const mv = chatSet("model"), c0 = P.cli[P.sel.pc] || {};
    $("#pj-cfg").title = `Bu sohbetin ayarları: ${$(".pj-sum").textContent}${mv ? ` (${mv})` : c0.default_resolved ? ` (${c0.default_resolved.id})` : ""}`;
  } else {
    const p = pjProjRaw();
    el.hidden = !P.defOpen || !p || !p.exists || p.scratch || P.sel.key === SCRATCH;
    if (el.hidden) return;
  }
  const c = P.cli[P.sel.pc] || {}, ft = c.features || {}, g = (k) => setGet(scope, k), key = (k) => `${scope}:${k}`;
  const field = (k) => $(`[data-f="${k}"]`, el), input = (k) => $(`[data-k="${k}"]`, el);
  const show = (k, on) => { const x = field(k); if (x) x.hidden = !on; };
  const hint = (k, text) => { const h = $(`[data-h="${k}"]`, el); if (h && h.textContent !== text) h.textContent = text; };
  for (const x of $$("[data-f]", el)) {
    const k = x.dataset.f, src = scope === "chat" && isSet(g(k)) ? setSrc(k) : "";
    const t = src === "chat" ? "· bu sohbet" : src === "project" ? "· proje varsayılanı" : "";
    const s = $(".src", x);
    if (s && s.textContent !== t) s.textContent = t;
  }
  // model (+ the real model behind it)
  const models = c.models || [], dr = c.default_resolved;
  show("model", !!c.found);
  const opt = (m) => `<option value="${esc(m.id)}">${esc(modelOptText(m, P.sel.pc))}</option>`;
  const cur = models.filter((m) => m.group !== "older"), old = models.filter((m) => m.group === "older");
  setOpts(input("model"), `<option value="">${esc(dr ? `Varsayılan · ${dr.label} · ${dr.id}` : c.default_model ? `Varsayılan (${c.default_model})` : "Varsayılan")}</option>` +
    (cur.length ? `<optgroup label="Güncel modeller">${cur.map(opt).join("")}</optgroup>` : "") +
    (old.length ? `<optgroup label="${esc(pcDe(P.sel.pc))} daha önce kullanılanlar">${old.map(opt).join("")}</optgroup>` : "") +
    `<option value="__custom">Başka model kimliği…</option>`, key("model"));
  const mv = g("model"), inList = models.some((x) => x.id === mv);
  const ck = `${scope}|${scope === "chat" ? curKey() : P.sel.pc + "|" + P.sel.key}`, custom = (!!mv && !inList) || !!P.custom[ck];
  setVal(input("model"), custom ? "__custom" : mv);
  input("model_custom").hidden = !custom;
  setVal(input("model_custom"), inList ? "" : mv);
  hint("model", modelHint(c, custom && !mv ? "" : mv, P.sel.pc));
  // effort
  show("effort", !!c.efforts?.length);
  setOpts(input("effort"), `<option value="">Varsayılan</option>` + (c.efforts || []).map((x) => `<option value="${esc(x)}">${esc(EFFORT_TR[x] || x)}</option>`).join(""), key("effort"));
  setVal(input("effort"), (c.efforts || []).includes(g("effort")) ? g("effort") : "");
  // fast mode
  show("fast", !!ft.fast);
  const why = c.fast?.reason;
  hint("fast", why ? `${pcDe(P.sel.pc)} şu an kullanılamıyor: ${FAST_WHY[why] || why}. Açılırsa istenir; Claude Code izin vermezse normal hızda çalışır.` : "Daha hızlı yanıt; ek kullanım olarak ücretlendirilir.");
  setVal(input("fast"), g("fast") === "on" ? "on" : "");
  // output style
  const styles = c.styles || [], sv = g("style");
  show("style", !!ft.style && styles.length > 0);
  setOpts(input("style"), `<option value="">Varsayılan</option>` + styles.filter((x) => x.id !== "default").map((x) => `<option value="${esc(x.id)}">${esc(STYLE_TR[x.id] ? `${STYLE_TR[x.id]} (${x.id})` : x.id)}</option>`).join("") +
    (sv && !styles.some((x) => x.id === sv) ? `<option value="${esc(sv)}">${esc(sv)} (${esc(pcDe(P.sel.pc))} yok)</option>` : ""), key("style"));
  setVal(input("style"), sv);
  hint("style", STYLE_DESC[sv] || styles.find((x) => x.id === sv)?.desc || "");
  // permission mode
  const modes = c.modes || [];
  setOpts(input("mode"), (scope === "project" || !modes.length ? `<option value="">${esc(c.default_mode ? `Varsayılan · ${MODE_TR[c.default_mode] || c.default_mode}` : "Varsayılan")}</option>` : "") +
    modes.map((x) => `<option value="${esc(x)}">${esc(MODE_TR[x] || x)}</option>`).join(""), key("mode"));
  setVal(input("mode"), scope === "chat" ? effMode() : modes.includes(g("mode")) ? g("mode") : "");
  if (scope === "chat") pjDrawPcs();
  else patch(".pj-defbox .pj-defpcs", `<span class="faint small" title="Yeni sohbetler bu seçimle başlar; her sohbette ayrıca değiştirilebilir">Yeni sohbetlerin kullanabileceği PC'ler</span>${pcChips("project", pjProjRaw()?.pcs ?? "all", P.sel.pc)}${pcsMsgHtml(`proj:${P.sel.pc}|${P.sel.key}`)}`);
  // advanced
  const branch = scope === "project" ? pjProjRaw()?.branch : pjProject(P.sel.pc, P.sel.key)?.branch;
  const wt = !!ft.worktree && !!branch && (scope === "project" || P.sel.sid === "yeni");
  const adv = { light: !!ft.light, max_turns: !!ft.max_turns, budget: !!ft.budget, worktree: wt, dirs: !!ft.dirs, instructions: !!ft.instructions };
  for (const [k, on] of Object.entries(adv)) show(k, on);
  $(".set-adv", el).hidden = !Object.values(adv).some(Boolean);
  setVal(input("light"), g("light") === "on" ? "on" : "");
  setVal(input("worktree"), g("worktree") === "on" ? "on" : "");
  setVal(input("max_turns"), String(g("max_turns") || ""));
  setVal(input("budget"), String(g("budget") || ""));
  setVal(input("dirs"), (g("dirs") || []).join("\n"));
  setVal(input("instructions"), g("instructions") || "");
  const advSum = [adv.light && g("light") === "on" && "hafif", adv.max_turns && g("max_turns") && `≤${g("max_turns")} tur`, adv.budget && g("budget") && `≤$${g("budget")}`,
    adv.dirs && g("dirs").length && `${g("dirs").length} klasör`, adv.instructions && g("instructions") && "talimat", wt && g("worktree") === "on" && "worktree"].filter(Boolean).join(" · ");
  const as = $(".adv-sum", el), ast = advSum ? ` · ${advSum}` : "";
  if (as.textContent !== ast) as.textContent = ast;
  // chat actions
  if (scope === "chat") {
    const s = pjSession(), sec = $(".set-chat", el), isNew = P.sel.sid === "yeni" || !s;
    sec.hidden = isNew;
    if (!isNew) {
      $(".set-title", el).hidden = !ft.rename;
      setVal(input("title"), P.titleDraft[curKey()] ?? s.name ?? "");
      $("[data-act=fork]", el).hidden = !ft.fork;
      const arch = $("[data-act=archive]", el), at = s.archived ? "Arşivden çıkar" : "Arşivle";
      if (arch.textContent !== at) arch.textContent = at;
      arch.title = s.archived ? "Sohbet listede yeniden görünür" : "Sohbeti bu paneldeki listeden gizler (Claude uygulamasındaki arşivi değiştirmez); 'Arşivlenmiş sohbetler' altında durur";
      $("[data-act=reset]", el).hidden = !(s.settings_saved || []).length;
      const ag = $(".set-agent", el), cb = $("[data-agent]", el);
      ag.hidden = s.agent === undefined; // an older agent on that PC does not know sub-agent chats
      if (document.activeElement !== cb) cb.checked = !!s.agent;
      $("[data-act=agent-auto]", el).hidden = s.agent_manual === null || s.agent_manual === undefined;
      const ah = s.agent_manual != null ? "elle ayarlandı" : s.agent_by === "ikiz" ? (s.agent ? "başka bir Claude başlattı" : "panelden başlatıldı") : s.agent ? "otomatik: Claude Code ile başlatılmış, başlıksız" : "";
      if ($(".set-agent-h", el).textContent !== ah) $(".set-agent-h", el).textContent = ah;
      const busy = !!pjActiveRun() || S.online[P.sel.pc] === false;
      for (const b of $$("[data-act]", el)) b.disabled = busy || P.acting;
      cb.disabled = P.acting;
    }
  }
  const msg = scope === "chat" ? P.setMsg : P.defMsg;
  patch(scope === "chat" ? ".pj-set .set-msg" : ".pj-defbox .set-msg", msg ? `<span class="${msg.err ? "errtxt" : "faint"}">${esc(msg.text)}</span>` : "");
}
async function pjSave(scope, name, value) {
  const { pc, key, sid } = P.sel, m = mach(pc);
  if (!m) return;
  const done = (text) => { pjSetMsg(scope, { text }); setTimeout(() => { const cur = scope === "chat" ? P.setMsg : P.defMsg; if (cur?.text === text && $(".pj")) pjSetMsg(scope, null); }, 2500); };
  if (scope === "project") {
    const p = pjProjRaw();
    if (!p) return;
    const before = p.settings ? { ...p.settings } : {};
    p.settings = { ...before, [name]: value }; // shown at once; put back if the PC refuses it
    pjSetMsg(scope, { text: "Kaydediliyor…" });
    try {
      await post(m, "/api/claude/settings", { cwd: key, [name]: value });
      for (const s of p.sessions) if (!(s.settings_saved || []).includes(name)) s.settings = { ...(s.settings || {}), [name]: value };
      done("Kaydedildi; yeni sohbetler bununla başlar.");
    } catch (e) { p.settings = before; pjSetMsg(scope, { err: true, text: `Kaydedilemedi: ${e.message}` }); }
    if ($(".pj")) { pjDrawSide(); pjDrawSet(); }
    return;
  }
  if (!sid) return;
  const k = curKey();
  (P.set[k] ||= {})[name] = value;
  if (sid === "yeni") { pjSetMsg(scope, { text: "İlk mesajla birlikte kaydedilir." }); pjDrawHead(); return; }
  pjSetMsg(scope, { text: "Kaydediliyor…" });
  try {
    await post(m, "/api/claude/settings", { session_id: sid, cwd: pjCwd(), [name]: value });
    const s = (P.projects[pc] || []).flatMap((p) => p.sessions).find((x) => x.id === sid);
    if (s) { s.settings = { ...(s.settings || {}), [name]: value }; s.settings_saved = [...new Set([...(s.settings_saved || []), name])]; }
    if (P.set[k]) delete P.set[k][name];
    done("Kaydedildi.");
  } catch (e) {
    if (P.set[k]) delete P.set[k][name];
    pjSetMsg(scope, { err: true, text: `Kaydedilemedi: ${e.message}` });
  }
}
// values a sent run carried stay in P.set until the project list shows them as saved
function pjCleanSets() {
  for (const [k, obj] of Object.entries(P.set)) {
    const [pc, sid] = k.split("|");
    if (sid === "yeni") continue;
    const s = (P.projects[pc] || []).flatMap((p) => p.sessions).find((x) => x.id === sid);
    if (!s) continue;
    for (const n of Object.keys(obj)) if ((s.settings_saved || []).includes(n)) delete obj[n];
    if (!Object.keys(obj).length) delete P.set[k];
  }
}
async function pjChatAct(fn) {
  if (P.acting) return;
  P.acting = true;
  pjDrawForm("chat");
  try { await fn(); } catch (e) { P.setMsg = { err: true, text: e.message }; }
  P.acting = false;
  if ($(".pj")) pjDrawForm("chat");
}
function pjRename() {
  const { pc, sid } = P.sel, k = curKey(), inp = $(".pj-set [data-k=title]");
  const title = (inp?.value || "").trim();
  if (!title || !sid || sid === "yeni") return;
  P.titleDraft[k] = title;
  return pjChatAct(async () => {
    P.setMsg = { text: "Ad veriliyor…" };
    pjDrawForm("chat");
    try {
      const r = await post(mach(pc), "/api/claude/rename", { session_id: sid, title });
      const s = (P.projects[pc] || []).flatMap((p) => p.sessions).find((x) => x.id === sid);
      if (s) s.name = r.title;
      if (P.tr?.data && P.tr.sid === sid) P.tr.data.title = r.title;
      delete P.titleDraft[k];
      P.setMsg = { text: "Ad kaydedildi (Claude Code'un sohbet listesinde de görünür)." };
      pjDrawSide(); pjDrawHead();
    } catch (e) { delete P.titleDraft[k]; throw new Error(`Ad verilemedi: ${e.message}`); }
  });
}
function pjFork() {
  const { pc, key, sid } = P.sel;
  if (!sid || sid === "yeni") return;
  return pjChatAct(async () => {
    P.setMsg = { text: "Kopyalanıyor…" };
    pjDrawForm("chat");
    let r;
    try { r = await post(mach(pc), "/api/claude/fork", { session_id: sid }); }
    catch (e) { throw new Error(`Kopyalanamadı: ${e.message}`); }
    P.setMsg = { text: `Kopya oluşturuldu${r.title ? `: ${r.title}` : ""}. Açılıyor…` };
    await pollProjects();
    if (P.sel.pc === pc && P.sel.sid === sid) location.hash = pjHash(pc, key, r.session_id);
  });
}
function pjArchive() {
  const { pc, sid } = P.sel, s = pjSession();
  if (!s) return;
  return pjChatAct(async () => {
    const on = !s.archived;
    await post(mach(pc), "/api/claude/archive", { session_id: sid, cwd: pjCwd(), archived: on }).catch((e) => { throw new Error(`Değiştirilemedi: ${e.message}`); });
    s.archived = on;
    P.setMsg = { text: on ? "Arşivlendi; listede 'Arşivlenmiş sohbetler' altında durur." : "Arşivden çıkarıldı." };
    pjDrawSide();
  });
}
function pjSetAgent(value) { // true / false: the user's decision; null: back to the automatic one
  const { pc, sid } = P.sel, s = pjSession();
  if (!s) return;
  return pjChatAct(async () => {
    await post(mach(pc), "/api/claude/agent", { session_id: sid, cwd: pjCwd(), agent: value }).catch((e) => { throw new Error(`Değiştirilemedi: ${e.message}`); });
    await pollProjects(); // the automatic decision comes from the PC
    P.setMsg = { text: value === null ? "Otomatik karara dönüldü." : value ? "Alt ajan sohbeti olarak işaretlendi." : "Kendi sohbetin olarak işaretlendi." };
  });
}
async function pjHideProject() {
  const { pc, key } = P.sel, p = pjProject(pc, key);
  if (!p || p.scratch || P.acting) return;
  const on = !p.archived, k = `${pc}|${key}`;
  P.acting = true;
  delete P.projMsg[k];
  try {
    await post(mach(pc), "/api/claude/archive", { cwd: p.cwd, archived: on });
    for (const x of P.projects[pc] || []) if (x.cwd === p.cwd) x.archived = on;
  } catch (e) { P.projMsg[k] = `Değiştirilemedi: ${e.message}`; }
  P.acting = false;
  if ($(".pj")) pjDrawSide();
}
function pjResetChat() {
  const { pc, sid } = P.sel, s = pjSession();
  if (!s || !(s.settings_saved || []).length) return;
  return pjChatAct(async () => {
    await post(mach(pc), "/api/claude/settings", { session_id: sid, cwd: pjCwd(), reset: s.settings_saved }).catch((e) => { throw new Error(`Değiştirilemedi: ${e.message}`); });
    s.settings = { ...(pjProject(pc, P.sel.key)?.settings || {}) };
    s.settings_saved = [];
    delete P.set[curKey()];
    for (const k of Object.keys(P.custom)) if (k.startsWith("chat|")) delete P.custom[k];
    P.setMsg = { text: "Bu sohbet artık proje varsayılanlarını kullanıyor." };
  });
}
function pjToggleDef() {
  P.defOpen = !P.defOpen;
  P.defMsg = null;
  P.sig[".pj-phead"] = null;
  pjDrawSide();
  pjDrawForm("project");
}

/* ---------- context: how full the chat's window is ---------- */
function fmtTok(n) {
  if (n < 1000) return String(n);
  if (n < 1e6) return `${(n / 1000).toFixed(n < 1e4 ? 1 : 0).replace(".", ",")} bin`;
  return `${(n / 1e6).toFixed(n % 1e6 ? 1 : 0).replace(".", ",")} milyon`;
}
const COST_NOTE = "abonelikte faturalanmaz; API fiyatıyla tahmini karşılık";
const fmtUsd = (n) => `$${Number(n).toFixed(Number(n) >= 100 ? 2 : 3)}`;
const pjChatRuns = () => Object.values(P.runs).filter(runMatches).sort((a, b) => (a.run.started || 0) - (b.run.started || 0));
function pjCtx() {
  const { pc, sid } = P.sel;
  if (!sid || sid === "yeni") return null;
  const rs = pjChatRuns(), last = rs[rs.length - 1], t = P.tr && P.tr.pc === pc && P.tr.sid === sid ? P.tr : null;
  const fresh = last?.run.context && (last.run.state === "running" || !t?.loadedAt || (last.run.ended || 0) > t.loadedAt);
  const ctx = fresh ? last.run.context : t?.data?.context || last?.run.context || null;
  if (!ctx) return null;
  if (ctx.window) P.win[`${pc}|${ctx.model}`] = ctx.window;
  return { ...ctx, window: ctx.window || P.win[`${pc}|${ctx.model}`] || null };
}
function pjDrawCtx() {
  if (!$(".pj-ctx")) return;
  const ctx = pjCtx();
  if (!ctx) return patch(".pj-ctx", "");
  const rs = pjChatRuns(), last = [...rs].reverse().find((r) => r.run.state === "done" || r.run.state === "running") || rs[rs.length - 1];
  const pct = ctx.window ? Math.min(100, Math.round((ctx.tokens / ctx.window) * 100)) : null;
  const cls = pct >= 92 ? " crit" : pct >= 80 ? " hot" : "";
  const meta = [];
  if (last?.run.num_turns) meta.push(`son iş: ${last.run.num_turns} tur`);
  // cost: the run's own figure and the chat's running total are different numbers and are never added together
  const cur = rs[rs.length - 1]?.run, sess = [...rs].reverse().find((r) => r.run.cost_session_usd != null || (!("cost_session_usd" in r.run) && r.run.cost_usd != null))?.run;
  if (cur && "cost_session_usd" in cur && cur.cost_usd != null) meta.push(`bu çalıştırma ≈ ${fmtUsd(cur.cost_usd)}`);
  if (sess) meta.push(`sohbetin toplamı ≈ ${fmtUsd("cost_session_usd" in sess ? sess.cost_session_usd : sess.cost_usd)}`);
  const running = rs.some((r) => r.run.state === "running"), offline = S.online[P.sel.pc] === false;
  patch(".pj-ctx", `<div class="ctx-line" title="Konuşmanın bağlam penceresinde şu an kullanılan token${ctx.window ? " / pencere boyutu" : " (pencere boyutu bilinmiyor)"}">
      <span class="ctx-lab">Bağlam</span>${pct != null ? `<div class="bar ctx-bar${cls}" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"><i style="width:${pct}%"></i></div>` : ""}
      <span class="ctx-num${cls}">${esc(fmtTok(ctx.tokens))}${ctx.window ? ` / ${esc(fmtTok(ctx.window))} · %${pct}` : " token"}</span>
      ${ctx.compacted ? `<span class="faint small">(sıkıştırıldı)</span>` : ""}
      <span class="spacer"></span>
      <button type="button" class="sm ghost" data-compact ${running || offline ? "disabled" : ""} title="Konuşmayı özetleyip bağlamı küçültür (/compact)">Bağlamı sıkıştır</button></div>
    ${pct >= 80 ? `<div class="small ${cls.trim() === "crit" ? "errtxt" : "warntxt"}">Bağlam dolmak üzere; sıkıştırmak ya da yeni sohbet açmak iyi olur.</div>` : ""}
    ${meta.length ? `<div class="faint small" title="${esc(COST_NOTE)}">${esc(meta.join(" · "))}${sess ? ` <span class="faint">· ${esc(COST_NOTE)}</span>` : ""}</div>` : ""}`);
}
async function pjCompact() {
  if ($("#pj-send").disabled) return;
  if (!confirm("Bu sohbetin bağlamı özetlenerek sıkıştırılacak. Eski mesajların ayrıntıları özete dönüşür ve bu geri alınamaz. Devam edilsin mi?")) return;
  pjSend("/compact");
}

function pjOpenChat() {
  const { pc, key, sid } = P.sel;
  P.tr = null; P.stale = false;
  P.setMsg = null;
  P.qedit = null;
  if (P.pop) pjTogglePop(false);
  $(".run-items").innerHTML = "";
  $(".jump").hidden = true;
  const ta = $("#pj-text");
  ta.value = P.drafts[curKey()] || "";
  ta.style.height = "";
  if (!sid) {
    $(".tr-items").innerHTML = `<div class="empty pj-hint">${key ? "Soldan bir sohbet seç ya da <b>Yeni sohbet</b> başlat." : "Soldan bir proje seç. Sohbetlerini burada okuyup kaldığın yerden, o PC'de devam ettirebilirsin."}</div>`;
    return;
  }
  if (sid === "yeni") $(".tr-items").innerHTML = `<div class="empty pj-hint">Yeni sohbet <b>${esc(pc)}</b> üzerinde <span class="mono">${esc(key)}</span> klasöründe başlar.</div>`;
  else pjLoadTranscript();
  for (const r of Object.values(P.runs)) if (runMatches(r) && !r.absorbed) pjRunDraw(r, -1);
  if (!P.cli[pc]) pjLoadCli(pc);
  if (matchMedia("(min-width: 1100px)").matches) ta.focus();
  else if (matchMedia("(max-width: 860px)").matches) $(".pj").scrollIntoView({ block: "end" }); // phone: chat + composer fill the screen
}

async function pjLoadTranscript({ older = false } = {}) {
  const { pc, sid } = P.sel;
  const m = mach(pc);
  if (!m || !sid || sid === "yeni") return;
  let t = P.tr;
  if (!t || t.pc !== pc || t.sid !== sid) t = P.tr = { pc, sid, limit: 80, maxBytes: 1_500_000, seq: 0 };
  if (older) { t.limit *= 2; t.maxBytes = Math.min(t.maxBytes * 2, 24_000_000); }
  const seq = ++t.seq;
  const box = $(".tr-items"), log = $(".chat-log");
  if (!t.data) box.innerHTML = `<div class="empty">Yükleniyor…</div>`;
  const ob = $("[data-older]", box);
  if (ob) { ob.disabled = true; ob.textContent = "Yükleniyor…"; }
  try {
    const d = await api(m, `/api/claude/transcript?id=${encodeURIComponent(sid)}&limit=${t.limit}&max_bytes=${t.maxBytes}`, { timeout: 30000 });
    if (seq !== t.seq || P.tr !== t || !$(".pj")) return;
    const first = !t.data, bottom = nearBottom(log), fromBottom = log.scrollHeight - log.scrollTop;
    t.data = d;
    t.loadedAt = Date.now() / 1000;
    t.since = pjSession()?.since || Date.now() / 1000;
    box.innerHTML = renderTranscript(d);
    for (const r of Object.values(P.runs)) {
      if (runMatches(r) && r.run.state !== "running" && r.run.state !== "error") { r.absorbed = true; $(`.run[data-run="${CSS.escape(r.id)}"]`)?.remove(); }
    }
    if (first || bottom) log.scrollTop = log.scrollHeight;
    else if (older) log.scrollTop = log.scrollHeight - fromBottom;
    pjDrawHead();
    pjDrawCtx();
  } catch (e) {
    if (seq !== t.seq || P.tr !== t || !$(".pj")) return;
    if (older) { t.limit /= 2; t.maxBytes /= 2; }
    const msg = `Sohbet yüklenemedi: ${esc(e.message)}`;
    // right after a run the transcript may not be readable yet: keep what is on screen (the run's own output)
    if (!t.data && $(".run-items .run")) return;
    if (!t.data) box.innerHTML = `<div class="banner err"><span>${msg}</span><button class="sm" data-retry>Tekrar dene</button></div>`;
    else if (ob) { ob.disabled = false; ob.textContent = "Daha eski mesajlar"; ob.insertAdjacentHTML("afterend", `<div class="errtxt">${msg}</div>`); }
  }
}

function renderTranscript(d) {
  const out = [];
  if (d.truncated) out.push(`<div class="older"><button class="sm" data-older>Daha eski mesajlar</button></div>`);
  if (!d.items.length) out.push(`<div class="empty">Bu sohbette gösterilecek mesaj yok</div>`);
  let tools = [];
  const flush = () => { if (tools.length) out.push(toolGroup(tools)); tools = []; };
  for (const it of d.items) {
    if (it.role === "tool") { tools.push(it); continue; }
    flush();
    out.push(it.role === "user" ? `<div class="msg user" title="${esc(fmtTime(it.ts))}">${esc(it.text)}</div>`
      : `<div class="msg asst md" title="${esc(fmtTime(it.ts))}">${md(it.text)}</div>`);
  }
  flush();
  return out.join("");
}

function toolLine(t) {
  return `<div class="tool" title="${esc(t.text)}"><b>${esc(t.name || "araç")}</b><span>${esc(t.text)}</span></div>`;
}
function toolGroup(list) {
  if (list.length <= 3) return `<div class="tools">${list.map(toolLine).join("")}</div>`;
  const names = [...new Set(list.map((t) => t.name || "araç"))].slice(0, 4).join(", ");
  return `<details class="tools"><summary>${list.length} araç çağrısı <span>· ${esc(names)}</span></summary>${list.map(toolLine).join("")}</details>`;
}

// a message written to the running Claude while it works: delivered, then read at its next tool step
const SENT_TR = { sent: "çalışan Claude'a iletildi · bir sonraki araç adımında okunacak", read: "çalışan Claude'a iletildi · Claude okudu" };
function runItemHtml(it) {
  if (it.kind === "text") return `<div class="msg asst md">${md(it.text)}</div>`;
  if (it.kind === "tool") return `<div class="tools">${toolLine(it)}</div>`;
  if (it.kind === "tool_result") {
    const first = String(it.text || "").split("\n").find((x) => x.trim()) || "(boş)";
    return `<details class="tres"><summary>↳ ${esc(first.slice(0, 160))}</summary><pre>${esc(it.text)}</pre></details>`;
  }
  if (it.kind === "error") return `<div class="msg err">${esc(it.text)}</div>`;
  if (it.kind === "user") return `<div class="msg user" data-mid="${esc(it.name)}">${esc(it.text)}<div class="msg-st">${SENT_TR.sent}</div></div>`;
  return `<div class="sys">${esc(it.text)}</div>`;
}

function runStateHtml(r) {
  const x = r.run;
  const dur = fmtDur(((x.ended || Date.now() / 1000) - x.started) || 0);
  const pcs = x.pcs !== undefined ? ` · PC'ler: ${esc(pcsLabel(x.pcs, x.pc || r.pc))}` : "";
  const c = P.cli[x.pc || r.pc] || {};
  const used = x.model_used ? ` · <span title="${esc(x.model_used)}">${esc(deriveModel(x.model_used))}</span>`
    : x.model ? ` · istenen model: <span title="${esc(x.model)}">${esc(modelDisplay(c, x.model))}</span>` : "";
  const xs = x.settings || {};
  const opts = [x.style_used && x.style_used !== "default" ? `stil ${STYLE_TR[x.style_used] || x.style_used}` : "", xs.light ? "hafif" : "",
    x.fast_state === "on" ? "hızlı" : "", x.dirs_used?.length ? `+${x.dirs_used.length} klasör` : "", xs.max_turns ? `≤${xs.max_turns} tur` : "", xs.budget ? `≤$${xs.budget}` : ""].filter(Boolean);
  const optTxt = opts.length ? ` · ${esc(opts.join(", "))}` : "";
  const ctxt = x.context?.tokens ? ` · bağlam ${esc(fmtTok(x.context.tokens))}${x.context.window ? ` (%${Math.round((x.context.tokens / x.context.window) * 100)})` : ""}` : "";
  const extra = used + ctxt + optTxt;
  const cost = "cost_session_usd" in x && x.cost_usd != null ? ` · <span title="${esc(COST_NOTE)}">≈ ${fmtUsd(x.cost_usd)} (API fiyatıyla)</span>` : "";
  if (x.state === "running" && x.phase === "waiting") {
    const names = (x.bg_names || []).slice(0, 2).join(", ");
    return `<span class="state busy">arka plan işi bekleniyor</span><span class="faint">${dur}${extra}${pcs} · ${x.bg} arka plan işi sürüyor${names ? ` (${esc(names)})` : ""} · bu sırada mesaj yazabilirsin</span>`;
  }
  if (x.state === "running") return `<span class="state busy">çalışıyor</span><span class="faint">${dur}${extra}${pcs}${r.err ? ` · ${esc(r.err)}, yeniden deneniyor…` : ""}</span>`;
  if (x.state === "done" && x.note) return `<span class="state other">${x.interrupted ? "adım durduruldu" : "sınırda durdu"}</span><span class="faint">${dur}${extra}${x.num_turns ? ` · ${x.num_turns} tur` : ""}${cost}${pcs}</span>`;
  if (x.state === "done") return `<span class="state idle">bitti</span><span class="faint">${dur}${extra}${x.num_turns ? ` · ${x.num_turns} tur` : ""}${cost}${pcs}</span>`;
  if (x.state === "stopped") return `<span class="state other">durduruldu</span><span class="faint">${dur}</span>`;
  const why = [x.error, x.result].filter(Boolean).filter((v, i, a) => a.indexOf(v) === i).join("\n");
  return `<div class="msg err"><b>Çalışma hata ile bitti.</b>${why ? `\n${esc(why)}` : ""}</div>`;
}

// from < 0: (re)draw the whole block; otherwise append items[from:]
function pjRunDraw(r, from) {
  if (!$(".pj") || !runMatches(r) || r.absorbed) return;
  const log = $(".chat-log"), stick = nearBottom(log);
  let el = $(`.run[data-run="${CSS.escape(r.id)}"]`);
  if (!el || from < 0) {
    el?.remove();
    $(".run-items").insertAdjacentHTML("beforeend", `<div class="run" data-run="${esc(r.id)}">
      <div class="msg user">${esc(r.run.prompt)}</div><div class="ri">${r.items.map(runItemHtml).join("")}</div><div class="rstate"></div></div>`);
    el = $(`.run[data-run="${CSS.escape(r.id)}"]`);
  } else if (from < r.items.length) {
    $(".ri", el).insertAdjacentHTML("beforeend", r.items.slice(from).map(runItemHtml).join(""));
  }
  $(".rstate", el).innerHTML = runStateHtml(r);
  for (const x of r.run.sent || []) { const st = $(`.msg.user[data-mid="${x.id}"] .msg-st`, el); if (st && st.textContent !== SENT_TR[x.state]) st.textContent = SENT_TR[x.state]; }
  if (stick) log.scrollTop = log.scrollHeight;
  else if (from >= 0 && from < r.items.length) $(".jump").hidden = false;
}

function pjTrack(pc, run, chat) {
  const r = P.runs[run.id] || (P.runs[run.id] = { id: run.id, pc, chat, sid: run.session_id || null, run, items: [] });
  return r;
}

async function pjFollow(r) {
  if (r.following) return;
  r.following = true;
  let fails = 0;
  while (true) {
    const m = mach(r.pc); // re-resolved every time: the PC's address may have changed
    try {
      if (!m) throw new Error(`${r.pc} listede yok`);
      const x = await api(m, `/api/claude/runs/${encodeURIComponent(r.id)}?since=${r.items.length}`, { timeout: 8000 });
      const items = x.items || [];
      delete x.items;
      fails = 0; r.err = null;
      const from = r.items.length;
      r.run = x;
      r.items.push(...items);
      if (x.session_id && x.session_id !== r.sid) pjAdopt(r, x.session_id);
      pjRunDraw(r, from);
      if (x.state !== "running") break;
    } catch (e) {
      if (e.status === 404) { r.run = { ...r.run, state: "error", error: `İş artık bulunamıyor (ajan yeniden başlamış olabilir): ${e.message}` }; pjRunDraw(r, r.items.length); break; }
      fails++;
      r.err = e.message;
      if (fails === 2) refreshPeers().catch(() => {}); // maybe the PC got a new address: re-read it now
      pjRunDraw(r, r.items.length);
    }
    pjBadge();
    if (S.view === "projeler") pjDraw();
    await sleep(fails ? Math.min(5000, 1000 * fails) : 1000);
  }
  r.following = false;
  pjBadge();
  pjEnded(r);
}

// the run told us its session id: a new chat (or a fork) becomes that chat, without reloading the view
function pjAdopt(r, sid) {
  const viewing = runMatches(r);
  r.sid = sid;
  r.chat = chatKey(r.pc, sid);
  if (viewing && P.sel.sid !== sid) {
    const draft = P.drafts[curKey()], pcs = P.pcsSel[curKey()] ?? r.run.pcs;
    P.sel.sid = sid;
    if (r.sets) P.set[curKey()] = { ...r.sets }; // until the project list shows the saved values
    if (draft) P.drafts[curKey()] = draft;
    if (pcs !== undefined) P.pcsSel[curKey()] = pcs; // until the project list shows the saved selection
    P.tr = null;
    history.replaceState(null, "", pjHash(P.sel.pc, P.sel.key, sid));
    pjDraw();
  }
}

function pjEnded(r) {
  const x = r.run;
  if (S.view !== "projeler") return;
  if (x.state === "error" && /log ?in|giriş|oturum aç|401|OAuth/i.test(`${x.error} ${x.result}`)) pjLoadCli(r.pc, true);
  if (runMatches(r) && x.state !== "error" && P.sel.sid && P.sel.sid !== "yeni") pjLoadTranscript();
  pollProjects();
  pjDrawHead();
}

async function pjSend(forced, queueOnly) {
  const { pc, sid } = P.sel;
  const m = mach(pc);
  const ta = $("#pj-text");
  const prompt = typeof forced === "string" ? forced : ta.value.trim();
  if (!prompt || !m || !sid || $("#pj-send").disabled) return;
  const k = curKey();
  const body = { cwd: pjCwd(), prompt };
  if (sid !== "yeni") body.session_id = sid;
  const cli = P.cli[pc] || {};
  if (effMode()) body.mode = effMode();
  if (cli.models) body.model = chatSet("model"); // what the selector shows is what runs; "" = the default on purpose
  if (cli.efforts?.length) body.effort = chatSet("effort");
  const pending = P.set[k] || {}, ft = cli.features || {};
  for (const x of EXTRA_KEYS) if (x in pending && ft[x]) body[x] = pending[x];
  if (sid !== "yeni" && $("#pj-fork").checked && !$(".pj-fork").hidden) body.fork = true;
  body.pcs = chatPcs();
  if (queueOnly) body.queue_only = true;
  P.sending = true;
  delete P.errs[k];
  pjDrawHead();
  try {
    // existing chats go through /send (idle: starts; busy: delivers to the running Claude or queues on the PC);
    // an agent without it (older ikiz) only has /run
    let res;
    if (sid === "yeni" || body.fork) res = { outcome: "started", run: await post(m, "/api/claude/run", body) };
    else {
      try { res = await post(m, "/api/claude/send", body); }
      catch (e) { if (e.status !== 404 || pjActiveRun()) throw e; res = { outcome: "started", run: await post(m, "/api/claude/run", body) }; }
    }
    if (typeof forced !== "string") {
      if (curKey() === k) { ta.value = ""; ta.style.height = ""; }
      delete P.drafts[k];
      saveDrafts();
    }
    if (res.outcome === "delivered") {
      P.sendNote[k] = { at: Date.now(), text: "Çalışan Claude'a iletildi. Claude bir sonraki araç adımında okuyacak." };
      pollQueue(pc);
    } else if (res.outcome === "queued") {
      P.sendNote[k] = { at: Date.now(), text: res.held ? "Kuyruğa alındı. Kuyruk beklemede: Başlat'a basınca gönderilecek."
        : "Kuyruğa alındı. İş bitince gönderilecek." };
      await pollQueue(pc);
    } else {
      const run = res.run;
      if (sid === "yeni") { delete P.pcsMsg["chat:" + k]; delete P.pcsSel[k]; } // the run carries it to its new id
      $("#pj-fork").checked = false;
      const r = pjTrack(pc, run, k);
      r.sets = { model: run.model || "", effort: run.effort || "", mode: run.mode };
      for (const x of EXTRA_KEYS) if (x in pending && x !== "worktree") r.sets[x] = pending[x];
      if (sid === "yeni") delete P.set[k]; // the run carries them to the new id (pjAdopt)
      if (body.fork) r.sid = null;
      if (curKey() === k) $(".tr-items .pj-hint")?.remove();
      pjRunDraw(r, -1);
      $(".chat-log").scrollTop = 1e9;
      pjFollow(r);
    }
  } catch (e) {
    P.errs[k] = e.message;
    if (/log ?in|giriş|oturum/i.test(e.message)) pjLoadCli(pc, true);
  }
  P.sending = false;
  pjBadge();
  pjDrawHead();
}

// hard = kill the process tree (background work too); otherwise the soft stop when the run has one
async function pjStop(hard) {
  const r = pjActiveRun();
  if (!r) return;
  const soft = !hard && r.run.stream && r.run.can_send && r.run.phase === "working";
  if (!soft && r.run.bg && !confirm(`Claude ve onun başlattığı ${r.run.bg} arka plan işi kapatılacak. Devam edilsin mi?`)) return;
  P.stopping = true;
  pjDrawHead();
  try { await post(mach(r.pc), `/api/claude/runs/${encodeURIComponent(r.id)}/${soft ? "interrupt" : "stop"}`); }
  catch (e) { P.errs[curKey()] = `Durdurulamadı: ${e.message}`; }
  P.stopping = false;
  pjDrawHead();
}

/* ---------- waiting messages (queue): stored on the PC, shown and edited here ---------- */
const Q_HELD = {
  error: (d) => `Önceki iş hata ile bitti; kuyruktaki mesajlar beklemede.${d ? ` (${d})` : ""} Sorunu giderip Başlat'a basarsan ilk mesaj gönderilir.`,
  stopped: () => "Önceki iş durduruldu; kuyruktaki mesajlar beklemede. Başlat'a basarsan ilk mesaj gönderilir.",
  restart: (d, pc) => `${pc} ajanı yeniden başladı; kuyruktaki mesajlar beklemede. Başlat'a basarsan ilk mesaj gönderilir.`,
  start_failed: (d) => `Sıradaki mesaj başlatılamadı: ${d || "bilinmeyen hata"}. Düzeltip Başlat'a bas.`,
};
async function pollQueue(pc) {
  const m = mach(pc);
  if (!m) return;
  try { P.queue[pc] = await api(m, "/api/claude/queue", { timeout: 8000 }); }
  catch (e) { if (e.status === 404) P.queue[pc] = {}; return; } // an older agent has no queue
  if (S.view === "projeler" && $(".pj")) pjDrawQueue();
}
function pjDrawQueue() {
  const el = $(".pj-queue");
  if (!el) return;
  const { pc, sid } = P.sel, q = sid ? P.queue[pc]?.[sid] : null;
  if (P.qedit && !(q?.items || []).some((i) => i.id === P.qedit.id)) P.qedit = null;
  if (!q || !q.items.length) { patch(".pj-queue", ""); return; }
  const run = pjActiveRun();
  const head = q.held ? `<div class="banner"><span>${esc((Q_HELD[q.reason] || Q_HELD.error)(q.detail, pc))}</span><button class="sm primary" data-qstart>Başlat</button></div>`
    : `<div class="small faint">${run ? "Bu iş bitince sırayla gönderilecek." : "Birazdan gönderilecek."} Göndermeden önce düzenleyebilir ya da silebilirsin.</div>`;
  const items = q.items.map((it, i) => {
    const ed = P.qedit?.id === it.id;
    return `<div class="q-item" data-q="${esc(it.id)}"><span class="q-n">${i + 1}</span>
      ${ed ? `<textarea class="q-ta" rows="3" spellcheck="false">${esc(P.qedit.init)}</textarea>` : `<div class="q-text">${esc(it.prompt)}</div>`}
      <div class="q-act">${ed ? `<button class="sm primary" data-qsave>Kaydet</button><button class="sm ghost" data-qcancel>Vazgeç</button>`
      : `<button class="sm ghost" data-qedit>Düzenle</button><button class="sm ghost" data-qdel>Sil</button>`}</div></div>`;
  }).join("");
  const before = P.sig[".pj-queue"];
  patch(".pj-queue", `<div class="q-box"><div class="q-head"><b>Kuyrukta bekleyen mesajlar (${q.items.length})</b><span class="faint small">${esc(pc)} üzerinde saklanıyor; paneli kapatsan da kaybolmaz</span></div>${head}${items}</div>`);
  const ta = $(".q-ta");
  if (P.qedit && ta && P.sig[".pj-queue"] !== before && ta.value !== P.qedit.text) ta.value = P.qedit.text; // re-rendered under the user's hands
}
function wireQueue() {
  const el = $(".pj-queue");
  el.oninput = (e) => { if (e.target.classList.contains("q-ta") && P.qedit) P.qedit.text = e.target.value; };
  el.onclick = async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const { pc, sid } = P.sel, m = mach(pc), k = curKey();
    const id = b.closest(".q-item")?.dataset.q;
    const q = P.queue[pc]?.[sid];
    try {
      if (b.hasAttribute("data-qedit")) {
        const it = q?.items.find((x) => x.id === id);
        if (it) { P.qedit = { id, init: it.prompt, text: it.prompt }; P.sig[".pj-queue"] = null; pjDrawQueue(); $(".q-ta")?.focus(); }
      } else if (b.hasAttribute("data-qcancel")) { P.qedit = null; P.sig[".pj-queue"] = null; pjDrawQueue(); }
      else if (b.hasAttribute("data-qsave")) {
        await post(m, `/api/claude/queue/${encodeURIComponent(id)}/edit`, { prompt: P.qedit.text });
        P.qedit = null; P.sig[".pj-queue"] = null;
        await pollQueue(pc);
      } else if (b.hasAttribute("data-qdel")) {
        await post(m, `/api/claude/queue/${encodeURIComponent(id)}/remove`);
        await pollQueue(pc);
      } else if (b.hasAttribute("data-qstart")) {
        b.disabled = true;
        const res = await post(m, "/api/claude/queue/release", { session_id: sid });
        if (res.started) { const r = pjTrack(pc, res.started, k); pjRunDraw(r, -1); pjFollow(r); }
        await pollQueue(pc);
      }
    } catch (err) {
      P.errs[k] = err.message; // a message that already started is gone from the queue: just refresh
      await pollQueue(pc);
      pjDrawHead();
    }
    pjDrawHead();
  };
}

async function pollProjects() {
  if (S.view !== "projeler") return;
  await Promise.all(S.machines.map(async (m) => {
    const name = m.name;
    try {
      P.projects[name] = await api(m, "/api/claude/projects", { timeout: 10000 });
      delete P.perr[name];
      S.online[name] = true;
    } catch (e) {
      if (e instanceof TypeError) { S.online[name] = false; return; }
      P.perr[name] = e.status === 404 ? "Bu PC'deki ikiz projeleri desteklemiyor; güncelle." : `Projeler alınamadı: ${e.message}`;
    }
    if (!P.cli[name] || Date.now() - (P.cliAt[name] || 0) > 30000) pjLoadCli(name);
    // the PC selector shows PCs closed to models (Claude → Ajan erişimi) as unavailable
    api(m, "/api/access", { timeout: 8000 }).then((a) => (S.access[name] = { ...S.access[name], ...a }), () => {});
    pollQueue(name);
    try {
      const list = (S.runsList[name] = await api(m, "/api/claude/runs", { timeout: 8000 }));
      for (const x of list) {
        if (x.state === "running" && !P.runs[x.id]) pjFollow(pjTrack(name, x, chatKey(name, x.session_id, x.cwd)));
      }
    } catch { /* older agent */ }
  }));
  if (S.view !== "projeler" || !$(".pj")) return;
  for (const [k, v] of Object.entries(P.pcsSel)) {
    const [pc, sid] = k.split("|");
    const s = (P.projects[pc] || []).flatMap((p) => p.sessions).find((x) => x.id === sid);
    if (s?.pcs_saved && pcsKey(s.pcs) === pcsKey(v)) delete P.pcsSel[k];
  }
  const { pc: spc, key: skey, sid: ssid } = P.sel;
  if (ssid && ssid !== "yeni" && P.projects[spc] && !pjSession()) {
    const g = pjGroups(spc).find((x) => x.key !== skey && x.sessions.some((y) => y.id === ssid));
    if (g) { P.sel.key = g.key; history.replaceState(null, "", pjHash(spc, g.key, ssid)); P.sig[".pj-phead"] = null; }
  }
  pjBadge();
  pjDraw();
  // the chat was continued elsewhere (e.g. in the app on that PC): refresh, or offer to if the user is reading above
  const s = pjSession(), t = P.tr;
  if (s && t?.data && t.sid === s.id && s.since > (t.since || 0) + 1 && !pjActiveRun()) {
    if (nearBottom($(".chat-log"))) pjLoadTranscript();
    else { P.stale = true; $(".jump").hidden = false; }
  }
}

boot().catch((e) => { $("#view").innerHTML = `<div class="card"><div class="empty">Başlatılamadı: ${esc(e.message)}</div></div>`; });
