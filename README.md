# ikiz

**Türkçe** · [**English**](README.en.md)

İki (veya daha fazla) Windows PC'yi tek panelden izleyip yönetmek için küçük bir ajan + web paneli.

Her PC'de bir ajan çalışır (`python -m ikiz`, port 7777). Panel herhangi bir ajandan açılır (`http://localhost:7777` ya da telefondan `http://<ip>:7777`) ve tüm PC'lere aynı anda bağlanır.

| Bölüm | Ne yapar |
|---|---|
| Genel bakış | CPU, RAM, GPU (kullanım, VRAM, sıcaklık, güç), diskler, ağ, en çok CPU kullanan işlemler |
| Claude | İki PC'deki canlı Claude Code oturumları (çalışıyor/bekliyor, klasör, son cevap, claude.ai bağlantısı) ve son oturumlar |
| Dosyalar | Yan yana iki PC; sürükle-bırak ile yükle, satırı diğer panele sürükleyerek PC'ler arası gönder |
| Terminal | Seçilen PC'de PowerShell komutu |
| Klavye / Mouse | Deskflow durumu, başlat/durdur |
| Ses | Bir PC'de çalan sesi (WASAPI loopback) diğer PC'nin hoparlöründen çal |
| LLM | llama.cpp kur, `rpc-server` ile GPU'yu paylaş, `llama-server` ile modeli iki GPU'ya bölerek çalıştır, hızlı test |
| Bildirimler | Claude işi bitince, GPU ısınınca, disk dolunca, PC bağlantısı kopunca |

## Claude ajanları için MCP

Her ajan `/mcp` adresinde bir MCP sunucusu da sunar. `kur.ps1` her PC'nin sunucusunu (`ikiz-pc1`, `ikiz-pc2`, …) Claude Code'a kullanıcı kapsamında kaydeder; böylece hangi PC'de açılırsa açılsın her Claude oturumu iki makinede de şu araçları kullanabilir:

`run_command`, `pc_status`, `read_file`, `write_file`, `list_dir`, `send_file`, `transfer_status`, `claude_sessions`, `notify`

## Kurulum

İlk PC:

```powershell
git clone https://github.com/mehmettahacumurcu/ikiz.git D:\dev\ikiz
cd D:\dev\ikiz
powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC2
```

Diğer PC (token'ı ilk PC'nin panelinde Kurulum sayfasından kopyala):

```powershell
powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC1 -Token <token> -Esler "PC2=http://<ip>:7777"
```

Ajanlar aynı token'ı paylaştıkları sürece yerel ağda birbirlerini UDP yayınıyla (7779) otomatik bulur; DHCP IP değiştirse bile bağlantı kendini düzeltir. Güvenlik duvarı kuralı için betiği yönetici PowerShell ile çalıştır.

## Güvenlik

Ajan, token'ı bilen herkese o PC'de komut çalıştırma ve dosya erişimi verir. Token `config.json` içindedir (git'e girmez). Ajanın HTTP trafiği yerel ağda şifrelenmez. İkiz’i güvendiğin bir yerel ağda kullan ve 7777 portunu internete açma. Yalnızca bu PC'den erişim için `IKIZ_HOST=127.0.0.1` ile başlat.
