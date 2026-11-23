# Friday: sesli asistan

Friday, ikiz'in sesli asistan modudur. Panelden açılır. Açıkken başında oturduğun PC'nin mikrofonunu dinler. "Friday" deyip bir şey söylediğinde komutunu yazıya çevirir ve ikiz'de çalışan yerel modele gönderir. Model cevap verebilir ya da ikiz'in araçlarıyla iş yapabilir. İstersen cevabı sesli de okur.

Panel: **Friday** sekmesi. Burada şunlar var:
- durum (Kapalı / Dinliyor / Uyandı / Düşünüyor / Konuşuyor / Cevap bekliyor)
- mikrofon seviyesi
- konuşma geçmişi
- onay düğmeleri
- yazılı komut kutusu
- ayarlar

Friday bir PC'de dinlerken sol menüde "Friday"in yanında 🎙 görünür.

## Kullanım

1. **Friday** sekmesini aç. "Dinleyen PC (mikrofon)" seçili değilse panelin açıldığı PC seçilir (PC1).
2. "Friday bileşenleri kurulu değil" yazıyorsa **Kur** düğmesine bas. Ne kurulduğu aşağıda yazıyor. Kurulum birkaç dakika sürer.
3. **Friday'i aç** düğmesine bas. Ekranın sağ altında "● Friday dinliyor" etiketi çıkar.
4. Komutu ver, örneğin: "Friday, PC2 açık mı?", "Friday, PC2'de not defterini aç", "Friday, Deskflow'u başlat".
   - Uyandırma kelimesi ve komut tek nefeste söylenebilir.
   - Ya da önce "Friday" de, bipi duy, sonra komutu söyle. Bip sonrası 6 sn içinde konuşman gerekir.
5. Silme, durdurma, kapatma gibi bir işte Friday önce sorar: "…yapayım mı?" Cevap için üç yol var:
   - "evet" ya da "hayır" de; uyandırma kelimesi gerekmez, 10 sn beklenir.
   - Paneldeki **Onayla** / **İptal** düğmesine bas.
   - Cevap gelmezse iş iptal edilir.
6. Kapatmak için:
   - **Hızlı kapat** düğmesine bas,
   - ya da "Friday, kapan" de.

Yazılı komut kutusu sesli komutla aynı yoldan gider; mod kapalıyken de çalışır. Sesli cevap açıksa yazılı komutun cevabı da okunur.

## Mimari

```
PC1 (mikrofon burada)                                 STT PC (PC1 ya da PC2)      TTS PC (PC1 ya da PC2)
┌──────────────────────────── friday_worker.py ─┐
│ mikrofon → 16 kHz → Silero VAD → konuşma parçası │
│   └→ Whisper tiny.en (CPU) "friday" var mı?      │  yok → parça unutulur (hiçbir yere gitmez)
│        var → uyandırma kelimesinden itibaren     │
│        kayıt, sessizlikte (900 ms) biter ────────┼─→ /api/friday/stt (Whisper) ─┐
└──────────────────────────────────────────────────┘                              │
friday.py: metni temizle (Friday, ııı/şey, altyazı halüsinasyonu) ←────────────────┘
   → çalışan yerel model (llama-server, ikiz proxy'si üzerinden, client "friday")
   → araç çağrıları (pc_status, open_app, run_command, …); riskliyse onay bekle
   → cevap metni → /api/friday/tts (Piper) → WAV → PC1'in hoparlörü/kulaklığı
```

- `ikiz/friday_worker.py`: ses süreci. Mikrofon, VAD, uyandırma kelimesi, STT, TTS ve çalma burada. Kendi Python ortamıyla çalışır: `tools/friday/venv`. ikiz'den hiçbir şey import etmez; ajanla stdin/stdout üzerinden JSON satırlarıyla konuşur. Ağır paketler (CTranslate2, onnxruntime, Piper) bu yüzden ajanın sürecine hiç yüklenmez; kurulu değilse ajan etkilenmez.
- `ikiz/friday.py`: ajandaki denetleyici. İşleri:
  - durum ve ayarlar (`config.json` → `friday`), geçmiş
  - STT/TTS'yi seçilen PC'ye yönlendirme
  - yerel modelle araçlı konuşma, onay akışı
  - başka PC'lerin kullandığı STT/TTS servisleri
- `ikiz/api_friday.py`: `/api/friday*` uçları.
- `ikiz/web/friday.js` ve `friday.css`: panel sekmesi.
- Kurulum: `toolbox.py`'nin `friday` aracı (`tools_manifest.json`).
  - Python 3.12 venv'i, `ikiz/locks/friday-requirements.txt` ile `uv pip install --require-hashes` kurulur (her paket sha256'lı). ~2,3 GB.
  - GPU için NVIDIA'nın cuBLAS ve cuDNN pip paketleri (CUDA 12) de bu venv'e gelir; sistem çapında CUDA kurulumu gerekmez. Ses süreci açılışta bu DLL klasörlerini Windows'a gösterir. Bunlar olmadan CTranslate2 `cublas64_12.dll` bulamıyordu.
  - Kilit değişince (sürüm etiketi `tools_manifest.json`'da) panel "Güncelle" der; tek tuşla yeniden kurulur. Dinleme açıkken güncellenmez.
  - Modeller `tools/friday-models/` altındadır (whisper/, piper/). Resmi Hugging Face depolarından indirilir:
    - Whisper: `Systran/faster-whisper-*`, `mobiuslabsgmbh/faster-whisper-large-v3-turbo`
    - Piper: `rhasspy/piper-voices`
- Ajan kapanınca ses süreci de öldürülür. Ses süreci ajanın stdin'i kapanınca kendiliğinden de çıkar. Mikrofon ajandan uzun yaşamaz.

### API

Tüm uçlar `/api/friday` altında:

| Uç | Ne yapar |
|---|---|
| `GET /api/friday?since=<id>` | Durum ve `since`'ten sonraki geçmiş |
| `GET /models` | O PC'de indirilmiş modeller, kurulum durumu |
| `POST /settings` | Ayarları değiştirir; alanlar aşağıda |
| `POST /start`, `POST /stop` | Dinlemeyi açar/kapatır. `start` için `{inject: true}`: mikrofon açılmaz, test sesi beklenir |
| `POST /ask {text}` | Yazılı komut |
| `POST /confirm {yes}` | Bekleyen onaya cevap |
| `POST /clear` | Geçmişi temizler |
| `POST /quiet` | Okunan cevabı susturur |
| `POST /stt {pcm, model, device, language, prompt}` | Başka PC'nin Friday'i bu PC'yi STT için seçince çağrılır. `pcm`: base64, 16 kHz mono int16 |
| `POST /tts {text, voice, length_scale}` | Aynı şekilde TTS için; base64 WAV döner |
| `POST /inject {wav, realtime}` | Testler için: WAV'ı mikrofon duymuş gibi verir |
| `POST /install`, `POST /download {kind, name}` | Bileşenleri ya da tek bir modeli kurar |

## Seçilen modeller ve gerekçeler

### Uyandırma kelimesi: Silero VAD + Whisper tiny.en (CPU)

Seçenekler:

- **Porcupine:** Özel kelime için Picovoice konsolunda hesap ve AccessKey gerekir; 2026'da ücretsiz katmanı da kapandı. Yerel ve ücretsiz değil.
- **openWakeWord:** Hazır modellerinde "friday" yok. Özel model eğitmek için binlerce sentetik örnek ve gürültü veri setleri (GB'larca) gerekir; saatler süren bir iş. Türkçe aksan için ayrıca veri üretmek gerekir.
- **Küçük STT ile anahtar kelime yakalama (seçilen):**
  - Silero VAD sürekli çalışır: 512 örneklik çerçevede ~0,1 ms, oda sessizken başka hiçbir şey çalışmaz.
  - Yalnızca konuşma varken Whisper `tiny.en` (39M parametre, int8, 2 CPU çekirdeği) son 3 sn'lik pencereyi yazıya çevirir. Pencere başına ~0,15–0,2 sn.
  - Kelime zaman damgalarıyla "friday" aranır. Eşleşmeyi kolaylaştıran iki şey var:
    - `initial_prompt="Friday."`
    - harf düzeltme toleransı: kelime başına %20 düzenleme mesafesi, "fry day" gibi bölünmeler de birleştirilir.
  - Uyandırma kelimesinin başlangıcı bulunur. Ondan önceki ses atılır.

Ölçümler (sentezlenmiş ses):

| Söylenen | Ses | tiny.en (+istem) sonucu |
|---|---|---|
| "Fraydey, PC iki açık mı?" | TR | Friday ✓ |
| "Frayday not defterini aç" | TR | Friday ✓ |
| "Hey Fraydey, müzik aç" | TR | Friday ✓ |
| "Friday, is PC two on?" | EN | Friday ✓ |
| "Friday." (tek başına) | EN ve US | Friday ✓ |
| "Fraydey." / "Fraydi." / "Frayday." | TR | Friday ✓ |
| "Bugün hava çok güzel…" | — | uyanmadı ✓ |
| "Cuma günü toplantı var" | — | uyanmadı ✓ |
| "I need a free day tomorrow" | — | uyanmadı ✓ |
| "Fried rice is my favorite" | — | uyanmadı ✓ |

Bilinen durum: Türkçe Piper sesi İngilizce yazılışı tek başına harf harf okuyunca ("Fri-da-y" → "Free die") yakalanmıyor. İnsanlar böyle söylemiyor ama gerçek seste kaçırırsa ayarlardan uyandırma kelimelerine o yazılışı eklemek yeter (ör. `friday, fraydi`).

"Yalnızca cümle başında ya da duraksamadan sonra" ayarı varsayılan olarak açıktır. Açıkken "see you on Friday" gibi akan bir cümle Friday'i uyandırmaz.

`base.en` daha yavaş (~2 kat) ve Türkçe okunuşta daha kötüydü. `tiny.en` seçildi.

### Konuşma tanıma (STT): faster-whisper

- **Varsayılan: `large-v3-turbo`, cihaz otomatik.** GPU varsa float16 ile çalışır. Türkçe ve İngilizce'de large-v3'e yakın doğruluk, ~8 kat hız.
- **distil-large-v3 seçilmedi:** yalnızca İngilizce.
- **GPU yoksa, doluysa ya da CUDA kütüphanesi eksikse:** Friday kendiliğinden CPU'da `small` int8'e geçer.
  - CPU ölçümü: 2–3,5 sn'lik komut ~1,6 sn'de çözüldü.
- **GPU ölçümü (PC1, RTX 5070 Ti):** model 1,2 sn'de yükleniyor, 2,4 sn'lik komut 0,2 sn'de çözülüyor. Doğruluk CPU `small`'dan belirgin şekilde iyi ("PC2 açık mı?" CPU'da "PG2 açıkma", GPU'da doğru).
- **Dil:**
  - Varsayılan "otomatik"tir: Whisper'ın dil olasılıklarından yalnızca Türkçe ve İngilizce karşılaştırılır. Kısa komutun Azerice vb. sanılmasını önler.
  - Onay cevabında (evet/hayır) dil sorunun dilinden alınır. Tek kelimelik "Evet." otomatik tespitte İngilizce sanılıyordu.
- **İstem (prompt):** PC adları, ikiz, Deskflow, Claude. "PC2"nin "PC iki" yerine "PC2" yazılmasını sağlar.
- **Hangi PC'de çalışacağı panelden seçilir.** Komut sesi o PC'ye LAN üzerinden gider ve hiçbir yere kaydedilmez.

### Ses sentezi (TTS): Piper (CPU)

- **Türkçe (varsayılan): `tr_TR-ilkiz-medium`, kadın sesi.** rhasspy/piper-voices'ta Türkçe kadın sesi yok; bu, topluluğun eğittiği bir Piper sesi ([ilkeraktuna/piper-tts-tr-ilkiz-medium](https://huggingface.co/ilkeraktuna/piper-tts-tr-ilkiz-medium), MIT). Yalnızca ONNX + JSON dosyasıdır, kod çalıştırmaz. Sabit bir sürümden (commit `ecf42bc`) indirilir ve sha256 ile doğrulanır.
  - Anlaşılırlık ölçümü: 5 Türkçe cümle sentezlenip large-v3-turbo ile geri yazıya çevrildi. Kelime benzerliği ilkiz 0,86, dfki 0,84. Sayılar ("altmış iki" → "62") iki skoru da aşağı çekiyor.
  - `tr_TR-dfki-medium`: Piper'ın resmi Türkçe sesi; erkek sesi, robotumsu. Ayarlardan seçilebilir.
  - Değerlendirilen başka bir kadın sesi: Canora Turkish (Kokoro tabanlı, "elif"). Daha anlaşılır olduğu söyleniyor ama kendi Python fonem dönüştürücüsünü (`g2p_tr.py`) çalıştırmak gerekiyor; şimdilik eklenmedi.
- **İngilizce:** `en_GB-cori-high`. Kadın sesi, doğal.
- **Hız:** CPU'da gerçek zamandan ~50–70 kat hızlı (12 sn'lik cevap 0,18 sn'de sentezlendi). GPU gerekmez.
- **Cevabın dili:** metinden tahmin edilir (Türkçe harfler ve sık kelimeler), ses ona göre seçilir. Markdown, kod, bağlantı ve emoji okunmadan önce temizlenir.
- **Değerlendirilip ertelenenler:**
  - EMA Lightning (Apache 2.0) ve Ahenk Cep (CC BY 4.0): 2026'da çıkan, 8,6M parametreli Türkçe-özel CPU modelleri. Daha doğal olabilirler ama PyTorch ister ve tek seslidir; Ahenk, Hugging Face'ten Python kodu çalıştırır. Sabah dinleyerek karşılaştırılması önerilir.
  - XTTS-v2 ve Chatterbox Multilingual: Türkçe destekler, daha doğal, ama GPU ister.
  - Kokoro: Türkçe yok.

### Yerel model

- Friday kendi modelini getirmez; LLM bölümünde çalışan modeli kullanır.
  - Seçim: "çalışan herhangi biri" (önce bu PC'deki) ya da belirli bir PC.
  - ikiz'in başlatmadığı, elle açılmış bir llama-server da kullanılır.
- İstekler o PC'nin proxy'sinden `friday` istemci adıyla geçer. Bu yüzden LLM bölümündeki istek kaydında ve canlı t/s'te görünürler.
- Düşünme kapalıdır (`thinking: off`), cevap en fazla 400 token. Kısa ve hızlı cevap içindir.
- Model çalışmıyorsa Friday bunu söyler. LLM bölümünde son kullanılan model kayıtlıysa "Son kullandığın X modelini başlatayım mı?" diye sorar. "Evet" denirse modeli başlatır, hazır olunca ilk komutu yapar.

### Araçlar (modelin yapabildikleri)

| Araç | Ne yapar | Onay |
|---|---|---|
| `pc_list` | PC'ler, açık mı, modellere açık mı | — |
| `pc_status` | CPU, RAM, GPU, en çok CPU kullanan işlemler | — |
| `open_app` | Uygulama, dosya, klasör ya da URL açar (`Start-Process`) | — |
| `run_command` | PowerShell komutu çalıştırır | Değişiklik yapan her komut |
| `find_files` | Dosya arar (glob) | — |
| `deskflow` | Başlatır / durdurur / durumunu verir | Durdurma |
| `audio_bridge` | Görüşme köprüsünü açar / kapatır / durumunu verir | Kapatma |
| `llm_status` | Hangi modelin nerede çalıştığı | — |
| `llm_start` | Model başlatır | — |
| `llm_stop` | Modeli durdurur | Evet |
| `ask_claude` | Claude'a danışır (mevcut `llm_claude.ask`) | — |
| `friday_off` | Dinlemeyi kapatır | — |

`run_command` için "değişiklik yapan" ne demek:

- Onaysız çalışanlar: yalnızca okuyan fiiller (`Get-*`, `Test-*`, `Select-*`, `Sort-*`, `Measure-*`, `nvidia-smi`, `ipconfig`, `tasklist`…) ve `Start-Process`.
- Komut `;` ve `|` ile parçalara bölünür; her parça tek tek denetlenir.
- Bunlar her zaman onay ister: dosyaya yazma (`>`), `iex`, `-Verb RunAs`, `Remove-*`, `del`, `rm`.

`models_allowed=false` olan PC'ye dokunacak her araç önce onay ister ("PC2 modellere kapalı… Yine de … yapayım mı?"). Onaylanırsa panelin kendi yolundan yapılır (`/api/run`, `/api/status`): kullanıcı bizzat istemiş olur. Yerel modeli arama kapalı PC'leri atlar (LLM bölümünün MCP araçlarıyla aynı kural).

## Gizlilik

- **Mikrofon yalnızca mod açıkken açılır.** Ajan yeniden başlayınca Friday kapalı başlar (ses köprüsünün mikrofonu gibi, kendiliğinden açılmaz).
- **Uyandırma kelimesinden önceki ses** yalnızca ses sürecinin belleğinde durur: en fazla son 0,4 sn ön tampon ve süren konuşma parçası. "Friday" içermeyen parça biter bitmez atılır. Diske yazılmaz, ajana bile gönderilmez.
- **Komut sesi** (uyandırma kelimesinden sessizliğe kadar) STT için seçilen PC'ye gider. Bu PC ya da LAN'daki diğer ikiz PC'sidir; internete çıkmaz. Kaydedilmez.
- **Dinliyor göstergeleri:**
  - Panelde durum ve menüde 🎙.
  - Ekranda sağ altta her zaman üstte duran "● Friday dinliyor" etiketi; renk durumla değişir. Ayarlardan kapatılabilir.
- **Kayıt saklama** (ikisi de varsayılan kapalı):
  - "Konuşma metnini diske kaydet" → `friday-data/history.jsonl`
  - "Komut seslerini kaydet" → `friday-data/audio/*.wav`. Yalnızca komutlar kaydedilir, öncesindeki ses asla.
  - Kapalıyken geçmiş yalnızca bellekte durur (son 100 kayıt) ve ajan yeniden başlayınca silinir.
- **Friday kendi sesini duymaz:** konuşurken ve düşünürken dinleme durur (yarı çift yönlü).

## Ayarlar (`config.json` → `friday`)

| Alan | Varsayılan | Not |
|---|---|---|
| `mic_device` / `out_device` | `""` | Windows varsayılanı |
| `wake_words` | `["friday"]` | Virgülle birden çok |
| `tolerance` | 0.2 | Harf başına düzenleme mesafesi; 0 = birebir |
| `start_only` | true | Cümle başı ya da duraksama şartı |
| `kws_model` | tiny.en | Her zaman CPU |
| `silence_ms` | 900 | Komut sonu |
| `wait_s` | 6 | Tek başına "Friday"den sonra bekleme |
| `max_command_s` | 20 | |
| `beep` | true | |
| `overlay` | true | |
| `stt_pc` | `""` | `""` = bu PC |
| `stt_model` | large-v3-turbo | |
| `stt_device` | auto | auto / cuda / cpu |
| `stt_language` | auto | auto / tr / en |
| `voice_reply` | false | |
| `tts_pc` | `""` | |
| `voice_tr` | tr_TR-ilkiz-medium | Kadın sesi |
| `voice_en` | en_GB-cori-high | |
| `speed` | 1.0 | |
| `volume` | 100 | |
| `llm_pc` | `""` | Herhangi biri |
| `max_tokens` | 400 | |
| `instructions` | `""` | Sistem istemine eklenir |
| `confirm_s` | 10 | |
| `keep_history` | false | |
| `keep_audio` | false | |

## Testler

Mikrofonsuz testler: cümleler Friday'in kendi TTS'iyle sentezlenir, sessiz oda gürültüsüyle doldurulur ve `/api/friday/inject` ile dinleyiciye verilir. Bu kipte çalma "kuru"dur, hoparlörden ses çıkmaz.

```powershell
# test ajanı: kendi config'i, kendi portu, eşsiz (canlı ajanlara dokunmaz)
$env:IKIZ_CONFIG="C:\temp\friday-test\config.json"; $env:IKIZ_HOST="127.0.0.1"; uv run python -m ikiz
# config.json: {"name":"TEST1","port":7791,"token":"test-friday-token","peers":[],"audio_port":7792,
#               "llm":{"server_port":7795},"friday":{"stt_model":"small","stt_device":"cpu"}}
uv run python scripts/friday_mock_llm.py 7795 C:\temp\friday-test\mock.jsonl          # sahte model (araç çağırır)
uv run python scripts/friday_e2e.py http://127.0.0.1:7791 test-friday-token --mock-log C:\temp\friday-test\mock.jsonl --gpu   # --gpu: STT large-v3-turbo GPU'da
$env:IKIZ_CONFIG="C:\temp\friday-test\config.json"; uv run python scripts/friday_unit.py   # metin kuralları, kapalı PC
```

`friday_e2e.py` sahte model olmadan çalıştırılırsa "çalışan yerel model yok" cevabını sınar.
