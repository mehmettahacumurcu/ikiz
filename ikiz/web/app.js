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
  term: {}, termOn: null, view: "genel", unread: 0,
};

async function api(m, path, opts = {}) {
  const headers = { Authorization: `Bearer ${S.token}`, ...(opts.headers || {}) };
  let body = opts.body;
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opts.json); }
  let res;
  try { res = await fetch(m.base + path, { method: opts.method || (body ? "POST" : "GET"), headers, body }); }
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
  S.machines = peers.map((p, i) => ({ ...p, base: baseOf(p), cls: i % 2 ? "pc-b" : "pc-a" }));
  S.machines.forEach((m) => (S.term[m.name] = { lines: [], hist: [], hi: 0, cwd: "" }));
  S.termOn = (S.machines.find((m) => m.self) || S.machines[0]).name;

  renderNotifBtn();
  window.addEventListener("hashchange", () => go(location.hash.slice(1)));
  go(location.hash.slice(1) || "genel");

  every(2000, pollStatus);
  every(3000, pollEvents);
  every(5000, pollClaude);
  every(3000, pollView);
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
    <span><b>${esc(p.name)}</b> (${esc(p.ip)}) bu PC'yle eşleşmek istiyor. Onaylarsan o PC token'ı alır ve iki PC birbirini tam kontrol edebilir.</span>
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
  await eachMachine(async (m) => { S.claude[m.name] = await api(m, `/api/claude?recent=${recent}`); });
  const busy = Object.values(S.claude).flatMap((c) => c.live).filter((s) => s.status === "busy").length;
  $("#claude-count").textContent = busy || "";
  if (S.view === "claude") renderClaude();
  if (S.view === "genel") renderGenel();
}

async function pollView() {
  const v = S.view;
  if (v === "klavye") { await eachMachine(async (m) => (S.deskflow[m.name] = await api(m, "/api/deskflow"))); renderKlavye(); }
  if (v === "ses") { await eachMachine(async (m) => (S.audio[m.name] = await api(m, "/api/audio"))); renderSes(); }
  if (v === "llm") { await eachMachine(async (m) => (S.llm[m.name] = await api(m, "/api/llm"))); updateLlm(); }
  if (v === "dosyalar") { await eachMachine(async (m) => (S.transfers[m.name] = await api(m, "/api/files/transfers"))); renderTransfers(); }
}

/* ---------- routing ---------- */
const VIEWS = {
  genel: ["Genel bakış", renderGenel], claude: ["Claude oturumları", renderClaude],
  dosyalar: ["Dosyalar", mountFiles], terminal: ["Terminal", mountTerminal],
  klavye: ["Klavye / Mouse (Deskflow)", renderKlavye], ses: ["Ses paylaşımı", renderSes],
  llm: ["LLM", mountLlm], bildirimler: ["Bildirimler", renderEvents], kurulum: ["Kurulum", mountSetup],
};
function go(view) {
  if (!VIEWS[view]) view = "genel";
  S.view = view;
  $$("#menu a").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
  $("#view-title").textContent = VIEWS[view][0];
  $("#view").innerHTML = "";
  $("#view").className = "";
  if (view === "bildirimler") { S.unread = 0; $("#event-count").textContent = ""; }
  VIEWS[view][1]();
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
  const mcpRows = S.machines.map((m) => {
    const regs = S.claude[m.name]?.mcp;
    const want = S.machines.map((x) => `ikiz-${x.name.toLowerCase()}`);
    const ok = regs && want.every((w) => regs.includes(w));
    return `<div class="row">${badge(m)} ${regs == null ? `<span class="faint">bilinmiyor</span>`
      : ok ? `<span style="color:var(--ok)">✓ ${esc(regs.join(", "))}</span>`
      : `<span style="color:var(--warn)">eksik: ${esc(want.filter((w) => !regs.includes(w)).join(", ") || "-")}</span> <a href="#kurulum">kur →</a>`}</div>`;
  }).join("");
  $("#view").innerHTML = `
    <div class="grid2" style="margin-bottom:16px">
      <div class="card"><h2>Ajan erişimi</h2>
        <p class="muted" style="margin-top:0">Her iki PC'deki Claude oturumları <code>ikiz-*</code> MCP araçlarıyla iki makinede de komut çalıştırabilir, dosya okuyup yazabilir, dosya gönderebilir.</p>${mcpRows}</div>
      <div class="card"><h2>Remote Control</h2>
        <p class="muted" style="margin-top:0">"claude.ai'da aç" bağlantısı, oturumu telefondan ya da diğer PC'nin tarayıcısından sürdürmeni sağlar. Bağlantı çıkmayan oturumlarda Remote Control kapalıdır. Claude uygulamasında Ayarlar → Claude Code → <i>Connect new sessions to Remote Control</i> açık olursa yeni oturumlar otomatik bağlanır.</p></div>
    </div>
    <div class="card"><h2>Açık oturumlar <span class="faint">${live.length}</span></h2>
      ${live.length ? live.map(([s, m]) => sessionRow(s, m)).join("") : `<div class="empty">Şu an açık Claude oturumu yok</div>`}</div>
    <div class="card" style="margin-top:16px"><h2>Son oturumlar</h2>
      ${recent.length ? recent.slice(0, 16).map(([s, m]) => sessionRow(s, m)).join("") : `<div class="empty">Yükleniyor…</div>`}</div>`;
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
  $("#view").innerHTML = `<div class="grid2">${S.machines.map((m) => {
    const d = S.deskflow[m.name];
    if (!S.online[m.name]) return offlineCard(m);
    if (!d) return `<div class="card ${m.cls}"><div class="empty">Yükleniyor…</div></div>`;
    const role = d.role === "server" ? "Sunucu (klavye/mouse bu PC'de)" : d.role === "client" ? `İstemci → ${esc(d.remote_host || "")}` : "–";
    return `<div class="card ${m.cls}">
      <div class="pc-head"><span class="tag">${esc(m.name)}</span>
        <span class="state ${d.connected_to.length ? "idle" : d.running ? "busy" : "other"}">${d.connected_to.length ? "bağlı" : d.running ? "çalışıyor, bağlantı yok" : "kapalı"}</span></div>
      <div class="kv"><span>Kurulu</span><span>${d.installed ? "evet" : "hayır"}</span>
        <span>Rol</span><span>${role}</span>
        <span>Bağlı olduğu</span><span class="mono">${esc(d.connected_to.join(", ") || "–")}</span>
        <span>İşlemler</span><span class="mono">${esc(d.processes.join(", ") || "–")}</span></div>
      <div class="row" style="margin-top:14px">
        <button class="primary" data-a="start" ${d.running ? "disabled" : ""}>Başlat</button>
        <button data-a="restart">Yeniden başlat</button>
        <button class="danger" data-a="stop" ${d.running ? "" : "disabled"}>Durdur</button></div>
    </div>`;
  }).join("")}</div>
  <p class="faint" style="margin-top:14px">Deskflow GUI'si açılınca kayıtlı ayarla bağlanır. Bağlanmazsa önce sunucu PC'yi, sonra istemciyi yeniden başlat.</p>`;
  S.machines.forEach((m, i) => {
    $$(`.grid2 > .card:nth-child(${i + 1}) [data-a]`).forEach((b) => (b.onclick = async () => {
      b.disabled = true;
      try { S.deskflow[m.name] = await post(m, `/api/deskflow/${b.dataset.a}`); } catch (e) { toast("Deskflow", e.message, "error", m); }
      await sleep(1500); pollView();
    }));
  });
}

/* ---------- audio ---------- */
function renderSes() {
  const pairs = S.machines.flatMap((a) => other(a).map((b) => [a, b]));
  $("#view").innerHTML = `
    <div class="card"><h2>Hangi PC'nin sesi nerede çalsın?</h2>
      <p class="muted" style="margin-top:0">Kaynak PC'de çalan her şey (oyun, video, Discord) yakalanır ve hedef PC'nin hoparlöründen/kulaklığından çalınır. Gecikme ~50–100 ms.</p>
      ${pairs.map(([a, b]) => {
        const sa = S.audio[a.name];
        const live = sa?.sending?.to === b.name;
        return `<div class="direction ${live ? "live" : ""}">
          ${badge(a)} <span class="muted">${esc(sa?.devices?.output || "")}</span>
          <span class="arrow">→</span> ${badge(b)} <span class="muted">${esc(S.audio[b.name]?.devices?.output || "")}</span>
          <span class="spacer"></span>
          ${live ? `<span class="state idle">canlı · ${fmtDur(Date.now() / 1000 - sa.sending.since)}</span><button class="danger" data-stop="${esc(a.name)}">Durdur</button>`
            : `<button class="primary ${a.cls}" data-from="${esc(a.name)}" data-to="${esc(b.name)}" ${sa?.available === false ? "disabled" : ""}>Başlat</button>`}
        </div>`;
      }).join("")}
      ${S.machines.map((m) => S.audio[m.name]?.error ? `<div style="color:var(--err)">${badge(m)} ${esc(S.audio[m.name].error)}</div>` : "").join("")}
    </div>`;
  $$("[data-from]").forEach((b) => (b.onclick = async () => {
    const a = S.machines.find((x) => x.name === b.dataset.from);
    b.disabled = true;
    try { await post(a, "/api/audio/send", { peer: b.dataset.to }); } catch (e) { toast("Ses", e.message, "error", a); }
    pollView();
  }));
  $$("[data-stop]").forEach((b) => (b.onclick = async () => {
    const a = S.machines.find((x) => x.name === b.dataset.stop);
    await post(a, "/api/audio/stop").catch((e) => toast("Ses", e.message, "error", a));
    pollView();
  }));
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
    <p class="faint">Büyük model iki GPU'ya bölünecekse: önce diğer PC'de <b>GPU paylaşımını</b> aç, sonra modeli çalıştıracağın PC'de o PC'nin kutusunu işaretleyip başlat. Modeller <code>~/models</code>, paylaşım klasöründeki <code>models</code> ya da config'teki <code>llm.model_dirs</code> altından okunur.</p>`;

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
    $(".rpcstate", c).innerHTML = l.rpc.running ? `<span style="color:var(--ok)">açık</span> · port ${l.rpc.port} (diğer PC bu GPU'yu kullanabilir)` : "kapalı";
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
    <div class="row" style="margin-bottom:6px"><span class="muted">Son ${evs.length} olay (iki PC birlikte)</span><span class="spacer"></span><button class="sm" id="ev-clear">Temizle</button></div>
    ${evs.length ? evs.map((e) => `<div class="event"><span class="lv ${e.level}"></span>${badge(e.m)}<span><b>${esc(e.title)}</b></span>
      <span class="faint">${new Date(e.ts * 1000).toLocaleTimeString("tr-TR")}</span>${e.body ? `<div class="body">${esc(e.body)}</div>` : ""}</div>`).join("")
      : `<div class="empty">Henüz bildirim yok</div>`}</div>`;
  $("#ev-clear").onclick = () => { S.events = []; renderEvents(); };
}

/* ---------- setup ---------- */
async function mountSetup() {
  const self = S.machines.find((m) => m.self);
  let info;
  try { info = await api(self, "/api/setup"); } catch (e) { $("#view").innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  const mcpCmds = S.machines.map((m) =>
    `claude mcp add --scope user --transport http ikiz-${m.name.toLowerCase()} ${m.url}/mcp --header "Authorization: Bearer ${info.token}"`).join("\n");
  const code = (txt) => `<div class="codebox">${esc(txt)}<button class="sm copy">Kopyala</button></div>`;
  $("#view").innerHTML = `
    <div class="grid2">
      <div class="card"><h2>Bu PC: ${badge(self)}</h2>
        <div class="kv"><span>Adres</span><span class="mono">${esc(info.url)}</span>
          <span>Paylaşım klasörü</span><span class="mono">${esc(info.shared_dir)}</span>
          <span>Token</span><span class="mono">${esc(info.token.slice(0, 6))}… <button class="sm" id="tok-copy">Kopyala</button></span>
          <span>Claude MCP</span><span>${info.mcp.length ? esc(info.mcp.join(", ")) : `<span style="color:var(--warn)">kayıtlı değil</span>`}</span></div></div>
      <div class="card"><h2>Telefondan / başka cihazdan</h2>
        <p class="muted" style="margin-top:0">Aynı ağdaysan tarayıcıda <code>${esc(info.url)}</code> adresini aç ve token'ı bir kez gir.</p></div>
    </div>
    <div class="card" style="margin-top:16px"><h2>Yeni PC ekle / diğer PC'yi kur</h2>
      <p class="muted" style="margin-top:0">Diğer PC'de PowerShell aç ve çalıştır (<code>-Ad</code> o PC'nin adı, IP'leri kontrol et):</p>
      ${code(`git clone https://github.com/mehmettahacumurcu/ikiz.git C:\\ikiz\ncd C:\\ikiz\npowershell -ExecutionPolicy Bypass -File .\\kur.ps1 -Ad PC1 -Eslestir ${info.url.replace(/^https?:\/\//, "").replace(/:\d+$/, "")}`)}
      <p class="faint" style="margin-top:0">Komut çalışınca bu panelin üstünde "eşleşmek istiyor" bandı çıkar; <b>Onayla</b>'ya basınca token o PC'ye kendiliğinden geçer.</p>
      <h3>Claude'a iki PC'yi de ver (MCP)</h3>
      <p class="muted" style="margin-top:0"><code>kur.ps1</code> bunu otomatik yapar. Elle yapmak istersen <b>her iki PC'de</b> çalıştır, sonra Claude oturumlarını yeniden başlat:</p>
      ${code(mcpCmds)}
    </div>`;
  $$(".copy").forEach((b) => (b.onclick = () => { navigator.clipboard.writeText(b.parentElement.firstChild.textContent); b.textContent = "Kopyalandı"; }));
  $("#tok-copy").onclick = (e) => { navigator.clipboard.writeText(info.token); e.target.textContent = "Kopyalandı"; };
}

boot().catch((e) => { $("#view").innerHTML = `<div class="card"><div class="empty">Başlatılamadı: ${esc(e.message)}</div></div>`; });
