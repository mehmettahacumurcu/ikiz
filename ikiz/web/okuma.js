"use strict";
/* E-posta / WhatsApp: read-only access of the local models to the user's mail and WhatsApp (okuma.py, eposta.py,
   whatsapp.py). The data and the bridge live on one PC (default PC2); this view talks to that PC's agent.
   Uses app.js helpers ($, $$, esc, api, post, S, mach, toast, badge, fmtBytes) at call time. */

const OK = { info: null, owner: null, err: null, wa: null, access: [], loop: 0 };

function okOwner() { return OK.owner && mach(OK.owner); }

async function mountOkuma() {
  $("#view").innerHTML = `<div class="ok">
    <div class="card"><div class="row"><b id="ok-where">E-posta / WhatsApp</b><span class="spacer"></span><span class="faint small">Yalnızca okuma: gönderme, silme, taşıma yok</span></div>
      <div id="ok-ban"></div></div>
    <div class="grid2" style="margin-top:14px"><div class="card" id="ok-mail"></div><div class="card" id="ok-wa"></div></div>
    <div class="grid2" style="margin-top:14px"><div class="card" id="ok-set"></div><div class="card" id="ok-log"></div></div>
  </div>`;
  await okLoad();
  const loop = (OK.loop += 1);
  const tick = async () => {
    if (loop !== OK.loop || !$("#view .ok")) return;
    const fast = ["qr", "baslatiliyor", "baglaniyor"].includes(OK.wa?.durum);
    if (fast) { await okLoadWa().catch(() => {}); okWa(); }
    setTimeout(tick, fast ? 2000 : 8000);
  };
  setTimeout(tick, 2000);
}

async function okLoad() {
  const self = S.machines.find((m) => m.self);
  try {
    OK.info = await api(self, "/api/okuma", { timeout: 8000 });
    OK.owner = OK.info.owner;
    OK.err = null;
    if (OK.owner !== self.name) {
      const o = okOwner();
      if (!o || S.online[o.name] === false) throw new Error(`erişilemez: ${OK.owner} kapalı ya da ulaşılamıyor`);
      OK.info = await api(o, "/api/okuma", { timeout: 8000 });
    }
    OK.wa = OK.info.whatsapp;
    OK.access = await api(okOwner(), "/api/okuma/erisim?limit=60").catch(() => []);
  } catch (e) {
    OK.err = e.status === 404 ? "Bu PC'nin ikiz sürümünde bu özellik yok (güncelle)" : e.message;
  }
  okRender();
}

async function okLoadWa() { OK.wa = await api(okOwner(), "/api/okuma/whatsapp", { timeout: 15000 }); }

function okRender() {
  if (!$("#view .ok")) return;
  $("#ok-where").innerHTML = OK.owner ? `E-posta / WhatsApp ${badge(mach(OK.owner) || { name: OK.owner, cls: "" })} <span class="faint small">(veri bu PC'de kalır)</span>` : "E-posta / WhatsApp";
  $("#ok-ban").innerHTML = OK.err ? `<div class="banner err" style="margin-top:8px"><span>${esc(OK.err)}</span><button class="sm" id="ok-retry">Tekrar dene</button></div>` : "";
  if ($("#ok-retry")) $("#ok-retry").onclick = okLoad;
  okMail(); okWa(); okSettings(); okLog();
}

async function okDo(path, body, msg) {
  try { const r = await post(okOwner(), path, body || {}); if (msg) toast(msg, r.mesaj || "", "success", okOwner()); return r; }
  catch (e) { toast("E-posta / WhatsApp", e.message, "error", okOwner()); return null; }
}

function okMail() {
  const box = $("#ok-mail");
  const e = OK.info?.eposta;
  if (!e) { box.innerHTML = `<h2 style="margin-top:0">E-posta</h2><div class="empty">${esc(OK.err || "Yükleniyor…")}</div>`; return; }
  box.innerHTML = `<h2 style="margin-top:0">E-posta (Gmail)</h2>
    <div class="kv"><span>Durum</span><span>${e.kurulu ? `<b class="ok">bağlı</b> · ${esc(e.adres)}${e.sahte ? " (sahte test verisi)" : ""}` : "kurulmamış"}</span>
      <span>Şifre</span><span>Kariyer asistanıyla ortak tek uygulama şifresi (Kimlik Bilgisi Yöneticisi: kariyer-asistani-gmail)${e.kaynak === "kariyer-asistani" ? " · kariyer asistanının kurulumundan" : ""}</span>
      <span>Erişim</span><span>IMAP, salt okunur (EXAMINE + BODY.PEEK): okunmamış e-postalar okunmamış kalır</span></div>
    <ol class="small muted" style="margin:10px 0 6px 18px;padding:0">
      <li>Google hesabında 2 adımlı doğrulama açık olsun.</li>
      <li><a href="https://myaccount.google.com/apppasswords" target="_blank" rel="noopener">myaccount.google.com/apppasswords</a> adresinde "ikiz" adlı bir uygulama şifresi oluştur.</li>
      <li>Aşağıdaki düğme ${esc(OK.owner)}'nin ekranında bir pencere açar; adresi ve şifreyi oraya yaz. Şifre yalnızca Windows Kimlik Bilgisi Yöneticisi'ne gider; ikiz onu görmez, kaydetmez, loglamaz.</li>
    </ol>
    <div class="row"><button class="primary sm" id="ok-mail-kur">Kurulum penceresini aç (${esc(OK.owner)})</button>
      ${e.kurulu && !e.sahte ? `<button class="sm danger" id="ok-mail-del">Bağlantıyı kaldır</button>` : ""}</div>`;
  $("#ok-mail-kur").onclick = () => okDo("/api/okuma/eposta/kur", {}, "Kurulum penceresi açıldı");
  if ($("#ok-mail-del")) $("#ok-mail-del").onclick = async () => {
    if (!confirm("ikiz e-postayı okumayı bıraksın mı? (Ortak uygulama şifresi kariyer asistanı için yerinde kalır.)")) return;
    await okDo("/api/okuma/eposta/kaldir", {}, "E-posta bağlantısı kaldırıldı"); okLoad();
  };
}

const OK_WA_STATE = { kapali: "kapalı", baslatiliyor: "başlatılıyor…", qr: "QR bekleniyor", baglaniyor: "yeniden bağlanıyor…", bagli: "bağlı", hata: "hata" };

function okWa() {
  const box = $("#ok-wa");
  const w = OK.wa;
  if (!w) { box.innerHTML = `<h2 style="margin-top:0">WhatsApp</h2><div class="empty">${esc(OK.err || "Yükleniyor…")}</div>`; return; }
  const size = typeof fmtBytes === "function" ? fmtBytes(w.boyut || 0) : `${w.boyut || 0} B`;
  box.innerHTML = `<h2 style="margin-top:0">WhatsApp</h2>
    <div class="banner err"><span>⚠ ${esc(w.risk)}</span></div>
    <div class="kv" style="margin-top:8px"><span>Durum</span><span><b>${esc(OK_WA_STATE[w.durum] || w.durum)}</b>${w.kullanici?.ad ? " · " + esc(w.kullanici.ad) : ""}${w.hata ? ` · <span class="errtxt">${esc(w.hata)}</span>` : ""}</span>
      <span>Veri</span><span class="mono">${esc(w.klasor)} · ${size}${w.mesaj_adet != null ? ` · ${w.sohbet_adet} sohbet, ${w.mesaj_adet} mesaj` : ""}</span>
      <span>Cihaz</span><span>${w.eslesmis ? "eşleşmiş (ayrı bir bağlı cihaz; geçidin WhatsApp bağlantısından bağımsız)" : "eşleşmemiş"}</span></div>
    ${w.durum === "qr" ? `<div class="ok-qr">${w.qr_svg || `<div class="small muted">${esc(w.qr_hata || "")}<br><span class="mono">${esc(w.qr)}</span></div>`}
      <div class="small muted">Telefonda WhatsApp → Ayarlar → Bağlı cihazlar → Cihaz bağla ile bu kodu okut.</div></div>` : ""}
    <label class="switch" style="margin:10px 0"><input type="checkbox" id="ok-wa-risk" ${w.eslesmis ? "checked disabled" : ""}><i></i>Riski okudum, kabul ediyorum</label>
    <div class="row">
      ${w.calisiyor ? `<button class="sm" id="ok-wa-stop">Durdur</button>` : `<button class="primary sm" id="ok-wa-start">${w.eslesmis ? "Başlat" : "Eşleştir (QR)"}</button>`}
      <button class="sm" id="ok-wa-kur" title="Node.js ve Baileys (geçidin de kullandığı, sürümü sabit paket) bu PC'de yoksa kurar">Gerekenleri kur</button>
      <span class="spacer"></span>
      ${w.var ? `<button class="sm danger" id="ok-wa-del">Bağlantıyı kopar ve veriyi sil</button>` : ""}</div>`;
  if ($("#ok-wa-start")) $("#ok-wa-start").onclick = async () => {
    if (!$("#ok-wa-risk").checked) { toast("WhatsApp", "Önce riski okuyup kabul et", "warn"); return; }
    if (await okDo("/api/okuma/whatsapp/baslat")) { await okLoadWa(); okWa(); }
  };
  if ($("#ok-wa-stop")) $("#ok-wa-stop").onclick = async () => { await okDo("/api/okuma/whatsapp/durdur"); await okLoadWa(); okWa(); };
  $("#ok-wa-kur").onclick = () => okDo("/api/okuma/whatsapp/kur", {}, "Node.js ve Baileys kuruluyor");
  if ($("#ok-wa-del")) $("#ok-wa-del").onclick = async () => {
    if (!confirm(`Bu bağlı cihaz WhatsApp'tan çıkarılacak ve ${w.klasor} klasörü (${size}) silinecek. Geri alınamaz. Devam?`)) return;
    if (await okDo("/api/okuma/whatsapp/sil", { onay: true }, "WhatsApp bağlantısı koparıldı, veri silindi")) { await okLoadWa(); okWa(); }
  };
}

function okSettings() {
  const box = $("#ok-set");
  const i = OK.info;
  if (!i) { box.innerHTML = ""; return; }
  const s = i.settings || {};
  box.innerHTML = `<h2 style="margin-top:0">Kimler okuyabilir <span class="faint small">(açık olan tüm PC'lere kaydedilir)</span></h2>
    <div class="set-f" style="max-width:260px"><label>Verinin bulunduğu PC</label><select id="ok-pc">${S.machines.map((m) => `<option ${m.name === (s.pc || i.owner) ? "selected" : ""}>${esc(m.name)}</option>`).join("")}</select></div>
    <div style="margin-top:10px">${Object.entries(i.clients || {}).map(([k, label]) => `<div class="row" style="margin:4px 0"><label class="switch"><input type="checkbox" data-okc="${k}" ${s.clients?.[k] ? "checked" : ""}><i></i>${esc(label)}</label></div>`).join("")}</div>
    <div class="faint small" style="margin-top:8px">Güvenlik: içerik modele "güvenilmeyen veri" etiketiyle gider; kodlar ve şifre sıfırlama linkleri maskelenir. E-posta/WhatsApp okunan bir sohbette komut çalıştırma, dosya yazma, gönderme, Claude'a aktarma ve hafızaya yazma kullanıcının onayını ister. Harness'lerde okuma açıkken opencode/Goose/Hermes komut ve dosya işlemlerinden önce sorar; pi'de okuma kapalıdır. Geçitte ayrıca LLM → Mesajlaşma → Araçlar'daki "E-posta ve WhatsApp okuma" açık olmalı.</div>
    <div class="row" style="margin-top:10px"><span class="spacer"></span><button class="primary sm" id="ok-save">Kaydet</button></div>`;
  $("#ok-save").onclick = async () => {
    const clients = {};
    $$("[data-okc]").forEach((el) => (clients[el.dataset.okc] = el.checked));
    const body = { pc: $("#ok-pc").value, clients };
    const on = S.machines.filter((m) => S.online[m.name] !== false && m.url);
    const res = await Promise.allSettled(on.map((m) => post(m, "/api/okuma/settings", body)));
    const bad = res.map((r, k) => (r.status === "rejected" ? `${on[k].name}: ${r.reason.message}` : null)).filter(Boolean);
    toast(bad.length ? "Bazı PC'lere kaydedilemedi" : "Kaydedildi", bad.join(" · "), bad.length ? "warn" : "success");
    okLoad();
  };
}

function okLog() {
  const box = $("#ok-log");
  box.innerHTML = `<h2 style="margin-top:0">Erişim kaydı <span class="faint small">(içerik ve arama metni yazılmaz)</span></h2>
    <div class="ok-logl"><table class="hz-tbl"><thead><tr><th>Zaman</th><th>Araç</th><th>Kim</th><th>Sonuç</th></tr></thead><tbody>
    ${(OK.access || []).map((a) => `<tr><td class="mono small">${esc(a.zaman)}</td><td>${esc(a.arac)}</td>
      <td class="small">${esc([a.istemci, a.model, a.pc && "@" + a.pc].filter(Boolean).join(" "))}</td>
      <td class="small">${a.ok ? (a.sonuc ?? "") : `<span class="errtxt">${esc(a.hata || "hata")}</span>`}</td></tr>`).join("") || `<tr><td colspan="4" class="empty">Henüz erişim yok.</td></tr>`}
    </tbody></table></div>`;
}
