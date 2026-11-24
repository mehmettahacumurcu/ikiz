"""E-mail set-up for ikiz. THE USER runs this, on the PC that holds the data (default PC2), in the ikiz folder:

    uv run python -m ikiz.eposta_kur            (or: .venv\\Scripts\\python.exe -m ikiz.eposta_kur)

One app password for ikiz AND the career assistant (C:\\kariyer-asistani): it is kept in the python-keyring entry
"kariyer-asistani-gmail" / <address> of the Windows Credential Manager, the one `python -m ilan.gmail_kurulum`
writes. If the assistant is already set up, nothing is asked: ikiz just uses that entry.

Gmail: two-step verification must be on; create an app password at https://myaccount.google.com/apppasswords and
make sure IMAP is enabled in Gmail's settings. The password is never shown, written to a file or logged: getpass reads
it, a read-only test login checks it, and it goes only into the Credential Manager. The address goes into eposta.json
(and into the assistant's gmail.json when it has none, so it finds the same entry).

    python -m ikiz.eposta_kur --kaldir                 ikiz stops using e-mail (the shared password stays)
    python -m ikiz.eposta_kur --kaldir --sifreyi-sil   also deletes the shared password (the assistant loses it too)
"""
import getpass
import imaplib
import json
import sys

from . import wincred
from .eposta import CONF, KEYRING_SERVICE, _kariyer_gmail_json, account


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if "--kaldir" in sys.argv:
        a = account()
        CONF.unlink(missing_ok=True)
        if "--sifreyi-sil" in sys.argv and a:
            try:
                wincred.delete_keyring(KEYRING_SERVICE, a["adres"])
            except OSError:
                pass
            print("ikiz'in e-posta bağlantısı ve ortak uygulama şifresi silindi (kariyer asistanı da artık okuyamaz).")
        else:
            print("ikiz artık e-postayı okumuyor. Ortak uygulama şifresi (kariyer asistanınınki) yerinde duruyor.")
        return 0
    print("ikiz e-posta kurulumu (yalnızca okuma). Şifren ekranda görünmez ve hiçbir dosyaya yazılmaz.\n")
    existing = account()
    if existing and existing.get("kaynak") == "kariyer-asistani":
        if wincred.read_keyring(KEYRING_SERVICE, existing["adres"]):
            CONF.write_text(json.dumps({"adres": existing["adres"], "kaynak": "kariyer-asistani"}, ensure_ascii=False),
                            encoding="utf-8")
            print(f"Kariyer asistanında kurulu Gmail bulundu: {existing['adres']}.\n"
                  "ikiz aynı uygulama şifresini kullanacak; yeni şifre gerekmiyor.")
            input("\nKapatmak için Enter'a bas...")
            return 0
    adres = input("Gmail adresin: ").strip()
    sunucu = input("IMAP sunucusu [imap.gmail.com]: ").strip() or "imap.gmail.com"
    if wincred.read_keyring(KEYRING_SERVICE, adres):
        print("Bu adres için kayıtlı bir uygulama şifresi zaten var (kariyer asistanıyla ortak); o kullanılacak.")
    else:
        sifre = getpass.getpass("Uygulama şifresi (Gmail: 16 harf, boşluklar önemsiz): ").replace(" ", "")
        print("Deneniyor (salt okunur)...")
        try:
            imap = imaplib.IMAP4_SSL(sunucu, 993, timeout=60)
            imap.login(adres, sifre)
            imap.select("INBOX", readonly=True)
            imap.logout()
        except (imaplib.IMAP4.error, OSError) as e:
            print(f"Giriş olmadı: {e}\nUygulama şifresini ve e-posta ayarlarında IMAP'in açık olduğunu kontrol et.")
            input("\nKapatmak için Enter'a bas...")
            return 1
        wincred.write_keyring(KEYRING_SERVICE, adres, sifre)  # python-keyring's format: the assistant reads it too
        sifre = None
    CONF.write_text(json.dumps({"adres": adres, "sunucu": sunucu, "port": 993}, ensure_ascii=False), encoding="utf-8")
    k = _kariyer_gmail_json()
    if k and k.parent.parent.exists() and not k.exists():  # the assistant is here but not set up: same entry for it
        k.parent.mkdir(parents=True, exist_ok=True)
        k.write_text(json.dumps({"adres": adres}), encoding="utf-8")
        print(f"Kariyer asistanı da aynı bağlantıyı kullanacak ({k}).")
    print("\nTamam. Yerel modeller artık e-postanı okuyabilir (gönderemez, silemez, taşıyamaz). Panelden istemci "
          "başına açıp kapatabilirsin.")
    input("\nKapatmak için Enter'a bas...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
