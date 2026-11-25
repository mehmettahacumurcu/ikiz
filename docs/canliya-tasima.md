# Canlıya taşıma: ses köprüsü ve LLM bölümü

Bu belge, `claude/entegrasyon-aab770` dalını (iki yönlü ses + LLM bölümü) PC1 ve PC2'deki canlı ikiz kurulumuna
taşımayı anlatır. Taşımayı kullanıcı onaylar ve yapar. Betik hazır ama hiçbir canlı sistemde çalıştırılmadı.

## Ne taşınıyor

| | |
|---|---|
| Taban | `feat/uzak-gelistirme` @ `4bd8d7a` (şu an iki PC'de de çalışan kod) |
| Ses | `claude/ses-mikrofon-2fc62a` (son birleştirilen: `06974b9`, inceleme düzeltmeleri): iki yönlü ses köprüsü (README → "Ses köprüsü"). Yeni ses kodu eski bir alıcıya mikrofon göndermez, yalnız ses akışı gider. |
| LLM | `claude/llm-bolumu-780a2e` (son birleştirilen: `24af952`, inceleme düzeltmeleri + Qwen3.8 256k profili): LLM sekmesi, harness'ler, yerel LLM ↔ Claude (`docs/llm.md`) |
| Hedef | `claude/entegrasyon-aab770` dalının ucu; `feat/uzak-gelistirme`'nin doğrudan devamı, yani PC1'de fast-forward |

Taşıma anındaki hedef commit her zaman şu komutla alınır (aşağıda `$H`):

```powershell
$H = git -C C:\ikiz rev-parse claude/entegrasyon-aab770
```

## Şu anki canlı durum (15 Kasım'da salt okunur bakıldı)

| | PC1 (192.168.1.100) | PC2 (192.168.1.102) |
|---|---|---|
| Klasör | `C:\ikiz`, git, dal `feat/uzak-gelistirme` @ 4bd8d7a, temiz | `D:\dev\ikiz`, git, dal `feat/uzak-gelistirme` ama HEAD `10eb3b8`; dosyalar elle kopyalanmış |
| Kod | 4bd8d7a | Dosya dosya karşılaştırıldı: `ikiz\`, `kur.ps1`, `pyproject.toml`, `uv.lock` 4bd8d7a ile birebir aynı; yalnız `.gitignore` ve `README.md` eski |
| Ajan | `C:\ikiz\.venv\Scripts\pythonw.exe -m ikiz`, port 7777, Başlangıç klasöründeki `ikiz.lnk` ile | `D:\dev\ikiz\.venv\Scripts\pythonw.exe -m ikiz`, port 7777, `ikiz.lnk` ile |
| venv | Python 3.12, uv 0.13.6, **numpy yok** | Python 3.12, uv 0.11.16, **numpy yok** |
| config `llm` | boş (varsayılanlar) | boş (varsayılanlar) |
| config `audio` | yok | yok |
| `tools\` | yok | yok |

Not: PC1'de panelin statik dosyaları diskten anlık okunur. `C:\ikiz` değiştiği anda panel yeni JS'i yükler, ama
API ajan yeniden başlayana kadar eski kalır. Bu yüzden PC1'de kod değişikliği ile yeniden başlatma arka arkaya
yapılır; betik ikisini birlikte yapar.

## Kullanıcının vermesi gereken kararlar

1. **Ne zaman:** LLM oturumu bitip son hali birleştirme dalına alınıp doğrulandıktan sonra. Taşıma süresi PC başına
   ~1 dakika; aradaki birkaç dakikada PC1 ile PC2 farklı sürümde olur (ses köprüsü ve PC2'nin LLM kartı o arada
   çalışmaz). **Mikrofon köprüsü iki PC de yeni sürüme geçene kadar kullanılmamalı.** Yeni ses kodu eski bir alıcıya
   mikrofon göndermiyor, ama eski bir gönderici yeni alıcıya bağlanabilir.
2. **PC2'ye kod nasıl gitsin:**
   - **Önerilen: git bundle.** PC1'de tek dosyalık bir git paketi üretilir, PC2'ye gönderilir, PC2 bunu `git fetch`
     ile alır. GitHub'a push gerekmez. Bundan sonra PC2 de gerçek bir git klonu gibi güncellenir.
   - Alternatif: `feat/uzak-gelistirme`'yi GitHub'a (`origin`) push etmek, PC2'de `git pull --ff-only`. Uzun vadede
     (format sonrası `kur.ps1` ve yeni PC'ler için) en temiz yol bu, ama push kararı kullanıcının.
3. **Diğer oturumların test ajanları:** Canlıya geçmeden önce kapatılmalı (aşağıda "Ön koşullar").
4. **PC2'de sanal mikrofon:** Şimdilik SteelSeries Sonar'ın "Microphone" kanalı yetiyor; sürücü kurmak gerekmiyor.
   İstenirse panelden tek tuşla VB-CABLE kurulabilir (yönetici izni ister).
5. **Araçlar (`tools\`):** Taşımadan sonra LLM → Kurulum → "Hepsini kur" (PC1 ~1.8 GB, `C:\llm` kopyalarından;
   PC2 ~1.6 GB, PC1'den LAN ile). Her kopya `ikiz/tools_hashes.json` ile doğrulanır. Yalnız Hermes her PC'de
   PyPI'dan hash'li olarak kurulur; yerel ya da LAN kopyası hash'i tutmayan bir araç da resmi kaynaktan iner.
   Yapılmazsa ikiz eski `<sürücü>:\llm\llama` kurulumunu kullanmaya devam eder; harness'ler (opencode, Goose, pi,
   Hermes) ise kurulana kadar açılmaz.
6. **PC2 formatı:** Taşımayı formattan **önce** yapmayı öneririm. O zaman `D:\dev\ikiz` güncel bir git klonu
   olur ve format sonrası yalnızca `kur.ps1` çalıştırmak yeter (aşağıda "PC2 formatından sonra").

## Yeni bağımlılıklar ve ayarlar

- **pip:** yalnızca `numpy` (ses motoru). `uv.lock`'ta Python 3.12 için `numpy==2.5.4`. Başka paket değişmedi.
  Betik bunu `uv pip install` ile mevcut venv'e ekler. Bu ekleme eski kodu etkilemez, yani geçişten önce yapılabilir.
  `uv sync` kullanılmıyor, çünkü PC2'deki uv 0.11.16, `uv.lock`'un yeni biçimini (revision 5) okuyamayabilir. Format
  sonrası `kur.ps1` güncel uv'yi kurar. Betik kullanılmazsa her PC'de `uv sync` (PC2'de önce `uv self update`)
  ya da `kur.ps1` şart: numpy yoksa ses bölümü çalışmaz.
- **Sanal ses sürücüsü:** Gerekmiyor (yukarıda karar 4).
- **`tools\`:** git'e girmez (`.gitignore`). Sürümler `ikiz/tools_manifest.json` dosyasında sabit. Karar 5'e bak.
- **config.json:** Elle değişiklik gerekmiyor.
  - `llm.llama_dir` ve `llm.model_dirs` boş kalabilir. ikiz her sürücüde `<sürücü>:\llm` klasörünü kendisi bulur:
    PC1'de `C:\llm`, PC2'de `E:\llm`. `\llm-*` klasörleri de taranır (ör. PC2'deki `B:\llm-models-dl`). Kontrol:
    test ajanında PC1 için motor `C:\llm\llama` b12032 olarak bulundu.
  - İstenirse `llm.home` ile klasör sabitlenebilir. "Hepsini kur"dan sonra `tools\llama` önceliklidir.
  - Yeni kod kendi anahtarlarını ilk kullanımda ekler: `audio` (cihazlar, `mic_gain`, açık akışlar `active`),
    `llm.last` ve `llm.harness`. Eski kod bunları yok sayar, bu yüzden geri dönüşü bozmazlar.
  - **Elle yapılacak tek ayar:** PC1'in giden mikrofon seviyesi. Ses → Görüşme köprüsü → "Giden mikrofon seviyesi"
    %180–200 olmalı (kullanıcı istedi; test ajanındaki değer taşınmaz).
- **Portlar ve güvenlik duvarı:** Değişmedi. Açık portlar: 7777 (panel), 7778 (ses), 8080 (llama-server),
  50052 (GPU RPC), 7779/udp (keşif). `ikiz` ve `ikiz-kesif` kuralları iki PC'de de var.

### LLM'e özgü notlar (eskiden `docs/llm.md` → "Canlı sisteme taşıma")

- **llama-server API anahtarı:** ikiz'in başlattığı llama-server'lar artık bir API anahtarı istiyor (`/health` hariç).
  - Anahtar ikiz token'ından türetiliyor ve `<ikiz>\logs\llm-api-key.txt` dosyasında duruyor. Komut satırında
    görünmüyor (`--api-key-file`).
  - ikiz'in açtığı sohbet uygulamalarına (`tools\` içindeki opencode, Goose, pi, Hermes) anahtar kendiliğinden
    veriliyor.
  - Kullanıcının kendi `C:\llm\apps` ayarları (opencode, Goose) ikiz'in başlattığı sunucuya bağlanacaksa bu
    anahtarı kullanmalı.
- **`C:\llm\llm-baslat.ps1`:** Kullanıcının kendi llama-server router'ı etkilenmez. Ama o da 8080'i kullanır;
  ikisi birlikte çalışmamalı. Panel bu durumu "ikiz dışında bir llama-server çalışıyor" diye gösterir.
- **GPU paylaşımı (`ggml-rpc-server`):**
  - Artık `0.0.0.0` yerine PC'nin LAN IP'sine bağlanıyor.
  - Model durunca, başlatma hata verince ya da llama-server çökünce kendiliğinden kapanıyor.
  - İstenirse güvenlik duvarında 50052 yalnız 192.168.1.100'e açılabilir. Bunu ikiz yapmaz; kullanıcının kararı.
- **Windows Akıllı Uygulama Denetimi:** 15 Kasım'da PC1'de llama.cpp'yi engelledi. Kullanıcı kapattı, şu an iki
  PC'de de kapalı. Açık olan bir PC'de (ör. format sonrası PC2, LAPTOP) Kurulum sekmesi uyarır.
- **Sohbet geçmişi:** Paneli sunan PC'nin ikiz klasöründe, `llm-chats\<id>.json` içinde durur (git'e girmez).
- **Çalışma klasörü:** Sohbet uygulaması seçilen klasörde açılır; boşsa eskisi gibi `~\llm-sohbet`.
  - Son 8 klasör o PC'nin `config.json` dosyasında `llm.harness_dirs` altında tutulur.
  - Her açılış (klasör, model, profil, context) `logs\harness-launches.json` dosyasına yazılır.
  - Oturumların klasörü ve modeli uygulamaların kendi kayıtlarından okunur: opencode, Goose ve Hermes'te SQLite (salt
    okunur), pi'de oturum dosyası.
  - Goose'a dosya ve kabuk araçları için `--with-builtin developer` veriliyor.
- **Modele giden istekler ajan üzerinden geçiyor:** Sohbet uygulamaları, panel sohbeti ve MCP araçları modele
  `http://<modelin PC'si>:7777/llm/<istemci>/v1` adresinden ulaşıyor. Bu kısa aracı `ikiz/llm_proxy.py`; istekleri
  aynı PC'deki llama-server'a aynen iletiyor.
  - Ek port açmak gerekmiyor: 7777 zaten açık. Aracı, ikiz token'ı değil llama-server API anahtarını istiyor.
  - Karşı PC'nin ajanı eski sürümdeyse ikiz eskisi gibi doğrudan llama-server'a bağlanıyor.
  - **İstek kaydı:** Model başlatılırken ya da çalışırken açılabiliyor, varsayılan kapalı. Kayıtlar
    `logs\llm-requests\` altında tutuluyor: en fazla 200 istek / 60 MB, eskiler siliniyor. Token ve API anahtarı
    `***` ile maskeleniyor.
  - **Canlı hız:** `/api/llm/live`, llama-server'ın `/slots` ucunu yalnız panel açıkken soruyor. Son cevapların
    hızları, aracıdan geçen isteklerin zamanlamalarından geliyor.

## Ön koşullar (taşıma günü)

1. LLM dalının son hali birleştirme dalında ve doğrulanmış olmalı.
2. **Diğer oturumların test ajanları kapalı olmalı.** 15 Kasım itibarıyla açık olanlar:
   - PC1: ses testi (7787), LLM testi (7790, ayrıca `0.0.0.0:8080` ve `7798` dinleyen bir test ajanı; canlı
     llama-server'ın 8080'i ile çakışır), birleştirme testi (7795).
   - PC2: `D:\dev\ikiz-test-ses` (7787) ve `D:\dev\ikiz-test-llm` (8080, canlı llama-server ile çakışır).
   - Test ajanlarında açık kalan ses köprüsü de bu sırada kapanır.
3. Canlı ajanlarda çalışan Claude işi ya da kuyruk olmamalı. Varsa yeniden başlatma 409 döner, betik kodu geri alıp
   durur.
4. `C:\llm\llm-baslat.ps1` (8080'i kullanan elle başlatılan llama-server) çalışmıyor olmalı.

## Taşıma betiği

`scripts/canliya-tasi.ps1` (PowerShell 5.1, UTF-8 BOM). Adımları:

| Adım | Ne yapar | Canlıya dokunur mu |
|---|---|---|
| `hazirlik` | (`-Bundle` verilirse) git paketini getirir. Kodun 4bd8d7a ile aynı olduğunu dosya dosya kontrol eder. `ikiz\`, `config.json` ve benzerlerini `<üst klasör>\ikiz-yedek-<zaman>` içine yedekler. numpy kurar. Yeni kodu geçici bir klasörde, canlı venv ile, loopback ve 7795 portunda açıp `/api/status`, `/api/audio`, `/api/llm` ve paneli dener, sonra kapatır. | Hayır (yalnız numpy eklenir) |
| `gecis` | Kod 4bd8d7a değilse durur (`-Zorla` ile geçilir). PC1'de `merge --ff-only`, PC2'de `reset --hard` ile kodu `$H`'ye alır ve `/api/restart` çağırır. Yeni ajanın (yeni PID) 120 sn içinde ses + LLM + panel ile yanıt vermesini bekler. **Gelmezse kendiliğinden 4bd8d7a'ya döner** ve eski ajanı başlatır. | Evet |
| `geri` | 4bd8d7a'ya döner, ajanı yeniden başlatır, yanıt verdiğini doğrular. | Evet |
| `kontrol` | Dal/commit, ajan adı, ses motoru, llama.cpp yolu/sürümü, sağlık. | Hayır |

`-Bekci` (yalnız `gecis` / `geri`): Adımı, ajan kapanınca ölmeyen tek seferlik bir zamanlanmış görevde
(`ikiz-tasima-<adım>`, kullanıcının oturumunda) çalıştırır. Görev bitince kendini siler. ikiz'in `run_command`'ı
ile, yani ajanın içinden tetiklenen geçişlerde bu şarttır. Sonuç `<Kok>\logs\tasima.log` dosyasındadır.

**Prova (15 Kasım, PC1, geçici klonda, port 7800):** Betik canlıya dokunmadan, 4bd8d7a'da çalışan bir prova ajanı
üzerinde denendi:

| Adım | Sonuç |
|---|---|
| `hazirlik` | numpy 2.5.4 kuruldu, yedek alındı, duman testi geçti (~5 sn) |
| `gecis` | Fast-forward oldu; yeni ajan ~4 sn'de açıldı, `kontrol` "iyi" dedi |
| `geri -Bekci` | Zamanlanmış görev ile geri dönüldü, görev kendini sildi |
| Kasıtlı bozuk commit'e `gecis` | 120 sn sonra kendiliğinden 4bd8d7a'ya döndü, "eski sürüm geri geldi" |

Provada bulunan iki hata düzeltildi: geri dönüş sonrası sağlık kontrolü eski sürüm için yanlış alarm veriyordu;
yeniden başlarken hâlâ yanıt veren eski süreç "sağlıklı" sayılabiliyordu.

## Adım adım

Sıra: önce PC2, sonra PC1. Gerekçe: Kullanıcı ve Claude PC1'den bakıyor. PC2 bozulursa PC1'in sağlam ajanı ve
MCP'si ile izlenip geri alınabilir. PC1 en son ve kullanıcının kendi terminalinden geçer.

### 0. Hazırlık dosyaları (PC1)

```powershell
$T = 'C:\ikiz-tasima'; New-Item -ItemType Directory -Force $T | Out-Null
$H = git -C C:\ikiz rev-parse claude/entegrasyon-aab770
git -C C:\ikiz archive -o "$T\betik.zip" claude/entegrasyon-aab770 scripts/canliya-tasi.ps1
Expand-Archive "$T\betik.zip" $T -Force
git -C C:\ikiz bundle create "$T\ikiz.bundle" claude/entegrasyon-aab770
$H
```

`ikiz.bundle` ve `scripts\canliya-tasi.ps1` dosyalarını PC2'de `D:\dev\ikiz-tasima\` içine gönder: panelde
Dosyalar sayfasıyla ya da Claude'a "send_file ile gönder" diyerek. Sonuç: `D:\dev\ikiz-tasima\ikiz.bundle` ve
`D:\dev\ikiz-tasima\scripts\canliya-tasi.ps1`.

### 1. PC1 hazırlık (canlıya dokunmaz)

```powershell
powershell -ExecutionPolicy Bypass -File C:\ikiz-tasima\scripts\canliya-tasi.ps1 -Adim hazirlik -Kok C:\ikiz -Hedef $H
```

### 2. PC2 hazırlık (canlıya dokunmaz)

Bu adım PC2'nin terminalinden ya da PC1'den `run_command` (pc=PC2) ile çalıştırılabilir:

```powershell
powershell -ExecutionPolicy Bypass -File D:\dev\ikiz-tasima\scripts\canliya-tasi.ps1 -Adim hazirlik -Kok D:\dev\ikiz -Bundle D:\dev\ikiz-tasima\ikiz.bundle -Hedef <$H değeri>
```

Beklenen çıktı: "kod 4bd8d7a ile birebir aynı", "duman testi geçti".

### 3. PC2 geçiş

```powershell
powershell -ExecutionPolicy Bypass -File D:\dev\ikiz-tasima\scripts\canliya-tasi.ps1 -Adim gecis -Kok D:\dev\ikiz -Hedef <$H değeri> -Bekci
```

1–2 dakika sonra `D:\dev\ikiz\logs\tasima.log` dosyasında "GEÇİŞ TAMAM" görünmeli. PC1'den `list_pcs` çağrılınca
PC2 çevrimiçi görünmeli. Ardından `-Adim kontrol -Kok D:\dev\ikiz` ile durumu kontrol et.

PC2'de `D:\dev\ikiz` artık 4bd8d7a'dan türeyen gerçek bir git klonu. `.gitignore` ve `README.md` de güncellendi;
yerel dosyalar (`config.json`, `chat_pcs.json`, `queue.json`, `logs\`) olduğu gibi kaldı.

### 4. PC1 geçiş (kullanıcının kendi PowerShell penceresinden)

```powershell
powershell -ExecutionPolicy Bypass -File C:\ikiz-tasima\scripts\canliya-tasi.ps1 -Adim gecis -Kok C:\ikiz -Hedef $H
```

Bu adım Claude'a ikiz MCP'si üzerinden yaptırılacaksa `-Bekci` eklenmeli.

`feat/uzak-gelistirme` fast-forward ile `$H`'ye ilerler. Paneli yenile: index'te `?v=21` olmalı.

### 5. Taşıma sonrası kontrol listesi (kullanıcının elle testleri, en sonda)

- [ ] İki PC'de `-Adim kontrol`: sağlık "iyi", motor PC1'de `C:\llm\llama`, PC2'de `E:\llm\...`.
- [ ] Panel → Genel bakış: PC1 ve PC2 çevrimiçi; Claude, Dosyalar, Terminal, Klavye/Mouse ve Bildirimler eskisi gibi
      çalışıyor.
- [ ] Ses → Görüşme köprüsü: PC1 başında, PC2 uzakta → "Köprüyü aç".
  - PC2'de çalan ses PC1 kulaklığından duyuluyor.
  - PC2'de "SteelSeries Sonar - Microphone" PC1 mikrofonunu duyuyor.
  - Gecikme ~100 ms, kesinti 0.
- [ ] PC1 giden mikrofon seviyesini %180–200 yap. Ajanı yeniden başlatınca ses akışı kendiliğinden geri gelir; mikrofon
      gizlilik için gelmez, köprü yeniden açılmalı. Ses motoru hataları `logs\audio.log` dosyasına yazılır.
- [ ] LLM → Kurulum: iki PC'de de motor b12032. "Hepsini kur" önce PC1'de, sonra PC2'de.
- [ ] LLM → Modeller: Önce "PC1 tek" bir model başlat ve sohbet et. Sonra "PC1 + PC2" (RPC) dene; PC2 paylaşımı
      kendiliğinden açılıp kapanmalı.
- [ ] Ses köprüsü açıkken bir model cevap üretsin; seste cızırtı olmamalı (ses motoru ayrı süreçte).
- [ ] Sohbet: "Claude'a sor" düğmesi ve MCP `local_llm_status` aracı.
- [ ] Model çalışırken `logs\llm-api-key.txt` oluşmuş; ikiz'den açılan bir sohbet uygulaması (ör. opencode) modele
      bağlanıyor. Kendi `C:\llm\apps` kurulumun ikiz'in sunucusuna bağlanacaksa bu anahtarı ver.
- [ ] LLM → Modeller: "📁 llm-sohbet" düğmesiyle bir proje klasörü seç ve uyarıyı oku. Model başlayınca uygulama o
      klasörde açılıyor; modelden bir dosya okumasını ve yazmasını iste.
- [ ] LLM → Sohbet → "Sohbet uygulamalarındaki oturumlar": oturumun klasörü görünüyor. "Devam et" aynı uygulamayı aynı
      klasörde açıyor; model çalışmıyorsa onu başlatmayı teklif ediyor. Goose oturumu (pencereyi kapatıp) "Devam et" ile
      açılıyor ve geçmişi yüklü geliyor.
- [ ] Bir uygulama açılır açılmaz kapanırsa (ör. silinmiş bir oturum) panelde kırmızı "… açılamadı" kutusu çıkıyor:
      çıkış kodu ve uygulamanın son satırları. Kutu tıklanınca kapanıyor; uygulama penceresi de hatayla açık kalıyor
      ve bir tuşa basınca kapanıyor.
- [ ] Model çalışırken LLM görünümünün üstünde canlı kart görünüyor: durum, üretim ve prompt t/s, token, context,
      son 3 dakikanın grafiği. PC1+PC2'de iki GPU da kartta. Genel bakışta PC kartında tek satır özet.
      "son cevap" altında cevabı isteyen uygulama yazıyor (ör. goose@PC1). "proxy dışı" yazıyorsa o uygulama modele
      ikiz'in aracısı üzerinden değil doğrudan bağlı: uygulamayı panelden yeniden aç (taşımadan önce açılmış
      pencereler böyledir).
- [ ] LLM → İstekler: "istekleri kaydet"i aç, bir sohbet uygulamasından yaz. İstek listede görünüyor; ayrıntıda
      sistem talimatı, araçlar, mesajlar, cevap ve token sayıları var. Kayıtta token ya da API anahtarı geçmiyor.
- [ ] PC'yi yeniden başlatınca ajan Başlangıç kısayoluyla açılıyor (kısayol değişmedi).

## Ajanın açık kalması (yaşam kaydı, bekçi görevi)

**25 Kasım'daki "uykudan sonra kapandı" olayı uyku değildi.** Olay günlüğü şunu gösterdi:
- 02:23:56'da Başlat menüsünden **Kapat** seçilmiş (User32 1074).
- Hızlı başlatma açık (`HiberbootEnabled=1`). Bu yüzden kapatma uyku gibi görünür: oturum kapanır, bütün
  kullanıcı süreçleri (pythonw dahil) biter, açılış hibrit önyüklemedir (Kernel-Boot 27, tür 0x1).
- 24 Kasım 15:42'deki de bir **Yeniden başlat** idi.
- Ajan çökmedi; Windows'la birlikte kapandı.

Oturum açılınca Windows önce Run anahtarındaki programları sırayla açar (Steam ~30 sn, Riot ~25 sn...). Başlangıç
klasörünü en son açar. `ikiz.lnk` bu yüzden oturum açıldıktan **~2 dakika sonra** çalıştı (13:58:45 → 14:00:34).
`agent.log`'un sonundaki "port 7777 kullanımda" hataları, elle başlatmanın bu gecikmiş açılışla çakışmasıydı.

Bundan sonra:
- **`logs\yasam.log`** (zaman damgalı) şunları kaydeder:
  - ajanın başlamasını ve kapanmasını;
  - yakalanmayan hataları;
  - Windows'un uyku/uyanma ve oturum bitirme (kapat, yeniden başlat, oturum kapat) bildirimlerini;
  - ikinci bir başlatmanın sessizce çıkmasını;
  - bekçinin başlatmalarını.

  `agent.log` her başlatmada zaman damgalı bir satırla açılır. Bildirimleri görünmeyen bir pencere alır; saatin
  ileri atlaması da yedek uyku işaretidir.
- **Uyanınca:** Eş PC denetimi hemen ve birkaç kez tekrar çalışır. Adresi değişen PC (DHCP) işaretinden ya da
  bilgisayar adından yeniden bulunur. İşaret dinleyicisi ağ koparsa soketini yeniden açar; açılışta ağ yoksa
  bağlanmayı yeniden dener.
- **İkinci kopya:** Ajan çalışırken ikinci kopya başlatılırsa (kısayol + bekçi) hata yığını yazmadan çıkar.
- **Bekçi görevi** (`scripts\bekci-gorevi.ps1`, kullanıcı onayıyla kurulur):
  - Görev Zamanlayıcı'da `ikiz-bekci` görevi oturum açılınca hemen ve 5 dakikada bir `pythonw -m ikiz.bekci`
    çalıştırır.
  - Ajan çalışıyorsa hiçbir şey yapmaz. Çalışmıyorsa (ve `/api/restart` sürmüyorsa) başlatır.
  - Yönetici izni gerekmez; yalnızca bu kullanıcının oturumunda çalışır.
  - Kurulum: `powershell -ExecutionPolicy Bypass -File .\scripts\bekci-gorevi.ps1 -Adim kur` (kaldırmak için
    `-Adim kaldir`, bakmak için `-Adim durum`). `ikiz.lnk` kalabilir.

## Geri dönüş

- **Otomatik:** `gecis` yeni ajanı 120 sn'de sağlıklı göremezse kendisi 4bd8d7a'ya döner.
- **Elle, betikle:**
  - PC1: `canliya-tasi.ps1 -Adim geri -Kok C:\ikiz`
  - PC2: `canliya-tasi.ps1 -Adim geri -Kok D:\dev\ikiz -Bekci`
- **Elle, betiksiz:**
  - `git -C <Kok> reset --hard 4bd8d7a`
  - Sonra ajanı yeniden başlat: `POST /api/restart` (token ile; MCP'den ya da `Invoke-RestMethod` ile) ya da ajan
    süreçlerini kapatıp Başlangıç kısayolunu çalıştır. Panelde bunun için bir düğme yok.
- **PC2'ye ağdan ulaşılamıyorsa:** PC2 başında (ya da Deskflow/uzak masaüstü ile) aynı `geri` komutu çalıştırılır.
  Ya da `git -C D:\dev\ikiz reset --hard 4bd8d7a` yapılıp PC yeniden başlatılır.
- **Neler kalır:**
  - numpy venv'de kalır; zararsız.
  - `config.json`'a eklenen `audio`/`llm.*` anahtarları da zararsız. Yedeği `ikiz-yedek-<zaman>\config.json`.
  - `tools\` kalır. Eski kod da `tools\llama`'yı kullanabilir.
  - Birleştirme commit'leri `claude/entegrasyon-aab770` dalında durur; sorun giderilince yeniden denenir.
- **Panel sohbet geçmişi:** Yeni kod sohbetleri `<Kok>\llm-chats\` içinde tutar. Geri dönüşte silinmez.

## PC2 formatından sonra (D: korunuyor)

Neler yerinde kalır, neler gider:
- **Kalır (D: üzerinde):** `D:\dev\ikiz`
  - kod (git)
  - `config.json` (token, eşler, ses ve LLM ayarları)
  - `logs\` ve `tools\` (~1.6 GB)
- **Gider (C: üzerinde):**
  - uv ve uv'nin Python'u. Bu yüzden `.venv` bozulur: tabanı `C:\Users\TAHA\AppData\Roaming\uv\python`.
  - Başlangıç kısayolu
  - Güvenlik duvarı kuralları
  - Claude CLI girişi
  - Git for Windows (git ve pi'nin kabuğu için gerekli)
  - SteelSeries Sonar (sanal mikrofon)
  - NVIDIA sürücüsü (CUDA 13 llama.cpp için R580+)
- `E:\llm` ve `B:\llm-models-dl` ayrı disklerdeyse kalır; değilse modeller PC1'den LAN ile geri getirilir
  (LLM → Kurulum → "Bu PC'nin modellerini LAN'dan getir").

Format sonrası sıra:
1. NVIDIA sürücüsü, Git for Windows, (isteğe bağlı) SteelSeries Sonar.
2. Akıllı Uygulama Denetimi: Yeni Windows'ta "değerlendirme" modunda gelir ve llama.cpp'nin imzasız DLL'lerini
   engelleyebilir. Kurulum sekmesi uyarır; kapatmak kullanıcının kararı (bkz. `docs/llm.md`).
3. `Remove-Item -Recurse D:\dev\ikiz\.venv`
4. Kodu güncelle: `git -C D:\dev\ikiz pull --ff-only` (GitHub'a push edildiyse) ya da yeni bir bundle ile
   `git fetch` ve ardından `git merge --ff-only`.
5. Yönetici PowerShell'de `D:\dev\ikiz` içinde `powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC2`. Bu adım:
   - uv'yi kurar ve `uv sync -p 3.12` çalıştırır (numpy dahil);
   - var olan config'i kullanır;
   - MCP kaydını, güvenlik duvarını ve Başlangıç kısayolunu yapar.
6. `claude auth login` (ya da panelde "Giriş yap").
7. Panel → LLM → Kurulum → PC2: `tools\` yerindeyse hazır görünür, değilse "Hepsini kur".
8. Ses köprüsünü dene (kontrol listesi).

## Temizlik (taşıma oturduktan sonra, kullanıcı onayıyla)

- PC2: `D:\dev\ikiz-test-ses`, `D:\dev\ikiz-test-llm` (~1.6 GB), `D:\dev\ikiz-tasima`
- PC1: `C:\ikiz-tasima`; `C:\ikiz\.claude\worktrees\` altındaki üç çalışma ağacı (LLM ağacında ~1.8 GB test
  araçları var)
- Bir hafta sorunsuz geçince: `ikiz-yedek-*` klasörleri
- Dallar: `claude/ses-mikrofon-2fc62a`, `claude/llm-bolumu-780a2e`, `claude/entegrasyon-aab770` (hepsi
  `feat/uzak-gelistirme`'de)
