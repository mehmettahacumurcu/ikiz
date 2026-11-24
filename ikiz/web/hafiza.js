"use strict";
/* Hafıza: ikiz's shared memory vault (hafiza.py). The vault lives on one PC (the owner); this view talks to that
   PC's agent. Uses app.js helpers ($, $$, esc, api, post, S, mach, toast, badge) at call time. */

const HZ = { info: null, owner: null, notes: [], q: "", tur: "", cur: null, recent: [], tab: "notlar", err: null };
const HZ_TYPES = { kullanici: "Kullanıcı", proje: "Projeler", karar: "Kararlar", bilgi: "Bilgi", gunluk: "Günlük" };

function hzOwner() { return HZ.owner && mach(HZ.owner); }
const hzObsidian = (path) => `obsidian://open?path=${encodeURIComponent(path)}`;

async function mountHafiza() {
  $("#view").innerHTML = `<div class="hz">
    <div class="card hz-top">
      <div class="row"><b id="hz-where">Hafıza</b><span class="spacer"></span>
        <a class="btn sm" id="hz-obs" target="_blank" title="Kasayı Obsidian'da aç (Obsidian bu PC'de kurulu olmalı; kasa ilk seferde 'klasörü kasa olarak aç' ile eklenir)">Obsidian'da aç</a></div>
      <div class="muted small" id="hz-sub"></div>
      <div id="hz-ban"></div>
      <div class="pj-tabs hz-tabs"><button class="tab" data-hzt="notlar">Notlar</button><button class="tab" data-hzt="yazimlar">Son yazımlar</button><button class="tab" data-hzt="ayarlar">Ayarlar</button></div>
    </div>
    <div id="hz-body"></div>
  </div>`;
  $$("[data-hzt]").forEach((b) => (b.onclick = () => { HZ.tab = b.dataset.hzt; hzRender(); }));
  await hzLoad();
}

async function hzLoad() {
  const self = S.machines.find((m) => m.self);
  try {
    HZ.info = await api(self, "/api/hafiza", { timeout: 6000 });
    HZ.owner = HZ.info.owner;
    HZ.err = null;
    if (HZ.owner !== self.name) {
      const o = hzOwner();
      if (!o || S.online[o.name] === false) throw new Error(`hafıza şu an erişilemez: ${HZ.owner} kapalı ya da ulaşılamıyor`);
      HZ.info = await api(o, "/api/hafiza", { timeout: 6000 });
    }
    await Promise.all([hzLoadNotes(), hzLoadRecent()]);
  } catch (e) {
    HZ.err = e.status === 404 ? "Bu PC'nin ikiz sürümünde hafıza yok (güncelle)" : e.message;
  }
  hzRender();
}

async function hzLoadNotes() {
  const o = hzOwner();
  HZ.notes = await api(o, `/api/hafiza/notes?q=${encodeURIComponent(HZ.q)}&tur=${encodeURIComponent(HZ.tur)}`);
}

async function hzLoadRecent() { HZ.recent = await api(hzOwner(), "/api/hafiza/recent?limit=60"); }

function hzRender() {
  if (!$("#view .hz")) return;
  $$("[data-hzt]").forEach((b) => b.classList.toggle("on", b.dataset.hzt === HZ.tab));
  const i = HZ.info || {};
  $("#hz-where").innerHTML = HZ.owner ? `Hafıza ${badge(mach(HZ.owner) || { name: HZ.owner, cls: "" })}` : "Hafıza";
  $("#hz-sub").innerHTML = i.path ? `<span class="mono">${esc(i.path)}</span> · ${i.notes ?? 0} not · ${i.git ? "git geçmişi açık" : i.exists ? "git yok: geçmiş tutulmuyor" : "henüz oluşturulmadı (ilk yazımda açılır)"}` : "";
  const obs = $("#hz-obs");
  obs.href = i.path ? hzObsidian(i.path) : "#";
  obs.style.display = i.path && mach(HZ.owner)?.self ? "" : "none"; // obsidian:// opens on the PC this browser runs on
  $("#hz-ban").innerHTML = HZ.err ? `<div class="banner err"><span>${esc(HZ.err)}</span><button class="sm" id="hz-retry">Tekrar dene</button></div>` : "";
  if ($("#hz-retry")) $("#hz-retry").onclick = hzLoad;
  if (HZ.tab === "ayarlar") return hzSettings();
  if (HZ.err) { $("#hz-body").innerHTML = ""; return; }
  if (HZ.tab === "yazimlar") return hzRecent();
  hzNotes();
}

function hzNotes() {
  const groups = {};
  for (const n of HZ.notes) (groups[n.yol.split("/")[0]] ||= []).push(n);
  const list = Object.entries(groups).map(([g, ns]) => `<div class="hz-g"><div class="faint small">${esc(g)}</div>${ns.map((n) =>
    `<div class="hz-n ${HZ.cur?.yol === n.yol ? "sel" : ""}" data-yol="${esc(n.yol)}"><b>${esc(n.baslik)}</b>
      <span class="faint small">${esc(n.guncelleme || "")}${n.etiketler?.length ? " · " + n.etiketler.map((t) => "#" + esc(t)).join(" ") : ""}</span>
      ${HZ.q ? `<div class="small muted">${esc(n.ozet)}</div>` : ""}</div>`).join("")}</div>`).join("");
  $("#hz-body").innerHTML = `<div class="hz-main">
    <div class="card hz-side">
      <form class="row" id="hz-form"><input id="hz-q" placeholder="Hafızada ara…" value="${esc(HZ.q)}">
        <select id="hz-tur"><option value="">Hepsi</option>${Object.entries(HZ_TYPES).map(([k, v]) => `<option value="${k}" ${HZ.tur === k ? "selected" : ""}>${v}</option>`).join("")}</select></form>
      <div class="row" style="margin:8px 0"><button class="sm" id="hz-new">Yeni not</button><span class="faint small">${HZ.notes.length} not</span></div>
      <div class="hz-list">${list || `<div class="empty">${HZ.q ? "Eşleşen not yok." : "Hafıza boş. Modeller kalıcı bir şey öğrendikçe buraya yazar."}</div>`}</div>
    </div>
    <div class="card hz-edit" id="hz-edit">${HZ.cur ? "" : `<div class="empty">Soldan bir not seç.</div>`}</div>
  </div>`;
  $("#hz-form").onsubmit = async (e) => { e.preventDefault(); HZ.q = $("#hz-q").value.trim(); await hzLoadNotes(); hzRender(); };
  $("#hz-tur").onchange = async () => { HZ.tur = $("#hz-tur").value; await hzLoadNotes(); hzRender(); };
  $("#hz-new").onclick = hzNew;
  $$(".hz-n").forEach((el) => (el.onclick = () => hzOpen(el.dataset.yol)));
  if (HZ.cur) hzEditor();
}

async function hzOpen(yol) {
  try { HZ.cur = await api(hzOwner(), `/api/hafiza/note?yol=${encodeURIComponent(yol)}`); }
  catch (e) { toast("Hafıza", e.message, "error"); return; }
  hzRender();
}

function hzNew() {
  const tur = prompt("Tür: kullanici, proje, karar, bilgi ya da gunluk", "bilgi");
  if (!tur || !HZ_TYPES[tur]) return;
  const title = prompt("Başlık");
  if (!title) return;
  const folder = { kullanici: "Kullanici", proje: "Projeler", karar: "Kararlar", bilgi: "Bilgi", gunluk: "Gunluk" }[tur];
  const now = new Date().toISOString().slice(0, 16).replace("T", " ");
  HZ.cur = { yol: `${folder}/${title}.md`, baslik: title, yeni: true, gecmis: [],
    ham: `---\ntur: ${tur}\netiketler: []\nkaynak: panel\nolusturma: ${now}\nguncelleme: ${now}\n---\n\n` };
  hzRender();
}

function hzEditor() {
  const n = HZ.cur;
  const box = $("#hz-edit");
  box.innerHTML = `<div class="row"><b>${esc(n.yol)}</b><span class="spacer"></span>
      ${n.tam_yol && mach(HZ.owner)?.self ? `<a class="btn sm" href="${esc(hzObsidian(n.tam_yol))}">Obsidian'da aç</a>` : ""}
      ${n.yeni ? "" : `<button class="sm danger" id="hz-del">Sil</button>`}<button class="sm primary" id="hz-save">Kaydet</button></div>
    <textarea id="hz-text" spellcheck="false">${esc(n.ham || "")}</textarea>
    <div class="faint small">Parola, token, kart numarası gibi şeyler kaydederken maskelenir. Silinen not kasadaki .cop klasörüne gider.</div>
    ${n.gecmis?.length ? `<h3>Geçmiş (git)</h3><div class="hz-hist">${n.gecmis.map((c) => `<div class="small"><span class="mono">${esc(c.commit)}</span> ${esc(c.tarih)} · ${esc(c.mesaj)}</div>`).join("")}</div>` : ""}`;
  $("#hz-save").onclick = async () => {
    try {
      const r = await post(hzOwner(), "/api/hafiza/note", { yol: n.yol, text: $("#hz-text").value, pc: S.machines.find((m) => m.self)?.name });
      toast("Not kaydedildi", r.uyari || r.yol, r.uyari ? "warn" : "success");
      await hzLoadNotes(); await hzOpen(r.yol);
    } catch (e) { toast("Kaydedilemedi", e.message, "error"); }
  };
  if ($("#hz-del")) $("#hz-del").onclick = async () => {
    if (!confirm(`${n.yol} silinsin mi? (kasadaki .cop klasörüne taşınır, git geçmişinde kalır)`)) return;
    try { await post(hzOwner(), "/api/hafiza/delete", { yol: n.yol, pc: S.machines.find((m) => m.self)?.name }); HZ.cur = null; await hzLoadNotes(); hzRender(); }
    catch (e) { toast("Silinemedi", e.message, "error"); }
  };
}

function hzRecent() {
  const src = (k) => [k?.istemci, k?.model, k?.pc && "@" + k.pc].filter(Boolean).join(" ");
  $("#hz-body").innerHTML = `<div class="card"><table class="hz-tbl"><thead><tr><th>Zaman</th><th>İşlem</th><th>Not</th><th>Kaynak</th></tr></thead><tbody>
    ${HZ.recent.map((r) => `<tr><td class="mono small">${esc(r.zaman)}</td><td>${esc(r.islem)}${r.maskelenen?.length ? ` <span class="chip warn">maskelendi</span>` : ""}</td>
      <td><a href="#" data-yol="${esc(r.yol)}">${esc(r.yol)}</a></td><td class="small">${esc(src(r.kaynak))}</td></tr>`).join("") || `<tr><td colspan="4" class="empty">Henüz yazım yok.</td></tr>`}
  </tbody></table></div>`;
  $$("#hz-body [data-yol]").forEach((a) => (a.onclick = (e) => { e.preventDefault(); HZ.tab = "notlar"; hzOpen(a.dataset.yol); }));
}

function hzSettings() {
  const i = HZ.info || {};
  const s = i.settings || {};
  const names = S.machines.map((m) => m.name);
  const cl = i.clients || {};
  $("#hz-body").innerHTML = `<div class="card hz-set">
    <h2 style="margin-top:0">Hafıza ayarları <span class="faint small">(açık olan tüm PC'lere kaydedilir)</span></h2>
    <div class="set-grid">
      <div class="set-f"><label>Kasanın bulunduğu PC</label><select id="hz-owner">${names.map((n) => `<option ${n === (s.owner || i.owner) ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></div>
      <div class="set-f" style="grid-column: span 2"><label>Klasör (boş = D:\\ikiz-hafiza, D: yoksa Belgeler\\ikiz-hafiza)</label><input id="hz-path" value="${esc(s.path || "")}" placeholder="${esc(i.path || "")}"></div>
      <div class="set-f"><label>Özet en fazla (token)</label><input type="number" id="hz-tok" min="100" max="3000" step="50" value="${s.summary_tokens || 800}"></div>
    </div>
    <div class="row" style="margin:10px 0"><label class="switch"><input type="checkbox" id="hz-on" ${s.enabled !== false ? "checked" : ""}><i></i>Hafıza açık</label></div>
    <h3>İstemciler</h3>
    <table class="hz-tbl"><thead><tr><th></th><th title="Sohbet başında hafızanın kısa özeti modele verilir">Başta özet ver</th><th title="Modele ne zaman kaydedeceğini anlatan yönerge + sohbet sonunda Günlük'e özet">Kendisi yazsın</th></tr></thead><tbody>
      ${Object.entries(cl).map(([k, label]) => `<tr><td>${esc(label)}</td>
        <td><label class="switch"><input type="checkbox" data-cl="${k}" data-w="oku" ${s.clients?.[k]?.oku ? "checked" : ""}><i></i></label></td>
        <td><label class="switch"><input type="checkbox" data-cl="${k}" data-w="yaz" ${s.clients?.[k]?.yaz ? "checked" : ""}><i></i></label></td></tr>`).join("")}
    </tbody></table>
    <div class="faint small" style="margin-top:8px">Araçlar (ara, oku, yaz, ekle, sil) hafıza açıkken her istemcide durur; bu anahtarlar yalnızca otomatik davranışı açıp kapatır. Harness'ler ve geçit ayarı bir sonraki açılışta alır.</div>
    <div class="row" style="margin-top:12px"><span class="spacer"></span><button class="primary" id="hz-save-set">Kaydet</button></div>
  </div>`;
  $("#hz-save-set").onclick = async () => {
    const clients = {};
    $$("[data-cl]").forEach((el) => ((clients[el.dataset.cl] ||= {})[el.dataset.w] = el.checked));
    const body = { owner: $("#hz-owner").value, path: $("#hz-path").value.trim(), enabled: $("#hz-on").checked,
      summary_tokens: +$("#hz-tok").value, clients };
    const on = S.machines.filter((m) => S.online[m.name] !== false && m.url);
    const res = await Promise.allSettled(on.map((m) => post(m, "/api/hafiza/settings", body)));
    const bad = res.map((r, k) => (r.status === "rejected" ? `${on[k].name}: ${r.reason.message}` : null)).filter(Boolean);
    toast(bad.length ? "Bazı PC'lere kaydedilemedi" : "Hafıza ayarları kaydedildi", bad.join(" · "), bad.length ? "warn" : "success");
    await hzLoad();
  };
}
