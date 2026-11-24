"""E-mail set-up for ikiz. THE USER runs this, on the PC that holds the data (default PC2), in the ikiz folder:

    uv run python -m ikiz.eposta_kur            (or: .venv\\Scripts\\python.exe -m ikiz.eposta_kur)

Gmail: two-step verification must be on; create an app password named "ikiz" at
https://myaccount.google.com/apppasswords and make sure IMAP is enabled in Gmail's settings.
The password is never shown, written to a file or logged: getpass reads it, a read-only test login checks it,
and it goes only into the Windows Credential Manager (target "ikiz/eposta"). The address goes into eposta.json.

    python -m ikiz.eposta_kur --kaldir         removes both.
"""
import getpass
import imaplib
import json
import sys

from . import wincred
from .eposta import CONF, CRED


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if "--kaldir" in sys.argv:
        try:
            wincred.delete(CRED)
        except OSError:
            pass
        CONF.unlink(missing_ok=True)
        print("E-posta bağlantısı kaldırıldı (şifre Kimlik Bilgisi Yöneticisi'nden silindi).")
        return 0
    print("ikiz e-posta kurulumu (yalnızca okuma). Şifren ekranda görünmez ve hiçbir dosyaya yazılmaz.\n")
    adres = input("E-posta adresin: ").strip()
    sunucu = input("IMAP sunucusu [imap.gmail.com]: ").strip() or "imap.gmail.com"
    sifre = getpass.getpass("Uygulama şifresi (Gmail: 16 harf, boşluklar önemsiz): ").replace(" ", "")
    print("Deneniyor (salt okunur)...")
    try:
        imap = imaplib.IMAP4_SSL(sunucu, 993, timeout=60)
        imap.login(adres, sifre)
        imap.select("INBOX", readonly=True)
        imap.logout()
    except (imaplib.IMAP4.error, OSError) as e:
        print(f"Giriş olmadı: {e}\nUygulama şifresini ve e-posta ayarlarında IMAP'in açık olduğunu kontrol et.")
        return 1
    wincred.write(CRED, sifre, user=adres)
    sifre = None
    CONF.write_text(json.dumps({"adres": adres, "sunucu": sunucu, "port": 993}, ensure_ascii=False), encoding="utf-8")
    print("\nTamam. Şifre Windows Kimlik Bilgisi Yöneticisi'ne kaydedildi. Yerel modeller artık e-postanı "
          "okuyabilir (gönderemez, silemez, taşıyamaz). Panelden istemci başına açıp kapatabilirsin.")
    input("\nKapatmak için Enter'a bas...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
