"use strict";
/* Friday: voice assistant mode. Uses helpers from app.js ($, esc, api, post, S, mach, toast, badge). */

const FR = { pc: localStorage.getItem("friday-pc") || "", st: {}, hist: {}, last: {}, models: {}, devs: {}, loop: 0 };
const FR_STATE_CLS = { off: "", starting: "wait", listening: "on", awake: "wake", follow: "wake", captured: "think",
  thinking: "think", speaking: "speak", error: "bad" };
const FR_LANG = { auto: "Otomatik (Türkçe / İngilizce)", tr: "Türkçe", en: "İngilizce" };
const FR_DEV = { auto: "Otomatik (GPU varsa GPU)", cuda: "GPU (CUDA)", cpu: "CPU" };

function frOnline() { return S.machines.filter((m) => S.online[m.name] !== false && m.url); }
function frMic() {
  const on = frOnline();
  return mach(FR.pc) && on.includes(mach(FR.pc)) ? mach(FR.pc) : on.find((m) => m.self) || on[0];
}
const frSet = () => FR.st[frMic()?.name]?.settings || {};

function mountFriday() {
  $("#view").innerHTML = `<div class="fr">
    <div class="card fr-top">
      <div class="row">
        <div class="fr-state" id="fr-state"><span class="fr-dot"></span><b>Kapalı</b></div>
        <div class="fr-meter" title="Mikrofon seviyesi"><div class="bar"><i id="fr-level" style="width:0%"></i></div></div>
        <span class="spacer"></span>
        <label class="inline">Dinleyen PC (mikrofon) <select id="fr-pc"></select></label>
        <button class="primary" id="fr-toggle">Friday'i aç</button>
      </div>
      <div class="muted small" id="fr-sub"></div>
      <div id="fr-banners"></div>
    </div>
    <div class="fr-main">
      <div class="card fr-chat">
        <div class="row"><h2 style="margin:0">Konuşma</h2><span class="spacer"></span>
          <button class="sm ghost" id="fr-quiet" title="Şu an okunan cevabı sustur">Sustur</button>
          <button class="sm ghost" id="fr-clear">Geçmişi temizle</button></div>
        <div class="fr-log" id="fr-log"></div>
        <form class="fr-input" id="fr-form"><input id="fr-text" placeholder="Friday'e yaz (sesli komutla aynı yoldan gider)…" autocomplete="off">
          <button class="primary" id="fr-send">Gönder</button></form>
      </div>
      <div class="card fr-set" id="fr-set"></div>
    </div>
  </div>`;
  $("#fr-pc").onchange = () => { FR.pc = $("#fr-pc").value; localStorage.setItem("friday-pc", FR.pc); FR.setSig = ""; frPoll(true); };
  $("#fr-toggle").onclick = frToggle;
  $("#fr-clear").onclick = async () => { const m = frMic(); await post(m, "/api/friday/clear"); FR.hist[m.name] = []; FR.last[m.name] = 0; frLog(); };
  $("#fr-quiet").onclick = () => post(frMic(), "/api/friday/quiet").catch(() => {});
  $("#fr-form").onsubmit = async (e) => {
    e.preventDefault();
    const text = $("#fr-text").value.trim();
    if (!text) return;
    $("#fr-text").value = "";
    const m = frMic();
    try { frTake(m, await post(m, "/api/friday/ask", { text })); } catch (err) { toast("Friday", err.message, "error", m); }
  };
  const loop = (FR.loop += 1);
  const tick = async () => {
    if (loop !== FR.loop || !$("#view .fr")) return;
    await frPoll().catch(() => {});
    const st = FR.st[frMic()?.name];
    setTimeout(tick, st?.enabled || st?.busy ? 350 : 2000);
  };
  FR.setSig = "";
  tick();
}

function frTake(m, st) {
  FR.st[m.name] = st;
  const h = (FR.hist[m.name] ||= []);
  for (const e of st.history || []) {
    const i = h.findIndex((x) => x.id === e.id);
    if (i >= 0) h[i] = e; else h.push(e);
  }
  if (h.length > 200) h.splice(0, h.length - 200);
  FR.last[m.name] = Math.max(FR.last[m.name] || 0, ...(st.history || []).map((x) => x.id), 0);
  frRender();
}

async function frPoll(full) {
  const m = frMic();
  if (!m) return;
  if (full) { FR.hist[m.name] = []; FR.last[m.name] = 0; }
  // the last few entries again: an answer gets its spoken-reply details after it was first shown
  const since = Math.max(0, (FR.last[m.name] || 0) - 3);
  try { frTake(m, await api(m, `/api/friday?since=${since}`, { timeout: 4000 })); }
  catch (e) { FR.st[m.name] = { error: e.status === 404 ? "Bu PC'nin ikiz sürümünde Friday yok (güncelle)" : e.message, missing: true }; frRender(); }
  if (full || !FR.models[m.name] || Date.now() - (FR.models[m.name].t || 0) > 15000) frModels();
}

async function frModels() {
  const s = frSet();
  const pcs = new Set([frMic()?.name, s.stt_pc || frMic()?.name, s.tts_pc || frMic()?.name].filter(Boolean));
  await Promise.all([...pcs].map(async (name) => {
    try { FR.models[name] = { ...(await api(mach(name), "/api/friday/models", { timeout: 4000 })), t: Date.now() }; }
    catch (e) { FR.models[name] = { error: e.message, t: Date.now() }; }
  }));
  const m = frMic();
  if (m && !FR.devs[m.name]) {
    try { FR.devs[m.name] = await api(m, "/api/audio/devices", { timeout: 6000 }); } catch { FR.devs[m.name] = {}; }
  }
  FR.setSig = "";
  frRender();
}

function frRender() {
  if (!$("#view .fr")) return;
  const m = frMic();
  const names = frOnline().map((x) => x.name);
  const sel = $("#fr-pc");
  const sig = JSON.stringify(names);
  if (sel.dataset.sig !== sig) { sel.innerHTML = names.map((n) => `<option>${esc(n)}</option>`).join(""); sel.dataset.sig = sig; }
  if (m && document.activeElement !== sel) sel.value = m.name;
  const st = (m && FR.st[m.name]) || {};
  const state = st.state || "off";
  $("#fr-state").className = `fr-state ${FR_STATE_CLS[state] || ""}`;
  $("#fr-state b").textContent = st.missing ? "Bilinmiyor" : st.state_label || "Kapalı";
  $("#fr-level").style.width = `${Math.min(100, Math.round(Math.sqrt(st.level || 0) * 260))}%`;
  const t = $("#fr-toggle");
  t.textContent = st.enabled ? "Hızlı kapat" : "Friday'i aç";
  t.className = st.enabled ? "danger" : "primary";
  t.disabled = !m || st.missing || (!st.installed && !st.outdated) || state === "starting";
  const s = st.settings || {};
  $("#fr-sub").innerHTML = st.enabled
    ? `🎙 <b>${esc(m.name)}</b> mikrofonu dinleniyor (${esc(st.mic || "")}). "Friday" deyip komutunu söyle. Uyandırma kelimesinden önceki ses hiçbir yere gitmez.`
    : st.missing ? "" : `Kapalıyken mikrofon hiç açılmaz. Açınca ${esc(m?.name || "")} PC'sinin mikrofonu yalnızca bu PC'de dinlenir.`;
  const ban = [];
  if (st.error) ban.push(`<div class="banner err"><span>${esc(st.error)}</span></div>`);
  if (m && st.installed === false) {
    const mm = FR.models[m.name] || {};
    const job = mm.tool;
    ban.push(`<div class="banner"><span>${st.outdated ? `Friday ses bileşenlerinin yeni sürümü var (${esc(m.name)}).`
      : `Friday ses bileşenleri ${esc(m.name)}'de kurulu değil (Python ortamı GPU kütüphaneleriyle ~2,3 GB, modeller ~2,5 GB; tek tuşla kurulur).`}
      ${job?.state === "running" ? `Kuruluyor: ${esc(job.detail || "")}` : job?.state === "error" ? `Kurulamadı: ${esc(job.error || "")}` : ""}</span>
      <button class="primary sm" data-fr="install" ${job?.state === "running" ? "disabled" : ""}>${st.outdated ? "Güncelle" : "Kur"}</button></div>`);
  }
  if (st.pending) ban.push(`<div class="banner"><span>❔ ${esc(st.pending.text)}</span>
      <button class="primary sm" data-fr="yes">Onayla</button><button class="sm" data-fr="no">İptal</button></div>`);
  if (st.enabled && s.voice_reply === false) ban.push(`<div class="faint small">Sesli cevap kapalı: cevaplar yalnızca burada yazılır.</div>`);
  const bsig = ban.join("");
  if ($("#fr-banners").dataset.sig !== bsig) {
    $("#fr-banners").innerHTML = bsig; $("#fr-banners").dataset.sig = bsig;
    $$("[data-fr]", $("#fr-banners")).forEach((b) => (b.onclick = () => frAct(b.dataset.fr)));
  }
  frLog();
  frSettings();
}

async function frAct(what) {
  const m = frMic();
  try {
    if (what === "install") { await post(m, "/api/friday/install"); toast("Friday bileşenleri kuruluyor", "Birkaç dakika sürer", "info", m); }
    if (what === "yes" || what === "no") frTake(m, await post(m, "/api/friday/confirm", { yes: what === "yes" }));
  } catch (e) { toast("Friday", e.message, "error", m); }
  frPoll();
}

async function frToggle() {
  const m = frMic();
  const st = FR.st[m.name] || {};
  $("#fr-toggle").disabled = true;
  try {
    if (st.enabled) frTake(m, await post(m, "/api/friday/stop"));
    else {
      // only one PC listens at a time
      await Promise.all(frOnline().filter((x) => x !== m && FR.st[x.name]?.enabled).map((x) => post(x, "/api/friday/stop").catch(() => {})));
      frTake(m, await post(m, "/api/friday/start"));
    }
  } catch (e) { toast("Friday", e.message, "error", m); frPoll(); }
}

function frEntry(e) {
  const when = new Date(e.ts * 1000).toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
  if (e.role === "user") {
    if (e.empty) return `<div class="sys">${when} · 🎙 anlaşılır bir komut duyulmadı${e.heard ? ` ("${esc(e.heard)}")` : ""}</div>`;
    const meta = [when, e.source === "voice" ? "🎙 sesli" : "⌨ yazılı"];
    if (e.stt) meta.push(`STT ${esc(e.stt.pc)} · ${esc(e.stt.model)} · ${e.stt.seconds}s`);
    const heard = e.heard && e.heard.trim() !== e.text ? `<div class="faint small">duyulan: "${esc(e.heard)}"</div>` : "";
    return `<div class="fr-u"><div class="msg user">${esc(e.text)}</div><div class="fr-meta">${meta.join(" · ")}</div>${heard}</div>`;
  }
  const tools = (e.tools || []).map((t) => `<div class="tool"><b>${t.ok === false ? "✗" : t.pending ? "…" : "✓"} ${esc(t.name)}</b><span>${esc(JSON.stringify(t.args || {}))}${t.error ? " → " + esc(t.error) : ""}</span></div>`).join("");
  const meta = [when];
  if (e.model) meta.push(`${esc(e.model)} @ ${esc(e.pc)}`);
  if (e.seconds != null) meta.push(`${e.seconds}s`);
  if (e.tts) meta.push(`🔊 ${esc(e.tts.voice)} @ ${esc(e.tts.pc)}`);
  if (e.tts_error) meta.push(`<span class="errtxt">ses: ${esc(e.tts_error)}</span>`);
  return `<div class="fr-f">${tools ? `<div class="tools">${tools}</div>` : ""}
    <div class="msg asst ${e.error ? "err" : ""}">${esc(e.text)}</div><div class="fr-meta">Friday · ${meta.join(" · ")}</div></div>`;
}

function frLog() {
  const m = frMic();
  const h = (m && FR.hist[m.name]) || [];
  const box = $("#fr-log");
  const sig = JSON.stringify(h.map((e) => [e.id, e.text, !!e.tts, e.tts_error, (e.tools || []).length]));
  if (box.dataset.sig === sig) return;
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.innerHTML = h.length ? h.map(frEntry).join("") : `<div class="empty">Henüz konuşma yok. Friday'i açıp "Friday, PC2 açık mı?" de ya da aşağıya yaz.</div>`;
  box.dataset.sig = sig;
  if (atEnd || !box.dataset.once) box.scrollTop = box.scrollHeight;
  box.dataset.once = "1";
}

function frOpt(list, value, label = (x) => x, mark = () => "") {
  return list.map((x) => `<option value="${esc(x)}" ${x === value ? "selected" : ""}>${esc(label(x))}${mark(x)}</option>`).join("");
}

function frSettings() {
  const m = frMic();
  const box = $("#fr-set");
  if (!m || !FR.st[m.name]?.settings) { box.innerHTML = ""; return; }
  if (box.contains(document.activeElement) && document.activeElement !== document.body) return;
  const s = FR.st[m.name].settings;
  const sig = JSON.stringify([s, FR.models, Object.keys(FR.devs)]);
  if (box.dataset.sig === sig && FR.setSig) return;
  box.dataset.sig = sig; FR.setSig = sig;
  const pcs = frOnline().map((x) => x.name);
  const sttPc = s.stt_pc || m.name, ttsPc = s.tts_pc || m.name;
  const mm = (pc) => FR.models[pc] || {};
  const have = (pc, kind, name) => (mm(pc)[kind] || []).includes(name);
  const wList = mm(sttPc).whisper_choices || ["small", "large-v3-turbo"];
  const pList = mm(ttsPc).piper_choices || [s.voice_tr, s.voice_en];
  const dl = (pc, kind, name) => mm(pc).installed && !have(pc, kind, name)
    ? `<button class="sm" data-dl="${esc(pc)}|${kind}|${esc(name)}">${esc(name)} → ${esc(pc)}'e indir</button>` : "";
  const sw = (k, label) => `<label class="switch"><input type="checkbox" data-k="${k}" ${s[k] ? "checked" : ""}><i></i>${label}</label>`;
  const mics = (FR.devs[m.name]?.inputs || []).map((d) => d.name || d);
  const outs = (FR.devs[m.name]?.outputs || []).map((d) => d.name || d);
  const downloads = [dl(sttPc, "whisper", s.stt_model), dl(ttsPc, "piper", s.voice_tr), dl(ttsPc, "piper", s.voice_en),
    dl(m.name, "whisper", s.kws_model)].filter(Boolean).join(" ");
  box.innerHTML = `<h2 style="margin-top:0">Ayarlar <span class="faint small">(${esc(m.name)}'de kayıtlı)</span></h2>
    <div class="fr-sec"><h3>Konuşma tanıma (STT)</h3><div class="set-grid">
      <div class="set-f"><label>Hangi PC'de çalışsın</label><select data-k="stt_pc">${frOpt(["", ...pcs.filter((x) => x !== m.name)], s.stt_pc, (x) => x || `${m.name} (bu PC)`)}</select></div>
      <div class="set-f"><label>Model</label><select data-k="stt_model">${frOpt(wList, s.stt_model, (x) => x, (x) => have(sttPc, "whisper", x) ? " ✓" : "")}</select></div>
      <div class="set-f"><label>Cihaz</label><select data-k="stt_device">${frOpt(Object.keys(FR_DEV), s.stt_device, (x) => FR_DEV[x])}</select></div>
      <div class="set-f"><label>Dil</label><select data-k="stt_language">${frOpt(Object.keys(FR_LANG), s.stt_language, (x) => FR_LANG[x])}</select></div>
    </div><div class="faint small">✓ = o PC'de indirilmiş. Önerilen: GPU'da large-v3-turbo; GPU yoksa ya da doluysa CPU'da small (otomatik geri düşer).</div></div>
    <div class="fr-sec"><h3>Sesli cevap (TTS)</h3><div class="row">${sw("voice_reply", "Cevapları sesli oku")}</div><div class="set-grid">
      <div class="set-f"><label>Hangi PC'de sentezlensin</label><select data-k="tts_pc">${frOpt(["", ...pcs.filter((x) => x !== m.name)], s.tts_pc, (x) => x || `${m.name} (bu PC)`)}</select></div>
      <div class="set-f"><label>Türkçe ses</label><select data-k="voice_tr">${frOpt(pList.filter((x) => x.startsWith("tr_")), s.voice_tr, (x) => x, (x) => have(ttsPc, "piper", x) ? " ✓" : "")}</select></div>
      <div class="set-f"><label>İngilizce ses</label><select data-k="voice_en">${frOpt(pList.filter((x) => x.startsWith("en_")), s.voice_en, (x) => x, (x) => have(ttsPc, "piper", x) ? " ✓" : "")}</select></div>
      <div class="set-f"><label>Hız</label><input type="number" data-k="speed" min="0.6" max="1.6" step="0.1" value="${s.speed}"></div>
      <div class="set-f"><label>Ses seviyesi %</label><input type="number" data-k="volume" min="10" max="200" step="10" value="${s.volume}"></div>
      <div class="set-f"><label>Çıkış (${esc(m.name)})</label><select data-k="out_device">${frOpt(["", ...outs], s.out_device, (x) => x || "Varsayılan çıkış")}</select></div>
    </div><div class="faint small">Ses nerede sentezlenirse sentezlensin, ${esc(m.name)}'nin hoparlöründen/kulaklığından çalar.</div></div>
    <div class="fr-sec"><h3>Yerel model (LLM)</h3><div class="set-grid">
      <div class="set-f"><label>Hangi PC'deki model</label><select data-k="llm_pc">${frOpt(["", ...pcs], s.llm_pc, (x) => x || "Çalışan herhangi biri")}</select></div>
      <div class="set-f"><label>En fazla token</label><input type="number" data-k="max_tokens" min="64" max="4096" step="64" value="${s.max_tokens}"></div>
    </div><div class="set-f" style="margin-top:6px"><label>Ek talimat</label><textarea data-k="instructions" rows="2" placeholder="ör. Bana 'patron' de.">${esc(s.instructions)}</textarea></div></div>
    <div class="fr-sec"><h3>Uyandırma ve mikrofon</h3><div class="set-grid">
      <div class="set-f"><label>Mikrofon (${esc(m.name)})</label><select data-k="mic_device">${frOpt(["", ...mics], s.mic_device, (x) => x || "Varsayılan giriş")}</select></div>
      <div class="set-f"><label>Uyandırma kelimeleri</label><input data-k="wake_words" value="${esc((s.wake_words || []).join(", "))}"></div>
      <div class="set-f"><label>Esneklik (0 = birebir)</label><input type="number" data-k="tolerance" min="0" max="0.4" step="0.05" value="${s.tolerance}"></div>
      <div class="set-f"><label>Komut sonu sessizliği (ms)</label><input type="number" data-k="silence_ms" min="400" max="3000" step="100" value="${s.silence_ms}"></div>
    </div><div class="row" style="margin-top:6px">${sw("start_only", "Yalnızca cümle başında ya da duraksamadan sonra")} ${sw("beep", "Uyanınca bip")} ${sw("overlay", "Ekranda 'dinliyor' göstergesi")}</div></div>
    <div class="fr-sec"><h3>Gizlilik</h3><div class="row">${sw("keep_history", "Konuşma metnini diske kaydet")} ${sw("keep_audio", "Komut seslerini kaydet")}</div>
      <div class="faint small">İkisi de varsayılan kapalı. Kapalıyken geçmiş yalnızca bellekte durur, ajan yeniden başlayınca silinir.</div></div>
    ${downloads ? `<div class="fr-sec"><h3>Eksik modeller</h3><div class="row">${downloads}</div></div>` : ""}`;
  $$("[data-k]", box).forEach((el) => (el.onchange = async () => {
    const k = el.dataset.k;
    let v = el.type === "checkbox" ? el.checked : el.value;
    if (el.type === "number") v = +v;
    try { frTake(m, await post(m, "/api/friday/settings", { [k]: v })); FR.setSig = ""; if (/_pc$/.test(k)) frModels(); }
    catch (e) { toast("Friday ayarı", e.message, "error", m); }
  }));
  $$("[data-dl]", box).forEach((b) => (b.onclick = async () => {
    const [pc, kind, name] = b.dataset.dl.split("|");
    b.disabled = true;
    try { await post(mach(pc), "/api/friday/download", { kind, name }); toast("Model indiriliyor", `${name} → ${pc}`, "info", mach(pc)); }
    catch (e) { toast("İndirme", e.message, "error", mach(pc)); }
    setTimeout(frModels, 5000);
  }));
}

/* menu badge: 🎙 while any PC listens (privacy: visible from every view) */
async function frBadge() {
  let on = [];
  await Promise.all(frOnline().map(async (m) => {
    try {
      const st = await api(m, "/api/friday?since=999999999", { timeout: 3000 });
      FR.st[m.name] = { ...st, history: [] };
      if (st.enabled) on.push(m.name);
    } catch { /* older agent without Friday */ }
  }));
  const b = $("#friday-dot");
  if (b) { b.textContent = on.length ? "🎙" : ""; b.title = on.length ? `Friday dinliyor: ${on.join(", ")}` : ""; }
}
