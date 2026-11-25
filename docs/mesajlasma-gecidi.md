# Mesajlaşma geçidi (Telegram, WhatsApp)

Panelin **LLM → Mesajlaşma** sekmesi, Hermes Agent'ın mesajlaşma geçidini (`hermes gateway`) seçilen PC'de
çalıştırır. Telefondan Telegram ya da WhatsApp ile yazılan mesaj o PC'deki Hermes'e, oradan seçilen PC'deki yerel
modele (ikiz'in LLM proxy'si üzerinden) gider. Kod: `ikiz/gateway.py`, `ikiz/api_gateway.py`, `ikiz/wincred.py`,
`ikiz/web/gateway.js`.

## Kurulum (bir kez)

1. **LLM → Kurulum**: o PC'de *Hermes Agent* (0.19.0+mcp+msg: Telegram/WhatsApp bağımlılıklarıyla) ve WhatsApp
   kullanılacaksa *WhatsApp köprüsü (Hermes)* kurulur. İkisi de sabit sürümlü: Python paketleri
   `locks/hermes-requirements.txt` (hash'li), köprü `locks/hermes-whatsapp` (Hermes v2026.7.20 / 0.19.0'ın
   `scripts/whatsapp-bridge` kaynağı, commit 3ef6bbd, MIT; npm paketleri `npm ci` ile kilit dosyasından).
2. **Model**: modelin çalıştığı PC ve model seçilir (en az 64k context; Hermes daha azını kabul etmez). Geçit
   modeli başlatmaz; o PC'de model çalışıyor olmalı. PC2'nin RAM'i dar olduğundan öneri: geçit PC2'de, model PC1'de
   (ör. Qwen3.6 35B-A3B · PC1 tek · 64k).
3. **Telegram**: aşağıdaki "Telegram'ı 3 adımda bağla" bölümü. Token Windows Kimlik Bilgisi Yöneticisi'nde
   (`ikiz/hermes-gateway/telegram-bot-token`) saklanır; config'e, kayıtlara ya da API cevaplarına yazılmaz, geçide
   yalnızca ortam değişkeniyle verilir. Yalnızca girilen kullanıcı kimliğine cevap verilir.
4. **WhatsApp**: mod (kendi numaranla kendine yazma ya da ayrı bot numarası) ve kendi numaran (ülke koduyla, +
   olmadan) girilir, *QR ile eşleştir* ile panelde çıkan QR telefondan okutulur (Ayarlar → Bağlı cihazlar → Cihaz
   bağla). Oturum `tools\hermes\home\ikiz-gateway\platforms\whatsapp\session` içindedir; *Eşleşmeyi kaldır* onu siler
   (telefondaki bağlı cihaz listesinden de kaldırmak gerekir). WhatsApp resmi olmayan WhatsApp Web bağlantısıyla
   (Baileys) çalışır; küçük bir hesap kısıtlama riski vardır.
5. **Başlat**. İstenirse "oturum açılınca otomatik başlat" işaretlenir: ikiz o PC'de başlayınca geçit de başlar.

## Telegram'ı 3 adımda bağla

Panel → Mesajlaşma → Telegram kartı. Önce Modeller'den en az 64k context'li bir model başlat.

1. **Bot ve token**: Telegram'da **@BotFather**'a `/newbot` yaz, bota bir ad ve `_bot` ile biten bir kullanıcı adı
   ver. BotFather'ın verdiği token'ı (`123456789:AA...` biçiminde) kartın 1. alanına yapıştır. Token'ı kimseyle
   paylaşma; sızarsa BotFather'da `/revoke` ile yenile.
2. **Kullanıcı kimliğin**: Telegram'da kendi botuna herhangi bir mesaj at, sonra *Kimliğimi bul*'a bas ve listede
   kendini seç (geçit kapalıyken çalışır). Ya da **@userinfobot**'a yaz; verdiği sayıyı 2. alana gir. Bot
   yalnızca bu kimliğe cevap verir.
3. **Bağla → Test mesajı gönder**: *Bağla* token'ı saklar, Telegram'a botu sorar (`getMe`) ve geçidi başlatır.
   *Test mesajı gönder* ile bot sana Telegram'dan yazar. Sonra bota bir soru sor; cevabı yerel model verir.

Uç noktalar: `POST /api/gateway/telegram/connect` (`{token?}`), `/telegram/test`, `/telegram/whoami`. Geçidin ev
kanalı (Hermes `TELEGRAM_HOME_CHANNEL`) kullanıcının kendi sohbetidir; böylece Hermes'in İngilizce `/sethome`
uyarısı çıkmaz.

### Sahte Telegram ile uçtan uca test

`scripts/telegram_sahte.py <port> <log.jsonl>` Bot API'yi taklit eder (`getMe`, bir kullanıcı mesajı veren
`getUpdates`, `sendMessage`'ı JSONL'e yazar). ikiz'i `IKIZ_TELEGRAM_API=http://127.0.0.1:<port>` ile başlatınca hem
panel uçları hem de Hermes (`platforms.telegram.extra.base_url`) gerçek Telegram yerine ona gider. 25 Kasım 2026
denemesi (PC1, Qwen3.6 35B-A3B 64k, sahte token): *Kimliğimi bul* 111222333'ü buldu, *Bağla* geçidi başlattı, bot
"2 artı 2 kaç eder?" sorusuna 8 sn'de "Dört" diye cevap verdi, test mesajı gitti; token config.yaml'da ve geçit
kaydında yoktu.

## Güvenlik

- Mesajlaşmada açılabilen araçlar yalnızca: hafıza, yapılacaklar, geçmiş sohbet araması, seçenekli soru, web
  (sağlayıcı anahtarı gerekir) ve görsel inceleme. Komut çalıştırma, dosya okuma/yazma, kod çalıştırma, tarayıcı,
  alt ajan, zamanlanmış görev, beceriler ve MCP sunucuları (ask_claude, kariyer) hiç verilmez; bu yüzden uzaktan
  gelen mesaj `.env`, token dosyaları ya da `.ssh` gibi dosyalara ulaşamaz. Onay modu `manual`.
- Slash komutları kısıtlı: `/new /reset /retry /undo /stop /status /title /resume /sessions /usage /compress
  /reasoning /btw /help /whoami`. `/update`, `/model`, `/sethome`, `/rollback`, `/reload-mcp`, `/bg` ve beceri
  komutları kapalı (Hermes'in `allow_admin_from` kapısı, hiç kimsenin sahip olmadığı bir kimlikle açılır).
- Yalnızca girilen Telegram kimliğine / WhatsApp numarasına cevap verilir; yabancı mesajlar sessizce yok sayılır
  (`unauthorized_dm_behavior: ignore`), WhatsApp grupları kapalıdır.
- Diğer tüm Hermes platformları (Discord, Slack...) config'te açıkça kapatılır; ortamdan kalan bir anahtar onları
  açamaz.
- Hermes'in config'i (`tools\hermes\home\ikiz-gateway\config.yaml`) her başlatmada ikiz tarafından yeniden yazılır.

## Kayıtlar ve durum

- Geçidin çıktısı: `logs\hermes-gateway.log` (panelde *Kayıt*; token biçimindeki her şey maskelenir).
- Platform durumu Hermes'in `gateway_state.json` dosyasından okunur (bağlı / yeniden deniyor / hata).
- Geçit ikiz yeniden başlasa da çalışmaya devam eder; ikiz onu pid + başlangıç zamanıyla tanır.

## Testler

`python -m unittest tests.test_gateway` (ikiz'in venv'iyle, depo kökünden): ayar doğrulama, Hermes config'i,
ortam değişkenleri, token maskeleme ve Kimlik Bilgisi Yöneticisi. Gerçek Telegram/WhatsApp bağlantısı token ve
telefon ister; onu kullanıcı yapar.
