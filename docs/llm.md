# Yerel LLM bölümü

Panelin **LLM** sayfası evdeki PC'lerde llama.cpp ile yerel modelleri kurar, indirir, çalıştırır ve onlarla
sohbet ettirir. Üç sekmesi var: **Sohbet**, **Modeller**, **Kurulum**.

## Eskiden neden hiç model görünmüyordu?

- ikiz llama.cpp'yi yalnızca `C:\ikiz\tools\llama` içinde, modelleri de yalnızca `~/models` ve paylaşım
  klasöründe arıyordu. Oysa kurulum PC1'de `C:\llm` (motor `C:\llm\llama`, modeller `C:\llm\models`),
  PC2'de `E:\llm` altında. Config'teki `llama_dir` ve `model_dirs` de boştu.
- llama.cpp'nin yeni sürümlerinde `rpc-server.exe` dosyasının adı `ggml-rpc-server.exe` oldu; eski kod onu da
  bulamıyordu.

Şimdi ikiz her sürücüde `<sürücü>:\llm` klasörünü kendisi buluyor. Ayarlı preset'ler (`C:\llm\models.ini`)
kataloğa taşındı.

## Kullanım

**Kurulum:** Her PC için motor sürümü, klasörler, boş disk alanı, model sunucusu ve GPU paylaşımı burada
görünür. Kurulumu olmayan bir PC'de (ör. ileride LAPTOP) **Tek tuşla kur** düğmesi şunları yapar:
`<en boş sürücü>:\llm` klasörünü hazırlar ve GitHub'daki resmi llama.cpp CUDA paketini kurar (sürücü R580 öncesiyse
CUDA 12 paketini, bozuk çıktı verdiği bilinen CUDA 13.2'yi de atlar). Var olan kurulum ezilmez; **Motoru
güncelle** yeni sürümü ayrı bir klasöre kurar. PC1 ile PC2'nin birlikte çalışabilmesi (RPC) için iki PC'de de aynı
llama.cpp sürümü olmalı. Bu yüzden tek tuş kurulum diğer PC'lerdeki sürümü (şu an b12032) kurar. Sürümler
farklıysa panel uyarır. Windows Akıllı Uygulama Denetimi açıksa ya da değerlendirme modundaysa, Kurulum sekmesi
bunu ve nasıl kapatılacağını gösterir: bu ayar llama.cpp'nin imzasız DLL'lerini engelleyebiliyor.

**Modeller:** Katalog `ikiz/llm_catalog.json` dosyasındadır: 20 model, 6'sı abliterated/heretic. Liste
15 Kasım'daki araştırma raporundan geliyor; boyutlar Hugging Face'ten doğrulandı. Her modelin yanında şunlar
yazar: hangi PC'de çalışacağı (PC1 tek / PC2 tek / PC1 + PC2), context aralığı, hız ve o PC'de indirilmiş olup
olmadığı. Hızlar ölçülmüşse 2 Kasım benchmark'ından gelir; ölçülmemişse "tahmini" diye işaretlidir. Modeller her
sürücüdeki `\llm\models` ve `\llm-*` klasörlerinde de aranır (ör. PC2'deki `B:\llm-models-dl`). Diskte bulunan
ama katalogda olmayan `.gguf` dosyaları "diskte bulundu" etiketiyle listelenir.
- **İndir:** Hugging Face'ten o profilin ana PC'sine (`<sürücü>:\llm\models`) indirir. Önce boyutu ve boş alanı
  sorar. 6 paralel parçayla iner; iptal edilirse kaldığı yerden devam eder.
- **Başlat:** Düşünme seviyesini ve context boyutunu seç, Başlat'a bas. Profil PC1+PC2 ise ikiz önce PC2'de
  GPU paylaşımını (`ggml-rpc-server`) açar, sonra PC1'de modeli başlatır. Model hazır olunca, üstteki
  "Başlat'a basınca sohbet … ile … PC'sinde açılsın" seçimine göre sohbet uygulaması yeni bir pencerede açılır
  (bkz. aşağıda "Sohbet uygulaması"). Panelin kendi sohbeti yedek seçenek olarak duruyor. Model durdurulunca
  PC2'deki paylaşım da kapanır. Her PC'de aynı anda tek model çalışır; GPU'sunu paylaşan bir PC kendi modelini
  çalıştıramaz.
- Düşünme seviyesi sunucu başlatılırken uygulanır, bu yüzden her uygulamada geçerlidir:
  - Qwen3.5/3.6/Gemma'da "Kapalı" → `--reasoning off`, diğer seviyeler → `--reasoning-budget 1024/4096/sınırsız`.
  - Qwen3.8 ve gpt-oss'ta → `--chat-template-kwargs {"reasoning_effort": …}`.
- **Sil:** Model dosyalarını o PC'den kalıcı olarak siler (onay ister).

**Sohbet uygulaması (harness):** Modeller sekmesinin üstünde "Başlat'a basınca sohbet [uygulama] ile [PC]
PC'sinde açılsın" seçicisi var. Son seçim hem tarayıcıda hem o PC'nin ayarında hatırlanır.

| Uygulama | Sürüm | Neden listede |
|---|---|---|
| opencode | 1.19.5 | Kullanıcı zaten kullanıyordu; düşünmeyi ayrı gösteriyor, MCP var, oturumları CLI'dan yönetilebiliyor. Kod işinde güçlü. |
| Goose | 1.57.0 | Kullanıcı zaten kullanıyordu; MCP eklentileri temel tasarımında, oturumları saklıyor. |
| pi | 1.5.2 | Hızlı ve minimal; düşünme seviyeleri, MCP (`mcp.json`) ve dosya olarak saklanan oturumlar var. Kabuk aracı için Git Bash kullanıyor (PC1 ve PC2'de var). |
| Hermes Agent | 0.19.0 | Kullanıcı istedi; genel asistan (hafıza, beceriler, MCP). Native Windows'ta çalıştı. `hermes-agent[mcp,cli]` ile kurulur; MCP eki olmadan `ask_claude` aracını göremiyor. 64k ve üstü context önerilir. |

Listeye alınmayanlar:
- Codex ve Gemini CLI: PC2'de kurulu, ama kendi bulut modellerine bağlılar.
- LM Studio ve Ollama: kendi motorları var; ikiz'in llama.cpp, RPC ve preset düzenine bağlanmıyorlar.

- **Hangi PC'de:** Uygulama seçilen PC'de açılır (varsayılan PC1). Model başka bir PC'de çalışıyorsa uygulama o
  PC'nin llama-server'ına bağlanır.
- **Kullanıcının kendi kurulumlarına dokunulmaz:** Bütün uygulamalar ikiz'in `tools\<id>` klasöründen çalışır.
  Ayarları ve oturumları `tools\<id>\home` altında durur; bunu ortam değişkenleri sağlar:
  - opencode: `XDG_*_HOME`
  - Goose: `GOOSE_PATH_ROOT`
  - pi: `PI_CODING_AGENT_DIR`
  - Hermes: `HERMES_HOME`

  Bu yüzden kullanıcının `C:\llm\apps` altındaki ve profilindeki ayarları değişmez. Uygulamalar `~\llm-sohbet`
  klasöründe açılır.
- **ikiz araçları:** Her uygulamaya `ikiz-claude` adlı bir MCP sunucusu eklenir (`ikiz/mcp_gui.py`, GUI ajanınınkiyle
  aynı, ama ekran araçları olmadan: `IKIZ_MCP_EKRAN=0`). Yerel model onunla iki PC'yi yönetir: `list_pcs`,
  `run_command` (pc=PC1/PC2), dosya okuma/yazma, işler, `ask_claude` / `ask_codex`, `hafiza_*`, panel
  izin veriyorsa `eposta_*` / `whatsapp_*`. `claude_run*` ve `local_llm_*` harness'lerde kapalıdır
  (`IKIZ_MCP_PROFIL=harness`): yerel model, üzerinde çalıştığı modeli durduramaz ve araç listesi kısalır. Hermes'te
  tarayıcı, ses, resim üretme, zamanlanmış görev ve Hermes'in kendi hafızası kapalıdır (ortak hafıza `hafiza_*`).
  opencode ve Goose CLI, `~/.claude/skills` altındaki yalnızca Claude uygulamasında çalışan skill'leri görmez:
  opencode'da `permission.skill = deny`, Goose'ta aynı adlı uyarı skill'i (GUI ajanıyla aynı kural). E-posta/WhatsApp okunduktan sonra 30 dk komut, dosya yazma, Claude/Codex
  ve hafızaya yazma reddedilir. (25 Kasım'a kadar uygulamalarda yalnızca `ask_claude` ve hafıza vardı.) Token komut
  satırında görünmez; config.json'dan okunur.
  Not: bu uygulamaların kabuk araçları olduğu için yerel model dosyaları okuyabilir. Testte, MCP'siz kurulan Hermes
  aracı bulamayınca config dosyasını okuyup uç noktayı kendisi çağırdı. Bu, ajan uygulamalarının doğası.
- **Oturumlar:** Sohbet sekmesinde "Sohbet uygulamalarındaki oturumlar" başlığı altında dört uygulamanın
  oturumları listelenir. Tıklamak oturumu çalışan modelle yeniden açar. ✕ ile silme:
  - opencode, pi ve Hermes'te doğrudan.
  - Goose onay istediği için küçük bir Goose penceresi açılır; silme orada Enter ile onaylanır.

## Araçlar: taşınabilir kurulum (tools klasörü)

llama.cpp, dört sohbet uygulaması ve ihtiyaç duydukları Node.js ile uv, ikiz klasörünün içindeki `tools\`
klasöründe yaşar. Bu klasör git'e girmez; repo'ya binary konmaz. Repo'da şunlar durur:
- `ikiz/tools_manifest.json`: sürümler ve indirme adresleri.
- `ikiz/tools_hashes.json`: dosyaların sha256 değerleri.
- `ikiz/locks/`: pi için `package-lock.json`, Hermes için hash'li `requirements` dosyası.

- **Kurulum sırası:** Kurulum sekmesindeki "Kur" ya da "Hepsini kur" düğmesi her araç için sırayla şunları dener:
  1. **Bu PC'deki kopya:** Yalnız sabit disklerde aranır (ör. `C:\llm\apps\opencode-cli`, `C:\llm\llama`).
     Dosyaları sabit hash'lerle tutarsa kopyalanır. Kaynağa dokunulmaz, sürüm öğrenmek için hiçbir şey çalıştırılmaz.
  2. **Ağdaki başka bir ikiz PC:** O PC'nin `tools\<id>` klasörü tek parça bir akışla çekilir.
  3. **Resmi kaynak:**
     - GitHub sürümleri ve nodejs.org: zip'in sha256'sı doğrulanır.
     - pi: `npm ci` lock dosyasıyla kurulur (paket bütünlüğü kontrol edilir).
     - Hermes: `uv pip install --require-hashes` ile kurulur.
- **Doğrulama ve değiştirme:**
  - Kaynak ne olursa olsun yeni kopya `tools_hashes.json` ile doğrulanır. llama.cpp'de CUDA 13.4 ve 12.4 paketlerinin
    ikisi de kabul edilir.
  - Eski kopya ancak yenisi yerine oturunca silinir.
  - Programı çalışan bir araç (açık bir sohbet penceresi, llama-server) güncellenmez.
- **Hermes:** Python ortamı olduğu için LAN'dan kopyalanmaz. Her PC'de PyPI'dan hash'li olarak kurulur.
- **Modeller:**
  - Önce LAN'a bakılır: başka bir PC'de varsa oradan kopyalanır (testte ~72 MB/s; Hugging Face'te ~1.1 MB/s).
  - Hugging Face indirmeleri katalogdaki commit'e (`rev`) sabitlenir.
  - Her iki yolda da dosyanın sha256'sı katalogla karşılaştırılır.
  - "Bu PC'nin modellerini LAN'dan getir" düğmesi, bu PC'de çalışacak profili olan ama burada eksik olan modelleri
    diğer PC'den çeker.
- **Format sonrası (PC2):**
  1. `kur.ps1` ile ikiz'i kur.
  2. Panelde LLM → Kurulum → PC2 → "Hepsini kur". Testte PC2'deki 7 aracın tamamı PC1'den ~2 dakikada geldi.
  3. "Bu PC'nin modellerini LAN'dan getir".
- **Disk:** PC1'de `tools` ~1.8 GB. PC2'ye LAN'dan gelen kopyada uv önbelleği yok, ~1.6 GB.

**Sohbet:** Soldaki liste tüm PC'lerdeki yerel LLM sohbetlerini gösterir; aranabilir, açılabilir ve ✕ ile
silinebilir. Cevaplar akışlı gelir. Düşünme metni cevaptan ayrı, katlanabilir bir bölümde görünür.
- **Düşünme:** Kapalı / Düşük (~1k token) / Orta (~4k) / Yüksek (sınırsız). Her model kendi mekanizmasıyla
  ayarlanır:
  - Qwen3.5/3.6 ve Gemma 4: `enable_thinking`.
  - Qwen3.8: Düşük / Orta / Yüksek → `reasoning_effort` low / medium / xhigh. Kapalı → `enable_thinking: false`
    (şablon `none` değerini kabul etmiyor).
  - gpt-oss: `reasoning_effort` low/medium/high; düşünme kapatılamaz.

  Düşünme açıkken ve kapalıyken modelin önerdiği farklı sampling ayarları kullanılır. Bütçe dolunca ikiz llama-server'a "düşünmeyi bitir" der (`reasoning_control`). Bütçeyi
  **Ayarlar** bölümünden token olarak da verebilirsin.
- **Context:** Çalışan modelin context'i seçilebilir; değiştirince model o boyutla yeniden başlar. Alttaki
  sayaç ne kadarının dolduğunu gösterir.
- **Ayarlar:** Sistem mesajı, sıcaklık, en çok token, düşünme bütçesi. Sohbetle birlikte kaydedilir.
- Sohbetler, paneli sunan PC'nin ikiz klasöründe (`llm-chats\<id>.json`) saklanır. Bir sohbet
  başka bir PC'de çalışan modelle de sürdürülebilir.

## Altyapı notu

Altyapı llama.cpp. Ollama'da PC'ler arası RPC ve MoE/MTP ayarları yok. ikiz, router modu
(`--models-preset`) yerine her başlatmada tek bir llama-server açıyor ve preset ayarlarını katalogdan komut
satırına çeviriyor. Bunun nedenleri:
- context her başlatmada seçilebiliyor;
- PC2'deki GPU paylaşımı, model başlarken açılıp model durunca kapanıyor;
- durum ve kayıtlar model başına görülebiliyor.

`C:\llm\models.ini` ve `llm-baslat.ps1` olduğu gibi duruyor.

## Görsel (resim) desteği

Kataloğun 25 modeli resim görebilir:
- Qwen3.6, Qwen3.8, Qwen3.5 (9B, 122B);
- Gemma 4 (E4B, 12B, 26B-A4B, 31B);
- Mistral Small 4, Muse Glimmer;
- Inkling 2 Mini ve sansürsüz/abliterated türevleri.

Bu modeller "görsel" etiketini taşır; Modeller'de "Görsel" filtresiyle bulunur. Görmeyenler: gpt-oss, Qwen3-Coder,
Qwen3-30B-Instruct, Qwen3-Next, Nex.

- **Görsel dosyası (mmproj):**
  - Her modelin kendi resmi Hugging Face reposundaki vision projector'ı, katalogda modelin revizyonuna sabit ve
    sha256'lı olarak durur (`"vision"`).
  - İsteğe bağlıdır: model onsuz da "indirilmiş" sayılır, yalnızca resim göremez.
  - Model indirilirken birlikte iner. Zaten indirilmiş modellerde "Görsel dosyasını indir" düğmesi çıkar
    (0.2–2 GB).
  - Farklı repolarda aynı adı taşıyan dosyalar (`mmproj-F16.gguf`) karışmasın diye her biri kendi adıyla saklanır
    (ör. `Qwen3.6-35B-A3B-MTP-mmproj-F16.gguf`).
- **Başlatma:**
  - Dosya varsa llama-server `--mmproj` ile açılır.
  - PC2 profillerinde ve PC1+PC2 bölünmüş profillerde GPU zaten dolu olduğu için resimler CPU'da kodlanır
    (`--no-mmproj-offload`).
  - Hem b12032 hem llama-inkling b12617 destekliyor. PC1'de denendi: Qwen3.6 ve Inkling 2 Mini.
- **Sohbet:**
  - 🖼 düğmesi, yapıştırma ya da sohbete sürükle-bırak ile mesaja en çok 6 resim eklenir.
  - Panel resmi göndermeden önce küçültür (uzun kenar 1536 px, JPEG).
  - Resimler sohbetin yanında dosya olarak saklanır (`llm-chats/<sohbet>/<mesaj>-<n>.jpg`); sohbet ya da mesaj
    silinince onlar da silinir.
  - Görmeyen bir modele resmin yalnızca adı söylenir. Görsel dosyası olmadan başlatılmış bir model resim içeren
    isteğe hata verirse, sohbette ne yapılacağı yazar.
  - Başka yerden gelen resimler (Friday, e-posta ekleri) aynı arayüzü kullanabilir:
    `llm_chat.send(..., images=[{"name", "data": "data:image/...;base64,..."}])`.
- **Harness'ler:**
  - opencode'a `attachment: true` ve `modalities.input: ["text","image"]`, pi'ye `input: ["text","image"]`, Hermes'e
    `model.supports_vision: true` yazılır.
  - Goose'un bu ayarı yok; resimleri modele kendi gönderir.
- **Mesajlaşma geçidi:** Hermes config'ine `supports_vision` yazılır. Telegram/WhatsApp'tan gelen fotoğraf modele
  piksel olarak gider. Hermes'in yerel API sunucusuyla denendi; gerçek Telegram/WhatsApp ile denenmedi.
- **KV önbelleği:** Resim içeren konuşmalar diske kaydedilmez ve diskten yüklenmez. Metin hazırlama resim
  embedding'lerini yeniden kuramaz, dosya da pikselleri taşırdı. Bu konuşmalar llama-server'ın kendi bellek içi
  önbelleğiyle çalışır.

Öneri:
- PC1: Qwen3.6 35B-A3B (hızlı, iyi görüyor; görsel dosyası 0.9 GB).
- PC2: Gemma 4 12B (görsel dosyası 0.18 GB) ya da Inkling 2 Mini IQ4_NL (0.64 GB; RAM notuna bak).

## Sohbet önbelleği (KV, diskte)

### PC2 / Inkling: OpenCode ilk istek doğrulaması

- 32k veya tercihen 64k context ile başlayın; iki denemede aynı model, context, thinking seviyesi, çalışma klasörü ve araçları kullanın. PC2'de RAM sayfalaması olmadığını kontrol edin.
- OpenCode'un baseURL adresi ikiz proxy'sini içermeli: `http://PC2:7777/llm/opencode@PC1/v1` (PC adları ve portlar gerçek kuruluma göre değişir). API anahtarını paylaşmayın.
- Modeli ikiz üzerinden, sohbet önbelleği açıkken başlatın. İlk istek gerçek bir soğuk prefill olabilir. 28k token / 20 t/s yaklaşık 23 dakika; bu maliyet önceden hazırlanmış cache yoksa kaçınılmazdır.
- İlk cevaptan sonra, aynı çalışma klasöründe yeni OpenCode oturumu açın; farklı, kısa bir ilk mesaj gönderin. Ardından modeli aynı parametrelerle yeniden başlatıp tekrarlayın.
- LLM → İstekler ve `/api/llm/live` çıktısında `phase=cache_prepare` ve son isteğin `kv_state`, `kv_tokens`, `kv_prefill_ms`, `kv_restore_ms`, `prompt_n`, `cache_n` alanlarını inceleyin. `prefix_built` diske yazılmış yeni prefix, `prefix_warm` yalnızca hazırlanmış prefix, `prefix` diskten geri yüklenmiş ortak prefix anlamına gelir. Son iki alanın gerçek cache kullanımını doğrulaması gerekir; bir restore tek başına token reuse kanıtı değildir.
- Uzun prefix hesaplamasında 900 saniyelik sabit sınır yerine prompt boyutuna göre 30 dakika–24 saat arasında HTTP read timeout kullanılır. Timeout oluşursa aynı isteği otomatik tekrar göndermez; 504 döner. Tek slot meşgulse bekleme sınırı sonunda 503 döner.
- Aynı prefix tekrar kullanılmıyorsa gerçek sistem mesajları, tool şemaları ve template alanlarının değişip değişmediğini inceleyin. Tarih, çalışma dizini, hafıza gibi değişiklikleri sessizce silmek veya yeniden sıralamak bu düzeltmenin kapsamı değildir.
- Test: `python -m unittest tests.test_kv_cache tests.test_slow_prefix`. GPU olmadan regresyon kontrolleri. PC2 üzerinde canlı test ayrıca gerekir.



Bir sohbete geri dönünce ya da model yeniden başlatılınca uzun sohbet baştan okunmasın diye her sohbetin KV
cache'i modelin çalıştığı PC'de diske kaydedilir (`kv_cache.py`, klasör `kv-cache\`).

- llama-server `--slot-save-path` ile açılır. Bu ayar "açık"tan sonraki ilk model başlatmada devreye girer.
- **Hangi sohbet:** Panel sohbetleri kendi kimliğiyle gelir. Harness'ler (opencode, Goose, pi, Hermes) ikiz'in
  proxy'sinden geçtiği için onlar da önbellekten yararlanır; sohbetleri sistem mesajı, araçlar ve ilk kullanıcı
  mesajıyla tanınır.
- **Harness başlangıcı (`p-` dosyaları):** Bir harness'in sistem mesajı ve araç listesi her yeni oturumda aynıdır
  (opencode ~28k, Goose ~24k, Hermes ~34k token). Bu baş kısım ayrıca kaydedilir. Aynı harness'te yeni bir oturum
  açılınca, slot başka bir şeyle dolu olsa bile, baş kısım diskten yüklenir ve yalnızca yeni mesaj okunur. İlk
  kayıt, sohbetin kendisi kaydedildikten sonra boşta yapılır ve ek okuma gerektirmez. Ölçüm aşağıda.
- **Hazırlama:** Her cevaptan sonra slot, bir sonraki isteğin başı olacak şekilde hazırlanır (sohbet şablonu
  cevapla birlikte yeniden uygulanır, düşünme kısmı çıkar). Böylece takip mesajında yalnızca yeni mesaj okunur;
  Qwen3.6 gibi geri sarılamayan katmanları olan modellerde de bu böyle.
- **Kaydetme:** Yazma modeli birkaç saniye meşgul eder (32k token'lık Qwen3.6 sohbeti ~1.5 GB, ~7 sn). Bu yüzden
  her cevaptan hemen sonra değil şu durumlarda yazılır:
  - 30 sn yeni istek gelmezse;
  - model durdurulmadan önce;
  - başka bir sohbete geçilirken, bırakılan sohbetin diskte kopyası yoksa ya da çok gerideyse. Cevaptan hemen
    sonra sohbet değiştirmek bu yüzden bir kez birkaç saniye bekletebilir.

  Eski bir kopya da işe yarar: ortak baş kısım yüklenir, yalnızca geri kalanı okunur.
- **Geri yükleme:**
  - llama-server son kullanılan sohbetleri RAM'de de tutar (`--cache-ram`). Bu model sürecinin gördüğü bir sohbete
    geçince RAM'dekiyle devam edilir; bu diskten hızlıdır.
  - Diskten yükleme, modelin yeniden başlatılmasından sonra yapılır. RAM önbelleği kapalı profillerde
    (`cache-ram 0`, ör. PC2'nin Inkling profilleri) her sohbet değişiminde yapılır.
- **Uyumsuzluk kilidi:** Her dosya şu bilgilerle eşleştirilir:
  - model kimliği ve dosyası (ad, boyut, katalog sha256), quant ve LoRA;
  - context boyutu;
  - KV türleri ve KV'yi etkileyen diğer bayraklar;
  - llama.cpp sürümü.

  Biri uymazsa dosya silinir, sohbet baştan okunur ve mesajın altında "önbellek uyumsuz, baştan okundu" yazar.
- **Yer:**
  - Toplam en fazla 20 GB (değiştirilebilir) ve diskte en az 10 GB boş yer kalır; en eski kullanılanlar silinir.
  - Sohbet silinince önbelleği de silinir.
  - Panel: **LLM → İstekler**, "Sohbet önbelleği" satırı (boyut, sınır, aç/kapat, temizle).

Ölçüm (PC1, Qwen3.6 35B-A3B, 64k, ~32k token'lık sohbet, ilk token süresi):

| Durum | Önbelleksiz | Önbellekle |
|---|---|---|
| İlk okuma | 12.4–18.9 sn | aynı |
| Aynı sohbette takip mesajı | ~0.3 sn | ~0.2–0.3 sn (yalnızca yeni ~20 token okunur) |
| Başka sohbete geçip dönmek | ~0.3 sn (llama-server RAM önbelleği) | aynı |
| Model yeniden başlatıldıktan sonra | 12.4 sn (baştan okuma) | 2.0–3.8 sn (yükleme 1.4–2 sn); bir kez 9.5 sn |
| Harness, 53k token, model yeniden başlatıldıktan sonra | 28–64 sn | 2.9–6.8 sn (yükleme 2.2–5.9 sn) |

PC2'de (gemma-4-e4b, yalnız CPU, 8k context, `cache-ram 0`, ~5.9k token'lık sohbet):

| Durum | İlk token |
|---|---|
| İlk okuma | 119.6 sn (~51 t/s) |
| Aynı sohbette takip mesajı | 1.9 sn |
| Başka sohbete geçip dönmek (diskten, yükleme 0.19 sn) | 1.6 sn |

Bu sohbetin kayıt dosyası 254 MB, yazılması 0.15 sn sürdü. Model yeniden başlatıldıktan sonraki ölçüm PC2'de
yapılamadı: oyun lane'leri RAM'i doldurdu ve bekçi 6 GB'ta testi durdurdu. Aynı diskten yükleme yolu PC1'de yeniden
başlatma sonrasında ölçüldü.

Inkling 2 Mini (llama-inkling b12617) ilk denemede kazanç göstermedi. PC2'de, 128k, ~13k token'lık sohbette:
- ilk okuma 623 sn sürdü;
- diskten yükleme 0.25 sn (model yeniden başlatıldıktan sonra 2.8 sn) çalıştı, ama ilk token yine ~623 sn'de geldi;
- takip mesajı 1229 sn sürdü.

Sebep önbellek değildi. Panel düşünme seviyesini iki yerden gönderiyordu: `chat_template_kwargs.reasoning_effort` ve
üst düzey `reasoning_effort` ("none"). llama-inkling üst düzey alanı kendi yorumluyor ve sistem mesajını "Thinking effort
level: 0.9" yapıyor. Hazırlama yalnızca kwargs ile "0" yazıyordu. İki prompt 58. karakterde ayrıldı; hazırlama da
sonraki mesaj da her şeyi baştan okudu. Aynı hata yüzünden panelde "düşünme kapalı" Inkling'de aslında 0.9 seviyesinde
düşünüyordu.

Düzeltme:
- Hazırlama, özgün isteğin istemi etkileyen bütün alanlarıyla şablonu uygular.
- Inkling'in katalog düşünme ayarı `"top_level": false`: seviye yalnızca kwargs ile gider.

`--swa-full` gerekmedi: llama-inkling öneki zaten yeniden kullanıyor (1500 token'lık cevaptan sonra bile takip mesajı
16 token okudu).

Düzeltmeden sonra PC1'de PC2 profiliyle (uzmanlar CPU'da, ubatch 16, q4_0, `cache-ram 0`, 128k), ~4.2k token'lık
sohbet:

| Durum | İlk token |
|---|---|
| İlk okuma | 73 sn (57 t/s) |
| Takip mesajı | 0.6 sn (yalnızca yeni ~12–20 token) |
| Sohbet değişimi sonrası diskten dönmek (yükleme 0.2 sn) | 1.05 sn |
| Model yeniden başlatıldıktan sonra (yükleme 0.27 sn) | 1.3 sn |
| Farklı context (64k) ile açınca | "önbellek uyumsuz", dosya silindi, baştan okudu (73.6 sn) |
| Önbellek boyutu | ~0.55 GB (4.2k token, kayıt noktalarıyla) |

PC2'de doğrulama (25 Kasım; Inkling IQ4_NL, 32k, uzmanlar CPU'da, `cache-ram 0`, ~9.4k token'lık sohbet, düşünme
"kapalı"):

| Durum | İlk token |
|---|---|
| İlk okuma | 476 sn (19.7 t/s) |
| Takip mesajı | 2.3 sn (hazırlama yalnızca 13 token okudu) |
| Başka sohbete geçiş (önce bu sohbet diske yazıldı) | 6.8 sn |
| Model yeniden başlatıldıktan sonra (diskten 9.4k token, yükleme 5.7 sn) | 13.5 sn |
| Ondan sonraki takip mesajı | 3.9 sn |
| Önbellek boyutu | 9.4k token 472 MB; 2k token 310 MB |

- **Düşünme seviyesi:** "kapalı" artık gerçekten en düşük seviyede ("Thinking effort level: 0"). Düzeltmeden önce
  aynı türden bir soruda ~1200 token düşünüyordu, şimdi 200–800 karakter. Inkling düşünmeyi tamamen kapatamıyor.
- **Seviye değiştirmek:** Sohbetin ortasında düşünme seviyesini değiştirmek sistem mesajının başını değiştirir.
  Konuşma o yüzden bir kez baştan okunur (2k token'lık sohbette 145 sn).
- **RAM:** En düşük boş RAM 2.2 GB oldu; diske yazma olmadı. 128k context, ~18 GB boş RAM'le sığmadı (boş RAM
  1.2 GB'a indi).
- **Öneri:** PC2'de Inkling için 32–64k context kullanılsın.

Önbelleği yeniden kullanamayan bir model için koruma duruyor:
- katalogda `"kv_cache": false` olan model `--slot-save-path` almaz;
- hazırlama isteği sohbetin tamamını baştan okursa (en az 2000 token), o model süreci için hazırlama ve kaydetme
  kendiliğinden kapanır ve panelde bir uyarı çıkar.

Yavaş PC'lerde kazanç çok daha büyük olur. PC2'de Inkling ~20 t/s prompt okur; 32k token baştan ~27 dakika
sürerken önbellekten birkaç saniyede yüklenir. Bu PC2'de ölçülmedi.

## Test edilenler (2026-11-15, ayrı test örnekleriyle)

| Ne | Sonuç |
|---|---|
| Qwen3.6 35B-A3B, PC1 tek, 64k | 21 sn'de yüklendi, sohbet ~130 t/s; Düşük, Kapalı ve bütçe kesme (40 token) çalıştı |
| Qwen3.8 27B, PC1 + PC2 (RPC), 32k | PC2 paylaşımı kendiliğinden açıldı, 34 sn'de yüklendi, ~22.7 t/s; durdurunca PC2 paylaşımı kapandı |
| Qwen3.8 27B, PC1 + PC2 (RPC), **256k** (KV q4_0, `--fit`, `ctx-checkpoints 4`) | 28 sn'de yüklendi; kısa sohbette ~9–11 t/s. 192.811 token'lık prompt'ta iğne testi geçti: prompt işleme 271 t/s (~12 dk), üretim 7.35 t/s. KV q8_0 ile ~6 t/s'de kaldığı için q4_0 seçildi |
| İnceleme düzeltmeleri (15 Kasım) | Geçersiz context RPC açmadan reddedildi. llama-server öldürülünce PC2'deki paylaşım kendiliğinden kapandı. Anahtarsız istek 401 aldı. Akış sürerken yapılan yeniden adlandırma ve cevap birlikte kaydedildi. pi `npm ci` + lock ile, Hermes `--require-hashes` ile kuruldu. PC2'de 7 araç hash doğrulamalı akışla 161 sn'de geldi; llama.cpp CUDA 12.4 olarak doğrulandı |
| Qwen3.6 35B-A3B, PC2 tek, 32k (dosya `B:\llm-models-dl`) | 63 sn'de yüklendi, ~25.7 t/s; sohbet PC1'deki panelden yapıldı |
| Qwen3.8 27B, PC1 tek, 16k (`--fit`) | Düşük → kısa düşünme. Kapalı artık `enable_thinking: false` ile; ilk denemedeki `reasoning_effort=none` şablonda geçersiz çıktı |
| Durdur düğmesi | Yarım cevap "durduruldu" olarak kaydedildi |
| Geçmiş | Kaydetme, yeniden açma ve silme çalıştı |
| İndirici | 11 MB'lık bir HF parçası 6 paralel parçayla indirildi |

## Canlı sisteme taşıma

Ses köprüsü ile birlikte tek bir taşıma olarak yapılır; bütün adımlar, kararlar, geri dönüş ve LLM'e özgü notlar
(API anahtarı, 8080'deki `llm-baslat.ps1`, GPU paylaşımının LAN IP'ye bağlanması, Akıllı Uygulama Denetimi,
"Hepsini kur", test kalıntıları) `docs/canliya-tasima.md` dosyasında.

## Yerel modeller ve Claude birlikte

Claude çağrıları, paneli sunan PC'deki Claude Code ile yapılır (ikiz'in zaten bulduğu CLI). Her soru tek bir
`claude -p` çağrısıdır: araç yok, MCP yok, kalıcı oturum yok, kısa bir sistem mesajı var. Her çağrı kullanıcının
Claude kotasından harcar. Panel her Claude mesajının yanında tahmini API fiyatını gösterir; abonelik çağrı başına
ücretlendirilmez. Panelde Claude modeli seçilebilir (varsayılan Sonnet; deneme için Haiku ucuzdur).

**(a) Claude yerel modele iş verir (MCP araçları).** ikiz MCP sunucusunda dört yeni araç var:
- `local_llm_status`: Hangi PC'de hangi model çalışıyor, hangi indirilmiş modeller başlatılabilir.
- `local_llm_ask(prompt, model?, pc?, system?, thinking?, chat_id?, start_if_needed?, ...)`: Çalışan modele sorar,
  cevabı döndürür. `chat_id` ile konuşma sürer. Her alışveriş panelin LLM sohbet geçmişine "Claude → …" başlığıyla
  kaydedilir.
- `local_llm_start(model, profile?, ctx?)` ve `local_llm_stop(pc)`.

Model çalışmıyorsa `local_llm_ask` hata fırlatmaz. `ok: false` döner; yanında çalışanları, başlatılabilecekleri
ve ne yapılabileceğini yazar. Claude ya kullanıcıya sorar ya da `start_if_needed=true` ile modeli başlatır.
Araç açıklaması, kullanıcının kullandığı bir modeli sormadan durdurmamasını söyler. Bir PC'de zaten model
çalışıyorsa `local_llm_start` o PC'de yeni model başlatmaz. Headless ikiz sohbetlerinin PC sınırlarına ve
"modellere kapalı" PC'lere uyulur.

**(b) Panel sohbetinde Claude'a danışma.** İki yol var:
- **Claude'a sor** düğmesi: Kutudaki metni (boşsa "sohbeti değerlendir") Claude'a sorar. Claude sohbetin tamamını
  görür ve cevabı sohbete "Claude" mesajı olarak eklenir. Yerel model sonraki mesajlarda bunu `[Claude]: …`
  olarak görür.
- **Ayarlar → Claude'a danışma: Model gerekince sorar:** Yerel modele `ask_claude` aracı verilir (llama.cpp
  araç çağrısı). Model emin olmadığında ya da kullanıcı istediğinde soruyu kendisi Claude'a gönderir ve cevabı
  kullanarak devam eder. Mesaj başına en çok 2 danışma yapılır. Danışmalar cevabın üstünde katlanabilir
  "Claude'a danıştı: …" kutularında görünür.

**(c) Claude ile tartışma.** Sohbet listesindeki **Claude ile tartışma** düğmesi bir form açar. Formda konu,
tur sayısı (1–10; bir tur = iki tarafın birer mesajı), kimin başlayacağı, Claude modeli ve isteğe bağlı roller
(ör. "kedileri savun") seçilir. Yerel modelin mesajları akışlı gelir, Claude'unkiler bütün halinde. **Durdur**
istenen an keser. Her mesaj tamamlanınca kaydedilir ve tartışma geçmişte normal bir sohbet olarak durur.

**(d) Claude yerine Codex.** Sohbet ayarlarındaki **Danışılan** seçimi (Claude / Codex) (a)–(c)'nin hepsini
Codex'e çevirir: düğme "Codex'e sor" olur, model `ask_codex` aracını alır, tartışma Codex'le yapılır; mesajlar
`[Codex]: …` olarak görünür. Harness'ler (opencode, Goose, pi, Hermes) MCP'de `ask_codex` aracını da görür.
Codex, ikiz'in araç kutusundaki Codex CLI ile (`@openai/codex` 0.172.0, `tools/codex`, `locks/codex` kilidiyle
`npm ci`) `codex exec --sandbox read-only --ephemeral` olarak çalışır: dosya yazamaz, oturum kaydetmez; soru
komut satırında değil stdin'den gider. Giriş Codex masaüstü uygulamasının `~/.codex` oturumunu kullanır; ikiz
`auth.json`'ı yalnızca var mı diye bakar, hiç okumaz. Giriş yoksa "Codex'e giriş yapılmamış" der; giriş
kullanıcıya bırakılır (`codex login`). `GET /api/llm/codex` durumu, `POST /api/llm/ask-codex` tek soruyu verir.
E-posta/WhatsApp okunmuş sohbetlerde `ask_codex`, `ask_claude` gibi onaysız çalışmaz.

| Test (15 Kasım, Qwen3.6 PC1, Claude Haiku) | Sonuç |
|---|---|
| Claude'a sor | Claude, yerel modelin "en uzun nehir Fırat" hatasını düzeltti; yerel model sonraki mesajda bunu kabul etti |
| Otomatik danışma | Model `ask_claude` aracını çağırdı, Claude'un cevabıyla yanıt verdi |
| Tartışma (1 tur, roller verilerek) | İki mesaj akışlı geldi ve kaydedildi; 2 turluk denemede Durdur çalıştı |
| MCP `local_llm_status` / `local_llm_ask` | Cevap geldi, `chat_id` ile ikinci soru önceki cevabı hatırladı; model yokken `ok:false` ve başlatılabilecek liste döndü |
| MCP `start_if_needed` + `local_llm_stop` | Kapalı model 28 sn'de başlatılıp cevap alındı, sonra durduruldu |

| opencode (Başlat → PC1'de pencere) | Model hazır olunca "OpenCode" penceresi açıldı; `opencode run` ile yerel model `ask_claude` aracını çağırıp Claude'un cevabını yazdı |
| Goose (Başlat → PC1'de pencere) | Pencere açıldı; `goose run` ile yerel model `ask_claude` üzerinden Claude'a sordu |
| Düşünme seviyesi sunucuda | "Kapalı" ile `--reasoning off`, "Düşük" ile `--reasoning-budget 1024` eklendi; sunucu sorunsuz açıldı |
| Uygulama oturumları | ikiz'den açılanlar listelendi, opencode oturumu panelden silindi; kullanıcının kendi opencode oturumu silinmeye çalışılınca reddedildi |

Bu turdaki tüm Claude testlerinin toplamı ~$0.002 (tahmini API fiyatı).
