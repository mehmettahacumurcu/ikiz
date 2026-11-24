"use strict";
/* Kariyer view: the career assistant (C:\kariyer-asistani) on the PC that has it (PC1). Loaded before app.js;
   uses its helpers ($, esc, api, post, toast, copyText, S, mach) only at call time.
   Tabs: İlanlar, Başvurular, CV, Projeler ve beceriler, Fırsatlar, Şirket ağı, Kişiler (read-only: the panel never sends
   a message or opens LinkedIn by itself; outreach drafts are only shown and copied). A status bar shows the assistant's services
   and the last listing scan. Nothing here submits an application: "Formu doldur" opens the page in the
   assistant's own browser window and stops; "Gönderdim" / "Başvurdum" only record what the user says they did.
   Application e-mails (confirmations, interviews, rejections...) are read by the assistant from Gmail, read-only. */

const K = {
  tab: "ilanlar", pc: null, pcAt: 0, durum: null, durumAt: 0,
  ilanlar: null, ilanlarAt: 0, sel: null, detay: {}, basvurular: null, ciktilar: null, kb: null, firsatlar: null,
  f: { q: "", tur: "", konum: "", alan: "", durum: "", eski: false },
  kbf: { alan: "", q: "" }, cv: { ilan: null, dil: "tr" },
  jobs: {}, rapor: {}, busy: {}, err: null, askedSent: null,
};
try { Object.assign(K.f, JSON.parse(localStorage.getItem("ikiz-kariyer-f") || "{}")); } catch { /* storage blocked */ }
const kSaveF = () => { try { localStorage.setItem("ikiz-kariyer-f", JSON.stringify(K.f)); } catch { /* ignore */ } };

const K_TABS = [["ilanlar", "İlanlar"], ["basvurular", "Başvurular"], ["cv", "CV"], ["projeler", "Projeler ve beceriler"], ["firsatlar", "Fırsatlar"],
  ["sirketler", "Şirket ağı"], ["kisiler", "Kişiler"]];
const K_TUR = { staj: "Staj", "yeni-mezun": "Yeni mezun", "yari-zamanli": "Yarı zamanlı" };
const K_ILAN_DURUM = { yeni: "Yeni", incelendi: "İncelendi", hazirlaniyor: "Hazırlanıyor", hazir: "Hazır", basvuruldu: "Başvuruldu",
  olumsuz: "Olumsuz", olumlu: "Olumlu", elendi: "Elendi" };
const K_BAS_DURUM = { hazirlaniyor: "Hazırlanıyor", "form-dolduruldu": "Form dolduruldu (gönderilmedi)",
  "kullanici-gonderdi": "Gönderildi (sen)", "yanit-bekleniyor": "Yanıt bekleniyor", odev: "Ödev / test", mulakat: "Görüşme",
  teklif: "Teklif", olumsuz: "Ret", olumlu: "Kabul", vazgecildi: "Vazgeçildi" };
// states the user can move an application to from the panel ("Gönderildi" only via Başvurdum / Gönderdim)
const K_USER_STATES = ["yanit-bekleniyor", "odev", "mulakat", "teklif", "olumsuz", "olumlu", "vazgecildi"];
const K_OLAY = { "kullanici-gonderdi": "Gönderildi", onay: "Onay", odev: "Ödev", mulakat: "Görüşme", teklif: "Teklif",
  olumsuz: "Ret", olumlu: "Kabul", vazgecildi: "Vazgeçildi", guncelleme: "Bildirim", belirsiz: "?", not: "Not",
  "yanit-bekleniyor": "Bekleniyor", hazirlaniyor: "Hazırlık", "form-dolduruldu": "Form" };
const K_KAYNAK = { kullanici: "sen", eposta: "e-posta", asistan: "asistan" };
const K_ALAN = { "ai-ml": "Yapay zekâ / ML", llm: "LLM", "ses-isleme": "Ses işleme", "goruntu-3d": "Görüntü / 3B", mlops: "MLOps",
  "oyun-gelistirme": "Oyun geliştirme", backend: "Backend", web: "Web", masaustu: "Masaüstü", sistem: "Sistem", veri: "Veri",
  otomasyon: "Otomasyon", donanim: "Donanım", algoritma: "Algoritma" };
const K_CALISMA = { ofis: "Ofis", uzaktan: "Uzaktan", hibrit: "Hibrit" };
const K_FIRSAT = { hackathon: "Hackathon", yarisma: "Yarışma", "oyun-jam": "Oyun jam", burs: "Burs", fellowship: "Fellowship",
  "yaz-okulu": "Yaz okulu", bootcamp: "Bootcamp", "acik-kaynak": "Açık kaynak programı", "arastirma-staji": "Araştırma stajı",
  "ogrenci-programi": "Öğrenci programı", konferans: "Konferans", "elci-programi": "Elçi programı" };
const K_ACIK = { acik: "başvuru açık", yakinda: "yakında açılır", kapali: "kapalı", belirsiz: "" };
const kAlan = (a) => K_ALAN[a] || a;
// konum_sinifi (SOZLESME.md, written by the scanner); an unknown code is shown as it is
const K_KONUM = { ankara: "Ankara (ofis/hibrit)", "turkiye-diger": "Türkiye (diğer şehir)", "uzaktan-tr-uygun": "Uzaktan (Türkiye'den uygun)",
  "uzaktan-kisitli": "Uzaktan (kısıtlı)", "yurtdisi-ofis": "Yurt dışı (ofis)" };
const kKonumSinifi = (v) => (v ? K_KONUM[v] || String(v) : "");
const kFitCls = (v) => (v == null ? "" : v >= 75 ? "k-hi" : v >= 55 ? "k-mid" : "k-lo");
const kFit = (v) => `<span class="k-fit ${kFitCls(v)}" title="Uygunluk">${v == null ? "–" : `%${Math.round(v)}`}</span>`;
const kDate = (v) => (v ? String(v).slice(0, 10) : "");
// a file the form got (CV, cover letter) is reported as a full path: its name is enough
const kShort = (v) => { const s = String(v); return /^[A-Za-z]:[\\/]/.test(s) ? s.split(/[\\/]/).pop() : s.slice(0, 140); };
const kM = () => mach(K.pc);
const kApi = (path, opts) => { const m = kM(); if (!m) throw new Error("Kariyer asistanı olan PC bulunamadı"); return api(m, "/api/kariyer" + path, opts); };
const kPost = (path, json) => kApi(path, { method: "POST", json });
const kFileUrl = (ilan, ad, indir) => `${kM().base}/api/kariyer/dosya?ilan=${encodeURIComponent(ilan)}&ad=${encodeURIComponent(ad)}${indir ? "&indir=1" : ""}&token=${encodeURIComponent(S.token)}`;
const kHash = (...p) => "#" + ["kariyer", ...p].filter(Boolean).map(encodeURIComponent).join("/");

/* ---------- which PC has the career data ---------- */
// one search at a time: a slow, failed search finishing late must not undo one that found the PC
function kFindPc(force) {
  if (!force && K.pc && mach(K.pc) && Date.now() - K.pcAt < 60000) return Promise.resolve(K.pc);
  if (!K.finding) K.finding = kFindPcNow().finally(() => { K.finding = null; });
  return K.finding;
}
async function kFindPcNow() {
  const order = [...S.machines].sort((a, b) => (b.self ? 1 : 0) - (a.self ? 1 : 0));
  let answered = 0;
  for (const m of order) {
    if (S.online[m.name] === false) continue;
    try {
      const d = await api(m, "/api/kariyer/durum", { timeout: 8000 });
      answered++;
      if (d?.var) { K.pc = m.name; K.pcAt = Date.now(); K.durum = d; K.durumAt = Date.now(); return K.pc; }
    } catch (e) { if (e.status) answered++; /* an agent without the tab (404) answered; a timeout did not */ }
  }
  if (answered) K.pc = null; // only when the PCs said so; on timeouts keep what was found before
  K.pcAt = Date.now();
  return K.pc;
}

/* ---------- mount / tabs ---------- */
function mountKariyer(args = []) {
  if (K_TABS.some(([t]) => t === args[0])) K.tab = args[0];
  if (args[1]) { if (K.tab === "cv") K.cv.ilan = args[1]; else K.sel = args[1]; }
  $("#view").className = "kariyerv";
  $("#view").innerHTML = `
    <div class="k-top">
      <div class="k-tabs">${K_TABS.map(([t, n]) => `<button data-tab="${t}">${n}</button>`).join("")}</div>
      <div class="k-bar" id="k-bar"><span class="faint">Kariyer asistanı aranıyor…</span></div>
    </div>
    <div id="k-banner"></div>
    <div id="k-body"></div>
    <dialog id="k-dialog" class="k-dialog"></dialog>`;
  $$(".k-tabs button").forEach((b) => (b.onclick = () => kTab(b.dataset.tab)));
  kTab(K.tab, true);
  kFindPc(true).then(() => { if (S.view !== "kariyer") return; kRenderBar(); kLoadTab(true); });
}

function kTab(t, first) {
  K.tab = t;
  const want = kHash(t, t === "ilanlar" ? K.sel : t === "cv" ? K.cv.ilan : "");
  if (location.hash !== want) history.replaceState(null, "", want);
  $$(".k-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === t));
  $("#k-body").className = `k-${t}`;
  $("#k-body").innerHTML = "";
  kRender();
  if (!first) kLoadTab(false);
}

// app.js calls this from its 3 s view poll
async function updateKariyer() {
  if (S.view !== "kariyer" || !$("#k-bar")) return;
  if (Date.now() - K.durumAt < 8000) return;
  if (!K.pc) {
    await kFindPc(true);
    kRenderBar();
    if (K.pc) kLoadTab(true); else kRender(); // found it now (the agent or PC1 was not up yet when the tab opened)
    return;
  }
  try { K.durum = await kApi("/durum", { timeout: 8000 }); K.durumAt = Date.now(); } catch (e) { K.durum = { var: false, hata: e.message }; K.durumAt = Date.now(); }
  kRenderBar();
  kSentQuestion();
  // listings change when the scanner or the assistant writes the vault: refresh the list quietly once a minute
  if (K.tab === "ilanlar" && Date.now() - K.ilanlarAt > 60000) kLoadIlanlar().then(() => kRenderIlanList());
}

async function kLoadTab(force) {
  if (!K.pc) { kRender(); return; }
  K.err = null;
  try {
    if (K.tab === "ilanlar") { if (force || !K.ilanlar) await kLoadIlanlar(); if (K.sel) await kLoadDetay(K.sel, force); }
    if (K.tab === "basvurular") { K.basvurular = await kApi("/basvurular"); if (!K.ilanlar) await kLoadIlanlar(); }
    if (K.tab === "cv") { K.ciktilar = (await kApi("/ciktilar")).ciktilar; }
    if (K.tab === "projeler" && (force || !K.kb)) K.kb = await kApi("/kb");
    if (K.tab === "firsatlar") K.firsatlar = await kApi("/firsatlar");
    if (K.tab === "sirketler") K.sirketler = (await kApi("/sirketler")).sirketler;
    if (K.tab === "kisiler") { K.kisiler = (await kApi("/kisiler")).kisiler; if (!K.sirketler) K.sirketler = (await kApi("/sirketler")).sirketler; }
  } catch (e) { K.err = e.message; }
  kRender();
}
async function kLoadIlanlar() { K.ilanlar = (await kApi("/ilanlar")).ilanlar; K.ilanlarAt = Date.now(); }
async function kLoadDetay(slug, force) {
  if (!force && K.detay[slug]) return K.detay[slug];
  try { K.detay[slug] = await kApi(`/ilan?slug=${encodeURIComponent(slug)}`); } catch (e) { K.detay[slug] = { hata: e.message }; }
  return K.detay[slug];
}

function kRender() {
  const body = $("#k-body");
  if (!body) return;
  if (!K.pc) {
    body.innerHTML = `<div class="card empty">${K.pcAt && !K.finding ? "Kariyer asistanı açık PC'lerin hiçbirinde bulunamadı. Veriler PC1'de (C:\\kariyer-asistani ve Belgeler\\Kariyer); PC1 kapalıysa ya da ajanı eskiyse bu sekme boş kalır." : "Aranıyor…"}</div>`;
    return;
  }
  if (K.err) { body.innerHTML = `<div class="card empty">Okunamadı: ${esc(K.err)}</div>`; return; }
  ({ ilanlar: kRenderIlanlar, basvurular: kRenderBasvurular, cv: kRenderCv, projeler: kRenderKb, firsatlar: kRenderFirsatlar,
     sirketler: kRenderSirketler, kisiler: kRenderKisiler })[K.tab]();
}

/* ---------- status bar ---------- */
function kRenderBar() {
  const el = $("#k-bar");
  if (!el) return;
  const d = K.durum;
  if (!K.pc || !d?.var) { el.innerHTML = `<span class="k-chip"><span class="dot off"></span>Kariyer asistanı bulunamadı</span>`; el.dataset.sig = ""; return; }
  const svc = (key, name, title) => {
    const s = d[key] || {};
    const st = s.calisiyor ? "on" : s.basliyor ? "" : "off";
    const txt = s.calisiyor ? "çalışıyor" : s.basliyor ? "başlıyor…" : "kapalı";
    return `<span class="k-chip" title="${esc(title)}"><span class="dot ${st}"></span>${name} <small>${txt}${s.port ? ` · ${s.port}` : ""}</small>
      ${!s.calisiyor && !s.basliyor ? `<button class="sm" data-start="${key}">Başlat</button>` : ""}</span>`;
  };
  const t = d.tarama || {};
  const when = t.zaman || (t.dosya_zamani ? new Date(t.dosya_zamani * 1000).toLocaleString("tr-TR") : "");
  const scan = when
    ? `<span class="k-chip" title="İlan tarayıcı PC2'de her gün 09:00 ve 18:00'de çalışır; özet kasadaki Panolar/.ilan-pano.json'dan.${t.llm ? " Ön eleme: " + esc(t.llm) : ""}${t.hatali_kaynak ? ` · ${t.hatali_kaynak} kaynakta hata` : ""}">Son ilan taraması <b>${esc(when)}</b>${t.yeni != null ? ` <small>· ${t.yeni} yeni</small>` : ""}${t.kaynak_sayisi ? ` <small>· ${t.kaynak_sayisi} kaynak</small>` : ""}</span>`
    : `<span class="k-chip faint" title="Panolar/.ilan-pano.json yok">Henüz ilan taraması yok</span>`;
  const self = S.machines.find((m) => m.self);
  const where = self && self.name !== K.pc ? `<span class="k-chip" title="Kariyer verisi yalnız ${esc(K.pc)}'de; bu panel ${esc(self.name)}'de açık, istekler ${esc(K.pc)} ajanından geçer.">Veri: <b>${esc(K.pc)}</b></span>` : "";
  const html = `${svc("servis", "Başvuru servisi", "python -m basvuru servis (127.0.0.1): hazırlama, form doldurma, Gönderdim. Formu doldururken kendi tarayıcı penceresini açar; hiçbir zaman göndermez.")}
    ${svc("mcp", "MCP/REST", "mcp\\sunucu.py --http: ajanlar (Claude, ChatGPT, yerel modeller) için araçlar. Bu sekme ona ihtiyaç duymaz.")}
    ${scan}${where}<button class="sm ghost" id="k-refresh" title="Yenile">↻</button>`;
  if (el.dataset.sig === html) return; // unchanged: keep the buttons (hover, a click in flight)
  el.innerHTML = html;
  el.dataset.sig = html;
  $$("#k-bar [data-start]").forEach((b) => (b.onclick = () => kStart(b.dataset.start, b)));
  $("#k-refresh").onclick = () => { K.durumAt = 0; K.detay = {}; updateKariyer(); kLoadTab(true); };
}

async function kStart(which, btn) {
  if (btn) btn.disabled = true;
  try {
    const r = await kPost("/baslat", { hangi: which });
    toast(which === "servis" ? "Başvuru servisi başlatılıyor" : "MCP/REST sunucusu başlatılıyor", r.zaten ? "Zaten çalışıyor" : r.log ? `Günlük: ${r.log}` : "", "info", kM());
  } catch (e) { toast("Başlatılamadı", e.message, "error", kM(), { sticky: true }); }
  K.durumAt = 0;
  for (let i = 0; i < 12 && S.view === "kariyer"; i++) {
    await sleep(2500);
    K.durumAt = 0;
    await updateKariyer();
    if (K.durum?.[which]?.calisiyor) break;
  }
}
const kSvcOn = () => !!K.durum?.servis?.calisiyor;

/* ---------- small modal ---------- */
function kModal(title, html, buttons = [["Kapat", null]]) {
  const d = $("#k-dialog");
  d.innerHTML = `<form method="dialog"><h2>${esc(title)}</h2><div class="k-modal-body">${html}</div>
    <menu>${buttons.map(([t, v, cls], i) => `<button value="${i}" class="${cls || ""}">${esc(t)}</button>`).join("")}</menu></form>`;
  return new Promise((resolve) => {
    d.onclose = () => { const i = Number(d.returnValue); resolve(Number.isFinite(i) && buttons[i] ? buttons[i][1] : null); };
    d.returnValue = "";
    d.showModal();
  });
}

/* ---------- İlanlar ---------- */
function kFiltered() {
  const f = K.f, q = f.q.trim().toLocaleLowerCase("tr");
  return (K.ilanlar || []).filter((x) => {
    if (!f.eski && x.eski) return false;
    if (f.tur && x.tur_staj !== f.tur) return false;
    if (f.konum && kKonumSinifi(x.konum_sinifi) !== f.konum) return false;
    if (f.alan && !(x.alanlar || []).includes(f.alan)) return false;
    if (f.durum && (f.durum === "_acik" ? ["olumsuz", "elendi"].includes(x.durum) : x.durum !== f.durum)) return false;
    if (q && !`${x.sirket} ${x.baslik} ${x.konum}`.toLocaleLowerCase("tr").includes(q)) return false;
    return true;
  });
}

function kOptions(values, labels, cur, all) {
  return `<option value="">${all}</option>` + values.map((v) => `<option value="${esc(v)}"${v === cur ? " selected" : ""}>${esc(labels(v))}</option>`).join("");
}

function kRenderIlanlar() {
  const body = $("#k-body");
  if (!K.ilanlar) { body.innerHTML = `<div class="card empty">Yükleniyor…</div>`; return; }
  const all = K.ilanlar;
  const uniq = (fn) => [...new Set(all.flatMap(fn).filter(Boolean))];
  const turs = uniq((x) => [x.tur_staj]);
  const konums = uniq((x) => [kKonumSinifi(x.konum_sinifi)]);
  const alans = uniq((x) => x.alanlar || []).sort((a, b) => kAlan(a).localeCompare(kAlan(b), "tr"));
  const durums = uniq((x) => [x.durum]);
  const f = K.f;
  body.innerHTML = `
    <div class="k-split">
      <div class="card k-side">
        <div class="k-filters">
          <input id="kf-q" placeholder="Şirket, başlık, şehir…" value="${esc(f.q)}">
          <select id="kf-tur">${kOptions(turs, (v) => K_TUR[v] || v, f.tur, "Tür: hepsi")}</select>
          <select id="kf-konum" title="Konum sınıfı">${konums.length ? kOptions(konums, (v) => v, f.konum, "Konum: hepsi") : `<option value="">Konum sınıfı yok</option>`}</select>
          <select id="kf-alan">${kOptions(alans, kAlan, f.alan, "Alan: hepsi")}</select>
          <select id="kf-durum"><option value="">Durum: hepsi</option><option value="_acik"${f.durum === "_acik" ? " selected" : ""}>Elenmeyenler</option>${durums.map((v) => `<option value="${esc(v)}"${v === f.durum ? " selected" : ""}>${esc(K_ILAN_DURUM[v] || v)}</option>`).join("")}</select>
          <label class="inline" title="Yayını 6 aydan eski ilanlar (sürekli açık olabilir)"><input type="checkbox" id="kf-eski"${f.eski ? " checked" : ""}> Eski ilanlar</label>
          <button class="sm" id="k-add">+ İlan ekle</button>
        </div>
        <div class="k-count faint" id="k-count"></div>
        <div class="k-list" id="k-list"></div>
      </div>
      <div class="k-main" id="k-detail"></div>
    </div>`;
  const on = (id, key, ev = "change") => ($(id)[`on${ev}`] = (e) => { f[key] = e.target.type === "checkbox" ? e.target.checked : e.target.value; kSaveF(); kRenderIlanList(); });
  on("#kf-q", "q", "input"); on("#kf-tur", "tur"); on("#kf-konum", "konum"); on("#kf-alan", "alan"); on("#kf-durum", "durum"); on("#kf-eski", "eski");
  $("#k-add").onclick = kAddIlan;
  kRenderIlanList();
  kRenderDetay();
}

function kRenderIlanList() {
  const el = $("#k-list");
  if (!el || !K.ilanlar) return;
  const list = kFiltered();
  const hidden = K.ilanlar.length - list.length;
  $("#k-count").textContent = `${list.length} ilan${hidden ? ` · ${hidden} filtrede gizli` : ""} · uygunluğa göre`;
  el.innerHTML = list.length ? list.map((x) => {
    const chips = [K_TUR[x.tur_staj], x.konum, K_CALISMA[x.calisma], kKonumSinifi(x.konum_sinifi)].filter(Boolean);
    const b = x.basvuru;
    return `<a class="k-row${x.slug === K.sel ? " on" : ""}" href="${kHash("ilanlar", x.slug)}" data-slug="${esc(x.slug)}">
      ${kFit(x.uygunluk)}
      <div class="k-row-main">
        <div class="k-row-title">${esc(x.baslik || x.slug)}</div>
        <div class="k-row-sub"><b>${esc(x.sirket || "")}</b> ${chips.map((c) => `<span class="chip">${esc(c)}</span>`).join(" ")}</div>
        <div class="k-row-tags">
          ${x.durum ? `<span class="k-st k-st-${esc(x.durum)}">${esc(K_ILAN_DURUM[x.durum] || x.durum)}</span>` : ""}
          ${b ? `<span class="k-st k-st-b">${esc(K_BAS_DURUM[b.durum] || b.durum || "başvuru")}</span>` : ""}
          ${x.eski ? `<span class="chip warn" title="Yayını 6 aydan eski; sürekli açık olabilir">⏳ eski</span>` : ""}
          ${x.yalniz_linkedin ? `<span class="chip warn" title="Şirket sitesinde bulunamadı; yalnız 'Sadece hazırla'">🔗 yalnız LinkedIn</span>` : ""}
          ${x.kisit || x.tr_uygun === "hayir" ? `<span class="chip warn" title="Türkiye'den başvuru kısıtı">⛔ ${esc(x.kisit || "Türkiye'den uygun değil")}</span>` : ""}
          ${x.cikti ? `<span class="chip" title="Ciktilar klasörü hazır">📄 CV</span>` : ""}
        </div>
      </div></a>`;
  }).join("") : `<div class="empty">${K.ilanlar.length ? "Filtreye uyan ilan yok." : "Kasada henüz ilan yok. İlan tarayıcı PC2'de günde iki kez tarar; ya da + İlan ekle."}</div>`;
  $$("#k-list .k-row").forEach((a) => (a.onclick = (e) => { e.preventDefault(); kSelect(a.dataset.slug); }));
}

async function kSelect(slug) {
  K.sel = slug;
  history.replaceState(null, "", kHash("ilanlar", slug));
  $$("#k-list .k-row").forEach((a) => a.classList.toggle("on", a.dataset.slug === slug));
  kRenderDetay();
  await kLoadDetay(slug, true);
  if (K.sel === slug) kRenderDetay();
}

function kList(title, items, cls = "") {
  if (!items?.length) return "";
  return `<div class="k-sec ${cls}"><h3>${esc(title)}</h3><ul>${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`;
}

const K_REQ = { karsilaniyor: ["✅", "karşılanıyor"], kismen: ["🟡", "kısmen"], yok: ["❌", "yok"], belirsiz: ["❔", "teyit gerekli"] };

function kRenderDetay() {
  const el = $("#k-detail");
  if (!el) return;
  if (!K.sel) { el.innerHTML = `<div class="card empty">Soldan bir ilan seç.</div>`; return; }
  const x = K.detay[K.sel];
  const row = (K.ilanlar || []).find((i) => i.slug === K.sel) || {};
  if (!x) { el.innerHTML = `<div class="card empty">Yükleniyor…</div>`; return; }
  if (x.hata) { el.innerHTML = `<div class="card empty">${esc(x.hata)}</div>`; return; }
  const u = x.uygunluk_ayrinti || {};
  const job = K.jobs[x.slug];
  const busy = job && job.durum === "calisiyor";
  const svc = kSvcOn();
  const noSvc = svc ? "" : "Başvuru servisi kapalı; durum çubuğundan başlat.";
  const fillWhy = !x.doldurulabilir ? (row.yalniz_linkedin ? "Bu ilan yalnız LinkedIn'de bulundu; LinkedIn'de otomasyon yok. 'Sadece hazırla' + 'Cevaplar' kullan." : "İlanda başvuru adresi yok.") : noSvc;
  const chips = [
    K_TUR[x.tur_staj], x.konum, K_CALISMA[x.calisma], kKonumSinifi(x.konum_sinifi),
    ...(x.alanlar || []).map(kAlan),
  ].filter(Boolean);
  const dates = [x.yayin && `yayın ${kDate(x.yayin)}`, x.bulundu && `bulundu ${kDate(x.bulundu)}`, x.son_basvuru && `son başvuru ${kDate(x.son_basvuru)}`].filter(Boolean);
  const reqs = (u.satirlar || []).map((r) => `<tr class="k-req-${r.durum}"><td title="${esc(K_REQ[r.durum]?.[1] || r.durum)}">${K_REQ[r.durum]?.[0] || "·"}</td>
      <td>${esc(r.gereksinim)}</td><td class="faint">${esc(r.tur)}</td>
      <td>${r.kanit.map((s) => `<span class="chip">${esc(s)}</span>`).join(" ")}</td><td class="muted">${esc(r.aciklama)}</td></tr>`).join("");
  const projs = u.onerilen_projeler || [];
  const files = x.dosyalar || [];
  const pdfs = files.filter((f) => /^cv-.*\.pdf$/i.test(f.ad));
  el.innerHTML = `
    <div class="card k-detail">
      <div class="k-dhead">
        ${kFit(x.uygunluk)}
        <div class="k-dtitle">
          <div class="k-h">${esc(x.baslik || x.slug)}</div>
          <div class="muted"><b>${esc(x.sirket || "")}</b> · ${chips.map((c) => `<span class="chip">${esc(c)}</span>`).join(" ")}</div>
          <div class="faint small">${esc(dates.join(" · "))}${x.kaynak ? ` · kaynak: ${esc(x.kaynak)}` : ""}${x.durum ? ` · durum: ${esc(K_ILAN_DURUM[x.durum] || x.durum)}` : ""}${x.basvuru ? ` · başvuru: ${esc(K_BAS_DURUM[x.basvuru.durum] || x.basvuru.durum)}` : ""}</div>
        </div>
      </div>
      ${x.konum_sinifi || x.kisit || x.konum_ayari ? `<div class="faint small" style="margin-top:6px">Konum: ${esc([kKonumSinifi(x.konum_sinifi), x.ulke, x.kisit && `kısıt: ${x.kisit}`,
        x.tr_uygun && x.tr_uygun !== "evet" && `Türkiye'den uygun: ${x.tr_uygun}`, x.vize_sponsor && `vize desteği: ${x.vize_sponsor}`,
        x.konum_ayari ? `puana konum ayarı ${x.konum_ayari}${x.uygunluk_ham != null ? ` (ham %${x.uygunluk_ham})` : ""}` : ""].filter(Boolean).join(" · "))}</div>` : ""}
      ${row.eski ? `<div class="banner"><span>⏳ Yayını 6 aydan eski (${esc(kDate(x.yayin))}); ilan sürekli açık ya da kapanmış olabilir.</span></div>` : ""}
      ${x.not ? `<div class="banner"><span>🔗 ${esc(x.not)}</span></div>` : ""}
      <div class="k-acts">
        <button class="primary" data-act="hazirla" ${busy || !svc ? "disabled" : ""} title="${esc(noSvc || "CV (TR/EN, PDF+DOCX), ön yazı ve form cevapları Ciktilar klasörüne yazılır. Hiçbir şey gönderilmez.")}">Sadece hazırla</button>
        <button data-act="doldur" ${busy || !svc || !x.doldurulabilir ? "disabled" : ""} title="${esc(fillWhy || "Başvuru sayfası başvuru asistanının kendi tarayıcı penceresinde açılır ve doldurulur. GÖNDERMEZ: gönder düğmesine sen basarsın.")}">Formu doldur ↗</button>
        <button data-act="cevaplar" ${svc ? "" : "disabled"} title="${esc(noSvc || "Elle doldurma (ör. LinkedIn Easy Apply) için tek tıkla kopyalanacak cevaplar")}">Cevaplar</button>
        ${kAppliedBtn(x.slug, `${x.sirket || ""} — ${x.baslik || ""}`, x.basvuru, svc)}
        <button data-act="klasor" ${files.length ? "" : "disabled"} title="${files.length ? `Ciktilar klasörünü ${esc(K.pc)}'de Gezgin'de açar` : "Henüz çıktı yok; önce 'Sadece hazırla'"}">Klasörü aç</button>
        ${pdfs.length ? `<a class="k-link" href="${kHash("cv", x.slug)}">CV önizleme →</a>` : ""}
        <span class="spacer"></span>
        ${x.url ? `<a class="k-link" href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">İlanı aç ↗</a>` : ""}
      </div>
      <div id="k-job">${kJobHtml(x.slug)}</div>
      <div class="k-sec"><h3>Uygunluk</h3>
        ${u.puan != null ? `<div class="k-fitline"><b>%${u.puan}</b> <span class="faint">${esc(u.ozet || "")}</span></div>` : ""}
        ${x.uygunluk_gerekce ? `<p class="muted small">${esc(x.uygunluk_gerekce)}</p>` : u.puan == null ? `<p class="faint">Bu ilan henüz puanlanmadı.</p>` : ""}
      </div>
      <div class="k-grid2">
        ${kList("Güçlü yanlar", u.guclu_yanlar, "k-good")}
        ${kList("Eksikler", u.eksikler, "k-bad")}
        ${kList("Teyit gerekli", u.teyit_gerekli, "k-ask")}
        ${kList("Öneriler", u.oneriler)}
      </div>
      ${projs.length || x.cv_projeleri?.length ? `<div class="k-sec"><h3>Önerilen projeler</h3>
        <div class="row">${projs.map((p) => `<span class="chip k-proj" title="Gereksinim kanıtı">${esc(p.baslik)}</span>`).join("")}</div>
        ${x.cv_projeleri?.length ? `<div class="faint small" style="margin-top:6px">CV'de kullanılanlar: ${x.cv_projeleri.map((p) => esc(p.baslik)).join(" · ")}</div>` : ""}</div>` : ""}
      ${reqs ? `<div class="k-sec"><h3>Gereksinimler ve kanıt</h3><div class="tbl"><table class="k-reqs"><tr><th></th><th>Gereksinim</th><th>Tür</th><th>Kanıt</th><th>Açıklama</th></tr>${reqs}</table></div></div>`
        : kList("Gereksinimler", x.gereksinimler)}
      ${kList("Artılar", x.arti)}
      ${kList("Sorumluluklar", x.sorumluluklar)}
      ${x.on_eleme_notu ? `<div class="k-sec"><h3>Ön eleme${x.on_eleme ? ` (${esc(x.on_eleme)})` : ""}</h3><p class="muted">${esc(x.on_eleme_notu)}</p></div>` : ""}
      ${x.metin ? `<details class="k-sec"><summary>İlan metni</summary><div class="k-text">${esc(x.metin)}</div></details>` : ""}
    </div>`;
  $$("#k-detail [data-act]").forEach((b) => (b.onclick = () => kAct(b.dataset.act, x, b)));
  kBindApplied("#k-detail");
  kBindJob(x.slug);
}

/* ---------- actions on a listing ---------- */
async function kAct(act, x, btn) {
  if (act === "hazirla") return kRunJob(x.slug, "hazirla");
  if (act === "doldur") {
    const ok = await kModal("Formu doldur", `<p>Başvuru sayfası (<code>${esc(x.basvuru_adresi || x.url || "")}</code>) başvuru asistanının kendi tarayıcı
      penceresinde açılır ve profilinle doldurulur. Gerekirse önce CV ve cevaplar hazırlanır.</p>
      <p><b>Hiçbir şey gönderilmez.</b> Pencerede formu kontrol et; gönder düğmesine yalnız sen basarsın.</p>`,
    [["Vazgeç", false], ["Pencerede doldur", true, "primary"]]);
    if (ok) kRunJob(x.slug, "doldur");
    return;
  }
  if (act === "cevaplar") return kAnswers(x, btn);
  if (act === "klasor") {
    try { const r = await kPost("/klasor", { ilan: x.slug }); toast("Klasör açıldı", `${K.pc}: ${r.klasor}`, "info", kM()); }
    catch (e) { toast("Klasör açılamadı", e.message, "error", kM()); }
  }
}

async function kRunJob(slug, kind) {
  K.rapor[slug] = null;
  K.jobs[slug] = { durum: "calisiyor", ad: kind, baslangic: Date.now() / 1000 };
  kRenderDetay();
  let j;
  try { j = await kPost(`/${kind}`, { ilan: slug }); }
  catch (e) { K.jobs[slug] = { durum: "hata", ad: kind, hata: e.message }; kRenderDetay(); return; }
  K.jobs[slug] = { ...j, ad: kind };
  kRenderDetay();
  while (K.jobs[slug]?.id === j.id && K.jobs[slug].durum === "calisiyor") {
    await sleep(1500);
    try { K.jobs[slug] = { ...(await kApi(`/is/${j.id}`, { timeout: 8000 })), ad: kind }; }
    catch (e) { if (e.status === 404 || e.status === 502) { K.jobs[slug] = { durum: "hata", ad: kind, hata: e.message }; } }
    if ($("#k-job") && K.sel === slug) { $("#k-job").innerHTML = kJobHtml(slug); kBindJob(slug); }
  }
  const done = K.jobs[slug];
  if (done?.durum === "bitti") {
    if (kind !== "hazirla") K.rapor[slug] = done.sonuc;
    toast(kind === "hazirla" ? "Hazırlandı" : "Form dolduruldu, GÖNDERİLMEDİ", kind === "hazirla" ? "CV, ön yazı ve form cevapları Ciktilar klasöründe." : "Pencerede kontrol et, gönder düğmesine kendin bas.", "info", kM());
  } else if (done?.durum === "hata") toast(kind === "hazirla" ? "Hazırlanamadı" : "Doldurulamadı", done.hata || "", "error", kM(), { sticky: true });
  await Promise.all([kLoadIlanlar().catch(() => {}), kLoadDetay(slug, true)]);
  K.ciktilar = null;
  if (S.view === "kariyer" && K.tab === "ilanlar") { kRenderIlanList(); kRenderDetay(); }
}

function kJobHtml(slug) {
  const j = K.jobs[slug];
  const r = K.rapor[slug];
  const x = K.detay[slug] || {};
  const parts = [];
  if (j?.durum === "calisiyor") {
    parts.push(`<div class="k-job run"><span class="k-spin"></span>${j.ad === "hazirla" ? "Hazırlanıyor: CV (TR/EN), ön yazı ve form cevapları… birkaç dakika sürebilir." : "Başvuru sayfası açılıyor ve dolduruluyor…"}
      <span class="faint small">${j.baslangic ? fmtDur(Date.now() / 1000 - j.baslangic) : ""}</span></div>`);
  } else if (j?.durum === "hata") {
    parts.push(`<div class="k-job err">${j.ad === "hazirla" ? "Hazırlık" : "Doldurma"} başarısız: ${esc(j.hata || "")}</div>`);
  } else if (j?.durum === "bitti" && j.ad === "hazirla") {
    const s = j.sonuc || {};
    parts.push(`<div class="k-job ok">Hazır. ${s.uyarilar?.length ? `<span class="warntxt">${s.uyarilar.length} uyarı</span>` : ""} <a class="k-link" href="${kHash("cv", slug)}">CV önizleme →</a></div>`);
  }
  if (r) {
    const kar = r.kararlar || [];
    const red = kar.filter((k) => k.guven === "bos"), yel = kar.filter((k) => k.guven === "oneri");
    const n = r.sayilar || {};
    const headline = r.durum === "kullanicida" ? "Form dolduruldu — GÖNDERİLMEDİ"
      : r.durum === "kullanici-bekleniyor" ? "Sende: giriş ya da CAPTCHA" : r.durum === "sadece-hazirla" ? "Doldurulacak adres yok: yalnızca hazırlandı"
        : r.durum === "reddedildi" ? "Reddedildi" : r.durum === "alan-yok" ? "Sayfada form alanı bulunamadı" : r.durum;
    parts.push(`<div class="k-form">
      <div class="k-form-head"><b>${esc(headline)}</b>${n.kesin != null ? ` <span class="k-g">yeşil ${n.kesin}</span> <span class="k-y">sarı ${n.oneri}</span> <span class="k-r">kırmızı ${n.bos}</span>` : ""}</div>
      ${r.durum === "kullanicida" ? `<p>Pencerede formu kontrol et, kırmızıları doldur, sarıları gözden geçir ve <b>gönder düğmesine kendin bas</b>. Çok adımlı formda "İleri"ye bastıktan sonra <i>Bu sayfayı doldur</i>.</p>` : ""}
      ${(r.notlar || []).map((t) => `<div class="muted small">• ${esc(t)}</div>`).join("")}
      ${red.length ? `<h3>Senin doldurman gerekenler</h3><ul class="k-r">${red.map((k) => `<li>${esc(k.etiket || "?")}${k.not ? ` <span class="faint">— ${esc(k.not)}</span>` : ""}</li>`).join("")}</ul>` : ""}
      ${yel.length ? `<h3>Kontrol et</h3><ul class="k-y">${yel.map((k) => `<li>${esc(k.etiket || "?")}${k.deger ? `: <span class="muted">${esc(kShort(k.deger))}</span>` : ""}</li>`).join("")}</ul>` : ""}
      <div class="row" style="margin-top:8px">
        <button class="sm" data-job="bu_sayfa" ${kSvcOn() ? "" : "disabled"} title="Pencerede açık olan sayfayı doldurur (çok adımlı formlar). Göndermez.">Bu sayfayı doldur</button>
        ${x.basvuru ? `<button class="sm" data-job="gonderdim" title="Başvuruyu pencerede KENDİN gönderdiysen işaretle">Gönderdim…</button>` : ""}
        <button class="sm ghost" data-job="kapat">Raporu kapat</button>
      </div></div>`);
  }
  return parts.join("");
}

function kBindJob(slug) {
  $$("#k-job [data-job]").forEach((b) => (b.onclick = async () => {
    const a = b.dataset.job;
    if (a === "kapat") { K.rapor[slug] = null; if (K.jobs[slug]?.durum !== "calisiyor") delete K.jobs[slug]; kRenderDetay(); return; }
    if (a === "gonderdim") return kMarkSent(K.detay[slug]?.basvuru?.slug, K.detay[slug]?.sirket);
    if (a === "bu_sayfa") return kRunJob(slug, "bu_sayfa");
  }));
}

async function kMarkSent(basvuru, label) {
  if (!basvuru) { toast("Başvuru kaydı yok", "Önce 'Sadece hazırla' ya da 'Formu doldur'.", "warn", kM()); return; }
  const ok = await kModal("Gönderdim", `<p><b>${esc(label || basvuru)}</b> başvurusunu kendin gönderdin mi?</p>
    <p class="faint">Bu düğme hiçbir şey göndermez; yalnızca kayda "gönderildi (sen)" ve bugünün tarihini yazar, 7 gün sonrası için takip hatırlatması kurar.</p>`,
  [["Hayır", false], ["Evet, ben gönderdim", true, "primary"]]);
  if (!ok) return;
  try {
    await kPost("/gonderdim", { basvuru });
    toast("İşaretlendi", "Gönderildi (sen); 7 gün sonra takip hatırlatması.", "info", kM());
  } catch (e) { toast("İşaretlenemedi", e.message, "error", kM(), { sticky: true }); }
  K.basvurular = null;
  await kLoadTab(true);
}

/* "Başvurdum": the user applied by themself (company site, e-mail, Easy Apply...). Records only; sends nothing. */
const K_SENT = ["kullanici-gonderdi", "yanit-bekleniyor", "odev", "mulakat", "teklif", "olumsuz", "olumlu", "vazgecildi"];
function kAppliedBtn(hedef, label, app, svc) {
  if (app && K_SENT.includes(app.durum)) {
    return `<span class="chip" title="${esc(K_BAS_DURUM[app.durum] || app.durum)}">✓ Başvuruldu${app.tarih_gonderim ? ` ${esc(kDate(app.tarih_gonderim))}` : ""}</span>`;
  }
  return `<button class="sm" data-applied="${esc(hedef)}" data-label="${esc(label)}" ${svc ? "" : "disabled title='Başvuru servisi kapalı'"}
    title="Başvuruyu kendin yaptıysan (şirket sitesi, e-posta, Easy Apply…) kaydet. Hiçbir şey göndermez.">Başvurdum…</button>`;
}
function kBindApplied(root) {
  $$(`${root} [data-applied]`).forEach((b) => (b.onclick = () => kApplied(b.dataset.applied, b.dataset.label)));
}
// reads the dialog's fields when it closes (kModal resolves after "close")
function kOnClose(read) {
  let v = null;
  $("#k-dialog").addEventListener("close", () => { v = read(); }, { once: true });
  return () => v;
}
async function kApplied(hedef, label) {
  const today = new Date().toISOString().slice(0, 10);
  const p = kModal("Başvurdum", `<p><b>${esc(label || hedef)}</b> başvurusunu kendin yaptın mı?</p>
    <label class="small">Tarih <input type="date" id="kap-t" value="${today}" max="${today}"></label>
    <textarea id="kap-n" rows="2" placeholder="Not (isteğe bağlı): nereden başvurdun, hangi CV…" style="width:100%;margin-top:8px"></textarea>
    <p class="faint small">Bu düğme hiçbir şey göndermez. Kayda "gönderildi (sen)", tarih ve varsa kullanılan CV / ön yazı yazılır;
    7 gün sonrası için takip hatırlatması kurulur. Şirketten gelen e-postalar (Gmail bağlıysa) sonra kendiliğinden işlenir.</p>`,
  [["Vazgeç", null], ["Evet, başvurdum", "evet", "primary"]]);
  const oku = kOnClose(() => ({ tarih: $("#kap-t")?.value || today, not: $("#kap-n")?.value.trim() || "" }));
  if (!(await p)) return;
  const v = oku() || { tarih: today, not: "" };
  try {
    await kPost("/basvurdum", { hedef, tarih: v.tarih, not: v.not });
    toast("Kaydedildi", "Başvuruldu (sen); 7 gün sonra takip hatırlatması.", "info", kM());
  } catch (e) { toast("Kaydedilemedi", e.message, "error", kM(), { sticky: true }); }
  K.basvurular = null; K.firsatlar = null; delete K.detay[hedef];
  await kLoadIlanlar().catch(() => {});
  await kLoadTab(true);
  if (K.sel === hedef) kSelect(hedef);
}
async function kState(basvuru, durum) {
  const p = kModal(`Durum: ${K_BAS_DURUM[durum] || durum}`, `<textarea id="kst-n" rows="2" placeholder="Not (isteğe bağlı): görüşme tarihi, ödev süresi…" style="width:100%"></textarea>`,
    [["Vazgeç", null], ["Kaydet", "ok", "primary"]]);
  const oku = kOnClose(() => $("#kst-n")?.value.trim() || "");
  if (!(await p)) return false;
  try { await kPost("/durum", { basvuru, durum, not: oku() || "" }); toast("Durum güncellendi", K_BAS_DURUM[durum], "info", kM()); }
  catch (e) { toast("Güncellenemedi", e.message, "error", kM()); }
  return true;
}
async function kNote(basvuru) {
  const p = kModal("Not ekle", `<textarea id="kno-n" rows="3" style="width:100%" placeholder="Ör. İK ile telefonda konuştum"></textarea>`,
    [["Vazgeç", null], ["Ekle", "ok", "primary"]]);
  const oku = kOnClose(() => $("#kno-n")?.value.trim() || "");
  if (!(await p)) return;
  const n = oku();
  if (!n) return;
  try { await kPost("/olay", { basvuru, not: n }); } catch (e) { toast("Eklenemedi", e.message, "error", kM()); }
  await kLoadTab(true);
}
async function kConfirm(basvuru, yes) {
  try { await kPost("/onay", { basvuru, ben_gonderdim: yes }); toast(yes ? "Onaylandı" : "Vazgeçildi olarak işaretlendi", "", "info", kM()); }
  catch (e) { toast("Kaydedilemedi", e.message, "error", kM()); }
  await kLoadTab(true);
}

// the service saw a thank-you page in its window: ask, never mark by itself
function kSentQuestion() {
  const t = K.durum?.tarayici;
  const el = $("#k-banner");
  if (!el) return;
  if (!t?.gonderilmis_gibi || !t.basvuru) { el.innerHTML = ""; return; }
  const key = `${t.basvuru}|${t.gonderim_url || ""}`;
  if (K.askedSent === key) { el.innerHTML = ""; return; }
  el.innerHTML = `<div class="banner k-ask-sent"><span>Başvuru penceresinde bir teşekkür sayfası göründü (<b>${esc(t.basvuru)}</b>). Başvuruyu sen gönderdin mi?</span>
    <button class="sm primary" id="k-sent-yes">Evet, gönderdim</button><button class="sm" id="k-sent-no">Hayır</button></div>`;
  $("#k-sent-no").onclick = () => { K.askedSent = key; el.innerHTML = ""; };
  $("#k-sent-yes").onclick = async () => { K.askedSent = key; el.innerHTML = ""; await kMarkSent(t.basvuru, t.basvuru); };
}

async function kAnswers(x, btn) {
  if (btn) btn.disabled = true;
  let list;
  try { list = (await kApi(`/kopyalanacaklar?ilan=${encodeURIComponent(x.slug)}`, { timeout: 60000 })).kopyalanacaklar || []; }
  catch (e) { toast("Cevaplar alınamadı", e.message, "error", kM()); return; }
  finally { if (btn) btn.disabled = false; }
  const html = list.length ? `<p class="faint">Elle doldurma (ör. LinkedIn Easy Apply) için. Her cevabı göndermeden önce oku.</p>
    <div class="k-answers">${list.map((a, i) => `<div class="k-ans"><div class="row"><b>${esc(a.etiket)}</b><span class="chip">${esc(a.tur || "")}</span><span class="spacer"></span><button type="button" class="sm" data-copy="${i}">Kopyala</button></div>
      <div class="k-ans-v">${esc(a.deger)}</div></div>`).join("")}</div>`
    : `<p class="faint">Bu ilan için hazır cevap yok. Önce 'Sadece hazırla'.</p>`;
  const p = kModal(`Cevaplar — ${x.sirket || ""}`, html);
  $("#k-dialog").classList.add("wide");
  $$("#k-dialog [data-copy]").forEach((b) => (b.onclick = (e) => { e.preventDefault(); copyText(list[Number(b.dataset.copy)].deger, b); }));
  await p;
  $("#k-dialog").classList.remove("wide");
}

async function kAddIlan() {
  const p = kModal("İlan ekle", `<p class="faint">Şirket sitesindeki ya da ATS'teki (Greenhouse, Lever, Workable…) ilanın adresi, ya da ilan metni.
    LinkedIn sayfası indirilmez: LinkedIn ilanı için metni kopyalayıp yapıştır (içinde şirketin başvuru linki varsa o kaydedilir).</p>
    <input id="ka-url" placeholder="https://…" style="width:100%">
    <textarea id="ka-text" rows="9" placeholder="…ya da ilan metnini buraya yapıştır" style="width:100%;margin-top:8px"></textarea>
    <div id="ka-msg" class="small"></div>`, [["Vazgeç", null], ["Ekle", "ekle", "primary"]]);
  $("#k-dialog").classList.add("wide");
  const form = $("#k-dialog form");
  form.onsubmit = async (e) => {
    if (e.submitter?.value !== "1") return; // "Vazgeç" closes
    e.preventDefault();
    const url = $("#ka-url").value.trim(), metin = $("#ka-text").value.trim();
    if (!url && !metin) { $("#ka-msg").innerHTML = `<span class="warntxt">Adres ya da metin gir.</span>`; return; }
    if (!kSvcOn()) { $("#ka-msg").innerHTML = `<span class="warntxt">Başvuru servisi kapalı; durum çubuğundan başlat.</span>`; return; }
    $$("#k-dialog button").forEach((b) => (b.disabled = true));
    $("#ka-msg").innerHTML = `<span class="k-spin"></span> Ekleniyor… ilan ayrıştırılıyor (bir dakika sürebilir).`;
    try {
      const r = await kPost("/ilan_ekle", { url, metin });
      if (r.hata) throw new Error(r.hata);
      $("#k-dialog").close();
      toast("İlan eklendi", r.slug || "", "info", kM());
      await kLoadIlanlar();
      if (r.slug) { K.f.q = ""; K.f.eski = true; kSaveF(); kRenderIlanlar(); kSelect(r.slug); } else kRenderIlanlar();
    } catch (err) {
      $("#ka-msg").innerHTML = `<span class="warntxt">${esc(err.message)}</span>`;
      $$("#k-dialog button").forEach((b) => (b.disabled = false));
    }
  };
  await p;
  $("#k-dialog").classList.remove("wide");
}

/* ---------- Başvurular ---------- */
const K_COLS = [
  ["Gönderilmeyi bekleyenler", ["hazirlaniyor", "form-dolduruldu"]],
  ["Yanıt bekleniyor", ["kullanici-gonderdi", "yanit-bekleniyor"]],
  ["Süreçte (ödev / görüşme / teklif)", ["odev", "mulakat", "teklif"]],
  ["Sonuçlananlar", ["olumsuz", "olumlu", "vazgecildi"]],
];

function kRenderBasvurular() {
  const body = $("#k-body");
  const d = K.basvurular;
  if (!d) { body.innerHTML = `<div class="card empty">Yükleniyor…</div>`; return; }
  const svc = kSvcOn();
  const rem = d.hatirlatmalar || [];
  const card = (b) => {
    const open = ["hazirlaniyor", "form-dolduruldu"].includes(b.durum);
    const after = !open;
    const ev = b.olaylar || [];
    const dates = [b.tarih_hazirlik && `hazırlık ${kDate(b.tarih_hazirlik)}`, b.tarih_gonderim && `gönderim ${kDate(b.tarih_gonderim)}`,
      b.hatirlatma && `hatırlatma ${kDate(b.hatirlatma)}`, b.son_basvuru && `son başvuru ${kDate(b.son_basvuru)}`].filter(Boolean);
    return `<div class="k-bcard k-st-${esc(b.durum || "")}">
      <div class="row"><b>${esc(b.sirket || "")}</b>${b.uygunluk != null ? kFit(b.uygunluk) : ""}</div>
      <div>${esc(b.baslik || b.slug)}</div>
      <div class="faint small">${esc(K_BAS_DURUM[b.durum] || b.durum || "")} · ${esc({ "doldur-ben-gondereyim": "doldursun, ben göndereyim", "sadece-hazirla": "sadece hazırla", "kullanici-kendisi": "kendin başvurdun" }[b.mod] || b.mod || "")}${b.kaynak === "eposta" ? " · e-postadan" : ""}</div>
      ${b.onay_bekliyor ? `<div class="banner k-ask-sent small"><span>E-postadan bulundu. Bu başvuruyu sen mi gönderdin?</span>
        <button class="sm primary" data-confirm="${esc(b.slug)}" data-yes="1" ${svc ? "" : "disabled"}>Evet</button><button class="sm" data-confirm="${esc(b.slug)}" ${svc ? "" : "disabled"}>Hayır</button></div>` : ""}
      ${dates.length ? `<div class="faint small">${esc(dates.join(" · "))}</div>` : ""}
      ${b.sonraki_adim ? `<div class="small k-next">→ ${esc(b.sonraki_adim)}</div>` : ""}
      <div class="row k-bacts">
        ${open ? `<button class="sm" data-applied="${esc(b.slug)}" data-label="${esc(`${b.sirket || ""} — ${b.baslik || ""}`)}" ${svc ? "" : "disabled title='Başvuru servisi kapalı'"}>Başvurdum…</button>` : ""}
        <select class="sm" data-state="${esc(b.slug)}" ${svc ? "" : "disabled title='Başvuru servisi kapalı'"}>
          <option value="">Durumu değiştir…</option>${K_USER_STATES.filter((s) => s !== b.durum && (after || s === "vazgecildi")).map((s) => `<option value="${s}">${esc(K_BAS_DURUM[s])}</option>`).join("")}</select>
        <button class="sm ghost" data-note="${esc(b.slug)}" ${svc ? "" : "disabled"}>Not…</button>
        ${b.ilan ? `<a class="k-link" href="${kHash("ilanlar", b.ilan)}">İlan</a><a class="k-link" href="${kHash("cv", b.ilan)}">CV</a>` : ""}
      </div>
      ${ev.length ? `<details${b.onay_bekliyor ? " open" : ""}><summary class="faint small">Geçmiş (${ev.length})</summary><ul class="small muted k-events">${ev.slice().reverse().map((o) =>
        `<li><span class="faint">${esc(kDate(o.tarih))}</span> <b>${esc(K_OLAY[o.tur] || o.tur)}</b>${o.ozet ? ` — ${esc(o.ozet)}` : ""} <span class="faint">(${esc(K_KAYNAK[o.kaynak] || o.kaynak || "")})</span></li>`).join("")}</ul></details>`
        : b.gecmis?.length ? `<details><summary class="faint small">Geçmiş (${b.gecmis.length})</summary><ul class="small muted">${b.gecmis.map((g) => `<li>${esc(g)}</li>`).join("")}</ul></details>` : ""}
    </div>`;
  };
  const bas = d.basvurular || [];
  body.innerHTML = `
    <div class="card k-rem"><h2>Bugün yapılacaklar</h2>${rem.length ? `<ul>${rem.map((r) => `<li><b>${esc(r.etiket)}</b> — ${esc(r.mesaj)}${r.taslak ? ` <a class="k-link" target="_blank" href="${kFileUrl(bas.find((b) => b.slug === r.basvuru)?.ilan || r.basvuru, r.taslak)}">taslak</a>` : ""}</li>`).join("")}</ul>` : `<div class="faint">Bugün için hatırlatma yok.</div>`}
      <div class="faint small" style="margin-top:6px">"Başvurdum / Gönderdim" yalnız senin beyanındır: başvuruyu kendin gönderdikten sonra bas. Takip e-postaları yalnız taslaktır.</div>
      <div class="faint small">📧 E-posta takibi: ${d.eposta?.gmail ? esc(`${d.eposta.not || ""}${d.eposta.son ? ` · son tarama ${kDate(d.eposta.son)}` : ""}`) : `Gmail kurulmadı <span class="faint">(PC2'de <code>python -m ilan.gmail_kurulum</code>; salt okunur)</span>`}</div></div>
    ${bas.length ? `<div class="k-board">${K_COLS.map(([t, sts]) => {
      const items = bas.filter((b) => sts.includes(b.durum));
      return `<div class="k-col"><div class="k-col-h">${esc(t)} <span class="count">${items.length || ""}</span></div>${items.map(card).join("") || `<div class="faint small k-col-empty">—</div>`}</div>`;
    }).join("")}</div>` : `<div class="card empty">Henüz başvuru yok. İlanlar sekmesinde bir ilan için "Sadece hazırla" ya da "Formu doldur" ile başlar.</div>`}`;
  $$("#k-body [data-sent]").forEach((b) => (b.onclick = () => { const x = bas.find((y) => y.slug === b.dataset.sent); kMarkSent(b.dataset.sent, `${x?.sirket || ""} — ${x?.baslik || ""}`); }));
  $$("#k-body [data-state]").forEach((s) => (s.onchange = async () => {
    if (!s.value) return;
    const v = s.value;
    s.value = "";
    if (await kState(s.dataset.state, v)) await kLoadTab(true);
  }));
  $$("#k-body [data-note]").forEach((b) => (b.onclick = () => kNote(b.dataset.note)));
  $$("#k-body [data-confirm]").forEach((b) => (b.onclick = () => kConfirm(b.dataset.confirm, !!b.dataset.yes)));
  kBindApplied("#k-body");
}

/* ---------- CV ---------- */
function kRenderCv() {
  const body = $("#k-body");
  const list = K.ciktilar;
  if (!list) { body.innerHTML = `<div class="card empty">Yükleniyor…</div>`; return; }
  if (!K.cv.ilan || !list.some((c) => c.ilan === K.cv.ilan)) {
    if (K.cv.ilan && !list.some((c) => c.ilan === K.cv.ilan)) {
      // the listing was chosen elsewhere but has no outputs yet
      const want = K.cv.ilan;
      const row = (K.ilanlar || []).find((x) => x.slug === want);
      body.innerHTML = `<div class="k-split"><div class="card k-side"><div class="k-list">${kCvList(list)}</div></div>
        <div class="card empty">${esc(row ? `${row.sirket} — ${row.baslik}` : want)} için henüz CV üretilmedi.
        <div style="margin-top:10px"><a class="k-link" href="${kHash("ilanlar", want)}">İlana git ve "Sadece hazırla" →</a></div></div></div>`;
      kBindCvList();
      return;
    }
    K.cv.ilan = list[0]?.ilan || null;
  }
  if (!list.length) { body.innerHTML = `<div class="card empty">Henüz üretilmiş CV yok. İlanlar sekmesinde bir ilan seçip "Sadece hazırla"ya bas: CV (TR/EN, PDF+DOCX), ön yazı ve form cevapları Ciktilar klasörüne yazılır.</div>`; return; }
  const c = list.find((x) => x.ilan === K.cv.ilan);
  const has = (n) => c.dosyalar.some((f) => f.ad === n);
  const langs = ["tr", "en"].filter((l) => has(`cv-${l}.pdf`));
  if (!langs.includes(K.cv.dil)) K.cv.dil = langs[0] || "tr";
  const pdf = `cv-${K.cv.dil}.pdf`;
  const other = c.dosyalar.filter((f) => !/^cv-(tr|en)\.pdf$/.test(f.ad) && !/\.kaynak\.json$/.test(f.ad));
  body.innerHTML = `<div class="k-split">
    <div class="card k-side"><div class="k-list">${kCvList(list)}</div></div>
    <div class="card k-cv">
      <div class="row">
        <div><b>${esc(c.sirket || "")}</b> ${esc(c.baslik || c.ilan)}</div><span class="spacer"></span>
        <div class="k-seg">${["tr", "en"].map((l) => `<button class="sm${l === K.cv.dil ? " on" : ""}" data-dil="${l}" ${langs.includes(l) ? "" : "disabled"}>${l.toUpperCase()}</button>`).join("")}</div>
        ${has(pdf) ? `<a class="k-link" href="${kFileUrl(c.ilan, pdf)}" target="_blank">Yeni sekmede aç ↗</a><a href="${kFileUrl(c.ilan, pdf, true)}"><button class="sm primary">PDF indir</button></a>` : ""}
        ${has(`cv-${K.cv.dil}.docx`) ? `<a href="${kFileUrl(c.ilan, `cv-${K.cv.dil}.docx`, true)}"><button class="sm">DOCX indir</button></a>` : ""}
      </div>
      <div class="k-files">${other.map((f) => `<a class="chip" href="${kFileUrl(c.ilan, f.ad, /\.docx$/i.test(f.ad))}" target="_blank" title="${esc(fmtBytes(f.boyut))}">${esc(f.ad)}</a>`).join(" ")}
        ${c.ilan_var ? `<a class="k-link" href="${kHash("ilanlar", c.ilan)}">İlan →</a>` : ""}</div>
      ${has(pdf) ? `<iframe class="k-pdf" src="${kFileUrl(c.ilan, pdf)}#navpanes=0&view=FitH" title="CV önizleme"></iframe>` : `<div class="empty">Bu ilan için PDF CV yok.</div>`}
    </div></div>`;
  kBindCvList();
  $$("#k-body [data-dil]").forEach((b) => (b.onclick = () => { K.cv.dil = b.dataset.dil; kRenderCv(); }));
}
function kCvList(list) {
  return list.map((c) => `<a class="k-row${c.ilan === K.cv.ilan ? " on" : ""}" href="${kHash("cv", c.ilan)}" data-cv="${esc(c.ilan)}">
    <div class="k-row-main"><div class="k-row-title">${esc(c.baslik || c.ilan)}</div>
    <div class="k-row-sub"><b>${esc(c.sirket || "")}</b> ${["tr", "en"].filter((l) => c.dosyalar.some((f) => f.ad === `cv-${l}.pdf`)).map((l) => `<span class="chip">${l.toUpperCase()}</span>`).join(" ")}
    <span class="faint small">${esc(new Date(c.degisti * 1000).toLocaleDateString("tr-TR"))}</span></div></div></a>`).join("") || `<div class="empty">Çıktı yok</div>`;
}
function kBindCvList() {
  $$("#k-body [data-cv]").forEach((a) => (a.onclick = (e) => { e.preventDefault(); K.cv.ilan = a.dataset.cv; history.replaceState(null, "", kHash("cv", K.cv.ilan)); kRenderCv(); }));
}

/* ---------- Projeler ve beceriler ---------- */
const K_LVL = { ileri: 3, orta: 2, temel: 1 };
function kRenderKb() {
  const body = $("#k-body");
  const kb = K.kb;
  if (!kb) { body.innerHTML = `<div class="card empty">Yükleniyor…</div>`; return; }
  const p = kb.profil || {};
  const alanlar = kb.alanlar || [];
  const maxP = Math.max(1, ...alanlar.map((a) => a.puan || 0));
  const cats = {};
  for (const b of kb.beceriler || []) (cats[b.kategori || "Diğer"] ||= []).push(b);
  for (const c of Object.values(cats)) c.sort((a, b) => (K_LVL[b.seviye] || 0) - (K_LVL[a.seviye] || 0) || a.ad.localeCompare(b.ad, "tr"));
  const f = K.kbf, q = f.q.trim().toLocaleLowerCase("tr");
  const projs = (kb.projeler || []).filter((x) => (!f.alan || (x.alanlar || []).includes(f.alan))
    && (!q || `${x.baslik} ${x.ozet} ${(x.stack || []).join(" ")}`.toLocaleLowerCase("tr").includes(q)));
  const edu = (p.egitim || [])[0] || {};
  body.innerHTML = `
    <div class="k-kbtop">
      <div class="card"><h2>${esc(p.ad || "Profil")}</h2>
        <div class="muted">${esc(p.unvan || "")}</div>
        ${edu.okul ? `<div class="small" style="margin-top:6px">${esc([edu.okul, edu.bolum, edu.sinif && `${edu.sinif}. sınıf`].filter(Boolean).join(" · "))}${edu.not_ortalamasi ? ` · GNO ${esc(edu.not_ortalamasi)}` : ""}</div>` : ""}
        ${(p.deneyim || []).length ? `<div class="small faint" style="margin-top:4px">${p.deneyim.map((d) => esc(`${d.rol || ""} — ${d.kurum || ""}`)).join("<br>")}</div>` : ""}
        ${(p.diller || []).length ? `<div class="small faint" style="margin-top:4px">${p.diller.map((d) => esc(`${d.dil} (${d.seviye})`)).join(" · ")}</div>` : ""}
        <div class="faint small" style="margin-top:8px">${kb.proje_sayisi || 0} proje · ${(kb.beceriler || []).length} beceri · bilgi bankası ${esc(kDate(kb.uretim))}</div>
      </div>
      <div class="card"><h2>Alanlar</h2><div class="k-areas">${alanlar.map((a) => `<button class="k-area${f.alan === a.ad ? " on" : ""}" data-alan="${esc(a.ad)}" title="${esc(a.gerekce || "")}">
        <span>${esc(kAlan(a.ad))}</span><span class="bar"><i style="width:${Math.round(((a.puan || 0) / maxP) * 100)}%"></i></span><small>${(a.kanitlar || []).length} proje</small></button>`).join("")}</div></div>
    </div>
    <div class="card"><h2>Beceri haritası <span class="faint small">ileri · orta · temel; üstüne gelince kanıt projeleri</span></h2>
      <div class="k-skills">${Object.entries(cats).map(([c, bs]) => `<div class="k-skillcat"><div class="k-skillcat-h">${esc(c)}</div><div>${bs.map((b) => `<span class="k-skill lvl-${esc(b.seviye)}" title="${esc(`${b.seviye} · ${(b.kanitlar || []).join(", ")}`)}">${esc(b.ad)}</span>`).join("")}</div></div>`).join("")}</div>
    </div>
    <div class="row k-projbar"><h2 style="margin:0">Projeler</h2><span class="faint">${projs.length}/${(kb.projeler || []).length}${f.alan ? ` · ${esc(kAlan(f.alan))} <button class="sm ghost" id="kb-clear">× filtre</button>` : ""}</span><span class="spacer"></span><input id="kb-q" placeholder="Proje ya da teknoloji ara…" value="${esc(f.q)}"></div>
    <div class="k-projects">${projs.map((x) => `<div class="card k-pcard">
      <div class="row"><b>${esc(x.baslik || x.slug)}</b>${x.onem ? `<span class="k-onem" title="Önem ${x.onem}/5">${"●".repeat(x.onem)}${"○".repeat(Math.max(0, 5 - x.onem))}</span>` : ""}</div>
      <div class="faint small">${esc([x.donem && !x.tahmini ? x.donem : x.donem ? `${x.donem} (tahmini)` : "", x.rol, x.tip, x.gorunurluk === "acik" ? "GitHub'da açık" : x.gorunurluk === "ozel" ? "özel" : ""].filter(Boolean).join(" · "))}${x.taslak ? ` · <span class="warntxt">taslak</span>` : ""}</div>
      <div class="muted small k-pdesc">${esc(x.ozet || "")}</div>
      <div class="k-stack">${(x.stack || []).slice(0, 10).map((s) => `<span class="chip">${esc(s)}</span>`).join(" ")}</div>
      ${(x.one_cikanlar || []).length ? `<ul class="small">${x.one_cikanlar.slice(0, 3).map((o) => `<li>${esc(o)}</li>`).join("")}</ul>` : ""}
      ${(x.metrikler || []).length ? `<div class="small k-metric">${x.metrikler.slice(0, 3).map(esc).join(" · ")}</div>` : ""}
      <div class="row small">${(x.alanlar || []).map((a) => `<span class="chip k-alanchip" data-alan="${esc(a)}">${esc(kAlan(a))}</span>`).join(" ")}</div>
    </div>`).join("") || `<div class="card empty">Eşleşen proje yok.</div>`}</div>`;
  $$("#k-body [data-alan]").forEach((b) => (b.onclick = () => { f.alan = f.alan === b.dataset.alan ? "" : b.dataset.alan; kRenderKb(); }));
  if ($("#kb-clear")) $("#kb-clear").onclick = () => { f.alan = ""; kRenderKb(); };
  $("#kb-q").oninput = (e) => { f.q = e.target.value; clearTimeout(K.kbT); K.kbT = setTimeout(() => { kRenderKb(); const i = $("#kb-q"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); }, 250); };
}

/* ---------- Fırsatlar ---------- */
function kRenderFirsatlar() {
  const body = $("#k-body");
  const d = K.firsatlar;
  if (!d) { body.innerHTML = `<div class="card empty">Yükleniyor…</div>`; return; }
  const list = d.firsatlar || [];
  if (!list.length) {
    body.innerHTML = `<div class="card empty k-empty-big"><div class="k-empty-ico">🏁</div>
      <b>Henüz fırsat yok</b>
      <p>İlan tarayıcı hackathon, yarışma, burs, yaz okulu ve açık kaynak programlarını da toplamaya başlayınca burada listelenir
      (kasada <code>Firsatlar/</code> klasörü${d.klasor ? "; klasör var ama boş" : "; henüz oluşmadı"}).</p></div>`;
    return;
  }
  const turKey = (x) => x.kategori || x.tur_firsat || "";
  const turs = [...new Set(list.map(turKey).filter(Boolean))];
  const konums = [...new Set(list.map((x) => kKonumSinifi(x.konum_sinifi)).filter(Boolean))];
  K.ff = K.ff || "";
  K.fk = K.fk || "";
  const shown = list.filter((x) => (!K.ff || turKey(x) === K.ff) && (!K.fk || kKonumSinifi(x.konum_sinifi) === K.fk)
    && (K.fPast || !(x.kalan_gun < 0 || x.acik === "kapali")));
  const past = list.length - list.filter((x) => !(x.kalan_gun < 0 || x.acik === "kapali")).length;
  body.innerHTML = `
    <div class="row" style="margin-bottom:12px"><select id="kff">${kOptions(turs, (v) => K_FIRSAT[v] || v, K.ff, "Tür: hepsi")}</select>
      ${konums.length ? `<select id="kfk">${kOptions(konums, (v) => v, K.fk, "Konum: hepsi")}</select>` : ""}
      ${past ? `<label class="inline"><input type="checkbox" id="kfp"${K.fPast ? " checked" : ""}> Kapananlar (${past})</label>` : ""}
      <span class="faint">${shown.length} fırsat · son başvurusu yakın olan önce · kayıt/başvuru yapılmaz</span></div>
    <div class="k-projects">${shown.map((x) => {
      const left = x.kalan_gun;
      const dl = left == null ? "" : left < 0 ? `<span class="faint">süresi geçti (${esc(kDate(x.son_basvuru))})</span>`
        : `<span class="${left <= 7 ? "warntxt" : ""}">son başvuru ${esc(kDate(x.son_basvuru))} · ${left} gün</span>`;
      const where = [x.konum, kKonumSinifi(x.konum_sinifi), x.tr_uygun === "hayir" ? "Türkiye'den uygun değil" : ""].filter(Boolean);
      const ev = x.etkinlik_tarihi || x.tarih;
      return `<div class="card k-pcard${(left != null && left < 0) || x.acik === "kapali" ? " k-past" : ""}">
        <div class="row">${turKey(x) ? `<span class="chip">${esc(K_FIRSAT[turKey(x)] || turKey(x))}</span>` : ""}${K_ACIK[x.acik] ? `<span class="k-st k-st-${x.acik === "acik" ? "yeni" : "b"}">${esc(K_ACIK[x.acik])}</span>` : ""}${x.durum && x.durum !== "yeni" ? `<span class="k-st">${esc(K_ILAN_DURUM[x.durum] || x.durum)}</span>` : ""}${x.uygunluk != null ? `<span class="spacer"></span>${kFit(x.uygunluk)}` : ""}</div>
        <b>${esc(x.baslik || x.slug)}</b>
        <div class="muted small">${esc(x.kurum || "")}${where.length ? ` · ${esc(where.join(" · "))}` : ""}</div>
        <div class="small">${dl || (x.donem ? `<span class="faint">${esc(x.donem)}</span>` : "")}${ev ? ` <span class="faint">· etkinlik ${esc(kDate(ev))}</span>` : ""}</div>
        ${(x.kosullar || []).length ? `<div class="k-stack">${[].concat(x.kosullar).map((k) => `<span class="chip">${esc(k)}</span>`).join(" ")}</div>` : ""}
        ${x.uygunluk_gerekce ? `<div class="faint small k-pdesc">${esc(x.uygunluk_gerekce)}</div>` : ""}
        ${x.ozet ? `<div class="muted small k-pdesc">${esc(x.ozet)}</div>` : ""}
        ${(x.alanlar || []).length ? `<div class="row small">${[].concat(x.alanlar).map((a) => `<span class="chip">${esc(kAlan(a))}</span>`).join(" ")}</div>` : ""}
        <div class="row">${x.url ? `<a class="k-link" href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">Sayfayı aç ↗</a>` : ""}<span class="spacer"></span>
          ${kAppliedBtn(x.slug, `${x.kurum || ""} — ${x.baslik || ""}`, x.basvuru, kSvcOn())}</div>
      </div>`;
    }).join("")}</div>`;
  kBindApplied("#k-body");
  $("#kff").onchange = (e) => { K.ff = e.target.value; kRenderFirsatlar(); };
  if ($("#kfk")) $("#kfk").onchange = (e) => { K.fk = e.target.value; kRenderFirsatlar(); };
  if ($("#kfp")) $("#kfp").onchange = (e) => { K.fPast = e.target.checked; kRenderFirsatlar(); };
}


/* ---------- Şirket ağı (Sirketler/ notes: ilan.sirket, ilan.ice_aktar) ---------- */
const kLink = (u, label) => (u && /^https?:\/\//.test(u) ? `<a class="k-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(label || u.replace(/^https?:\/\/(www\.)?/, "").slice(0, 48))} ↗</a>` : "");
function kRenderSirketler() {
  const body = $("#k-body");
  const list = K.sirketler;
  if (!list) { body.innerHTML = `<div class="card empty">Yükleniyor…</div>`; return; }
  if (!list.length) {
    body.innerHTML = `<div class="card empty k-empty-big"><div class="k-empty-ico">🕸️</div><b>Henüz şirket ağı yok</b>
      <p>Claude ya da yerel modelde <code>sirket_agi(sirket="…")</code> aracı ya da araştırma raporunun içe aktarılması
      (<code>python -m ilan.ice_aktar</code>) kasada <code>Sirketler/</code> notlarını oluşturur.</p></div>`;
    return;
  }
  K.sq = K.sq || ""; K.str = !!K.str; K.stas = !!K.stas;
  const bySlug = Object.fromEntries(list.map((x) => [x.slug, x]));
  const q = K.sq.toLocaleLowerCase("tr");
  const shown = list.filter((x) => (!K.str || x.turkiye_baglantisi) && (K.stas || !x.taslak)
    && (!q || [x.ad, x.ulke, x.merkez, x.tur_sirket, x.turkiye_baglantisi].join(" ").toLocaleLowerCase("tr").includes(q)));
  const draftN = list.filter((x) => x.taslak).length;
  const sel = K.ssel && bySlug[K.ssel] ? bySlug[K.ssel] : null;
  const card = (x) => {
    const rel = (x.iliskili || []).map((r) => {
      const ay = (x.iliskili_ayrinti || []).find((a) => a.ad === r.ad) || {};
      const flag = ay.isaret ? ` <span class="warntxt small">(${esc(ay.isaret)})</span>` : "";
      const label = ay.iliski ? ` <span class="faint small">${esc(ay.iliski)}</span>` : "";
      return (bySlug[r.slug] ? `<a href="#" class="k-rel" data-s="${esc(r.slug)}">${esc(r.ad)}</a>` : `<span>${esc(r.ad)}</span>`) + label + flag;
    });
    return `<div class="card k-pcard${x.slug === K.ssel ? " k-sel" : ""}" data-s="${esc(x.slug)}">
      <div class="row">${x.tur_sirket ? `<span class="chip">${esc(x.tur_sirket)}</span>` : ""}${x.turkiye_baglantisi ? `<span class="k-st k-st-yeni">🇹🇷 Türkiye bağlantısı</span>` : ""}${x.taslak ? `<span class="k-st">taslak</span>` : ""}${x.dogrulanmadi ? `<span class="k-st warntxt">doğrulanmadı</span>` : ""}</div>
      <b>${esc(x.ad || x.slug)}</b>
      <div class="muted small">${esc([x.merkez || x.ulke, x.sektor].filter(Boolean).join(" · "))}</div>
      ${x.turkiye_baglantisi ? `<div class="small">${esc(x.turkiye_baglantisi)}</div>` : ""}
      ${x.uzaktan ? `<div class="small">Uzaktan: ${esc(x.uzaktan)}${x.uzaktan_notu ? ` <span class="faint">— ${esc(x.uzaktan_notu)}</span>` : ""}</div>` : ""}
      ${x.arastirma_notu ? `<div class="faint small k-pdesc">${esc(x.arastirma_notu)}</div>` : ""}
      ${rel.length ? `<div class="small"><span class="faint">İlişkili:</span> ${rel.join(" · ")}</div>` : ""}
      <div class="row small">${kLink(x.kariyer_sayfasi, "Kariyer sayfası")}${kLink(x.web, "Web")}${x.ats ? `<span class="chip" title="Herkese açık ATS panosu">${esc(x.ats)}${x.taramaya_ekle ? " · taranıyor" : ""}</span>` : ""}</div>
      ${(x.kaynaklar || []).length ? `<div class="faint small">Kaynak: ${[].concat(x.kaynaklar).slice(0, 3).map((u) => kLink(u)).join(" ")}</div>` : ""}
      <div class="row small"><a href="#" class="k-people" data-s="${esc(x.slug)}">Kişiler →</a></div>
    </div>`;
  };
  body.innerHTML = `
    <div class="row" style="margin-bottom:12px"><input id="ksq" placeholder="Şirket, ülke, şehir ara" value="${esc(K.sq)}" style="min-width:220px">
      <label class="inline"><input type="checkbox" id="kstr"${K.str ? " checked" : ""}> Yalnız Türkiye bağlantılı</label>
      ${draftN ? `<label class="inline"><input type="checkbox" id="kstas"${K.stas ? " checked" : ""}> Taslak notlar (${draftN})</label>` : ""}
      <span class="faint">${shown.length} şirket · ilişkiye tıkla, o şirkete git · kaynaklar kamuya açık sayfalar</span></div>
    ${sel ? `<div class="k-projects" style="margin-bottom:12px">${card(sel)}</div><div class="faint small" style="margin-bottom:8px">Tüm şirketler:</div>` : ""}
    <div class="k-projects">${shown.map(card).join("")}</div>`;
  $("#ksq").oninput = (e) => { K.sq = e.target.value; const pos = e.target.selectionStart; kRenderSirketler(); const i = $("#ksq"); i.focus(); i.setSelectionRange(pos, pos); };
  $("#kstr").onchange = (e) => { K.str = e.target.checked; kRenderSirketler(); };
  if ($("#kstas")) $("#kstas").onchange = (e) => { K.stas = e.target.checked; kRenderSirketler(); };
  $$("#k-body .k-rel").forEach((a) => { a.onclick = (e) => { e.preventDefault(); K.ssel = a.dataset.s; if (bySlug[K.ssel]?.taslak) K.stas = true; kRenderSirketler(); window.scrollTo(0, 0); }; });
  $$("#k-body .k-people").forEach((a) => { a.onclick = (e) => { e.preventDefault(); K.kp = a.dataset.s; kTab("kisiler"); }; });
}

/* ---------- Kişiler (Kisiler/ notes: ilan.kisi, ilan.ice_aktar) ---------- */
function kRenderKisiler() {
  const body = $("#k-body");
  const list = K.kisiler;
  if (!list) { body.innerHTML = `<div class="card empty">Yükleniyor…</div>`; return; }
  if (!list.length) {
    body.innerHTML = `<div class="card empty k-empty-big"><div class="k-empty-ico">🧑‍💼</div><b>Henüz kişi yok</b>
      <p>Claude ya da yerel modelde <code>kisi_ara(sirket="…")</code> / <code>kisi_kaydet(…)</code> araçları kasada
      <code>Kisiler/</code> notlarını oluşturur. Yalnız kamuya açık mesleki bilgi tutulur.</p></div>`;
    return;
  }
  const norm = (s) => String(s || "").toLocaleLowerCase("tr").replace(/\s*\(.*\)$/, "").trim();
  const comps = K.sirketler || [];
  const compName = (slug) => (comps.find((c) => c.slug === slug) || {}).ad;
  const want = K.kp ? norm(compName(K.kp) || K.kp) : "";
  const firms = [...new Set(list.map((x) => x.sirket).filter(Boolean))].sort((a, b) => a.localeCompare(b, "tr"));
  K.kq = K.kq || "";
  const q = K.kq.toLocaleLowerCase("tr");
  const shown = list.filter((x) => (!want || norm(x.sirket).startsWith(want) || want.startsWith(norm(x.sirket)) || x.sirket_slug === K.kp)
    && (!q || [x.ad, x.rol, x.sirket, x.neden].join(" ").toLocaleLowerCase("tr").includes(q)));
  body.innerHTML = `
    <div class="row" style="margin-bottom:12px">
      <select id="kkp"><option value="">Şirket: hepsi</option>${firms.map((f) => `<option value="${esc(f)}"${want && norm(f) === want ? " selected" : ""}>${esc(f)}</option>`).join("")}</select>
      <input id="kkq" placeholder="Ad, rol ara" value="${esc(K.kq)}">
      <span class="faint">${shown.length} kişi · yalnız kamuya açık mesleki bilgi · mesaj gönderilmez, taslağı kopyalayıp kendin gönderirsin</span></div>
    <div class="k-projects">${shown.map((x, i) => `<div class="card k-pcard">
      <div class="row">${x.durum && x.durum !== "yeni" ? `<span class="k-st">${esc(x.durum)}</span>` : ""}${x.turkiye_baglantisi ? `<span class="k-st k-st-yeni" title="${esc(x.turkiye_baglantisi)}">🇹🇷</span>` : ""}${x.arastirma ? `<span class="chip">araştırma</span>` : ""}${x.guncellik ? `<span class="faint small">${esc(x.guncellik)}</span>` : ""}</div>
      <b>${esc(x.ad || "")}</b>
      <div class="muted small">${esc(x.rol || "")}${x.sirket ? ` · ${x.sirket_slug && comps.some((c) => c.slug === x.sirket_slug) ? `<a href="#" class="k-comp" data-s="${esc(x.sirket_slug)}">${esc(x.sirket)}</a>` : esc(x.sirket)}` : ""}</div>
      ${x.neden ? `<div class="small k-pdesc">${esc(x.neden)}</div>` : ""}
      ${x.kanal_notu ? `<div class="faint small">${esc(x.kanal_notu)}</div>` : ""}
      <div class="row small">${(x.kanal || []).map((u) => kLink(u)).join("")}${kLink(x.kaynak, "Kaynak")}</div>
      ${x.taslaklar ? `<details class="small"><summary>Mesaj taslağı (gönderilmedi)</summary><pre class="k-draft">${esc(x.taslaklar)}</pre>
        <button class="small k-copy" data-i="${i}">Kopyala</button></details>` : `<div class="faint small">Taslak yok — <code>outreach_taslak(kisi="${esc(x.slug)}")</code></div>`}
    </div>`).join("")}</div>`;
  $("#kkp").onchange = (e) => { const v = e.target.value; const c = comps.find((s) => norm(s.ad) === norm(v)); K.kp = v ? (c ? c.slug : v) : ""; kRenderKisiler(); };
  $("#kkq").oninput = (e) => { K.kq = e.target.value; const pos = e.target.selectionStart; kRenderKisiler(); const i = $("#kkq"); i.focus(); i.setSelectionRange(pos, pos); };
  $$("#k-body .k-copy").forEach((b) => { b.onclick = () => copyText(shown[+b.dataset.i].taslaklar, b); });
  $$("#k-body .k-comp").forEach((a) => { a.onclick = (e) => { e.preventDefault(); K.ssel = a.dataset.s; kTab("sirketler"); }; });
}
