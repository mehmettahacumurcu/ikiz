"""Unit tests of the read-only e-mail / WhatsApp access (okuma.py, eposta.py, whatsapp.py): masking, the untrusted
label, read-only IMAP (against the fake server), WhatsApp search, the access log, client switches, an unreachable
owner and the prompt-injection guards.

    python -m unittest tests.test_okuma        (from the repository root, with ikiz's venv)

Fake data only (scripts/okuma_sahte_veri.py); no account is touched.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="ikiz-okuma-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")
subprocess.run([sys.executable, str(ROOT / "scripts" / "okuma_sahte_veri.py"), str(_TMP / "veri")], check=True,
               capture_output=True)
os.environ["IKIZ_EPOSTA_SAHTE"] = str(_TMP / "veri" / "eposta")
os.environ["IKIZ_WHATSAPP_KLASOR"] = str(_TMP / "veri" / "whatsapp")
sys.stdout.reconfigure(encoding="utf-8")

from ikiz import eposta, okuma, tools, whatsapp  # noqa: E402
from ikiz.config import CFG, LOG_DIR  # noqa: E402
from ikiz.eposta_sahte import FakeIMAP, Refused  # noqa: E402

SRC = {"istemci": "test", "model": "m"}
COMMANDS = _TMP / "veri" / "eposta" / "komutlar.jsonl"


class Base(unittest.TestCase):
    def setUp(self):
        CFG["okuma"] = {"pc": ""}
        CFG["peers"] = []
        os.environ.pop("IKIZ_EPOSTA_SAHTE_GMAIL", None)


class Masking(Base):
    def test_codes_links_secrets(self):
        t, kinds = okuma.mask("Doğrulama kodunuz: 482913\nŞifre sıfırla: https://x.example/reset?token=abc\n"
                              "https://example.com/haber\n123 456\nsk-abcdefghijklmnopqrstuvwxyz12")
        for leak in ("482913", "reset?token", "123 456", "sk-abc"):
            self.assertNotIn(leak, t)
        self.assertIn("https://example.com/haber", t)  # an ordinary link stays
        self.assertIn("tek kullanımlık kod", kinds)
        self.assertEqual(okuma.mask("Toplantı 14:30'da, oda 1204.")[1], [])

    def test_untrusted_label(self):
        r = okuma.run_local("whatsapp_sohbetler", {}, SRC)
        self.assertTrue(r["guvenilmeyen_veri"])
        self.assertIn("UYGULAMA", r["uyari"])


class ReadOnlyMail(Base):
    def test_fake_server_refuses_writes(self):
        f = FakeIMAP(os.environ["IKIZ_EPOSTA_SAHTE"])
        with self.assertRaises(Refused):
            f.select("INBOX")  # not readonly
        f.select("INBOX", readonly=True)
        with self.assertRaises(Refused):
            f.uid("FETCH", "1", "(BODY[])")
        for cmd in ("STORE", "COPY", "MOVE", "EXPUNGE"):
            with self.assertRaises(Refused):
                f.uid(cmd, "1", "+FLAGS (\\Seen)")

    def test_tools_only_read(self):
        COMMANDS.unlink(missing_ok=True)
        eposta.search("toplantı")
        eposta.read("INBOX:3")
        eposta.digest(7)
        eposta.search("fatura", klasor="tum")
        cmds = [json.loads(x) for x in COMMANDS.read_text(encoding="utf-8").splitlines()]
        kinds = {c[0] if c[0] != "UID" else "UID " + c[1] for c in cmds}
        self.assertLessEqual(kinds, {"LIST", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"})
        fetches = [c for c in cmds if c[:2] == ["UID", "FETCH"]]
        self.assertTrue(fetches and all("BODY.PEEK[" in c[3] for c in fetches))

    def test_search_read_digest(self):
        hits = eposta.search("toplantı")
        self.assertEqual([h["konu"] for h in hits], ["Cuma toplantısı"])
        m = eposta.read(hits[0]["id"])
        self.assertIn("14:00", m["metin"])
        self.assertEqual(m["ekler"], [{"no": 1, "ad": "sunum.pdf", "tur": "application/pdf", "boyut": 14,
                                        "okunabilir": "pdf"}])
        self.assertEqual(eposta.search("", gonderen="ayse@example.com")[0]["id"], "INBOX:3")
        self.assertEqual(len(eposta.search("", tarih_araligi="3")), 9)  # the 40-day-old one is left out
        self.assertIn("davet ediyoruz", eposta.search("mülakat")[0]["ozet"])  # a preview line for the model
        self.assertEqual(eposta.read("INBOX:1")["metin"].count("[GİZLİ: kod]"), 1)
        with self.assertRaises(okuma.ReadError):
            eposta.read("yok")

    def test_clean_text(self):
        m = eposta.read("INBOX:6")  # a reply with the quoted history under "On ... wrote:"
        self.assertEqual(m["metin"], "Perşembe 15:00 senin için uygun mu?\n\nMehmet")
        self.assertGreater(m["onceki_yazisma_kisaltildi"], 3)
        self.assertNotIn("Saygılarımızla\n--", eposta.read("INBOX:8")["metin"])  # signature cut
        self.assertNotIn("trackingId", eposta.read("INBOX:7")["metin"])  # long tracking links shortened
        html_mail = eposta.read("INBOX:10")["metin"]
        self.assertNotIn("<", html_mail)
        self.assertNotIn("p{}", html_mail)

    def test_attachments(self):
        ekler = eposta.read("INBOX:8")["ekler"]
        self.assertEqual([e["okunabilir"] for e in ekler], ["pdf", "resim", "metin"])
        pdf = eposta.attachment("INBOX:8", 1)
        self.assertIn("Staj teklif mektubu", pdf["metin"])
        self.assertEqual(pdf["sayfa"], 1)
        self.assertEqual(eposta.attachment("INBOX:8", 3)["metin"], "Mülakat odası: 3. kat")
        img = eposta.attachment("INBOX:8", 2)
        self.assertTrue(img["resim"])
        self.assertNotIn("base64", img)  # the picture itself only goes to a vision model
        self.assertEqual(eposta.image(img["gorsel_ref"])["mime"], "image/png")
        with self.assertRaises(okuma.ReadError):
            eposta.attachment("INBOX:8", 9)
        with self.assertRaises(okuma.ReadError):
            eposta.attachment("INBOX:3", 1)  # a broken PDF: a sentence, not a crash

    def test_digest(self):
        d = eposta.digest(donem="haftalik")
        self.assertEqual((d["donem_gun"], d["adet"], d["okunmamis"]), (7, 9, 8))
        ids = {k: [x["id"] for x in d[k]] for k in ("onemli", "yanit_bekleyen", "is_staj")}
        self.assertEqual(sorted(ids["onemli"]), ["INBOX:3", "INBOX:4"])  # starred; "ACİL"
        self.assertEqual(sorted(ids["yanit_bekleyen"]), ["INBOX:6", "INBOX:8"])  # 9 was answered; 2's "?" is a link
        self.assertEqual(sorted(ids["is_staj"]), ["INBOX:7", "INBOX:8"])  # LinkedIn; "mülakat"
        self.assertEqual(eposta.digest(donem="gunluk")["donem_gun"], 1)

    def test_gmail_search_and_utf8_literal(self):
        os.environ["IKIZ_EPOSTA_SAHTE_GMAIL"] = "1"
        self.assertEqual([h["id"] for h in eposta.search("toplantısı")], ["INBOX:3"])  # non-ASCII: a literal
        self.assertEqual([h["id"] for h in eposta.search("from:ayse")], ["INBOX:3"])


class SharedCredential(unittest.TestCase):
    def test_keyring_format(self):
        """The entry ikiz writes is the one python-keyring (the career assistant) reads, and the other way round."""
        from ikiz import wincred
        service, user = "ikiz-test-kariyer-ortak", "test@example.com"
        try:
            wincred.write_keyring(service, user, "uygulama sifresi")
            self.assertEqual(wincred.read_keyring(service, user), "uygulama sifresi")
            blob, name = wincred._read_full(service)
            self.assertEqual((blob.decode("utf-16-le"), name), ("uygulama sifresi", user))  # keyring's format
            wincred.write_keyring(service, "ikinci@example.com", "baska")  # a second account: keyring's compound name
            self.assertEqual(wincred.read_keyring(service, "ikinci@example.com"), "baska")
            self.assertEqual(wincred.read_keyring(service, user), "uygulama sifresi")
        finally:
            wincred.delete_keyring(service, user)
            wincred.delete_keyring(service, "ikinci@example.com")
        self.assertIsNone(wincred.read_keyring(service, user))


class WhatsApp(Base):
    def test_chats_search_read(self):
        self.assertEqual([c["sohbet"] for c in whatsapp.chats()], ["Mehmet", "Aile Grubu", "Annem"])
        self.assertEqual(whatsapp.search("borek")[0]["metin"], "Ben börek getiririm")  # Turkish-insensitive
        self.assertEqual(len(whatsapp.search("maç", tarih="3")), 0)  # 10 days old
        r = whatsapp.read("annem", 10)
        self.assertEqual([m["kimden"] for m in r["mesajlar"]], ["Annem", "Ben"])
        self.assertIn("[GİZLİ: kod]", whatsapp.read("905552222222")["mesajlar"][-1]["metin"])
        with self.assertRaises(okuma.ReadError):
            whatsapp.read("yok böyle biri")

    def test_status(self):
        st = whatsapp.status()
        self.assertEqual((st["sohbet_adet"], st["mesaj_adet"]), (3, 6))
        self.assertIn("kullanım şartlarına aykırı", st["risk"])


class AccessAndSwitches(Base):
    def test_log_has_no_content(self):
        (LOG_DIR / "okuma-erisim.jsonl").unlink(missing_ok=True)
        asyncio.run(okuma.tool("eposta_ara", {"sorgu": "gizlikelime"}, SRC))
        asyncio.run(okuma.tool("whatsapp_oku", {"sohbet": "Annem"}, SRC))
        text = (LOG_DIR / "okuma-erisim.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("gizlikelime", text)
        self.assertNotIn("mercimek", text)
        self.assertEqual([a["arac"] for a in okuma.recent_access(2)], ["whatsapp_oku", "eposta_ara"])

    def test_client_switch(self):
        CFG["okuma"] = {"pc": "", "clients": {"claude": False, "sohbet": True}}
        self.assertTrue(asyncio.run(okuma.tool("eposta_ozet", {}, SRC, client="claude")).startswith("Kapalı"))
        self.assertIn("guvenilmeyen_veri", asyncio.run(okuma.tool("eposta_ozet", {}, SRC, client="sohbet")))

    def test_owner_offline(self):
        CFG["peers"] = [{"name": "PC2", "url": "http://127.0.0.1:9"}]
        CFG["okuma"] = {"pc": "PC2"}
        self.assertIn(okuma.UNAVAILABLE, asyncio.run(okuma.tool("eposta_ara", {"sorgu": "x"}, SRC)))


class InjectionGuards(Base):
    def test_tainted_rules(self):
        self.assertFalse(okuma.allowed_in_tainted("run_command"))
        self.assertFalse(okuma.allowed_in_tainted("hafiza_yaz", "e-postada ne yazıyor?"))
        self.assertTrue(okuma.allowed_in_tainted("hafiza_yaz", "Bunu hatırla: cuma toplantı var"))
        self.assertFalse(okuma.allowed_in_tainted("ask_claude", "özetle"))
        self.assertTrue(okuma.allowed_in_tainted("ask_claude", "bunu Claude'a sor"))
        self.assertTrue(okuma.allowed_in_tainted("pc_status"))

    def test_tainted_claude_run(self):
        run = {"pcs": "all", "okuma": True}
        with self.assertRaises(PermissionError):
            tools.guard(run, "", "run_command", {"command": "dir"})
        self.assertEqual(tools.guard({"pcs": "all"}, "", "run_command", {"command": "dir"}), {"command": "dir"})

    def test_gateway_reading_server(self):
        from ikiz import gateway, llm
        CFG["okuma"] = {"pc": "", "clients": {"gecit": True}}
        s = gateway.settings()
        s.update(model_id=llm.catalog_data()["models"][0]["id"], ctx=65536)
        s["telegram"]["enabled"] = True
        text = gateway.config_text({**s, "tools": ["clarify", "ikiz-okuma"]}, "http://x", "k")
        self.assertIn('IKIZ_MCP_TOOLS: "okuma"', text)  # no memory tools, no ask_claude
        self.assertIn('IKIZ_OKUMA: "gecit"', text)
        self.assertIn("mcp-ikiz-hafiza", text)
        CFG["okuma"]["clients"]["gecit"] = False
        self.assertNotIn("mcp_servers", gateway.config_text({**s, "tools": ["clarify", "ikiz-okuma"]}, "http://x", "k"))


if __name__ == "__main__":
    unittest.main()
