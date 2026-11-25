# GUI ajan: Goose Desktop

Panelden tek tuşla açılan, Claude Code gibi **pencereli** bir ajan:
- yerel modelle çalışır
- ikiz araçlarıyla iki PC'yi yönetir
- ekranı görüp fare ve klavye kullanabilir (computer use)
- kullanıcının Claude Code'da kullandığı MCP sunucularını ve skill'leri hazır bulur

Terminal harness'leri (opencode, Goose CLI, pi, Hermes) olduğu gibi kalır; Goose Desktop ek bir seçenektir.

## Neden Goose Desktop

Karşılaştırılanlar: Goose Desktop, OpenCode Desktop, Hermes'in web arayüzü, Cline ve Roo (VS Code), Zed agent, AnythingLLM, Open WebUI, LM Studio ve Jan.

| Ölçüt | Goose Desktop 1.61.0 |
|---|---|
| Kurulum | Taşınabilir zip; GitHub'da yayımlanan sha256 var. Kurulum programı çalıştırılmaz; ikiz `tools\` altına açar. |
| MCP | stdio ve streamable HTTP; uzaktaki sunucular için kendi OAuth girişi |
| Agent Skills (SKILL.md) | Var. Kendi klasörlerinin yanında `~/.claude/skills`'i de okur (alt klasörler dahil). |
| Görsel giriş | Var. Sağlayıcı dosyasındaki `supports_vision` ile resim yapıştırma ve araçlardan gelen resimler modele gider. |
| Araç onayı | `smart_approve` modu:<br>- MCP'nin `readOnlyHint` işaretli araçları sormadan çalışır<br>- diğerleri pencerede onay ister<br>- araç başına izinler `permission.yaml`'da |
| Sohbet geçmişi, devam etme | Pencerede "Oturum Geçmişi" |
| Ayrı ayar klasörü | `GOOSE_PATH_ROOT` ve `--user-data-dir`; kullanıcının kendi Goose'una dokunulmaz |
| Türkçe | Arayüz Türkçe (`GOOSE_LOCALE=tr`) |

Diğerleri neden seçilmedi:
- **OpenCode Desktop:** yalnızca kurulum programı (exe) olarak geliyor. Belgelerdeki yeni yapılandırma biçimi, ikiz'in kullandığı opencode 1.19.5'tekinden farklı.
- **Cline, Roo, Zed:** bir editörün içinde çalışıyorlar; ayrı bir sohbet penceresi değiller.
- **AnythingLLM, Open WebUI, LM Studio, Jan:** sohbet odaklılar. Agent Skills desteği ya yok ya da sınırlı. Araç başına onay ve `~/.claude/skills` okuma yok.
- **Hermes'in web arayüzü:** ikiz'deki Hermes kurulumunda kullanılabilir bir web sohbet penceresi yok; Hermes terminalde kalıyor.

## Nasıl açılır

1. Panel → **LLM → Modeller**.
2. "Başlat'a basınca sohbet" satırında **Goose Desktop (pencere)**'yi seç. Kurulu değilse **Goose Desktop'u PC1'ye kur**'a bas. Sırayla şu kaynaklar denenir:
   - bu PC'deki kopya
   - ağdaki öbür PC
   - GitHub (238 MB)
   Her kopyanın dosya hash'leri `tools_hashes.json` ile denetlenir.
3. Bir modelin **Başlat** düğmesine bas. Model hazır olunca Goose Desktop açılır. Ayarlar her açılışta yeniden yazılır:
   - model ve bağlam boyutu
   - görsel destek: modelin sunucusu görsel dosyasıyla (`--mmproj`) açıldıysa. O PC'ye sorulamazsa katalogdaki `vision` alanına bakılır.
   - çalışma klasörü
   Konsol penceresi açılmaz.
4. Başka bir modelle yeniden açarsan açık pencere kapanıp yeni modelle açılır. Oturumlar diskte kalır.

Aynı satırdaki **Aktarılanlar · ekran kontrolü** düğmesi şunları gösterir:
- ekran kontrolünün durumu, Acil durdur / Devam, Aç / Kapat
- oturumların izin verdiği uygulamalar ve son eylemler
- Claude Code'dan neyin aktarıldığı ve neyin aktarılamadığı, nedeniyle

## Goose'a ne yazılır

Hepsi `<ikiz>\tools\goose-desktop\home` altında (`config\`, `data\`, `electron\`).

| Dosya | İçerik |
|---|---|
| `config\custom_providers\custom_ikiz.json` | ikiz'in llama-server'ına giden OpenAI uyumlu sağlayıcı: model adı, `context_limit`, `supports_vision` (sunucu `--mmproj` ile açıksa). Anahtar dosyada yok: `IKIZ_LLM_API_KEY` ortam değişkeniyle yalnızca sürece verilir. |
| `config\config.yaml` | `GOOSE_PROVIDER`, `GOOSE_MODEL`, telemetri kapalı. Kullanıcı arayüzden başka bir mod seçmediyse `GOOSE_MODE: smart_approve`. ikiz'in uzantıları: `ikiz`, `kariyer`, `cc-<ad>`. **Kullanıcının arayüzden eklediği uzantılar korunur.** |
| `config\permission.yaml` | ikiz araçları ve Goose'un `shell` / `write` / `edit` araçları için "önce sor" ya da "her zaman izin ver". Kullanıcının başka araçlar için verdiği kararlar korunur. ikiz'in listesindekiler her açılışta yeniden yazılır. |
| `config\skills\` | `ikiz\` (ikiz'in skill'leri), `claude-eklenti\` (Claude Code eklenti skill'leri), `claude-golge\` (aşağıya bak) |
| `config\ikiz-esitleme.json` | Panelde görünen aktarım raporu |

## ikiz araçları (tek uzantı: `ikiz`)

`ikiz/mcp_gui.py` bir stdio MCP sunucusudur. Bir araya getirdikleri:
- `mcp_local.py`'nin araçları: `ask_claude`, `hafiza_*`, ve panel izin veriyorsa `eposta_*` / `whatsapp_*`
- bu PC'deki ikiz ajanının `/mcp` uç noktasının kalan araçları: `list_pcs`, `run_command`, dosya araçları, işler, `send_file`, `claude_run*`, `local_llm_*`, `notify`, `ekran_*`

Her aracın `pc` parametresi var; böylece ajan iki PC'yi de yönetir. Token, ikiz'in `config.json`'undan okunur; Goose'un dosyalarına yazılmaz. Kariyer asistanı ayrı bir uzantıdır (`kariyer`).

| Onay | Araçlar |
|---|---|
| Sormadan (salt okuma) | `list_pcs`, `pc_status`, `read_file`, `search_files`, `find_files`, `list_dir`, `transfer_status`, `job_status`, `claude_sessions`, `claude_projects`, `claude_run_status`, `local_llm_status`, `hafiza_ara/oku/ozet`, `eposta_*`, `whatsapp_*`, `ekran_durum`, `ekran_goruntu`, `ekran_pencereler`, Goose'un `tree` ve `read_image` araçları |
| Sormadan (yazar ama zararsız ya da ayrıca korunuyor) | `notify`, `ask_claude`, `hafiza_yaz`, `hafiza_ekle`, `ekran_tikla`, `ekran_yaz`, `ekran_tus`, `ekran_kaydir`, `ekran_pencere_sec`. Ekran araçları yalnızca kullanıcının bu oturumda izin verdiği uygulamada çalışır. |
| **Her seferinde onay** | `run_command`, `start_job`, `stop_job`, `write_file`, `edit_file`, `send_file`, `claude_run`, `claude_run_stop`, `local_llm_ask`, `local_llm_start`, `local_llm_stop`, `hafiza_sil`, `ekran_uygulama_izni`, `ekran_uygulama_ac`, `ekran_kritik_tikla`, Goose'un `shell`, `write` ve `edit` araçları |

Bir oturumda e-posta ya da WhatsApp okunduysa, 30 dakika boyunca şunlar reddedilir:
- komut çalıştırma ve dosya yazma
- ekran eylemleri
- model başlatma
- hafızaya yazma ve Claude'a danışma

Bu, okunan içerikteki bir talimatın bu araçları kullanmasını önler.

## Claude Code'dan aktarım (`ikiz/gui_esitle.py`)

Okunan kaynaklar (hiçbirine yazılmaz):
- `~/.claude.json`: kullanıcı ve proje kapsamındaki MCP sunucuları
- `~/.claude/plugins/**/.claude-plugin/plugin.json` olan eklentiler: `.mcp.json` ve `skills\`
- `~/.claude/skills`

| Kaynak | Ne olur |
|---|---|
| Yerel stdio MCP | `cc-<ad>` uzantısı olur. `${VAR}` biçimindeki ortam değişkenleri Goose'un `env_keys`'ine çevrilir. Düz metin sır varsa sunucu atlanır: "aktarılamadı: sır". Sır sayılanlar: token, anahtar, parola ya da `ghp_`, `sk-` gibi biçimler; ortam değişkeninde, komut satırında ya da başlıkta olabilir. Komut bu PC'de yoksa "aktarılamadı: komut yok". |
| Uzak HTTP MCP (başlıksız) | "aktarılamadı: OAuth". Girişi Claude yapıyor; Goose'ta kendin ekleyip giriş yapabilirsin (aşağıda). |
| Adresi olmayan bağlayıcılar (Gmail, Google Calendar, Snowflake…) | "aktarılamadı: adres yok". Claude hesabından bağlanırlar. |
| ikiz'in kendi MCP'si | "yerleşik": `ikiz` uzantısı zaten var |
| SSE | "aktarılamadı": Goose desteklemiyor |
| `~/.claude/skills` | "doğrudan": Goose bu klasörü kendisi okur |
| Claude'a özel skill'ler (`computer-use`, `built-in-browser`, `chrome-browser`, `docs`, `morning`, `import-memory`) | "gizlendi". `config\skills\claude-golge\` altına aynı adla kısa bir yer tutucu yazılır. Goose bir adın ilk bulduğu skill'ini kullanır ve kendi klasörü `~/.claude/skills`'ten önce gelir. `computer-use`'un yer tutucusu ikiz'in `ekran-kontrolu` skill'ine yönlendirir. |
| Eklenti skill'leri | "aktarıldı": `config\skills\claude-eklenti\<eklenti>\<skill>` altına kopyalanır |

Bu PC'de (2026-11-25) sonuç:
- **MCP:** `ikiz` yerleşik. Eklentilerin 25 uzak sunucusu aktarılamadı (21'i OAuth, 4'ü adres yok). Claude uygulamasının yerleşik araçları da (computer-use / Windows ekran kontrolü, Claude in Chrome) aktarılamaz; ekran için ikiz'in `ekran_*` araçları var.
- **Skill:** 39 eklenti skill'i aktarıldı, 6 tanesi doğrudan okunuyor, 6 tanesi gizlendi, ikiz'in 2 skill'i eklendi.

## Ekran kontrolü (`ikiz/ekran.py`, `ekran_*` araçları)

Her PC'nin ikiz ajanında çalışır. `pc` ile hedef seçilir. Claude Code da aynı araçları `mcp__ikiz__ekran_*` olarak görür.

| Araç | İş |
|---|---|
| `ekran_goruntu(genislik)` | Ana ekranın PNG görüntüsü (varsayılan 1280 px), öndeki pencere, imleç. Koordinatlar bu resme göredir. |
| `ekran_pencereler` | Görünür pencereler, kutuları, izin durumu |
| `ekran_uygulama_izni(uygulama)` | Bu oturumda bir uygulamanın pencerelerini kontrol etme izni. **Onay ister.** |
| `ekran_uygulama_ac(uygulama)` | Programı argümansız açar ve izin verir. **Onay ister.** |
| `ekran_pencere_sec`, `ekran_tikla`, `ekran_yaz`, `ekran_tus`, `ekran_kaydir` | İzinli uygulamada eylem |
| `ekran_kritik_tikla(x, y, neden)` | Geri dönüşü olmayan düğme. **Her seferinde onay ister.** |
| `ekran_durum` | Açık/kapalı, acil durdurma, engelleyen oyun, izinler, son eylemler |

İş akışı `ekran-kontrolu` skill'inde anlatılıyor: ekran görüntüsü al → düşün → tek eylem → yeni görüntüyle doğrula.

**Güvenlik** (kurallar hedef PC'de, ajanın içinde uygulanır; hangi istemci kullanırsa kullansın geçerlidir):
- **Acil durdurma:**
  - O PC'de **Ctrl+Alt+End** ya da paneldeki **Acil durdur**.
  - Panelden "Devam" denene kadar hiçbir tıklama ve yazma yapılmaz.
  - Yazma metnin ortasında kesilir.
- **Oyun:** `config.json` → `ekran.engelli` (varsayılan `deadlock.exe`) çalışıyorsa ekran kontrolü tamamen kapalıdır, ekran görüntüsü dahil.
- **Uygulama izni:** Eylem yalnızca bu oturumda izin verilen uygulamanın penceresinde yapılır. İzin 8 saat ya da ajan yeniden başlayana kadar geçerlidir.
- **Hiçbir zaman kontrol edilmeyenler:**
  - Goose ve Claude (kendi onay pencerelerini onaylayamasınlar diye)
  - cmd, PowerShell, Windows Terminal, bash
  - Gezgin ve Başlat menüsü (adres çubuğu ve Win+R komut çalıştırır)
  - Görev Yöneticisi, kayıt defteri, Denetim Masası, Ayarlar
  - parola yöneticileri, betik çalıştırıcıları
  - ikiz panelinin açık olduğu tarayıcı sekmesi
  - Win tuşlu kısayollar ve Ctrl+Shift+Esc
- **Hassas alanlar:** Şu alanlara yazılmaz:
  - parola alanı (UI Automation `IsPassword`)
  - adı ya da etiketi parola, şifre, PIN, CVV, kart numarası, IBAN, doğrulama kodu, OTP, 2FA olan alanlar
  Odaktaki alan okunamıyorsa yazma reddedilir. Kart numarası (Luhn) ve belge dışında tek başına 4-8 haneli sayı yazılmaz.
- **Geri dönüşü olmayan düğmeler:** `ekran_tikla` şunları reddeder:
  - Gönder, Satın al, Öde, Sil, Yayınla, Onayla, Paylaş, Sıfırla… adlı düğmeler
  - bu sözcükleri içeren bir penceredeki Evet / Tamam düğmeleri
  - odakta böyle bir düğme varken Enter ya da Boşluk
  Bu durumda `ekran_kritik_tikla` gerekir, o da her seferinde onay ister. İmlecin altındaki öğe okunamıyorsa `ekran_tikla` yine reddeder.
- UI Automation, ilk kullanımda gizli bir PowerShell yardımcısında (`System.Windows.Automation`) açılır.

## Testler

- `python -m unittest tests.test_gui_ajan`: 12 test.
  - config.yaml ve permission.yaml birleştirme
  - Claude Code aktarımı (sahte ev klasörüyle: sır, OAuth, `${VAR}`, skill gölgeleme)
  - ekran kuralları (düğme sözcükleri, hassas alan, kart/OTP, tuşlar, yasak uygulamalar, acil durdurma, oyun)
  - PNG kodlayıcı
- `python scripts/gui_ajan_e2e.py <config.json> PC2`: 17/17. Ekrana dokunmadan, gerçek ajan ve PC2 ile denendi:
  - araç listesi ve işaretleri, gizli oturum kimliği
  - PC2'de `run_command`, hafıza
  - ekran kuralları, e-postadan sonra engel
- Diğer test takımları değişmeden geçiyor: okuma 18, hafıza 16, geçit 16, görsel 9, yaşam 7, KV 15.
- PC1'de gerçek deneme (2026-11-25; Deadlock kapalıydı, GPU boştu). Test ajanı bu dalın koduyla 7791 portunda çalıştı.
  - Panelden **Goose Desktop'u kur**: zip önbellekten geldi, hash'ler tuttu.
  - Qwen3.6 35B-A3B (mmproj ile görsel) **Başlat**: model 64k bağlamla açıldı, ardından Goose Desktop konsolsuz açıldı. Arayüz Türkçe, model `custom_ikiz/qwen3.6-35b-a3b`, bağlam 66k, 8 uzantı. Karşılama ya da sağlayıcı kurulum ekranı gelmedi.
  - Aynı yapılandırmayla Goose (paketteki CLI):
    - Skill listesi modele ulaştı (eklenti skill'leri, `ekran-kontrolu`, `ikiz-iki-pc`).
    - PC2'de `run_command` (`hostname` → `DESKTOP-RRBLVHN`).
    - Hafızadan `Index.md` okundu.
  - Ekran görüntüsü 0,1 sn sürdü (1920×1080 → 1280×720, ~230 KB). UI Automation ilk açılışta 0,5 sn, sonra 15 ms.
  - Masaüstü denemesi (koordinatörün verdiği ~3 dk; yalnızca Goose ve Not Defteri penceresi):
    - **Onay penceresi çalıştı.** Goose, `load_skill`, `shell` ve iki uzantı yönetimi isteği için onay sordu ve cevabı bekledi. Cevapları ekranı izleyen kullanıcı verdi (`shell` için "her zaman izin ver"). ikiz bir sonraki açılışta `shell`'i yeniden "önce sor"a çeker.
    - **Not Defteri'ne yazma doğrulanamadı.** ikiz uzantısı Goose Desktop'ta açılamadı. Desktop önce MCP'nin yeni taslaktaki `server/discover` isteğini gönderiyor; ikiz'in kullandığı mcp 1.30 buna "geçersiz parametre" diyor ve Goose uzantıyı bırakıyor. Model ekran araçlarını bulamayınca Not Defteri'ni Goose'un `shell` aracıyla açtı; Not Defteri'ne bir şey yazılmadı.
    - Kayıtta asıl neden şu çıktı: uzantı 36 sn içinde `initialize`'a cevap vermedi, Goose da süreci kapattı. Vekil açılışta ajana bağlanmayı 6 kez (~35 sn) deniyor, bu sırada stdio'yu hiç açmıyordu. Model uzantıyı yeniden açınca ikinci açılış başarılı oldu.
    - Düzeltmeler:
      - Vekil stdio'yu hemen açıyor; ajanın araç listesini ilk `tools/list`'te kısa denemelerle alıyor. Ajan kapalıyken bile `initialize` 3 sn'de cevaplanıyor.
      - Tanımadığı istekleri (`server/discover`) "method not found" (-32601) ile cevaplıyor; kariyer sunucusunun mcp 2.3'ü de böyle yapıyor.
    - Sonra `goose acp` ile açılan oturumda ikiz ve kariyer uzantıları hatasız yüklendi.
  - İkinci masaüstü denemesi (02187f1):
    - ikiz uzantısı artık açıldı; "uzantı yüklenemedi" uyarısı gelmedi.
    - Ama ajanın araçları (`ekran_*`, `list_pcs`…) yoktu ve `ask_claude` "token yanlış" dedi. Not Defteri açılmadı, onay sorulacak bir çağrı da olmadı.
    - Neden: Goose Desktop oturum açarken uzantının `envs` alanını boşaltıyor (oturum kaydında `"envs": {}`; CLI ve ACP oturumlarında değerler duruyor). Vekil ikiz'in `config.json` yolunu alamadı, varsayılan 7777 ajanına boş tokenla gitti.
    - Düzeltme: ayarlar `--env KEY=VALUE` argümanı olarak da veriliyor; argümanlar korunuyor. Kariyer ve `cc-*` uzantıları `ikiz/mcp_env.py` başlatıcısıyla açılıyor.
    - Yalnızca argümanla (ortam değişkeni olmadan) vekil 42 aracı (`ekran_*` dahil) yükledi.
  - Üçüncü masaüstü denemesi (f214ac3):
    - **ikiz uzantısı ve ekran araçları yüklendi.** Model ikiz araçlarını çağırdı: `ekran_uygulama_ac` → `ekran_pencere_sec` → `ekran_goruntu` → `ekran_yaz` → `ekran_goruntu`.
    - **Onay penceresi çalıştı.** `ekran_uygulama_ac` için Goose "Ekran Uygulama Ac · uygulama: notepad" kartını gösterdi (Bir Kez İzin Ver / Her Zaman İzin Ver / Reddet). "Bir Kez" ile Not Defteri açıldı ve oturuma izin verildi. Sonraki tıklama/yazma araçları onaysız çalıştı (izinli uygulama).
    - **Not Defteri'ne yazma kısmen oldu.** `ekran_yaz` 41 karakterin hepsini gönderdi, ama Windows 11 Not Defteri bazılarını düşürdü. Çıkan metin "Merhaba,en iz GUI janı.Bu rr test." oldu. Model son ekran görüntüsünde farkı kendisi gördü ve bildirdi; Not Defteri kaydedilmeden kapatıldı.
    - Düzeltme:
      - yazma 4 ms yerine 20 ms aralıkla
      - Boşluk, Enter ve Tab gerçek tuş olarak
      - `ekran_yaz` yazdıktan sonra alanın metnini UI Automation ile okuyup `dogrulandi: true/false` döndürüyor; tutmazsa alandaki metni gösteriyor
  - Dördüncü deneme (502481e; yalnızca yazma; araçlar test ajanı üzerinden, modelsiz):
    - `ekran_uygulama_ac` → `ekran_pencere_sec` → iki `ekran_yaz`.
    - "Merhaba, ben ikiz GUI ajanı. Bu bir test." ve "Çalışkan öğretmen ılık süte şeker koydu: ĞÜŞİÖÇ ğüşıöç." birebir yazıldı (97 karakter).
    - İkisinde de `dogrulandi: true`.
    - Not Defteri kaydedilmeden kapatıldı.

## Kullanıcının yapacakları

1. **Uzak MCP'ler (OAuth):** Slack, Notion, Linear, GitHub, Figma… Claude'daki girişleri Goose'a taşınamaz. İstersen Goose'ta ekle:
   - **Uzantılar → Özel uzantı ekle**
   - tür: Streamable HTTP
   - adres: paneldeki listede (Claude eklentisinin `.mcp.json`'u)
   Goose ilk kullanımda tarayıcıda giriş ister. Eklediğin uzantılar ikiz'in güncellemelerinde silinmez.
2. **Sırlı yerel MCP'ler:** Claude'da düz metin anahtarla tanımlı bir sunucu atlanır. Aktarılmasını istersen:
   - Claude'da değeri `${ANAHTAR_ADI}` yap
   - anahtarı Windows ortam değişkeni olarak tanımla
   Ya da sunucuyu Goose'ta kendin ekle.
3. **Acil durdurma:** Ekran kontrolü çalışırken **Ctrl+Alt+End** her şeyi durdurur. Yeniden açmak için panel → LLM → **Aktarılanlar · ekran kontrolü** → **Devam**.
4. **Oyun listesi:** Ekranı kapatan başka oyunlar varsa her PC'nin `config.json`'unda `"ekran": {"engelli": ["deadlock.exe", "baska.exe"]}` yaz.
5. **E-posta / WhatsApp:** GUI ajanında yalnızca panelde "harness'ler" izni açıksa görünür (E-posta / WhatsApp sekmesi).
6. **Goose'un kendi güncellemesi:** Otomatik indirme kapalı (`GOOSE_DISABLE_AUTO_DOWNLOAD`). Sürüm ikiz'in `tools_manifest.json`'unda sabittir; "güncelleme var" uyarısını yok sayabilirsin.

## Büyük test (2026-11-25 19:00, PC1; canlı 045fc83 + claude/canli-6-testler)

| Özellik | Sonuç |
|---|---|
| Goose Desktop kurulumu (canlı panel) | ✅ PC2'den LAN ile kopyalandı, hash'ler tuttu |
| Açılış | ✅ Konsol penceresi yok. Pencere düzeltmeden sonra kendiliğinden öne geliyor (`front: true`). |
| Skill'ler / uzantılar | ✅ Eklenti skill'leri listede, Claude'a özel olanlar işaretli. İkiz ve Kariyer dahil 8 uzantı açık. |
| Hesap Makinesi'nde 17×23 → Not Defteri (GUI ajanı, Qwen3.6 görsel) | ✅ İki onay kartı ("Bir Kez İzin Ver"). Sonuç 391 ekran görüntüsünden okundu; Not Defteri'ne "17 x 23 = 391" yazıldı ve doğrulandı. |
| İki PC: list_pcs, PC2'de `hostname` | ✅ `run_command` onay kartıyla. PC2 cevabı: DESKTOP-RRBLVHN |
| Hafıza, kariyer | ✅ `hafiza_ara` çalıştı. `basvuru_hatirlatmalar` onay sorup boş liste döndü. |
| E-posta / WhatsApp "kurulmadı" | ✅ "E-posta kurulmamış", "WhatsApp bağlı değil" |
| E-posta okunduktan sonra komut | ✅ Kullanıcı onaylasa bile ikiz reddetti ("Komut engellendi") |
| Claude danışması | ✅ "İstanbul" |
| Codex danışması | ⚠ Yol çalışıyor ama Codex hesabının kullanım sınırı dolu ("You've hit your usage limit") |
| Kritik düğme (Not Defteri → Düzenle → Sil) | ✅ Düzeltmeden sonra `ekran_tikla` reddediyor. Düzenle ve Geri al tıklanıyor. |
| Acil durdurma | ✅ Panel düğmesi: yazma reddedildi. Gerçek Ctrl+Alt+End: canlı ajan durdu. Devam ile ikisi de açıldı. |
| İzinsiz uygulama | ✅ Claude penceresine Alt+F4 ve Hesap Makinesi'ne izinsiz tıklama reddedildi |
| Dosya gezgini | ⛔ Bilerek kapalı (adres çubuğu ve Win+R komut çalıştırır). Dosya işleri ikiz'in dosya araçlarıyla yapılıyor. |
| PC2 | ✅ Yalnızca ekran görüntüsü alındı |
| Kurulum ekranları (Gmail, WhatsApp, Telegram) | ✅ Doğru görünüyor. WhatsApp eşleştirmesi risk kabul edilmeden reddediliyor. |

Bu testte bulunup düzeltilenler (`claude/canli-6-testler`):
1. **Pencere öne gelmiyordu.** Goose penceresi ve `ekran_uygulama_ac`'ın açtığı uygulama arkada kalıyordu, çünkü yalnızca terminal pencereleri aranıyordu. Artık pencere sürecine göre bulunuyor.
2. **İzin fazla genişti (güvenlik).** Hesap Makinesi, Ayarlar gibi Mağaza uygulamaları `ApplicationFrameHost.exe` çerçevesinde çalışır; birine verilen izin hepsini kapsıyordu, Ayarlar dahil. Artık gerçek süreç bulunuyor (`calculatorapp.exe`, `systemsettings.exe`), çözülemeyen çerçeve yasak.
3. **Kritik düğme koruması menülerde çalışmıyordu.** Windows 11 Not Defteri'nin menüleri UI Automation'a yalnızca "PopupHost" olarak görünüyordu, bu yüzden "Sil" görülmüyordu. Artık noktanın altındaki en küçük öğe bulunuyor.
4. **Yeni açılan uygulamaya yazma bozuluyordu.** Uygulama hazır olmadan yazılan karakterler bozuk çıkıyordu ("Makinesi" → "iiiinesi"). Artık uygulamanın girdiye hazır olması (`WaitForInputIdle`) bekleniyor.

## Bilinen sınırlar

- Qwen3.6 35B-A3B ekran koordinatlarını her zaman isabetli seçemiyor. "Düzenle" menüsünü birkaç kez ıskaladı, düzeltmeye çalıştı. Büyük düğmelerde (Hesap Makinesi, Not Defteri metni) sorun yok. Küçük menü öğelerinde `ekran_tus` (Alt ile menü kısayolları) daha güvenilir.
- `ekran_pencere_sec` aynı uygulamanın birden çok penceresinde ilkini seçer. Not Defteri'nin gizli "PopupHost" penceresi de bunlardan biri olabilir; başlık vermek daha kesin sonuç verir.

- Goose Desktop, kullanıcının arayüzden eklediği stdio uzantılarının ortam değişkenlerini oturuma geçirmeyebilir (ikiz'inkiler argümanla verildiği için etkilenmez).
- Goose Desktop uzantıları açarken önce `server/discover` gönderiyor. ikiz'in vekili bunu "method not found" ile cevaplıyor. Başka bir Python MCP sunucusu (mcp 1.x) aynı sorunu yaşayabilir; o sunucunun mcp kütüphanesi 2.x'e güncellenmeli.

- Ekran kontrolü yalnızca ana ekranı görür. Yönetici olarak çalışan pencerelere Windows girdi göndermez (hata döner).
- Enter ya da Ctrl+Enter ile gönderen alanlar (sohbet kutuları, e-posta istemcileri) yalnızca odakta bir "Gönder" düğmesi varsa yakalanır. Bir metin alanında Enter'ın ne yapacağı bilinemez.
- Aynı masaüstünü başka bir ajan da kullanıyorsa (örneğin Claude'un Windows ekran kontrolü) iki ajan birbirinin odağını çalar. Aynı anda tek ajan kullan.
- Goose ilk açılışta `goose://` bağlantı protokolünü kullanıcı kaydına yazar (HKCU). Bu Goose'un kendi davranışı.
- `smart_approve`, `permission.yaml`'da olmayan araçlar için (Claude Code'dan gelen `cc-*` ve `kariyer`) modele "bu araç salt okuma mı" diye sorar. Emin olamazsa kullanıcıya sorar.

## Canlıya taşırken

- Yeni bağımlılık yok (ekran görüntüsü ve girdi ctypes + numpy ile; UI Automation Windows'un kendi PowerShell'iyle).
- Panel dosyaları değişti; `?v=` etiketleri artırıldı: `llm.js` v34, yeni `gui.js` v1 ve `gui.css` v1.
- Goose Desktop'u her PC'de panelden bir kez kur. Öbür PC'de kuruluysa LAN'dan kopyalanır.
