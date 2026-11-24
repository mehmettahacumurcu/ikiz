"""Kariyer tab: company network (Sirketler/) and people (Kisiler/) read from a throwaway vault.

    python -m unittest tests.test_kariyer_ag        (from the repository root, with ikiz's venv)
"""
import os
import tempfile
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-kariyer-ag-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")  # a throwaway config, never the PC's own
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")
os.environ["KARIYER_KASA"] = str(_TMP / "kasa")

from ikiz import kariyer  # noqa: E402

KASA = _TMP / "kasa"


def _not(rel: str, text: str) -> None:
    p = KASA / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


_not("Sirketler/cd-projekt-red.md", """---
tur: sirket
ad: CD PROJEKT RED
ulke: Polonya
turkiye_baglantisi: null
iliskili:
- '[[Sirketler/23-studios|23 Studios]]'
- '[[Sirketler/gog|GOG]]'
iliskili_ayrinti:
- ad: GOG
  iliski: eski bağlı şirket (doğrulanmadı)
  isaret: doğrulanmadı
kaynaklar:
- https://example.org/cdpr
---
# CD PROJEKT RED
""")
_not("Sirketler/23-studios.md", """---
tur: sirket
ad: 23 Studios
ulke: Türkiye
turkiye_baglantisi: Türk şirketi
---
# 23 Studios
""")
_not("Sirketler/gog.md", "---\ntur: sirket\nad: GOG\ntaslak: true\n---\n# GOG\n")
_not("Kisiler/ada-yilmaz-cd-projekt-red.md", """---
tur: kisi
ad: Ada Yılmaz
rol: Recruiter
sirket: '[[Sirketler/cd-projekt-red|CD PROJEKT RED]]'
kanal:
- https://x.com/ada
- mailto:ada@example.org
- https://www.linkedin.com/in/ada
kaynak: https://example.org/talk
durum: yeni
---
# Ada Yılmaz

## Mesaj taslakları

### 2026-11-25 · en · TASLAK — gönderilmedi

Hi Ada, ...

## Notlarım
benim notum
""")


class SirketAgi(unittest.TestCase):
    def test_companies(self):
        c = kariyer.companies()
        self.assertEqual([x["slug"] for x in c], ["23-studios", "cd-projekt-red", "gog"])  # TR first, drafts last
        cd = next(x for x in c if x["slug"] == "cd-projekt-red")
        self.assertEqual(cd["iliskili"], [{"slug": "23-studios", "ad": "23 Studios"}, {"slug": "gog", "ad": "GOG"}])
        self.assertEqual(cd["iliskili_ayrinti"][0]["isaret"], "doğrulanmadı")
        self.assertNotIn("turkiye_baglantisi", cd)

    def test_people(self):
        p = kariyer.people()
        self.assertEqual(len(p), 1)
        x = p[0]
        self.assertEqual((x["sirket"], x["sirket_slug"]), ("CD PROJEKT RED", "cd-projekt-red"))
        self.assertEqual(x["kanal"], ["https://x.com/ada", "https://www.linkedin.com/in/ada"])  # no mailto
        self.assertIn("TASLAK — gönderilmedi", x["taslaklar"])
        self.assertNotIn("benim notum", x["taslaklar"])

    def test_status_flags(self):
        st = kariyer.status()
        if st.get("var"):  # needs the assistant's repo folder too; the folder flags are what matters here
            self.assertTrue(st["sirket_klasoru"])
            self.assertTrue(st["kisi_klasoru"])


if __name__ == "__main__":
    unittest.main()
