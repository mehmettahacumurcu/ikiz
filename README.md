# ikiz

İki, üç veya daha fazla Windows PC'yi tek panelden izleyip yönetmek için küçük bir ajan + web paneli.

Her PC'de bir ajan çalışır (`python -m ikiz`, port 7777). Panel herhangi bir ajandan açılır ve tüm PC'lere aynı anda bağlanır. Bir PC'de paneli her zaman `http://localhost:7777` ile aç. Telefondan açmak için gereken `http://<ip>:7777` adresi modem IP dağıttıkça değişebilir; güncel adres her zaman panelde Kurulum sayfasında yazar. Kalıcı çözüm istersen modemde bu PC için DHCP rezervasyonu (sabit IP) tanımla; zorunlu değildir.

| Bölüm | Ne yapar |
|---|---|
| Genel bakış | CPU, RAM, GPU (kullanım, VRAM, sıcaklık, güç), diskler, ağ, en çok CPU kullanan işlemler |
| Projeler | Tüm PC'lerdeki projeler (klasörler) ve Claude sohbetleri; bir sohbeti seçip kaydını görür, o PC'de devam ettirirsin |
| Claude | Her PC'deki canlı Claude Code oturumları (çalışıyor/bekliyor, klasör, son cevap, claude.ai bağlantısı), son oturumlar, modellerin PC'yi kullanma izni ve MCP kaydı |
| Dosyalar | Yan yana iki PC; sürükle-bırak ile yükle, satırı diğer panele sürükleyerek PC'ler arası gönder |
| Terminal | Seçilen PC'de PowerShell komutu |
| Klavye / Mouse | Deskflow durumu, başlat/durdur |
| Ses | Bir PC'de çalan sesi (WASAPI loopback) başka bir PC'nin hoparlöründen çal |
| LLM | llama.cpp kur, `rpc-server` ile GPU'yu paylaş, `llama-server` ile modeli birden çok GPU'ya bölerek çalıştır, hızlı test |
| Friday | Sesli asistan: "Friday" de, komutun yerel modele gitsin, ikiz araçlarıyla iş yapsın, istersen sesli cevap versin (STT/TTS hangi PC'de çalışacak seçilir). Ayrıntı: [docs/friday.md](docs/friday.md) |
| Bildirimler | Claude işi bitince, GPU ısınınca, disk dolunca, PC bağlantısı kopunca |

## Projeler

Projeler görünümü, tüm çevrimiçi PC'lerdeki Claude projelerini (her projenin kendi klasörü ve sohbetleri) en yeni üstte olacak şekilde birleştirir. Bir proje seçince sohbetleri listelenir; bir sohbeti seçince kaydı görünür ve altındaki kutudan o PC'de, o projenin klasöründe aynı sohbete devam edebilirsin (`claude -p --resume`). "Yeni sohbet" ile sıfırdan başlatılır. Klasörsüz (scratch) sohbetler PC başına tek kayıtta toplanır.

Aynı sohbet birden çok PC'de görünürse (örneğin bir PC'nin sohbetleri diğerine kopyalanmışsa) listede bir kez, projenin klasörünün bulunduğu PC'de gösterilir; klasör hiçbirinde yoksa bir kez "klasör yok" olarak görünür ve çalıştırılamaz.

### Sohbet başına PC seçimi

Her sohbetin altında "Kullanabileceği PC'ler" satırı vardır: o sohbetteki Claude'un ikiz araçlarıyla hangi PC'lere dokunabileceğini seçersin (ör. yalnızca PC2 ve LAPTOP, ya da "Hepsi"; "Hepsi" sonradan eklenen PC'leri de kapsar). Sohbetin çalıştığı PC her zaman kullanılabilir. Proje başlığındaki "Yeni sohbetlerin PC'leri" satırı projenin varsayılanıdır; yeni sohbet onunla başlar, hiçbir şey kaydedilmemişse varsayılan "Hepsi"dir. Seçim, projenin bulunduğu PC'de `config.json`'un yanındaki `chat_pcs.json` dosyasında tutulur (git'e ve kurulum zip'ine girmez), yani her panel ve her model aynı seçimi görür; API: `GET/POST /api/claude/pcs`, `POST /api/claude/run` içinde `pcs`. "Ajan erişimi" anahtarı yine önce gelir: modellere kapalı bir PC seçili olsa da kullanılamaz (seçicide üstü çizili görünür).

Sohbet ayarları: sohbet ekranının altındaki özet satırına (ör. "Fable 5.2 · Yüksek · Otomatik · Tüm PC'ler · Hafif") basınca ayar kutusu açılır: **Model ve düşünme** (model, akıl yürütme, hızlı mod, çıktı stili), **İzinler ve PC'ler** (izin modu, PC seçimi), **Gelişmiş** (hafif mod, tur sınırı, bütçe sınırı, ek klasörler, özel talimat; yeni sohbette git projesiyse çalışma ağacı) ve **Sohbet** (adı kaydet, kopyasını oluştur, arşivle, proje varsayılanlarına dön). Bir ayar varsayılan değilse yanında nereden geldiği yazar ("bu sohbet" / "proje varsayılanı"). Proje başlığındaki "Yeni sohbetlerin varsayılanı" düğmesi aynı kutuyu proje için açar. Sıra: sohbetin kaydı → projenin varsayılanı → PC'nin/CLI'nin varsayılanı. Her PC yalnızca kendi Claude Code sürümünün yapabildiğini gösterir (`GET /api/claude/cli` → `features`, `models`, `styles`, `fast`).

Model adları: her PC, takma adların (opus, sonnet, haiku, fable, opusplan) o PC'de hangi modele gittiğini kotadan harcamadan öğrenir: `claude -p "/context"` yerel bir komuttur (API çağrısı yok, ücret 0); init olayı çözülen modeli, cevabı bağlam penceresini söyler. CLI sürümü başına bir kez, arka planda, görünmez süreçlerle yapılır (varsayılan model ~/.claude/settings.json değişince ya da 6 saatte bir yeniden); gerçek çalışmalar da eşlemeyi öğretir. Sonuç `chat_pcs.json` → `models` altında. Seçicide "Fable 5.2 · claude-fable-5-2" gibi görünür; doğrulanmamış takma ad "bu PC'de henüz doğrulanmadı" diye işaretlenir. "Bu PC'de daha önce kullanılanlar" grubu, Claude uygulamasının bu PC'deki oturum kayıtlarında ve ikiz çalışmalarında görülen eski modellerdir (erişim garanti değil). `[1m]` türevleri yalnızca farklı bir model ya da pencereye gidiyorsa listelenir (2.1.321'de hepsi zaten 1M).

Neyin nasıl geçtiği: hızlı mod ve çıktı stili `--settings` ile (`fastMode`, `outputStyle`), hafif mod `--strict-mcp-config --setting-sources project,local` (kişisel ayarlar, eklentiler ve ek MCP sunucuları yüklenmez; ikiz `--mcp-config` ile bağlı kalır), ek klasörler `--add-dir`, özel talimat ikiz'in kendi notunun ardına `--append-system-prompt` ile, tur sınırı `--max-turns`, bütçe `--max-budget-usd`, çalışma ağacı `--worktree`. ikiz `--system-prompt-snapshot off` da verir: yoksa CLI eklenen sistem metnini sohbetin ilk isteğinde dondurur ve sonradan değişen PC listesi/talimat uygulanmaz. Sınıra takılan iş hata değil "sınırda durdu" olarak biter. Ad verme Claude Code'un kendi `/rename` komutuyla (dökümdeki `custom-title`; panel ve Claude Code'un `/resume` listesi gösterir, Claude uygulamasının kenar çubuğu kendi kaydını kullanır), kopya `--fork-session` ile yapılır; ikisi de yerel komuttur, bir şey göndermez. Arşiv yalnızca ikiz panelindeki listeyi etkiler. API: `GET/POST /api/claude/settings` (`model`, `effort`, `mode`, `fast`, `style`, `light`, `dirs`, `instructions`, `max_turns`, `budget`, `worktree`; `""` = varsayılan; `reset: [...]` sohbetin kaydını siler), `POST /api/claude/run` içinde aynı alanlar, `POST /api/claude/rename {session_id, title}`, `POST /api/claude/fork {session_id, title?}`, `POST /api/claude/archive {session_id, archived}`; `claude_run` MCP aracı `model`/`effort`/`max_turns`/`max_budget_usd` alır. Model listesi `config.json` → `"claude": {"models": [...]}` ile değiştirilebilir.

Alt ajan sohbetleri ve gizli projeler: bir model `claude_run` ile başlattığı sohbetler ("lane"lar) proje listesinde asıl sohbetlerin arasına karışmaz; sohbet listesinin altında kapalı bir "Alt ajan sohbetleri (N)" bölümünde durur, proje kartında "8 sohbet · 3 alt ajan" yazar. Karar sırası: kullanıcının elle verdiği (sohbet ayarları → Sohbet → "Alt ajan sohbeti"; `POST /api/claude/agent {session_id, agent: true|false|null}`), ikiz'in kendi kaydı (`chat_pcs.json`: sohbeti panel mi `origin: panel`, model mi `origin: model` başlattı, modelse hangi sohbetin çalıştırması `parent`), kayıt yoksa dökümden: başsız (`entrypoint: sdk-cli`), ilk `user` kaydında `origin` yok ve hiç başlık kaydı yok. `session-owner` kaydı ayırt etmez (her başsız sohbette vardır, yalnızca kendi kimliğini taşır). Sohbet adı: canlı ad, `custom-title`/`agent-name` (sondaki 400 KB'ta yoksa baştan), yoksa ilk gerçek isteminin ilk satırı; son istem yalnızca önizlemedir. `POST /api/claude/archive {cwd, archived}` (`session_id` olmadan) bir projeyi listeden gizler (hiçbir şey silinmez); proje sayfasındaki "Projeyi gizle" ile, liste altındaki "Gizlenen projeler (N)" ile geri alınır. Bağlam çubuğu sohbetin son ana-zincir cevabının kullandığı token'ı gösterir; "Bağlamı sıkıştır" sohbete `/compact` gönderir.

### Çalışırken mesaj, kuyruk, maliyet

Claude çalışırken de mesaj yazabilirsin. Claude Code 2.1.321 ve üstünde panel çalıştırmaları `--input-format stream-json --replay-user-messages` ile açılır (`GET /api/claude/cli` → `features.stream_input`; `config.json` → `claude.stream_input` true/false zorlar). Doğrulananlar (gerçek CLI, haiku): satır biçimi `{"type":"user","message":{"role":"user","content":"..."}}`; çalışırken yazılan mesaj aynı turun bir sonraki araç adımında okunur (tek `result`, `--replay-user-messages` okunduğunu geri yankılar); her tur bir `init` + bir `result` verir, süreç `result` sonrası canlı kalır; arka plan işleri turlar arasında yaşar, bitince CLI kendiliğinden yeni tur başlatır; stdin kapatılınca CLI arka plan işlerini bekleyip 0 koduyla çıkar (hiçbir şey öldürülmez); `control_request` `interrupt` yalnızca o adımı keser (`error_during_execution`), süreç ve arka plan işleri kalır. `--max-turns` bu kipte uygulanmadığı için tur/bütçe sınırı açıkken, `/komut` istemlerinde ve model (MCP) çalıştırmalarında eski tek seferlik kip kullanılır. ikiz tur bitince bekleyen arka plan işi yoksa stdin'i kendisi kapatır, işi varsa açık tutar (mesaj yazılabilsin).

`POST /api/claude/send` (`/run` ile aynı gövde + `queue_only`): sohbet boşsa başlatır (`outcome: started`); çalışan Claude mesaj alabiliyorsa ve ayarlar aynıysa ona yazar (`delivered`); aksi halde PC'de `queue.json`'a kuyruğa alır (`queued`). Kuyruk kuralları: iş `done` bitince sıradaki mesaj kendiliğinden, kuyruğa alındığı ayarlarla başlar; iş hata verirse ya da Durdur (tümünü kapat) ile durdurulursa ya da ajan yeniden başlarsa kuyruk "beklemede" kalır ve panelde Başlat'a basılana kadar çalışmaz (yeni mesajlar sona eklenir); yumuşak durdurma kuyruğu bekletmez. Kuyrukta düzenle/sil: `GET /api/claude/queue`, `POST /api/claude/queue/{id}/edit|remove`, `POST /api/claude/queue/release`. `/api/restart` kuyruktaki mesajları da meşgul sayar. MCP `claude_run` meşgul sohbette hata vermez, `{queued: true, queue_id, position}` döner. Durdur: yumuşak (`POST /api/claude/runs/{id}/interrupt`: yalnızca adım) varsayılan, "Her şeyi kapat" (`/stop`) süreç ağacını öldürür.

Maliyet: CLI'nin `result.total_cost_usd` ve `modelUsage` değerleri oturumun TOPLAMIDIR (`--resume` önceki toplamdan başlar); `usage` ve `model_usage_since_last_result` bu çalıştırmanınkidir. Run alanları: `cost_usd` = bu çalıştırma (`model_usage_since_last_result` toplamı), `cost_session_usd` = sohbetin toplamı; ikisi de API fiyatıyla tahmini karşılıktır, abonelikte faturalanmaz. Hiçbir şey yapmadan hata veren çalıştırmanın `cost_usd` değeri yoktur.

Uygulama: ikiz her başsız çalıştırmayı kendi `ikiz` MCP bağlantısıyla başlatır (`--mcp-config`, çalıştırmaya özel gizli bir `X-Ikiz-Run` başlığıyla; diskte dosya yazılmaz) ve Claude'a hangi PC'de çalıştığını ve hangi PC'leri kullanabileceğini söyler (`--append-system-prompt`). İzin verilmeyen PC'ye yapılan araç çağrısı "Bu sohbetin PC2 PC'sini kullanma izni yok …" hatasıyla reddedilir; `list_pcs` her PC için `this_chat` / `usable` gösterir. Bir sohbetin `claude_run` ile başlattığı çalıştırma kendi listesini daraltabilir, genişletemez. Eski `ikiz-pc1`/`ikiz-pc2` kayıtlarının araçları bu çalıştırmalarda kapatılır (`--disallowedTools`); diğer MCP sunucuların açık kalır. Bu bir korkuluktur, güvenlik sınırı değil: çalıştırmanın o PC'de kabuğu var ve tüm PC'ler aynı token'ı paylaşıyor. Not: "Dosya düzenlemelerine izin ver" gibi kısıtlı izin modlarında Claude ikiz araçlarını (kabuk komutu gibi) onaysız kullanamaz; PC'ler arası iş için "Otomatik" modu kullan.

Her PC'de Claude CLI'ın **bir kez** giriş yapması gerekir: masaüstü uygulaması kendi oturumunu ayrı yönetir, tek başına `claude` komutu giriş yapmış sayılmaz. Panelde "Giriş yap" düğmesi o PC'de bir pencere açar (ya da PC'de `claude auth login` çalıştır); girişi o PC'nin tarayıcısında tamamlarsın. Giriş yoksa ikiz bunu açıkça söyler, takılıp kalmaz.

## Ses köprüsü

Ses görünümündeki **Görüşme köprüsü**: "Başında oturduğum PC" ve "Uzaktaki PC"yi seç, **Köprüyü aç**. İki akış birden açılır: uzaktaki PC'de çalan her şey buradaki kulaklığa gelir, buradaki mikrofon da uzaktaki PC'de sanal bir mikrofon olur. Uzaktaki PC'de Discord / Teams / tarayıcıda mikrofon olarak panelin yazdığı cihazı seç (VB-CABLE varsa **CABLE Output**, yoksa SteelSeries Sonar kuruluysa **SteelSeries Sonar - Microphone**). Her yön ayrıca tek başına başlatılıp durdurulabilir; satırlarda akıyor mu, hangi cihazlar, tahmini gecikme (~100 ms), tampon ve ses seviyesi görünür. "Giden mikrofon seviyesi" kaydırıcısı mikrofonu bağlantıyı koparmadan yükseltir/alçaltır. Açık bırakılan ses akışı ajan yeniden başlayınca kendiliğinden geri gelir (bildirimde yazar); **mikrofon gizlilik için asla kendiliğinden açılmaz**, yeniden başlatmadan sonra köprüyü tekrar açman gerekir. Kopan bağlantı birkaç saniyede yeniden kurulur; aynı hata sürerse denemeler seyrekleşir (3, 6, 12 … 60 sn) ve aynı hata bir kez bildirilir.

Cihazlar kartı (PC başına): gönderilen sesin hangi çıkışlardan yakalanacağı (otomatik: varsayılan hoparlör; Sonar varsayılansa Gaming + Chat gibi tüm Sonar kanalları, çünkü Sonar oyunları ve sohbet uygulamalarını ayrı kanallara koyar), gelen sesin çalınacağı çıkış, gönderilecek mikrofon, gelen mikrofonun çalınacağı sanal kablo ve tampon. Sanal mikrofonun kendisi asla yakalanmaz (yoksa karşı taraf kendi sesini geri duyar). Sanal kablo yoksa kart **VB-CABLE'ı indir ve kur** düğmesini gösterir: vb-audio.com'dan resmi paketi indirir, imzasını (VB-Audio) doğrular ve kurulumu o PC'de yönetici izniyle başlatır (UAC penceresi o PC'nin ekranında çıkar; gerekirse yeniden başlat).

Nasıl çalışır: her ajan `audio_port`'ta (7778) dinler; akış tek TCP bağlantısıdır (JSON başlık + 48 kHz 16 bit PCM; ses stereo, mikrofon mono). Alan taraf başlığa tek satır JSON ile cevap verir (`{"ok": true}` ya da `{"ok": false, "error": "..."}`): sanal kablo yoksa, başka bir PC zaten aynı türde akış gönderiyorsa (aynı PC'nin yeniden bağlanması devralır) ya da token yanlışsa nedeni gönderende görünür. Cevap vermeyen alıcı eski sürümdür: ona ses akışı gider ama mikrofon gitmez (eski alıcı mikrofonu hoparlörden çalıp geri besleme yapardı); panel de bu durumda mikrofonu başlatmaz. Ses motorunun hataları ve çökmeleri `logs/audio.log`'a yazılır; motor art arda çökerse yeniden başlatmalar seyrekleşir. Gönderen WASAPI loopback ya da mikrofonu yakalar, birden çok kaynağı karıştırır, sessizken gerçek zamanlı sessizlik yollar (kopan bağlantı hemen fark edilir); alan taraf kanal sayısını ve örnekleme hızını kendi cihazına çevirir (ör. Sonar Gaming 8 kanal / 96 kHz), kesinti olunca büyüyen, sakinleşince küçülen bir tampon tutar ve geride kalırsa eski sesi atar. Ses işleri ajanın içinde ayrı bir süreçte (`ikiz/audio_engine.py`) çalışır: ajanın diğer iş parçacıkları Python kilidini tutunca ses geri çağrıları gecikip cızırtı yapıyordu. API: `GET /api/audio` (durum + cihazlar), `GET /api/audio/devices`, `POST /api/audio/settings`, `POST /api/audio/{loopback|mic}/start {peer}` ve `/stop`, `POST /api/audio/cable/install`; eski `POST /api/audio/send {peer}` ve `/api/audio/stop` loopback içindir. Ayarlar `config.json` → `audio` altında (`sources`, `play_device`, `mic_device`, `mic_sink`, `buffer_ms`, `mic_gain`, açık akışlar `active`). Güncellerken: iki PC aynı sürümde olmalı (eski ajan yeni 48 kHz akışı 96 kHz'lik bir cihazda çalamaz) ve her PC'de ikiz klasöründe `uv sync` çalıştırılmalı (yeni bağımlılık: numpy). numpy yoksa ses bölümü çalışmaz ve panel "numpy kurulu değil: … 'uv sync' çalıştır" der.

## Claude ajanları için MCP

Her ajan `/mcp` adresinde bir MCP sunucusu sunar. Kurulum bunu Claude Code'a kullanıcı kapsamında **tek bir `ikiz` sunucusu** olarak kaydeder (`http://127.0.0.1:7777/mcp`). Araçların hepsinde isteğe bağlı bir `pc` parametresi vardır: boşsa bu PC, doluysa o isimdeki PC (istek yerel ajan üzerinden oraya iletilir ve PC'nin IP'si değişse bile çalışır). Önce `list_pcs` ile evdeki PC'lere (ad, çevrimiçi mi, donanım, Claude durumu) bakılır.

Araçlar: `list_pcs`, `run_command`, `start_job` / `job_status` / `stop_job` (uzun süren komutlar), `pc_status`, `read_file`, `write_file`, `edit_file`, `search_files`, `find_files`, `list_dir`, `send_file`, `transfer_status`, `claude_sessions`, `claude_projects`, `claude_run` / `claude_run_status` / `claude_run_stop`, `notify`.

Gerçek geliştirme işi için başka PC'de dosya dosya düzenlemek yerine `claude_run` ile o PC'deki projenin Claude'una iş vermek daha iyidir: o PC'nin klasöründe, projenin mevcut sohbetinden devam ederek çalışır.

Hangi PC'lerin modellere açık olacağını sen seçersin: Claude bölümünde "Ajan erişimi" kartında PC başına "Modeller bu PC'yi kullanabilsin" anahtarı vardır (`config.json` içinde `models_allowed`). Kapalı PC'yi modeller kullanamaz; panel ve sen yine erişirsin. Panelden başlatılan sohbetler için ayrıca sohbet başına PC seçimi vardır (yukarıya bak); `claude_run` isteğe bağlı `pcs` alır.

Eski kurulumlardaki `ikiz-pc1`, `ikiz-pc2` gibi PC başına kayıtlar kurulum sırasında silinip yerine tek `ikiz` kaydı yazılır. Yalnızca kaydı yenilemek için: `uv run python -m ikiz.kur --mcp-only`. Claude oturumlarını yeniden başlatınca değişiklik görünür.

## Kurulum

İlk PC (git ile):

```powershell
git clone https://github.com/mehmettahacumurcu/ikiz.git D:\dev\ikiz
cd D:\dev\ikiz
powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC2
```

`-Ad` verilmezse bilgisayar adı kullanılır. Betik `uv` ve Python bağımlılıklarını kurar, `config.json` yazar, MCP kaydını yapar, güvenlik duvarı kuralını ve açılışta başlatmayı ekler. Güvenlik duvarı için yönetici PowerShell kullan.

**Yeni PC ekle (tek satır).** Yeni PC'de yönetici PowerShell aç ve çalışan bir ikiz'in adresiyle şunu yapıştır (`LAPTOP` yeni PC'nin adı):

```powershell
irm "http://<ip>:7777/kur?ad=LAPTOP" | iex
```

Bu, projeyi çalışan ajandan (`/kur.zip`) indirir, `C:\ikiz` altına açar (`dir=D:\yol` ile değiştirilebilir; var olan `config.json` korunur), `kur.ps1`'i çalıştırır ve eşleşme ister. Eşleşme isteği çalışan PC'nin panelinde bildirim ve onay bandı olarak çıkar: **Onayla**'ya basınca token otomatik gelir, ajanlar birbirini bulur. Aynı şekilde dördüncü, beşinci PC de eklenebilir; hiçbir yer PC sayısını sabit varsaymaz. `/kur` ve `/kur.zip` token istemez (yalnızca proje kaynağını verir; `config.json`, token ve loglar asla dahil edilmez), bu yüzden ajan yerel ağ dışına açılmamalıdır. Panelde Kurulum sayfasındaki "Yeni PC ekle" bölümü bu satırı senin için hazırlar.

Elle bağlanmak istersen (token'ı bir PC'nin panelinde Kurulum sayfasından kopyala):

```powershell
powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC1 -Eslestir <ilk PC'nin IP'si>
```

Kurulumda IP yalnızca tek seferlik indirme ve eşleşme için kullanılır; yeni PC'ye yazılan hiçbir şey (MCP kaydı dahil, hep `127.0.0.1`) bu IP'nin sabit kalmasına bağlı değildir. Ajanlar aynı token'ı paylaştıkları sürece yerel ağda birbirlerini UDP yayınıyla (7779) otomatik bulur; DHCP IP değiştirse bile bağlantı kendini düzeltir. Kurulumdan sonra her yeni PC'de Claude için bir kez `claude auth login` gerekir (yukarıdaki Projeler bölümüne bak).

## Güvenlik

Ajan, token'ı bilen herkese o PC'de komut çalıştırma ve dosya erişimi verir. Token `config.json` içindedir (git'e girmez). Güvenlik duvarı kuralı yalnızca yerel alt ağa izin verir; ajanı internete açma. Yalnızca bu PC'den erişim için `IKIZ_HOST=127.0.0.1` ile başlat. Modellerin bir PC'yi kullanması `models_allowed` ile kapatılabilir. Tek istisna kurulum adresleridir (`/kur`, `/kur.zip`): token'sız ve yalnızca proje kaynağını sunar.
