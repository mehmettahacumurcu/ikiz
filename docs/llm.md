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
CUDA 12 paketini seçer). Var olan kurulum ezilmez; **Motoru güncelle** yeni sürümü ayrı bir klasöre kurar.
PC1 ile PC2'nin birlikte çalışabilmesi (RPC) için iki PC'de de aynı llama.cpp sürümü olmalı. Sürümler
farklıysa panel uyarır.

**Modeller:** Katalog `ikiz/llm_catalog.json` dosyasındadır. Her modelin yanında şunlar yazar: hangi PC'de
çalışacağı (PC1 tek / PC2 tek / PC1 + PC2), context aralığı, ölçülmüş hız ve o PC'de indirilmiş olup olmadığı.
Diskte bulunan ama katalogda olmayan `.gguf` dosyaları da "diskte bulundu" etiketiyle listelenir.
- **İndir:** Hugging Face'ten o profilin ana PC'sine (`<sürücü>:\llm\models`) indirir. Önce boyutu ve boş alanı
  sorar. 6 paralel parçayla iner; iptal edilirse kaldığı yerden devam eder.
- **Başlat:** Context boyutunu seç, Başlat'a bas. Profil PC1+PC2 ise ikiz önce PC2'de GPU paylaşımını
  (`ggml-rpc-server`) açar, sonra PC1'de modeli başlatır, ardından sohbet ekranına geçer. Model
  durdurulunca PC2'deki paylaşım da kapanır. Her PC'de aynı anda tek model çalışır; GPU'sunu paylaşan bir PC
  kendi modelini çalıştıramaz.
- **Sil:** Model dosyalarını o PC'den kalıcı olarak siler (onay ister).

**Sohbet:** Soldaki liste tüm PC'lerdeki yerel LLM sohbetlerini gösterir; aranabilir, açılabilir ve ✕ ile
silinebilir. Cevaplar akışlı gelir. Düşünme metni cevaptan ayrı, katlanabilir bir bölümde görünür.
- **Düşünme:** Kapalı / Düşük (~1k token) / Orta (~4k) / Yüksek (sınırsız). Her model kendi mekanizmasıyla
  ayarlanır: Qwen3.x'te `enable_thinking`, gpt-oss türünde `reasoning_effort`, bazılarında `/think` ve
  `/no_think`. Bütçe dolunca ikiz llama-server'a "düşünmeyi bitir" der (`reasoning_control`). Bütçeyi
  **Ayarlar** bölümünden token olarak da verebilirsin.
- **Context:** Çalışan modelin context'i seçilebilir; değiştirince model o boyutla yeniden başlar. Alttaki
  sayaç ne kadarının dolduğunu gösterir.
- **Ayarlar:** Sistem mesajı, sıcaklık, en çok token, düşünme bütçesi. Sohbetle birlikte kaydedilir.
- Sohbetler, paneli sunan PC'nin ikiz klasöründe (`llm-chats\<id>.json`) saklanır. Bir sohbet
  başka bir PC'de çalışan modelle de sürdürülebilir.

## Test edilenler (2026-11-15, ayrı test örnekleriyle)

| Ne | Sonuç |
|---|---|
| Qwen3.6 35B-A3B, PC1 tek, 64k | 21 sn'de yüklendi, sohbet ~130 t/s; Düşük, Kapalı ve bütçe kesme (40 token) çalıştı |
| Qwen3.8 27B, PC1 + PC2 (RPC), 32k | PC2 paylaşımı kendiliğinden açıldı, 34 sn'de yüklendi, ~22.7 t/s; durdurunca PC2 paylaşımı kapandı |
| Durdur düğmesi | Yarım cevap "durduruldu" olarak kaydedildi |
| Geçmiş | Kaydetme, yeniden açma ve silme çalıştı |
| İndirici | 11 MB'lık bir HF parçası 6 paralel parçayla indirildi |

## Canlı sisteme taşıma

Bu iş `claude/llm-bolumu-780a2e` dalında (`feat/uzak-gelistirme` tabanlı). Taşımak senin kararın:

1. **PC1** (`C:\ikiz`, git): dalı birleştir (`git merge claude/llm-bolumu-780a2e`), sonra ajanı yeniden başlat
   (`POST /api/restart`; ikiz bunu kendisi yapar, çalışan iş varsa önce uyarır). Yeni bağımlılık yok.
2. **PC2** (`D:\dev\ikiz`, git yok): `ikiz` klasörünün tamamını PC1'den kopyala (Dosyalar sayfası ya da
   `send_file`), sonra PC2 ajanını yeniden başlat.
3. Portlar değişmedi: model sunucusu 8080, GPU paylaşımı 50052. İki PC'nin güvenlik duvarında bu portlar
   zaten açık (`ikiz` kuralı).
4. `C:\llm\llm-baslat.ps1` (llama-server router) da 8080 portunu kullanır. İkisini aynı anda çalıştırma;
   panel bu durumu "ikiz dışında bir llama-server çalışıyor" diye gösterir.
5. PC1'de Windows Akıllı Uygulama Denetimi açık. Test sırasında bir kez llama.cpp DLL'lerini geçici olarak
   engelledi; sonra kendiliğinden geçti. Yeniden olursa Kurulum sekmesi bunu açıkça yazar. O zaman llama.cpp
   ancak Akıllı Uygulama Denetimi kapatılarak çalışır (Windows Güvenliği > Uygulama ve tarayıcı denetimi).
6. Test kalıntıları: PC2'de `D:\dev\ikiz-test-llm` klasörü silinebilir.

## Sonraki aşama için hazırlık (Claude ile konuşma)

- `ikiz/llm_chat.py` içindeki `complete(messages, pc, port, model, settings)` LAN'daki herhangi bir
  llama-server'a akışlı istek atar. Bir MCP aracı (ör. "yerel modele sor") doğrudan bunu kullanabilir.
- Mesajlarda `author` alanı var (`user`, `local`, ileride `claude`); böylece bir sohbette Claude ile yerel
  model sırayla konuşabilir, panel de bunları ayrı gösterebilir.
