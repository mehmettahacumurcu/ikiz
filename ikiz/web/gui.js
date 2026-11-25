"use strict";
/* GUI agent (Goose Desktop, gui_ajan.py) and screen control (ekran.py) of one PC: what was carried over from Claude
   Code (MCP servers, skills) and the screen-control switch, emergency stop and recent actions.
   Opened from the LLM tab's open bar when "Goose Desktop (pencere)" is chosen.
   Uses app.js helpers ($, $$, esc, api, post, mach, toast) at call time. */

const GUI = { pc: null, st: null, err: null, busy: false };

const GUI_STATE_CLS = { "aktarıldı": "ok", "doğrudan": "ok", "ikiz": "ok", "yerleşik": "ok", "gizlendi": "warn",
  "atlandı": "", "aktarılamadı": "warn" };

async function guiOpen(pc) {
  GUI.pc = pc;
  let d = $("#gui-dialog");
  if (!d) {
    d = document.createElement("dialog");
    d.id = "gui-dialog";
    d.className = "gui-dlg";
    document.body.append(d);
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
  }
  d.innerHTML = `<div class="gui-head row"><h2>Goose Desktop · ${esc(pc)}</h2><span class="spacer"></span><button class="sm" id="gui-x">Kapat</button></div><div id="gui-body" class="faint">Yükleniyor…</div>`;
  $("#gui-x").onclick = () => d.close();
  if (!d.open) d.showModal();
  await guiLoad();
}

async function guiLoad() {
  const m = mach(GUI.pc);
  try { GUI.st = await api(m, "/api/gui", { timeout: 15000 }); GUI.err = null; }
  catch (e) { GUI.err = e.message; }
  guiRender();
}

function guiChip(state) {
  return `<span class="chip ${GUI_STATE_CLS[state] ?? ""}">${esc(state)}</span>`;
}

function guiRender() {
  const el = $("#gui-body"); if (!el) return;
  if (GUI.err) { el.innerHTML = `<div class="empty">Okunamadı: ${esc(GUI.err)}</div>`; return; }
  const st = GUI.st, ek = st.ekran || {}, rep = st.rapor;
  const when = rep?.zaman ? new Date(rep.zaman * 1000).toLocaleString("tr-TR") : "";
  const games = (ek.engelli_acik || []).join(", ");
  const sessions = Object.entries(ek.oturumlar || {}).filter(([, a]) => a.length);
  const last = (ek.son || []).slice().reverse().slice(0, 10);
  const mcp = rep?.mcp || [], skills = rep?.skill || [];
  const count = (rows, ...states) => rows.filter((r) => states.includes(r.durum)).length;
  el.innerHTML = `
    <div class="card gui-ek">
      <div class="row"><b>Ekran kontrolü</b>
        <span class="chip ${ek.acik ? "ok" : ""}">${ek.acik ? "açık" : "kapalı"}</span>
        ${ek.durduruldu ? `<span class="chip warn">durduruldu: ${esc(ek.neden || "")}</span>` : ""}
        ${games ? `<span class="chip warn">${esc(games)} açık → kapalı</span>` : ""}
        <span class="spacer"></span>
        ${ek.durduruldu ? `<button class="sm primary" id="gui-devam">Devam</button>` : `<button class="sm danger" id="gui-durdur" title="Bu PC'de tüm tıklama ve yazmayı hemen durdurur">Acil durdur</button>`}
        <button class="sm" id="gui-onoff">${ek.acik ? "Kapat" : "Aç"}</button>
      </div>
      <div class="small faint">Acil durdurma kısayolu (o PC'de): <b>${esc(ek.kisayol || "-")}</b> · UI Automation: ${esc(ek.uia || "-")} · Engelleyen programlar: ${esc((ek.engelli || []).join(", ") || "yok")}${ek.ekran ? ` · Ekran ${ek.ekran[0]}×${ek.ekran[1]}` : ""}</div>
      <div class="small">Bu oturumlarda izin verilen uygulamalar: ${sessions.length ? sessions.map(([k, a]) => `<span class="chip">${esc(k)}: ${esc(a.join(", "))}</span>`).join(" ") : `<span class="faint">yok</span>`}</div>
      ${last.length ? `<details><summary class="small">Son eylemler (${last.length})</summary><table class="gui-t small">${last.map((x) => `<tr><td class="faint">${new Date(x.t * 1000).toLocaleTimeString("tr-TR")}</td><td>${esc(x.islem)}</td><td>${esc(x.uygulama || "")}</td><td class="faint">${esc(x.ozet || "")}</td></tr>`).join("")}</table></details>` : ""}
    </div>
    <div class="card">
      <div class="row"><b>Claude Code'dan aktarılanlar</b><span class="faint small">${when ? `son eşitleme ${esc(when)}` : "henüz eşitlenmedi (ilk açılışta yapılır)"}${rep?.model ? ` · model ${esc(rep.model)}${rep.vision ? " · görsel açık" : ""}` : ""}</span>
        <span class="spacer"></span><button class="sm" id="gui-esitle" ${st.installed ? "" : "disabled"}>Yeniden tara</button>
        ${st.running ? `<button class="sm" id="gui-kapat" title="Goose Desktop penceresini kapatır; oturumlar saklı kalır">Uygulamayı kapat</button>` : ""}</div>
      ${rep?.not ? `<div class="small faint">${esc(rep.not)}</div>` : ""}
      <div class="small faint">ikiz uzantısı her zaman var: iki PC, dosyalar, komutlar, claude_run, yerel modeller, hafıza, e-posta/WhatsApp (okuma, panel izniyle), ekran kontrolü. Komut, dosya yazma, başka PC'de iş, model başlatma ve uygulama izni Goose'un onay penceresinden geçer.</div>
      <h3>MCP sunucuları <span class="faint small">${count(mcp, "aktarıldı")} aktarıldı · ${count(mcp, "aktarılamadı")} aktarılamadı</span></h3>
      ${mcp.length ? `<table class="gui-t small"><tr><th>Ad</th><th>Durum</th><th>Neden</th><th>Kaynak</th></tr>${mcp.map((r) => `<tr><td>${esc(r.ad)}${r.goose_adi ? ` <span class="faint">→ ${esc(r.goose_adi)}</span>` : ""}</td><td>${guiChip(r.durum)}</td><td>${esc(r.neden)}</td><td class="faint">${esc(r.kaynak)}</td></tr>`).join("")}</table>` : `<div class="faint small">-</div>`}
      <h3>Skill'ler <span class="faint small">${count(skills, "aktarıldı", "doğrudan", "ikiz")} kullanılabilir · ${count(skills, "gizlendi", "atlandı")} gizlendi/atlandı</span></h3>
      ${skills.length ? `<details><summary class="small">Listeyi göster (${skills.length})</summary><table class="gui-t small"><tr><th>Ad</th><th>Durum</th><th>Neden</th><th>Kaynak</th></tr>${skills.map((r) => `<tr><td>${esc(r.ad)}</td><td>${guiChip(r.durum)}</td><td>${esc(r.neden)}</td><td class="faint">${esc(r.kaynak)}</td></tr>`).join("")}</table></details>` : `<div class="faint small">-</div>`}
    </div>`;
  const m = mach(GUI.pc);
  const act = async (fn, okMsg) => {
    if (GUI.busy) return; GUI.busy = true;
    try { const r = await fn(); if (okMsg) toast(okMsg, "", "success", m); if (r && r.acik !== undefined) GUI.st.ekran = r; }
    catch (e) { toast("İşlem yapılamadı", e.message, "error", m); }
    finally { GUI.busy = false; }
    await guiLoad();
  };
  const b = (id, fn) => { const x = $(`#${id}`); if (x) x.onclick = fn; };
  b("gui-durdur", () => act(() => post(m, "/api/ekran/durdur"), "Ekran kontrolü durduruldu"));
  b("gui-devam", () => act(() => post(m, "/api/ekran/devam"), "Ekran kontrolü yeniden açık"));
  b("gui-onoff", () => act(() => post(m, "/api/ekran/ayar", { acik: !GUI.st.ekran.acik })));
  b("gui-esitle", () => act(() => post(m, "/api/gui/esitle"), "Claude Code yeniden tarandı"));
  b("gui-kapat", () => act(() => post(m, "/api/gui/kapat"), "Goose Desktop kapatıldı"));
}
