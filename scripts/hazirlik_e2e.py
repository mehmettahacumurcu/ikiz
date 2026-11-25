"""End-to-end check of the Gmail / WhatsApp set-up screens with FAKE data (no account is touched):

    python scripts/hazirlik_e2e.py [port, default 7795]

Starts its own ikiz agent (loopback only, its own config and logs) that holds fake mail (eposta_sahte.py) and a fake
WhatsApp store (okuma_sahte_veri.py). The app password goes to a TEST Credential Manager entry ("ikiz-test-eposta"),
never to the shared "kariyer-asistani-gmail" one, and is deleted at the end. Checks: the panel's connect form (bad
address, test login, keyring, eposta.json, the career assistant's gmail.json, newest 5), no trace of the password in
logs or answers, the test button, the daily digest, the WhatsApp QR drawing, the "newest 5 chats" test and
"unlink and delete".
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 7795
TMP = Path(tempfile.mkdtemp(prefix="ikiz-hazirlik-"))
SERVICE = "ikiz-test-eposta"
ADDRESS = "deneme.ikiz@gmail.com"
PASSWORD = "abcd efgh ijkl mnop"  # a made-up app password: must never show up anywhere but the test keyring entry
TOKEN = "hazirlik-test-token"
results = []
sys.stdout.reconfigure(encoding="utf-8")


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"{'OK ' if ok else 'HATA'} {name}" + (f" — {detail}" if detail else ""))


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data, method=method,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def main():
    sys.path.insert(0, str(ROOT))
    subprocess.run([sys.executable, str(ROOT / "scripts" / "okuma_sahte_veri.py"), str(TMP / "veri")], check=True,
                   capture_output=True)
    (TMP / "kariyer" / "data" / "ilan").mkdir(parents=True)
    cfg = {"name": "TESTPC", "port": PORT, "token": TOKEN, "peers": [], "okuma": {"pc": "TESTPC"},
           "hafiza": {"enabled": False}, "llm": {"server_port": PORT + 1}, "audio_port": PORT + 2}
    (TMP / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    env = {**os.environ, "IKIZ_CONFIG": str(TMP / "config.json"), "IKIZ_LOG_DIR": str(TMP / "logs"),
           "IKIZ_HOST": "127.0.0.1", "PYTHONIOENCODING": "utf-8",
           "IKIZ_EPOSTA_SAHTE": str(TMP / "veri" / "eposta"), "IKIZ_WHATSAPP_KLASOR": str(TMP / "veri" / "whatsapp"),
           "IKIZ_EPOSTA_KEYRING": SERVICE, "IKIZ_EPOSTA_CONF": str(TMP / "eposta.json"),
           "IKIZ_EPOSTA_KARIYER_JSON": str(TMP / "kariyer" / "data" / "ilan" / "gmail.json")}
    out = open(TMP / "agent.out", "wb")
    agent = subprocess.Popen([sys.executable, "-m", "ikiz"], cwd=str(ROOT), env=env, stdout=out, stderr=out)
    from ikiz import wincred
    try:
        for _ in range(40):
            try:
                if call("GET", "/api/okuma")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        st, info = call("GET", "/api/okuma")
        check("ajan açıldı, veri bu PC'de", st == 200 and info.get("is_owner"), str(info.get("owner")))
        check("WhatsApp durumu köprü kurulumunu söylüyor", "kurulu" in (info.get("whatsapp") or {}))

        st, r = call("POST", "/api/okuma/eposta/bagla", {"adres": "adres-degil", "sifre": PASSWORD})
        check("geçersiz adres reddedildi", st == 400 and "adres" in r.get("error", ""), r.get("error"))
        st, r = call("POST", "/api/okuma/eposta/bagla", {"adres": ADDRESS, "sifre": ""})
        check("şifresiz (kayıt yokken) reddedildi", st == 400, r.get("error"))
        st, r = call("POST", "/api/okuma/eposta/bagla", {"adres": ADDRESS, "sifre": PASSWORD})
        check("Bağlan: test girişi geçti", st == 200 and r.get("ok"), str(r.get("error") or r.get("adres")))
        check("Bağlan: son 5 e-postanın başlığı döndü", len(r.get("son") or []) == 5,
              " | ".join(x.get("konu", "")[:30] for x in (r.get("son") or [])[:3]))
        check("cevapta şifre yok", PASSWORD.replace(" ", "") not in json.dumps(r) and PASSWORD not in json.dumps(r))
        stored = wincred.read_keyring(SERVICE, ADDRESS)
        check("şifre Kimlik Bilgisi Yöneticisi'nde (test girdisi, boşluksuz)", stored == PASSWORD.replace(" ", ""))
        stored = None
        conf = json.loads((TMP / "eposta.json").read_text(encoding="utf-8"))
        check("eposta.json yalnızca adres/sunucu", conf.get("adres") == ADDRESS and "sifre" not in json.dumps(conf))
        kj = json.loads((TMP / "kariyer" / "data" / "ilan" / "gmail.json").read_text(encoding="utf-8"))
        check("kariyer asistanının gmail.json'u aynı adresle (başvuru takibi)", kj.get("adres") == ADDRESS)
        st, r = call("POST", "/api/okuma/eposta/bagla", {"adres": ADDRESS, "sifre": ""})
        check("şifresiz yeniden bağlanma kayıtlı şifreyi kullanır", st == 200 and r.get("ok"), str(r.get("error")))

        st, r = call("POST", "/api/okuma/eposta/test")
        check("Test et: son 5 e-posta", st == 200 and len(r.get("son") or []) == 5)
        st, r = call("POST", "/api/okuma/eposta/ozet")
        oz = r.get("ozet") or {}
        check("günlük özet hazırlandı", st == 200 and "adet" in oz and "onemli" in oz,
              f"{st} {r.get('error')} {oz.get('adet')} e-posta")
        st, r = call("GET", "/api/okuma/eposta/ozet")
        check("son özet panelde okunuyor", st == 200 and (r.get("ozet") or {}).get("zaman"))

        from ikiz import whatsapp
        svg = whatsapp.qr_svg("2@deneme,qr,kodu,ikiz")
        check("QR SVG çiziliyor (Hermes gerekmeden)", svg.lstrip().startswith(("<?xml", "<svg")) and "path" in svg,
              f"{len(svg)} bayt")
        st, r = call("POST", "/api/okuma/whatsapp/test")
        rows = r.get("sohbetler") or []
        check("WhatsApp testi: son 5 sohbet", st == 200 and 0 < len(rows) <= 5,
              ", ".join(x.get("sohbet", "") for x in rows))
        st, r = call("POST", "/api/okuma/whatsapp/sil", {})
        check("onaysız silme reddedildi", st == 400)
        st, r = call("POST", "/api/okuma/whatsapp/sil", {"onay": True})
        check("bağlantıyı kopar ve veriyi sil", st == 200 and not (TMP / "veri" / "whatsapp").exists())

        logs = b"".join(p.read_bytes() for p in TMP.rglob("*") if p.is_file() and p.suffix in (".log", ".out", ".json",
                                                                                               ".jsonl"))
        for form in (PASSWORD, PASSWORD.replace(" ", "")):
            for enc in ("utf-8", "utf-16-le"):
                if form.encode(enc) in logs:
                    check(f"şifre loglarda yok ({enc})", False)
                    break
            else:
                continue
            break
        else:
            check("şifre log ve dosyalarda geçmiyor", True)
    finally:
        agent.terminate()
        try:
            agent.wait(timeout=10)
        except subprocess.TimeoutExpired:
            agent.kill()
        out.close()
        try:
            wincred.delete_keyring(SERVICE, ADDRESS)
        except OSError:
            pass
        check("test şifresi Kimlik Bilgisi Yöneticisi'nden silindi", not wincred.read_keyring(SERVICE, ADDRESS))
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} geçti")
    return all(results)


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
