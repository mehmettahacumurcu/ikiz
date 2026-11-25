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
    OK.digest = OK.info.eposta?.kurulu ? (await api(okOwner(), "/api/okuma/eposta/ozet").catch(() => ({}))).ozet : null;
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

function okMailList(rows) {
  if (!rows?.length) return `<div class="faint small">Gelen kutusu boş.</div>`;
  return `<table class="hz-tbl small"><tbody>${rows.map((r) => `<tr><td class="mono">${esc(r.tarih || "")}</td><td>${esc(r.gonderen || "")}</td><td>${esc(r.konu || "")}</td></tr>`).join("")}</tbody></table>`;
}

function okMail() {
  const box = $("#ok-mail");
  const e = OK.info?.eposta;
  if (!e) { box.innerHTML = `<h2 style="margin-top:0">E-posta</h2><div class="empty">${esc(OK.err || "Yükleniyor…")}</div>`; return; }
  const owner = okOwner();
  const remote = owner && !owner.self;  // the browser's panel is another PC's: the password crosses the home network
  const dg = OK.digest;
  const groups = { onemli: "Önemli", yanit_bekleyen: "Yanıt bekleyen", is_staj: "İş / staj" };
  box.innerHTML = `<h2 style="margin-top:0">E-posta (Gmail)</h2>
    <div class="kv"><span>Durum</span><span>${e.kurulu ? `<b class="ok">bağlı</b> · ${esc(e.adres)}${e.sahte ? " (sahte test verisi)" : ""}` : "bağlı değil"}</span>
      <span>Şifre</span><span>Kariyer asistanıyla ortak tek uygulama şifresi (Kimlik Bilgisi Yöneticisi: kariyer-asistani-gmail)${e.kaynak === "kariyer-asistani" ? " · kariyer asistanının kurulumundan" : ""}</span>
      <span>Erişim</span><span>IMAP, salt okunur (EXAMINE + BODY.PEEK): okunmamış e-postalar okunmamış kalır</span></div>
    <ol class="small muted" style="margin:10px 0 6px 18px;padding:0">
      <li>Google hesabında <a href="https://myaccount.google.com/signinoptions/twosv" target="_blank" rel="noopener">2 adımlı doğrulama</a> açık olsun.</li>
      <li><a href="https://myaccount.google.com/apppasswords" target="_blank" rel="noopener">myaccount.google.com/apppasswords</a> → ad: "ikiz" → Oluştur. Çıkan 16 harfli şifreyi kopyala.</li>
      <li>Gmail → Ayarlar → Tüm ayarlar → Yönlendirme ve POP/IMAP → IMAP etkin olsun.</li>
      <li>Adresi ve şifreyi aşağıya yazıp <b>Bağlan</b>'a bas. Şifre yalnızca ${esc(OK.owner)}'nin Windows Kimlik Bilgisi Yöneticisi'ne gider; ikiz onu göstermez, dosyaya yazmaz, loglamaz.</li>
    </ol>
    <form id="ok-mail-form" class="row" autocomplete="off" onsubmit="return false">
      <input id="ok-mail-adres" type="email" placeholder="adres@gmail.com" value="${esc(e.sahte ? "" : e.adres || "")}" style="min-width:220px" autocomplete="off">
      <input id="ok-mail-sifre" type="password" placeholder="${e.kurulu ? "uygulama şifresi (boş: kayıtlı olan)" : "uygulama şifresi"}" style="min-width:200px" autocomplete="new-password">
      <button class="primary sm" id="ok-mail-bagla">Bağlan</button>
      ${e.kurulu ? `<button class="sm" id="ok-mail-test">Test et (son 5 e-posta)</button>` : ""}
    </form>
    ${remote ? `<div class="small warntxt" style="margin-top:4px">Bu paneli ${esc(owner.name)} dışındaki bir cihazdan açtın: şifre ev ağında ${esc(owner.name)}'ye şifrelenmemiş HTTP ile gider. İstersen bu formu ${esc(owner.name)}'nin kendi panelinden doldur ya da <a href="#" id="ok-mail-kur">${esc(owner.name)}'nin ekranında kurulum penceresi aç</a>.</div>` : ""}
    <div id="ok-mail-out" style="margin-top:8px">${OK.mailTest ? okMailList(OK.mailTest) : ""}</div>
    ${e.kurulu ? `<div class="row" style="margin-top:8px"><b class="small">Günlük özet</b><span class="faint small">${dg ? `${esc(dg.zaman)} · ${dg.adet} e-posta · ${dg.onemli.length} önemli · ${dg.yanit_bekleyen.length} yanıt bekliyor · ${dg.is_staj.length} iş/staj` : "her gün 08:30'dan sonra kendiliğinden hazırlanır"}</span><span class="spacer"></span><button class="sm" id="ok-mail-ozet">Şimdi özetle</button></div>
      ${dg ? `<details class="small"><summary>Özeti göster</summary>${Object.keys(groups).map((k) => dg[k].length ? `<div style="margin-top:6px"><b>${groups[k]}</b>${okMailList(dg[k])}</div>` : "").join("")}</details>` : ""}` : ""}
    <div class="row" style="margin-top:8px"><span class="spacer"></span>
      ${e.kurulu && !e.sahte ? `<button class="sm danger" id="ok-mail-del">Bağlantıyı kaldır</button>` : ""}</div>`;
  const out = $("#ok-mail-out");
  $("#ok-mail-bagla").onclick = async () => {
    const adres = $("#ok-mail-adres").value.trim(), pw = $("#ok-mail-sifre");
    if (!adres) { toast("E-posta", "Adresi yaz", "warn"); return; }
    $("#ok-mail-bagla").disabled = true;
    out.innerHTML = `<div class="faint small">Deneniyor (salt okunur giriş)…</div>`;
    let r = null;
    try { r = await post(owner, "/api/okuma/eposta/bagla", { adres, sifre: pw.value }); }
    catch (err) { out.innerHTML = `<div class="errtxt small">${esc(err.message)}</div>`; }
    finally { pw.value = ""; if ($("#ok-mail-bagla")) $("#ok-mail-bagla").disabled = false; }
    if (!r) return;
    OK.mailTest = r.son;
    toast("E-posta bağlandı", `${r.adres}${r.kariyer ? " · kariyer asistanı da aynı bağlantıyı kullanacak" : ""}`, "success", owner);
    await okLoad();
  };
  if ($("#ok-mail-test")) $("#ok-mail-test").onclick = async () => {
    out.innerHTML = `<div class="faint small">Okunuyor…</div>`;
    try { OK.mailTest = (await post(owner, "/api/okuma/eposta/test")).son; out.innerHTML = okMailList(OK.mailTest); }
    catch (err) { out.innerHTML = `<div class="errtxt small">${esc(err.message)}</div>`; }
  };
  if ($("#ok-mail-ozet")) $("#ok-mail-ozet").onclick = async () => {
    const r = await okDo("/api/okuma/eposta/ozet", {}, "E-posta özeti hazırlandı");
    if (r) { OK.digest = r.ozet; okMail(); }
  };
  if ($("#ok-mail-kur")) $("#ok-mail-kur").onclick = (ev) => { ev.preventDefault(); okDo("/api/okuma/eposta/kur", {}, "Kurulum penceresi açıldı"); };
  if ($("#ok-mail-del")) $("#ok-mail-del").onclick = async () => {
    if (!confirm("ikiz e-postayı okumayı bıraksın mı? (Ortak uygulama şifresi kariyer asistanı için yerinde kalır.)")) return;
    await okDo("/api/okuma/eposta/kaldir", {}, "E-posta bağlantısı kaldırıldı"); OK.mailTest = null; okLoad();
  };
}

function okWaList(rows) {
  if (!rows?.length) return `<div class="faint small">Henüz sohbet kaydedilmedi (eşleştikten sonra geçmiş birkaç dakikada gelir).</div>`;
  return `<table class="hz-tbl small"><tbody>${rows.map((r) => `<tr><td>${esc(r.sohbet)}${r.grup ? ' <span class="chip">grup</span>' : ""}</td><td class="mono">${esc(r.son_mesaj || "")}</td><td class="faint">${r.mesaj_adet} mesaj</td></tr>`).join("")}</tbody></table>`;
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
      <span>Cihaz</span><span>${w.eslesmis ? "eşleşmiş (ayrı bir bağlı cihaz; geçidin WhatsApp bağlantısından bağımsız)" : "eşleşmemiş"}</span>
      <span>Köprü</span><span>${w.kurulu ? `<b class="ok">kurulu</b> (Node.js + Baileys, sürümü sabit): yalnızca QR okutmak kaldı` : "kurulu değil: önce 'Gerekenleri kur'"}</span></div>
    ${w.durum === "qr" ? `<div class="ok-qr">${w.qr_svg || `<div class="small muted">${esc(w.qr_hata || "")}<br><span class="mono">${esc(w.qr)}</span></div>`}
      <div class="small muted">Telefonda WhatsApp → Ayarlar → Bağlı cihazlar → Cihaz bağla ile bu kodu okut.</div></div>` : ""}
    <label class="switch" style="margin:10px 0"><input type="checkbox" id="ok-wa-risk" ${w.eslesmis ? "checked disabled" : ""}><i></i>Riski okudum, kabul ediyorum</label>
    <div class="row">
      ${w.calisiyor ? `<button class="sm" id="ok-wa-stop">Durdur</button>` : `<button class="primary sm" id="ok-wa-start">${w.eslesmis ? "Başlat" : "Eşleştir (QR)"}</button>`}
      ${w.kurulu ? "" : `<button class="sm" id="ok-wa-kur" title="Node.js ve Baileys (geçidin de kullandığı, sürümü sabit paket) bu PC'de yoksa kurar">Gerekenleri kur</button>`}
      ${w.eslesmis ? `<button class="sm" id="ok-wa-test">Test et (son 5 sohbet)</button>` : ""}
      <span class="spacer"></span>
      ${w.var ? `<button class="sm danger" id="ok-wa-del">Bağlantıyı kopar ve veriyi sil</button>` : ""}</div>
    <div id="ok-wa-out" style="margin-top:8px">${OK.waTest ? okWaList(OK.waTest) : ""}</div>`;
  if ($("#ok-wa-start")) $("#ok-wa-start").onclick = async () => {
    if (!$("#ok-wa-risk").checked) { toast("WhatsApp", "Önce riski okuyup kabul et", "warn"); return; }
    if (await okDo("/api/okuma/whatsapp/baslat")) { await okLoadWa(); okWa(); }
  };
  if ($("#ok-wa-stop")) $("#ok-wa-stop").onclick = async () => { await okDo("/api/okuma/whatsapp/durdur"); await okLoadWa(); okWa(); };
  if ($("#ok-wa-kur")) $("#ok-wa-kur").onclick = () => okDo("/api/okuma/whatsapp/kur", {}, "Node.js ve Baileys kuruluyor");
  if ($("#ok-wa-test")) $("#ok-wa-test").onclick = async () => {
    try { OK.waTest = (await post(okOwner(), "/api/okuma/whatsapp/test")).sohbetler; $("#ok-wa-out").innerHTML = okWaList(OK.waTest); }
    catch (err) { $("#ok-wa-out").innerHTML = `<div class="errtxt small">${esc(err.message)}</div>`; }
  };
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
