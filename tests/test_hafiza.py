"""Unit tests of the shared memory vault (ikiz/hafiza.py): notes, frontmatter, git history, the recycle bin, paths
that must stay inside the vault, secret masking, size limits, search, the summary and an unreachable owner.

    python -m unittest tests.test_hafiza        (from the repository root, with ikiz's venv)

Everything happens in a temporary folder with a throwaway config; the user's Documents are never touched.
"""
import asyncio
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-hafiza-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")
sys.stdout.reconfigure(encoding="utf-8")

from ikiz import hafiza  # noqa: E402
from ikiz.config import CFG  # noqa: E402

SRC = {"istemci": "test", "model": "deneme-model", "pc": "TEST"}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=_TMP))
        CFG["hafiza"] = {"path": str(self.dir / "kasa"), "owner": ""}
        CFG["peers"] = []
        CFG["models_allowed"] = True
        hafiza._git_ok.clear()
        hafiza._cache.clear()

    def root(self):
        return hafiza.vault()


class Notes(Base):
    def test_layout_and_git(self):
        hafiza.ensure_vault()
        for d in ("Kullanici", "Projeler", "Kararlar", "Bilgi", "Gunluk", ".cop"):
            self.assertTrue((self.root() / d).is_dir(), d)
        self.assertTrue((self.root() / "Index.md").is_file())
        self.assertTrue(hafiza._git_ok[str(self.root())], "git deposu açılmalı")

    def test_write_read_update(self):
        r = hafiza.write("Kahve tercihi", "Türk kahvesi, şekersiz. [[Sabah rutini]]", "kullanici", ["içecek", "#kahve"],
                         ["Sabah rutini"], SRC)
        self.assertEqual(r["yol"], "Kullanici/Kahve tercihi.md")
        self.assertEqual(r["durum"], "olusturuldu")
        self.assertTrue(r["commit"])
        n = hafiza.read("Kahve tercihi")
        self.assertEqual(n["meta"]["tur"], "kullanici")
        self.assertEqual(n["meta"]["etiketler"], ["içecek", "kahve"])
        self.assertIn("deneme-model", n["meta"]["kaynak"])
        self.assertIn("[[Sabah rutini]]", n["icerik"])
        created = n["meta"]["olusturma"]
        r2 = hafiza.write("kahve tercihi", "Türk kahvesi, az şekerli.", "kullanici", ["kahve"], None, SRC)
        self.assertEqual(r2["durum"], "guncellendi")
        self.assertEqual(r2["yol"], "Kullanici/Kahve tercihi.md")  # same note, case-insensitive title
        n2 = hafiza.read("Kullanici/Kahve tercihi.md")
        self.assertIn("az şekerli", n2["icerik"])
        self.assertEqual(n2["meta"]["olusturma"], created)
        self.assertEqual(len(hafiza.history("Kullanici/Kahve tercihi.md")), 2)
        self.assertIn("[[Kahve tercihi]]", (self.root() / "Index.md").read_text(encoding="utf-8"))

    def test_append_and_day_note(self):
        r = hafiza.append("2026-11-24", "## 10:00 · test\nÖzet.", SRC)
        self.assertEqual(r["yol"], "Gunluk/2026-11-24.md")
        hafiza.append("Gunluk/2026-11-24.md", "## 11:00 · test\nİkinci.", SRC)
        body = hafiza.read("Gunluk/2026-11-24")["icerik"]
        self.assertIn("Özet.", body)
        self.assertIn("İkinci.", body)

    def test_delete_to_recycle_bin(self):
        hafiza.write("Silinecek", "geçici", "bilgi", [], None, SRC)
        r = hafiza.delete("Silinecek", SRC)
        self.assertTrue(r["cop"].startswith(".cop/"))
        self.assertFalse((self.root() / "Bilgi" / "Silinecek.md").exists())
        self.assertTrue((self.root() / r["cop"]).exists())
        with self.assertRaises(hafiza.MemoryError_):
            hafiza.read("Silinecek")
        with self.assertRaises(hafiza.MemoryError_):
            hafiza.delete("Index.md", SRC)

    def test_found_by_the_title_given_to_write(self):
        """A model passes back the title it wrote with ("test/not-1", saved as "Bilgi/test not-1.md")."""
        r = hafiza.write("test/not-1", "geçici", "bilgi", [], None, SRC)
        self.assertEqual(r["yol"], "Bilgi/test not-1.md")
        self.assertEqual(hafiza.read("test/not-1")["yol"], "Bilgi/test not-1.md")
        self.assertEqual(hafiza.delete("test/not-1", SRC)["yol"], "Bilgi/test not-1.md")

    def test_paths_stay_inside(self):
        hafiza.ensure_vault()
        secret = self.dir / ".env"
        secret.write_text("TOKEN=abc", encoding="utf-8")
        for bad in ("../.env", "..\\.env", "Bilgi/../../.env", ".git/config", ".ikiz/yazimlar.jsonl", "C:/Windows/win.ini",
                    ".cop/x.md"):
            with self.assertRaises(hafiza.MemoryError_, msg=bad):
                hafiza.read(bad)
        with self.assertRaises(hafiza.MemoryError_):
            hafiza.append("../disari.md", "x", SRC)
        with self.assertRaises(hafiza.MemoryError_):
            hafiza.save_raw("../disari.md", "x", SRC)
        self.assertFalse((self.dir / "disari.md").exists())

    def test_secrets_masked(self):
        text = ("OpenAI sk-abcdefghijklmnopqrstuvwxyz123456, parolam: Gizli!2024, kart 4111 1111 1111 1111, "
                "bot 123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA, ghp_" + "a" * 36)
        r = hafiza.write("Sırlı", text, "bilgi", [], None, SRC)
        body = hafiza.read(r["yol"])["icerik"]
        for leak in ("sk-abcdef", "Gizli!2024", "4111 1111", "123456789:AAA", "ghp_aaaa"):
            self.assertNotIn(leak, body)
        self.assertIn("[GİZLİ:", body)
        self.assertIn("uyari", r)
        self.assertNotIn("1234 5678", hafiza.mask_secrets("tel 0532 123 45 67")[0].replace("0532 123 45 67", ""))
        self.assertEqual(hafiza.mask_secrets("PC2 1 Ocak 2026 saat 14:30")[1], [])  # ordinary text stays
        once = hafiza.mask_secrets("parolam: Gizli!2024")[0]
        self.assertEqual(hafiza.mask_secrets(once)[0], once)  # masking twice changes nothing

    def test_size_limit(self):
        CFG["hafiza"]["max_note_kb"] = 1
        with self.assertRaises(hafiza.MemoryError_):
            hafiza.write("Büyük", "x" * 3000, "bilgi", [], None, SRC)

    def test_bad_type_and_empty(self):
        with self.assertRaises(hafiza.MemoryError_):
            hafiza.write("A", "b", "sifre", [], None, SRC)
        with self.assertRaises(hafiza.MemoryError_):
            hafiza.write("A", "   ", "bilgi", [], None, SRC)

    def test_concurrent_writes(self):
        errors = []

        def w(i):
            try:
                hafiza.append("Gunluk/eszamanli", f"satır {i}", SRC)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        ts = [threading.Thread(target=w, args=(i,)) for i in range(12)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertFalse(errors)
        body = hafiza.read("Gunluk/eszamanli")["icerik"]
        self.assertEqual(sum(f"satır {i}" in body for i in range(12)), 12)

    def test_log_has_source(self):
        hafiza.write("Loglu", "x", "bilgi", [], None, SRC)
        last = hafiza.recent(1)[0]
        self.assertEqual(last["yol"], "Bilgi/Loglu.md")
        self.assertEqual(last["kaynak"]["model"], "deneme-model")


class SearchAndSummary(Base):
    def setUp(self):
        super().setUp()
        hafiza.write("Kahve tercihi", "Türk kahvesi içer, şekersiz.", "kullanici", ["kahve"], None, SRC)
        hafiza.write("ikiz projesi", "İki PC'yi tek panelden yöneten ajan. Port 7777.", "proje", ["ikiz"], None, SRC)
        hafiza.write("Model seçimi", "Varsayılan yerel model Qwen3.6 35B.", "karar", ["llm"], None, SRC)

    def test_bm25(self):
        hits = hafiza.search("kahvemi nasıl içerim")
        self.assertEqual(hits[0]["yol"], "Kullanici/Kahve tercihi.md")
        self.assertEqual(hafiza.search("panel ajan port")[0]["baslik"], "ikiz projesi")
        self.assertEqual([h["baslik"] for h in hafiza.search("", tur="karar")], ["Model seçimi"])
        self.assertEqual([h["baslik"] for h in hafiza.search("", etiket="#llm")], ["Model seçimi"])
        self.assertEqual(hafiza.search("zzzyok"), [])

    def test_summary_is_short_and_has_user_notes(self):
        for i in range(60):
            hafiza.write(f"Bilgi {i}", "uzun metin " * 50, "bilgi", [], None, SRC)
        text = hafiza.summary(200)
        self.assertLessEqual(len(text), 200 * 3.5 + 60)
        self.assertTrue(text.startswith("Kullanıcı hakkında:"))
        self.assertIn("şekersiz", text)

    def test_prompt_block_switches(self):
        CFG["hafiza"]["clients"] = {"sohbet": {"oku": True, "yaz": True}, "friday": {"oku": False, "yaz": False}}
        block = asyncio.run(hafiza.prompt_block("sohbet"))
        self.assertIn("hafiza_yaz", block)
        self.assertIn("şekersiz", block)
        self.assertEqual(asyncio.run(hafiza.prompt_block("friday")), "")

    def test_tool_text(self):
        out = asyncio.run(hafiza.tool("ara", {"sorgu": "kahve"}, SRC))
        self.assertIn("Kahve tercihi", out)
        self.assertTrue(asyncio.run(hafiza.tool("oku", {"yol": "../x"}, SRC)).startswith("Hata:"))


class Remote(Base):
    def test_owner_offline_is_a_message(self):
        CFG["peers"] = [{"name": "PC9", "url": "http://127.0.0.1:9"}]
        CFG["hafiza"]["owner"] = "PC9"
        self.assertFalse(hafiza.is_owner())
        out = asyncio.run(hafiza.tool("ara", {"sorgu": "x"}, SRC))
        self.assertIn(hafiza.UNAVAILABLE, out)
        self.assertIn("erişilemez", asyncio.run(hafiza.prompt_block("sohbet")))

    def test_closed_to_models(self):
        CFG["models_allowed"] = False
        self.assertIn("modellere kapalı", asyncio.run(hafiza.tool("ara", {"sorgu": "x"}, SRC)))
        self.assertIsInstance(asyncio.run(hafiza.call("ara", {"sorgu": "x"}, SRC)), list)  # not a model: allowed


if __name__ == "__main__":
    unittest.main()
