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
3. **Telegram**: @BotFather'dan bot token'ı alınır, paneldeki gizli alana yapıştırılıp *Kaydet*'e basılır. Token
   Windows Kimlik Bilgisi Yöneticisi'nde (`ikiz/hermes-gateway/telegram-bot-token`) saklanır; config'e, kayıtlara
   ya da API cevaplarına yazılmaz, geçide yalnızca ortam değişkeniyle verilir. Kullanıcı kimliği (@userinfobot)
   kimlik alanına girilir; yalnızca o kimliğe cevap verilir.
4. **WhatsApp**: mod (kendi numaranla kendine yazma ya da ayrı bot numarası) ve kendi numaran (ülke koduyla, +
   olmadan) girilir, *QR ile eşleştir* ile panelde çıkan QR telefondan okutulur (Ayarlar → Bağlı cihazlar → Cihaz
   bağla). Oturum `tools\hermes\home\ikiz-gateway\platforms\whatsapp\session` içindedir; *Eşleşmeyi kaldır* onu siler
   (telefondaki bağlı cihaz listesinden de kaldırmak gerekir). WhatsApp resmi olmayan WhatsApp Web bağlantısıyla
   (Baileys) çalışır; küçük bir hesap kısıtlama riski vardır.
5. **Başlat**. İstenirse "oturum açılınca otomatik başlat" işaretlenir: ikiz o PC'de başlayınca geçit de başlar.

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
