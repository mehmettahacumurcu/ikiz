"use strict";
/* LLM → Mesajlaşma: the Hermes messaging gateway (Telegram, WhatsApp) of one PC (ikiz/gateway.py). Loaded before
   app.js and after llm.js; uses their helpers ($, esc, api, post, toast, mach, S, L, kctx) only at call time.
   The form is drawn once per PC and kept while the user types; only the status parts are redrawn on each poll. */

const G = { pc: null, st: null, at: 0, busy: false, formFor: null, pairAt: 0, pair: null, log: null };

function gwDefaultPc() {
  try { const s = localStorage.getItem("ikiz-gw-pc"); if (s && mach(s)) return s; } catch { /* no storage */ }
  return mach("PC2") ? "PC2" : llmSelf()?.name;
}

async function gwLoad(force) {
  if (!G.pc || !mach(G.pc)) G.pc = gwDefaultPc();
  if (G.busy || (!force && Date.now() - G.at < 3000)) return;
  G.busy = true;
  try { G.st = await api(mach(G.pc), "/api/gateway", { timeout: 8000 }); G.err = null; }
  catch (e) { G.st = null; G.err = e.status === 404 ? "Bu PC'deki ikiz sürümünde mesajlaşma geçidi yok (güncelle)" : e.message; }
  finally { G.at = Date.now(); G.busy = false; }
}

function llmRenderGateway() {
  const body = $("#llm-body");
  if (!body) return;
  if (!body.querySelector(".gw")) {
    body.innerHTML = `<div class="gw"><div class="row gw-top"><h3 style="margin:0">Mesajlaşma geçidi <span class="faint small">(Hermes Agent)</span></h3>
      <label class="small">PC <select id="gw-pc"></select></label><span id="gw-state"></span><span class="spacer"></span>
      <span id="gw-actions" class="row"></span></div>
      <p class="faint small">Telefondan Telegram ya da WhatsApp ile yazdığın mesajlar bu PC'deki Hermes ajanına, oradan seçtiğin PC'deki yerel modele gider.
      Ajan uzaktan gelen mesajla komut çalıştıramaz, dosya okuyup yazamaz; yalnızca senin kimliğine / numarana cevap verir.</p>
      <div id="gw-dyn"></div><div id="gw-form"></div>
      <details id="gw-logbox"><summary>Kayıt</summary><div class="row" style="margin-top:6px"><button class="sm" id="gw-logr">Yenile</button></div><div class="log" id="gw-log"></div></details></div>`;
    G.formFor = null;
    $("#gw-logbox").ontoggle = () => { if ($("#gw-logbox").open) gwLoadLog(); };
    $("#gw-logr").onclick = gwLoadLog;
  }
  const sel = $("#gw-pc");
  const pcs = S.machines.map((m) => m.name);
  if (sel.dataset.pcs !== pcs.join(",")) {
    sel.dataset.pcs = pcs.join(",");
    sel.innerHTML = pcs.map((n) => `<option>${esc(n)}</option>`).join("");
    sel.onchange = () => { G.pc = sel.value; G.st = null; G.formFor = null; try { localStorage.setItem("ikiz-gw-pc", G.pc); } catch { /* ignore */ } gwLoad(true).then(llmRenderGateway); };
  }
  if (!G.pc) G.pc = gwDefaultPc();
  sel.value = G.pc;
  gwLoad(false).then(() => { if (L.tab === "mesajlasma") gwDraw(); });
  gwDraw();
}

function gwDraw() {
  const st = G.st, dyn = $("#gw-dyn");
  if (!dyn) return;
  if (!st) {
    $("#gw-state").innerHTML = "";
    $("#gw-actions").innerHTML = "";
    dyn.innerHTML = G.err ? `<div class="inline-err">${esc(G.err)}</div>` : `<div class="empty">Yükleniyor…</div>`;
    $("#gw-form").innerHTML = "";
    G.formFor = null;
    return;
  }
  const s = st.settings;
  $("#gw-state").innerHTML = st.running
    ? `<span class="ok small">● çalışıyor${st.since ? ` · ${gwAgo(st.since)}` : ""}</span>` : `<span class="faint small">○ kapalı</span>`;
  $("#gw-actions").innerHTML = st.running
    ? `${st.restart_needed ? `<button class="sm primary" data-gw="restart">Yeniden başlat (ayar değişti)</button>` : ""}<button class="danger sm" data-gw="stop">Durdur</button>`
    : `<button class="primary sm" data-gw="start" ${st.problems.length ? "disabled" : ""}>Başlat</button>`;
  $$("#gw-actions [data-gw]").forEach((b) => (b.onclick = () => gwAct(b.dataset.gw)));
  const plats = st.hermes?.platforms || {};
  const platTxt = ["telegram", "whatsapp"].filter((p) => s[p].enabled).map((p) => {
    const x = plats[p];
    const name = p === "telegram" ? "Telegram" : "WhatsApp";
    if (!st.running) return "";
    if (!x) return `<span class="chip">${name}: bağlanıyor…</span>`;
    const ok = x.state === "connected" || x.state === "running";
    return `<span class="chip ${ok ? "" : "warn"}" title="${esc(x.error || "")}">${name}: ${esc(x.state || "?")}${x.error ? " · " + esc(x.error.slice(0, 60)) : ""}</span>`;
  }).join(" ");
  const run = S.llm[s.model_pc]?.server;
  const modelNow = run?.running ? `${esc(s.model_pc)}'de şu an ${esc(run.model_name || run.model_id)} · ${kctx(run.ctx)} çalışıyor${run.ctx < st.min_ctx ? ` <b class="errtxt">(64k'dan az: Hermes kabul etmez)</b>` : ""}`
    : `<span class="errtxt">${esc(s.model_pc)}'de çalışan model yok: mesajlara cevap gelmez. Önce Modeller'den bir model başlat (en az 64k context).</span>`;
  dyn.innerHTML = `
    ${st.problems.length && !st.running ? `<div class="banner"><span>Başlatmadan önce: ${st.problems.map(esc).join(" · ")}</span></div>` : ""}
    ${platTxt ? `<div class="row" style="margin:6px 0">${platTxt}</div>` : ""}
    <div class="small" style="margin:6px 0">${modelNow}</div>`;
  if (G.formFor !== st.pc) gwForm(st);
  gwDrawSecretState(st);
  gwDrawPair(st);
}

function gwAgo(t) {
  const s = Math.max(0, Date.now() / 1000 - t);
  return s < 90 ? `${Math.round(s)} sn` : s < 5400 ? `${Math.round(s / 60)} dk` : `${(s / 3600).toFixed(1)} sa`;
}

function gwModels(pc) {
  const cat = L.cat[pc]?.models || L.cat[llmSelf()?.name]?.models || [];
  const out = [];
  for (const x of cat) {
    for (const p of x.profiles || []) {
      if ((p.host || "").toLowerCase() === pc.toLowerCase() && (p.ctx_max || 0) >= 64000) { out.push({ x, p }); break; }
    }
  }
  return out;
}

function gwForm(st) {
  G.formFor = st.pc;
  const s = st.settings;
  const pcs = S.machines.map((m) => m.name);
  const models = gwModels(s.model_pc);
  if (s.model_id && !models.some((o) => o.x.id === s.model_id)) models.unshift({ x: { id: s.model_id, name: s.model_id }, p: null });
  const ctxs = [65536, 131072, 262144].concat([s.ctx]).filter((v, i, a) => a.indexOf(v) === i).sort((a, b) => a - b);
  $("#gw-form").innerHTML = `<div class="gw-grid">
    <div class="card gw-card"><h4>Model</h4>
      <label class="small">Modelin çalıştığı PC <select id="gw-mpc">${pcs.map((n) => `<option ${n === s.model_pc ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      <label class="small">Model <select id="gw-model"><option value="">seç…</option>${models.map(({ x, p }) =>
        `<option value="${esc(x.id)}" ${x.id === s.model_id ? "selected" : ""}>${esc(x.name)}${p ? ` · ${esc(p.label)}` : ""}${x.local?.state === "ready" ? "" : p ? " (indirilmemiş)" : ""}</option>`).join("")}</select></label>
      <label class="small">Context <select id="gw-ctx">${ctxs.map((c) => `<option value="${c}" ${c === s.ctx ? "selected" : ""}>${kctx(c)}</option>`).join("")}</select></label>
      <p class="faint small">Geçit bu PC'de çalışır (~0.5 GB RAM); model seçtiğin PC'de çalışmalı, geçit onu başlatmaz.
      Öneri: PC2'nin RAM'i dar (Unreal açıkken ~16 GB boş), modeli PC1'de çalıştır: <b>Qwen3.6 35B-A3B · PC1 tek · 64k</b> (~150 t/s, araç çağırmada iyi).
      Hermes en az 64k context ister.</p></div>
    <div class="card gw-card"><h4><label><input type="checkbox" id="gw-tg" ${s.telegram.enabled ? "checked" : ""}> Telegram</label></h4>
      <label class="small"><b>1.</b> Bot token'ı <span id="gw-tok-st"></span>
        <span class="row"><input id="gw-tok" type="password" autocomplete="new-password" placeholder="@BotFather'ın verdiği token'ı yapıştır" style="flex:1">
        <button class="sm ghost" id="gw-tok-del" title="Kayıtlı token'ı sil">Sil</button></span></label>
      <label class="small"><b>2.</b> Senin Telegram kullanıcı kimliğin (yalnızca rakam; bot yalnızca bu kimliğe cevap verir)
        <span class="row"><input id="gw-tgu" value="${esc(s.telegram.users)}" placeholder="ör. 123456789" inputmode="numeric" autocomplete="off" style="flex:1">
        <button class="sm ghost" id="gw-tg-who" title="Bota bir mesaj at, sonra bas: mesaj atanları listeler (geçit kapalıyken)">Kimliğimi bul</button></span></label>
      <div id="gw-tg-people" class="small"></div>
      <div class="row"><b class="small">3.</b><button class="primary sm" id="gw-tg-connect" title="Token'ı saklar, botu Telegram'a sorar, geçidi başlatır">Bağla</button>
        <button class="sm" id="gw-tg-test" title="Bot sana (yalnızca girdiğin kimliğe) bir test mesajı yollar">Test mesajı gönder</button>
        <span class="small" id="gw-tg-res"></span></div>
      <ol class="faint small gw-steps"><li>Telegram'da <b>@BotFather</b>'a <code>/newbot</code> yaz, ad ve kullanıcı adı ver; verdiği token'ı 1'e yapıştır.</li>
        <li>Kimliğin için <b>@userinfobot</b>'a yaz ya da kendi botuna bir mesaj atıp <i>Kimliğimi bul</i>'a bas.</li>
        <li><i>Bağla</i>, sonra <i>Test mesajı gönder</i>: bot Telegram'dan sana yazar. Token Windows Kimlik Bilgisi Yöneticisi'nde saklanır; panel ve kayıtlar onu göstermez.</li></ol></div>
    <div class="card gw-card"><h4><label><input type="checkbox" id="gw-wa" ${s.whatsapp.enabled ? "checked" : ""}> WhatsApp</label></h4>
      <label class="small">Mod <select id="gw-wam">
        <option value="self-chat" ${s.whatsapp.mode === "self-chat" ? "selected" : ""}>Kendi numaram: kendime yazarak konuşurum</option>
        <option value="bot" ${s.whatsapp.mode === "bot" ? "selected" : ""}>Ayrı bot numarası: bota kendi numaramdan yazarım</option></select></label>
      <label class="small">Senin numaran (ülke koduyla, + olmadan) <input id="gw-wan" value="${esc(s.whatsapp.number)}" placeholder="ör. 905321234567" inputmode="numeric" autocomplete="off"></label>
      <div id="gw-pair"></div>
      <p class="faint small">WhatsApp resmi olmayan WhatsApp Web bağlantısıyla (Baileys) çalışır; küçük bir hesap kısıtlama riski vardır.
      Ayrı numara daha güvenlidir. Yalnızca girdiğin numaradan gelen mesajlara cevap verilir; gruplar kapalıdır.</p></div>
    <div class="card gw-card"><h4>Araçlar</h4>
      <div class="gw-tools">${st.tools.map((t) => `<label class="small gw-chk ${t.locked ? "faint" : ""}" title="${esc(t.about || "")}">
        <input type="checkbox" data-tool="${esc(t.id)}" ${t.on ? "checked" : ""} ${t.locked ? "disabled" : ""}> ${esc(t.name)}${t.locked ? ` <span class="chip">kapalı</span>` : ""}</label>`).join("")}</div>
      <p class="faint small">Kapalı olanlar mesajlaşmada hiç açılmaz: uzaktan gelen mesaj PC'de komut çalıştıramaz, dosyalara (.env, token dosyaları, .ssh dahil) erişemez.
      Telefondan çalışan komutlar: ${st.commands.map((c) => `/${esc(c)}`).join(" ")} /help /whoami.</p>
      <label class="small gw-chk"><input type="checkbox" id="gw-auto" ${s.autostart ? "checked" : ""}> ${esc(st.pc)}'de oturum açılınca (ikiz başlayınca) geçidi otomatik başlat</label></div>
  </div>
  <div class="row" style="margin-top:10px"><button class="primary sm" id="gw-save">Ayarları kaydet</button><span class="faint small" id="gw-saved"></span></div>`;
  $("#gw-mpc").onchange = () => {
    const pc = $("#gw-mpc").value, list = gwModels(pc);
    $("#gw-model").innerHTML = `<option value="">seç…</option>` + list.map(({ x, p }) => `<option value="${esc(x.id)}">${esc(x.name)} · ${esc(p.label)}${x.local?.state === "ready" ? "" : " (indirilmemiş)"}</option>`).join("");
    const run = S.llm[pc]?.server;
    if (run?.running && list.some((o) => o.x.id === run.model_id)) $("#gw-model").value = run.model_id;
  };
  $("#gw-save").onclick = gwSave;
  $("#gw-tok-del").onclick = () => { if (confirm("Kayıtlı Telegram bot token'ı silinsin mi?")) gwToken(""); };
  $("#gw-tg-connect").onclick = gwTgConnect;
  $("#gw-tg-test").onclick = gwTgTest;
  $("#gw-tg-who").onclick = gwTgWho;
}

const gwTgRes = (html) => { const el = $("#gw-tg-res"); if (el) el.innerHTML = html; };

// Bağla: settings (model, id, switches) are saved first, then the token (if pasted), the getMe check and the start
async function gwTgConnect() {
  $("#gw-tg").checked = true;
  await gwSave();
  const m = mach(G.pc), token = $("#gw-tok").value.trim();
  gwTgRes(`<span class="faint">bağlanıyor…</span>`);
  try {
    const r = await post(m, "/api/gateway/telegram/connect", token ? { token } : {});
    $("#gw-tok").value = "";
    gwTgRes(r.started ? `<span class="ok">@${esc(r.bot.username || "?")} bağlandı, geçit çalışıyor ✓</span>`
      : `<span class="warntxt">@${esc(r.bot.username || "?")} tanındı; başlamak için: ${esc((r.problems || []).join("; "))}</span>`);
    await gwLoad();
  } catch (e) { gwTgRes(`<span class="errtxt">${esc(e.message)}</span>`); }
}

async function gwTgTest() {
  gwTgRes(`<span class="faint">gönderiliyor…</span>`);
  try {
    const r = await post(mach(G.pc), "/api/gateway/telegram/test", {});
    gwTgRes(`<span class="ok">Test mesajı gönderildi (${r.sent.length} kişi). Telegram'a bak ✓</span>`);
  } catch (e) { gwTgRes(`<span class="errtxt">${esc(e.message)}</span>`); }
}

async function gwTgWho() {
  const box = $("#gw-tg-people");
  box.innerHTML = `<span class="faint">aranıyor…</span>`;
  try {
    const token = $("#gw-tok").value.trim();
    if (token) { G.st = await post(mach(G.pc), "/api/gateway/telegram-token", { token }); $("#gw-tok").value = ""; gwDrawSecretState(G.st); }
    const r = await post(mach(G.pc), "/api/gateway/telegram/whoami", {});
    box.innerHTML = r.people.length ? `Bota yazanlar: ${r.people.map((p) => `<button class="sm ghost" data-tgid="${esc(p.id)}">${esc(p.name || p.username || p.id)} · ${esc(p.id)}</button>`).join(" ")} <span class="faint">(kendini seç)</span>`
      : `<span class="faint">Kimse yazmamış: Telegram'da botuna bir mesaj at, sonra tekrar bas.</span>`;
    $$("[data-tgid]", box).forEach((b) => (b.onclick = () => { $("#gw-tgu").value = b.dataset.tgid; box.innerHTML = ""; }));
  } catch (e) { box.innerHTML = `<span class="errtxt">${esc(e.message)}</span>`; }
}

function gwDrawSecretState(st) {
  const el = $("#gw-tok-st");
  if (el) el.innerHTML = st.telegram_token ? `<span class="ok">· kayıtlı ✓</span>` : `<span class="faint">· kayıtlı değil</span>`;
}

async function gwSave() {
  const tools = $$("#gw-form [data-tool]").filter((c) => c.checked && !c.disabled).map((c) => c.dataset.tool);
  const body = {
    model_pc: $("#gw-mpc").value, model_id: $("#gw-model").value, ctx: Number($("#gw-ctx").value),
    telegram: { enabled: $("#gw-tg").checked, users: $("#gw-tgu").value },
    whatsapp: { enabled: $("#gw-wa").checked, mode: $("#gw-wam").value, number: $("#gw-wan").value },
    tools, autostart: $("#gw-auto").checked,
  };
  try {
    G.st = await post(mach(G.pc), "/api/gateway/settings", body);
    $("#gw-saved").textContent = G.st.running ? "Kaydedildi. Geçerli olması için geçidi yeniden başlat." : "Kaydedildi.";
    gwDraw();
  } catch (e) { toast("Ayarlar kaydedilmedi", e.message, "error", mach(G.pc)); }
}

async function gwToken(value) {
  try {
    G.st = await post(mach(G.pc), "/api/gateway/telegram-token", { token: value });
    if ($("#gw-tok")) $("#gw-tok").value = "";
    toast(value ? "Telegram token'ı kaydedildi" : "Telegram token'ı silindi", `${G.pc} · Windows Kimlik Bilgisi Yöneticisi`, "success", mach(G.pc));
    gwDraw();
  } catch (e) { toast("Token kaydedilmedi", e.message, "error", mach(G.pc)); }
}

async function gwAct(act) {
  const m = mach(G.pc);
  try {
    if (act === "restart") await post(m, "/api/gateway/stop");
    if (act === "start" || act === "restart") {
      toast("Geçit başlatılıyor", `${G.pc}`, "info", m);
      G.st = await api(m, "/api/gateway/start", { method: "POST", json: {}, timeout: 60000 });
      toast("Mesajlaşma geçidi çalışıyor", `${G.pc} · telefondan yazabilirsin`, "success", m);
    } else if (act === "stop") {
      G.st = await post(m, "/api/gateway/stop");
    }
  } catch (e) { toast("Geçit", e.message, "error", m, { sticky: true }); }
  await gwLoad(true);
  gwDraw();
}

/* ---------- WhatsApp QR pairing ---------- */
function gwDrawPair(st) {
  const el = $("#gw-pair");
  if (!el) return;
  const p = G.pair && G.pair.started === st.pairing.started ? G.pair : st.pairing;
  const live = p.state === "starting" || p.state === "qr";
  let html;
  if (live) {
    html = `<div class="gw-qr">${p.qr_svg ? p.qr_svg : `<div class="empty">QR hazırlanıyor…</div>`}</div>
      <ol class="small gw-steps"><li>Telefonda WhatsApp → <b>Ayarlar → Bağlı cihazlar → Cihaz bağla</b></li><li>Bu QR'ı okut (QR ~20 sn'de bir yenilenir)</li></ol>
      <button class="sm" data-wapair="cancel">İptal</button>`;
  } else if (st.whatsapp_paired) {
    html = `<div class="small"><span class="ok">● eşleşmiş</span>${p.user ? ` · ${esc(p.user)}` : ""}
      <button class="sm ghost" data-wapair="unlink" ${st.running ? "disabled title='Önce geçidi durdur'" : ""}>Eşleşmeyi kaldır</button></div>`;
  } else {
    html = `<div class="small">${p.state === "error" ? `<span class="errtxt">${esc(p.error || "eşleşme olmadı")}</span><br>` : ""}
      <button class="sm" data-wapair="start" ${st.installed.bridge && st.installed.node && !st.running ? "" : "disabled"}>QR ile eşleştir</button>
      ${!st.installed.bridge || !st.installed.node ? `<span class="faint"> önce LLM → Kurulum'dan "WhatsApp köprüsü"nü kur</span>` : st.running ? `<span class="faint"> önce geçidi durdur</span>` : ""}</div>`;
  }
  if (el.dataset.html !== html) {
    el.dataset.html = html;
    el.innerHTML = html;
    $$("[data-wapair]", el).forEach((b) => (b.onclick = () => gwPairAct(b.dataset.wapair)));
  }
  if (live && Date.now() - G.pairAt > 2000) {
    G.pairAt = Date.now();
    api(mach(G.pc), "/api/gateway/whatsapp/pair", { timeout: 15000 }).then((r) => {
      G.pair = r;
      if (G.st) G.st.pairing = { ...G.st.pairing, ...r, qr_svg: undefined };
      if (r.state === "connected") { gwLoad(true).then(gwDraw); toast("WhatsApp eşleşti", "Geçidi başlatabilirsin", "success", mach(G.pc)); }
      gwDrawPair(G.st);
    }).catch(() => {});
  }
}

async function gwPairAct(act) {
  const m = mach(G.pc);
  try {
    if (act === "start") { G.pair = await post(m, "/api/gateway/whatsapp/pair"); }
    else if (act === "cancel") { G.pair = await post(m, "/api/gateway/whatsapp/pair/cancel"); }
    else if (act === "unlink") {
      if (!confirm("Bu PC'deki WhatsApp oturumu silinsin mi? Telefondaki 'Bağlı cihazlar' listesinden de kaldır.")) return;
      G.st = await post(m, "/api/gateway/whatsapp/unlink"); G.pair = null;
    }
  } catch (e) { toast("WhatsApp eşleştirme", e.message, "error", m); }
  await gwLoad(true);
  gwDraw();
}

async function gwLoadLog() {
  try {
    const r = await api(mach(G.pc), "/api/gateway/log?n=300", { timeout: 8000 });
    $("#gw-log").textContent = r.lines.join("\n") || "(kayıt yok)";
    $("#gw-log").scrollTop = 1e9;
  } catch (e) { $("#gw-log").textContent = e.message; }
}
