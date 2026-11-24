"""Kariyer tab: application history (events, "did you send this?", e-mail status) read from a throwaway vault,
and the panel's whitelist of service actions. Nothing here talks to the real assistant or sends anything.

    python -m unittest tests.test_kariyer_basvuru        (from the repository root, with ikiz's venv)
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-kariyer-basvuru-test-"))
os.environ.setdefault("IKIZ_CONFIG", str(_TMP / "config.json"))  # a throwaway config, never the PC's own
os.environ.setdefault("IKIZ_LOG_DIR", str(_TMP / "logs"))
# KARIYER_KASA / IKIZ_KARIYER_DIR are set per test (setUp) so other test modules' vaults are left alone

from ikiz import kariyer  # noqa: E402

KASA = _TMP / "kasa"


def _not(rel: str, text: str) -> None:
    p = KASA / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


_not("Ilanlar/2026-11-22-vertigo-game-developer-intern.md", """---
tur: ilan
sirket: Vertigo
baslik: Game Developer - Intern
url: https://apply.workable.com/vertigogames/j/1
durum: basvuruldu
---
""")
_not("Basvurular/2026-11-22-vertigo-game-developer-intern.md", """---
tur: basvuru
ilan: '[[Ilanlar/2026-11-22-vertigo-game-developer-intern]]'
mod: kullanici-kendisi
durum: mulakat
tarih_gonderim: '2026-11-24'
olaylar:
- tarih: '2026-11-24'
  tur: kullanici-gonderdi
  ozet: Başvurdum
  kaynak: kullanici
- tarih: '2026-11-25'
  tur: mulakat
  ozet: Görüşme daveti — Vertigo
  kaynak: eposta
  kimlik: e123
---
## Geçmiş
- 2026-11-24: Gönderildi (sen)
""")
_not("Basvurular/2026-11-25-beta-backend.md", """---
tur: basvuru
ilan: null
sirket: Beta
baslik: Backend
mod: kullanici-kendisi
durum: olumsuz
kaynak: eposta
onay_bekliyor: true
olaylar:
- {tarih: '2026-11-25', tur: olumsuz, ozet: Ret — Beta, kaynak: eposta}
---
""")
_not("Basvurular/2026-11-25-acme-hackathon.md", """---
tur: basvuru
ilan: '[[Firsatlar/2026-11-22-acme-hackathon]]'
durum: kullanici-gonderdi
tarih_gonderim: '2026-11-25'
---
""")
_not("Firsatlar/2026-11-22-acme-hackathon.md", """---
tur: firsat
baslik: Acme Hackathon
kurum: AcmeOrg
son_basvuru: '2026-12-20'
---
""")


class _Kasa(unittest.TestCase):
    def setUp(self):  # another test module may have pointed these elsewhere; put them back afterwards
        self._eski = {k: os.environ.get(k) for k in ("KARIYER_KASA", "IKIZ_KARIYER_DIR")}
        os.environ["KARIYER_KASA"] = str(KASA)
        os.environ["IKIZ_KARIYER_DIR"] = str(_TMP / "repo")

    def tearDown(self):
        for k, v in self._eski.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class Basvurular(_Kasa):
    def test_events_and_confirmation(self):
        d = kariyer.applications()
        by = {b["slug"]: b for b in d["basvurular"]}
        v = by["2026-11-22-vertigo-game-developer-intern"]
        self.assertEqual([e["tur"] for e in v["olaylar"]], ["kullanici-gonderdi", "mulakat"])
        self.assertEqual(v["olaylar"][1]["kaynak"], "eposta")
        self.assertNotIn("kimlik", v["olaylar"][1])
        b = by["2026-11-25-beta-backend"]
        self.assertTrue(b["onay_bekliyor"])
        turler = {(r["basvuru"], r["tur"]) for r in d["hatirlatmalar"]}
        self.assertIn(("2026-11-25-beta-backend", "onay"), turler)
        self.assertIn(("2026-11-22-vertigo-game-developer-intern", "mulakat"), turler)
        self.assertEqual(by["2026-11-25-acme-hackathon"]["ilan_klasor"], "Firsatlar")

    def test_email_status(self):
        self.assertEqual(kariyer.applications()["eposta"]["not"], "Gmail kurulmadı")
        (_TMP / "repo" / "data").mkdir(parents=True, exist_ok=True)
        (_TMP / "repo" / "data" / "basvuru-eposta.json").write_text(json.dumps(
            {"son": "2026-11-25T18:30:00", "not": "3 başvuru e-postası, 2 olay işlendi", "gmail": True, "rapor": {}}),
            encoding="utf-8")
        e = kariyer.applications()["eposta"]
        self.assertTrue(e["gmail"])
        self.assertNotIn("rapor", e)

    def test_opportunity_shows_application(self):
        f = {x["slug"]: x for x in kariyer.opportunities()}
        self.assertEqual(f["2026-11-22-acme-hackathon"]["basvuru"]["durum"], "kullanici-gonderdi")


class ServisIzinleri(_Kasa):
    def test_whitelist(self):
        for p in ("basvurdum", "onay", "olay", "durum", "gonderdim"):
            self.assertIn(p, kariyer.POST_PATHS)
        self.assertIn("gecmis", kariyer.GET_PATHS)
        self.assertNotIn("kullanici-gonderdi", kariyer.USER_STATES)   # only via Başvurdum / Gönderdim
        self.assertTrue({"odev", "teklif", "vazgecildi"} <= kariyer.USER_STATES)
        with self.assertRaises(PermissionError):
            kariyer.service("POST", "submit", {})


if __name__ == "__main__":
    unittest.main()
