# Kalıcı hafıza (ikiz hafızası)

Evdeki modellerin hepsinin ortak kullandığı kalıcı bir not defteri. Kullananlar:
- ikiz sohbetindeki yerel modeller
- harness'ler (opencode, Goose, pi, Hermes)
- Friday
- Telegram/WhatsApp geçidi
- Claude

Bir model "kahvemi şekersiz içerim" gibi kalıcı bir şey öğrenince kendisi not yazar. Ertesi gün başka bir sohbette, başka bir PC'de ya da Friday'de bunu bilir.

Panel: **Hafıza** sekmesi. İçinde:
- arama ve not listesi
- notu düzenleme ve silme, notun git geçmişi
- son yazımlar ve kaynakları
- istemci başına ayarlar
- "Obsidian'da aç"

## Kasa

- **Yer:** Varsayılan olarak **PC2**'de `D:\ikiz-hafiza`. Yerel modeller PC2'de çalışıyor, PC1 oyun için. Sahip PC'de sabit bir D: diski yoksa `Belgeler\ikiz-hafiza` kullanılır.
  - PC1, Claude ve diğerleri kasaya ikiz üzerinden ulaşır.
  - Adı PC2 olan bir PC tanımlı değilse her PC kendi kasasını kullanır.
  - Panelden değiştirilebilir: Hafıza → Ayarlar → "Kasanın bulunduğu PC" ve "Klasör".
  - Ayar, açık olan bütün PC'lere kaydedilir. PC'ler hangi PC'nin sahip olduğu konusunda aynı ayarı taşımalı.
- **Biçim:** Obsidian uyumlu Markdown. Klasörü Obsidian'da "Klasörü kasa olarak aç" ile bir kez ekleyince "Obsidian'da aç" düğmesi doğrudan açar.
- **Klasörler:**

| Klasör | İçerik | `tur` |
|---|---|---|
| `Kullanici/` | Tercihler, alışkanlıklar | `kullanici` |
| `Projeler/` | Proje bilgileri | `proje` |
| `Kararlar/` | Alınan kararlar | `karar` |
| `Bilgi/` | Diğer kalıcı bilgiler | `bilgi` |
| `Gunluk/` | Tarihli sohbet özetleri (`Gunluk/2026-11-24.md`) | `gunluk` |
| `Index.md` | Giriş sayfası. `ikiz:otomatik` işaretleri arasındaki bölümü ikiz günceller; üstüne istediğini yazabilirsin. | |
| `.cop/` | Silinen notlar (tarihli adla) | |
| `.ikiz/yazimlar.jsonl` | Kim, ne zaman, neyi yazdı. Git'e girmez. | |

- **Not biçimi:**
  ```markdown
  ---
  tur: kullanici
  etiketler: [kahve, içecek]
  kaynak: "sohbet qwen3.6-35b-a3b @PC1"
  olusturma: "2026-11-24 13:49"
  guncelleme: "2026-11-24 13:49"
  ---

  Türk kahvesi, şekersiz. Sabahları [[Sabah rutini]].
  ```
- **Git:** Kasa kendi yerel git deposudur; her yazım otomatik commit'lenir.
  - Commit mesajında işlem, not ve kaynak yazar: `hafiza_yaz: Kullanici/Kahve tercihi.md (sohbet qwen… @PC1)`.
  - Geri almak için kasada `git log` ve `git revert`, ya da panelde notun geçmişine bakıp eski hâlini kopyalamak.
  - Git yoksa kasa yine çalışır; yalnızca geçmiş tutulmaz.
- **Kariyer kasası** (`Documents\Kariyer`) ayrı kalır, birleştirilmez. Gerekirse bir nota yol ya da bağlantı olarak yazılır.

## Erişim

- Kasa tek PC'de yaşar. Diğer PC'lerin ajanları istekleri ona iletir: `POST /api/hafiza/op/<işlem>`.
- Sahip PC kapalıysa araçlar hata vermez; "hafıza şu an erişilemez: PC2 kapalı ya da ulaşılamıyor" diye döner. Sohbet açılışındaki özet de tek satırlık bir notla atlanır.
- **Aynı anda yazımlar:** Ajanın içinde bir kilit, ayrıca kasada bir kilit dosyası (`.ikiz/yazim.lock`) var. Böylece aynı kasayı kullanan iki süreç de üst üste yazamaz. Takılı kalan kilit 60 sn sonra kendiliğinden kalkar.
- **Ajan erişimi kapalı PC:** Sahip PC'de Claude → "Modeller bu PC'yi kullanabilsin" kapalıysa modellerin araç çağrıları "modellere kapalı" diye reddedilir. Panel ve ikiz'in kendi özetleri çalışmaya devam eder.

## Araçlar

| Araç | Ne yapar |
|---|---|
| `hafiza_ara(sorgu, tur?, etiket?)` | Anahtar kelime araması (BM25). Başlık 3 kat, etiketler 2 kat ağırlıklı. Türkçe ekler için kelimenin ilk 5 harfi de eşleşir ("kahvemi" → "kahve"). Boş sorgu en yeni notları verir. |
| `hafiza_oku(yol)` | Yol (`Kullanici/Kahve tercihi.md`) ya da başlık ile okur |
| `hafiza_yaz(baslik, icerik, tur, etiketler, baglantilar)` | Oluşturur ya da aynı başlıklı notu günceller. Güncelleme gövdeyi değiştirir; modele "tamamını yaz, eklemek için `hafiza_ekle`" denir. |
| `hafiza_ekle(yol, metin)` | Nota ekler, yoksa oluşturur. `Gunluk/2026-11-24` o günün günlüğüdür. |
| `hafiza_sil(yol)` | `.cop/`'a taşır. Friday önce onay ister. |
| `hafiza_ozet()` | Kompakt özet (MCP istemcileri için) |

Arama `hafiza.Search` sınıfındadır: belgeler girer, sıralı liste çıkar. Gömme (embedding) tabanlı arama ileride aynı arayüzle eklenebilir.

### Hangi istemciye nasıl ulaşıyor

- **ikiz sohbeti:** Yerel model araçları doğrudan alır. Sohbette "🧠 hafıza" olayları görünür ve mesajla birlikte kaydedilir.
- **Harness'ler:** Her harness'in açtığı `mcp_local.py`'de `hafiza_*` araçları var. Yönerge ve özet her birine kendi yolundan verilir:
  - opencode: `instructions` dosyası
  - Goose: MCP sunucusunun talimatları
  - pi: kendi klasöründeki `AGENTS.md`. Kullanıcının yazdığı bir `AGENTS.md` asla değiştirilmez.
  - Hermes: `agent.environment_hint`
- **Friday:** Araçlar Friday'in araç listesinde; özet sistem metninde.
- **Mesajlaşma geçidi:** LLM → Mesajlaşma → Araçlar'da "ikiz hafızası (ortak)" seçeneği. Varsayılan açık.
  - Geçide ayrı ve sınırlı bir MCP sunucusu verilir: `mcp_local.py`, `IKIZ_MCP_TOOLS=hafiza`. Hermes onu `mcp-ikiz-hafiza` araç seti olarak görür.
  - Telefondan gelen mesaj yalnızca not arar, okur ve yazar. `ask_claude`, terminal ve dosya araçları yine kapalı.
- **Claude:** ikiz'in MCP sunucusunda (`/mcp`) `hafiza_*` araçları var. ikiz'in başlattığı Claude oturumlarının sistem metnine yönerge ve özet eklenir (`--append-system-prompt`).

## Otomatik davranış

Panelde Hafıza → Ayarlar → İstemciler. Her istemci için iki anahtar var; varsayılan olarak hepsi açık:

- **Başta özet ver:** Sohbet başında kompakt bir özet verilir: önce `Kullanici/` notları (her biri en fazla ~240 karakter), sonra diğer notların başlıkları, son 3 günlük.
  - Üst sınır 800 token (~2800 karakter). PC2 saniyede ~20 token okur; büyük metin enjekte edilmez.
  - Ayarlardan değiştirilebilir.
- **Kendisi yazsın:** Modele kısa bir yönerge verilir. Kalıcı tercihleri, proje bilgilerini ve kararları kaydet; önce ara, varsa güncelle; geçici şeyleri ve sırları kaydetme. Ayrıca sohbet sonunda `Gunluk/`'e kısa bir özet yazılır:
  - **ikiz sohbeti:** 30 dk sessiz kalan sohbetin yeni kısmı yazılır (başlık, ilk istek, son cevabın ilk cümlesi). Bunu ajan 10 dakikada bir yapar.
    - Özet modelsizdir: GPU kullanmaz, yavaş PC'yi bekletmez.
    - Hangi sohbetin nereye kadar özetlendiği `llm-chats/hafiza-gunluk.json`'da tutulur. Bu dosya sohbetin kendi dosyasına yazılmaz, yoksa sohbet listede yukarı kayardı.
  - **Friday:** Friday kapanınca ya da 10 dk sessizlikten sonra yeni konuşma başlarken komutların listesi ve son cevap yazılır.
  - **Harness'ler, geçit, Claude:** Sohbetin sonunu ikiz göremez. Yönerge modele "anlamlı bir sohbetin sonunda `hafiza_ekle` ile günlüğe özet ekle" der.

Araçların kendisi hafıza açıkken her istemcide durur. Anahtarlar yalnızca otomatik davranışı açıp kapatır. "Hafıza açık" anahtarı kapalıysa araçlar "hafıza kapalı" döner. Harness'ler ve geçit ayarı bir sonraki açılışta alır.

## Güvenlik

- **Sırlar:** Her yazımdan önce maskelenir ve `[GİZLİ: tür]` olur. Yazan modele "sırlar kaydedilmedi, maskelendi" uyarısı döner; panelde "maskelendi" etiketi görünür. Yakalanan desenler:
  - API anahtarları (`sk-…`, `sk-ant-…`, `ghp_…`, `github_pat_…`, `AKIA…`, `AIza…`, `xox…`, `hf_…`, `glpat-…`)
  - Telegram bot token'ı, JWT, `Bearer …`, özel anahtar blokları
  - "parola/şifre/password/token/api key: değer" kalıpları (ekli hâlleri de: "parolam:")
  - Luhn'u tutan kart numaraları, TR IBAN
- **Yol güvenliği:**
  - Yalnızca kasanın içindeki `.md` dosyaları okunup yazılır.
  - `..`, mutlak yollar, gizli klasörler (`.git`, `.ikiz`, `.cop`, `.env`, `.ssh`) ve kasa dışına çıkan bağlantılar reddedilir.
  - Model yalnızca beş klasöre yazabilir.
- **Kaynak kaydı:** Her yazım şunlarla `.ikiz/yazimlar.jsonl`'e ve git commit mesajına yazılır:
  - istemci (`sohbet`, `harness:opencode`, `friday`, `gecit`, `claude`, `panel`)
  - model
  - PC
- **Boyut:** Not en fazla 64 KB, tek ekleme en fazla 16 KB (ayarlanabilir).

## Claude için kayıt

Kullanıcının global Claude Code ayarına ikiz dokunmaz. Hafıza araçları ikiz'in mevcut `ikiz` MCP sunucusundadır:

- O sunucu Claude Code'a zaten kayıtlıysa (ikiz kurulumu bunu yapar) yapılacak bir şey yok. Yeni araçlar bir sonraki Claude oturumunda görünür.
- Kayıtlı değilse bu PC'de, ikiz klasöründe bir kez şunu çalıştır:

```powershell
uv run python -m ikiz.kur --mcp-only
```

Bu komut `ikiz` sunucusunu kullanıcı kapsamında `http://127.0.0.1:7777/mcp` olarak kaydeder. Kontrol için `claude mcp list` çalıştır; `ikiz` görünmeli. ikiz'in panelden başlattığı Claude oturumları hafızayı her durumda kendi bağlantılarıyla kullanır.

## API

Her uç tüm PC'lerde vardır; sahip olmayan PC isteği sahibine iletir.

| Uç | Ne yapar |
|---|---|
| `GET /api/hafiza` | Sahip PC, yol, not sayısı, git durumu, ayarlar |
| `POST /api/hafiza/settings` | `owner`, `path`, `enabled`, `summary_tokens`, `max_note_kb`, `max_append_kb`, `clients: {istemci: {oku, yaz}}` |
| `POST /api/hafiza/op/<ara\|oku\|yaz\|ekle\|sil\|ozet>` | `{args, kaynak}`. Model araçlarının tek yolu. |
| `GET /api/hafiza/ozet?istemci=` | Bir istemcinin sistem metnine giden blok (yönerge + özet) |
| `GET /api/hafiza/notes?q=&tur=&etiket=` | Panel (yalnızca sahip PC'de) |
| `GET /api/hafiza/note?yol=`, `POST /api/hafiza/note` | Panel (yalnızca sahip PC'de) |
| `POST /api/hafiza/delete` | Panel (yalnızca sahip PC'de) |
| `GET /api/hafiza/recent` | Panel (yalnızca sahip PC'de) |

## Testler

- `python -m unittest tests.test_hafiza`: kasa, git, çöp, yol güvenliği, sır maskeleme, boyut, eşzamanlı yazım, BM25, özet sınırı, kapalı sahip, modellere kapalı PC. Geçici klasörde çalışır.
- `python -m unittest tests.test_gateway`: geçidin hafıza sunucusu yalnızca hafıza araçlarını alıyor mu, `mcp-ikiz-hafiza` araç seti doğru mu.
- `scripts/hafiza_e2e.py`: test ajanı (kendi config'i, portu ve kasası) ile uçtan uca.
  - Model: llm.server_port'ta `scripts/friday_mock_llm.py` ya da gerçek bir `llama-server`.
  - 1. aşama: "bunu hatırla" → not, frontmatter, git, kaynak; yeni sohbette hatırlama; Claude MCP; harness `mcp_local`; geçit kipi; Friday; sır maskeleme.
  - 2. aşama (ajan yeniden başlatıldıktan sonra): hâlâ hatırlıyor; günlük özetleri.
  - Gerçek modelle denendi: gemma-4-e4b, CPU'da (`--device none`), PC1, 2026-11-24. Sonuç 14/14 + 3/3.
    - Model "hatırla"da notu kendisi yazdı.
    - Yeni sohbette ve ajan yeniden başladıktan sonra hatırladı.
    - Friday önce aradı, sonra yazdı.
    - Parolayı kaydetmeyi kendisi reddetti.
