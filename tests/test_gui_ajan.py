"""Unit tests of the GUI agent (gui_ajan.py, gui_esitle.py) and of screen control's guards (ekran.py).

    python -m unittest tests.test_gui_ajan        (from the repository root, with ikiz's venv)

No window is clicked or typed into; the Claude Code sync reads a fake home folder.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-gui-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")
sys.stdout.reconfigure(encoding="utf-8")

from ikiz import ekran, gui_ajan, gui_esitle  # noqa: E402

GOOSE_YAML = """GOOSE_MODE: approve
GOOSE_PROVIDER: openai
extensions:
  developer:
    bundled: true
    enabled: true
    name: developer
    type: platform
  ikiz:
    enabled: true
    type: stdio
    name: ikiz
    cmd: old.exe
    args:
    - old.py
  cc-eski:
    enabled: true
    type: stdio
    name: cc-eski
    cmd: x
    args: []
  benim:
    enabled: true
    type: streamable_http
    name: benim
    uri: https://example.com/mcp
GOOSE_TELEMETRY_ENABLED: true
"""


class YamlTest(unittest.TestCase):
    def test_keeps_user_extensions_and_replaces_ours(self):
        out = gui_ajan.update_yaml(GOOSE_YAML, top={"GOOSE_PROVIDER": "custom_ikiz", "GOOSE_MODEL": "m1"},
                                   top_if_missing={"GOOSE_MODE": "smart_approve"},
                                   extensions={"ikiz": {"name": "ikiz", "cmd": "new.exe"}}, drop={"cc-eski"})
        self.assertIn("GOOSE_MODE: approve", out)  # the user's choice stays
        self.assertIn('GOOSE_PROVIDER: "custom_ikiz"', out)
        self.assertIn('GOOSE_MODEL: "m1"', out)
        self.assertIn("  developer:\n    bundled: true", out)
        self.assertIn("  benim:\n", out)
        self.assertNotIn("cc-eski", out)
        self.assertNotIn("old.exe", out)
        self.assertIn('  ikiz: {"name": "ikiz", "cmd": "new.exe"}', out)
        self.assertEqual(out.count("extensions:"), 1)

    def test_fresh_file(self):
        out = gui_ajan.update_yaml("", top={"GOOSE_MODEL": "m"}, extensions={"ikiz": {"a": 1}})
        self.assertIn('GOOSE_MODEL: "m"', out)
        self.assertIn('extensions:\n  ikiz: {"a": 1}', out)

    def test_permissions_merge(self):
        old = ("user:\n  always_allow:\n  - ikiz__run_command\n  - other__tool\n  ask_before: []\n  never_allow:\n"
               "  - danger\nsmart_approve:\n  always_allow: []\n  ask_before:\n  - shell\n  never_allow: []\n")
        out = gui_ajan.merge_permissions(old, ask=["ikiz__run_command", "shell"], allow=["ikiz__list_pcs"])
        data = gui_ajan.parse_permissions(out)
        self.assertIn("ikiz__run_command", data["user"]["ask_before"])
        self.assertNotIn("ikiz__run_command", data["user"]["always_allow"])  # forced back to "ask"
        self.assertIn("other__tool", data["user"]["always_allow"])  # the user's own choice stays
        self.assertIn("danger", data["user"]["never_allow"])
        self.assertIn("ikiz__list_pcs", data["user"]["always_allow"])
        self.assertIn("smart_approve", data)

    def test_tool_lists_match_the_proxy(self):
        ask, allow = gui_ajan._ikiz_tool_lists()
        for t in ("ikiz__run_command", "ikiz__write_file", "ikiz__claude_run", "ikiz__local_llm_start",
                  "ikiz__ekran_uygulama_izni", "ikiz__ekran_kritik_tikla", "shell", "write", "edit"):
            self.assertIn(t, ask)
        self.assertIn("ikiz__read_file", allow)
        self.assertFalse(set(ask) & set(allow))


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.home = _TMP / "home"
        (self.home / ".claude" / "skills" / "benim-skill").mkdir(parents=True, exist_ok=True)
        (self.home / ".claude" / "skills" / "benim-skill" / "SKILL.md").write_text(
            "---\nname: benim-skill\ndescription: deneme\n---\nmetin\n", encoding="utf-8")
        (self.home / ".claude" / "skills" / "computer-use").mkdir(exist_ok=True)
        (self.home / ".claude" / "skills" / "computer-use" / "SKILL.md").write_text(
            "---\nname: computer-use\ndescription: x\n---\nmcp__computer-use__screenshot\n", encoding="utf-8")
        plug = self.home / ".claude" / "plugins" / "synced" / "a" / "p1"
        (plug / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (plug / ".claude-plugin" / "plugin.json").write_text('{"name": "eklentim"}', encoding="utf-8")
        (plug / "skills" / "rapor").mkdir(parents=True, exist_ok=True)
        (plug / "skills" / "rapor" / "SKILL.md").write_text("---\nname: rapor\ndescription: r\n---\n", encoding="utf-8")
        (plug / ".mcp.json").write_text(json.dumps({"mcpServers": {
            "uzak": {"type": "http", "url": "https://mcp.example.com/mcp"},
            "baglayici": {"type": "http", "url": ""}}}), encoding="utf-8")
        py = sys.executable.replace("\\", "\\\\")
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {
            "ikiz": {"type": "http", "url": "http://127.0.0.1:7777/mcp", "headers": {"Authorization": "Bearer x"}},
            "yerel": {"command": sys.executable, "args": ["-m", "sunucu"], "env": {"DIL": "tr",
                                                                                  "API_KEY": "${BENIM_ANAHTAR}"}},
            "sirli": {"command": sys.executable, "env": {"GITHUB_TOKEN": "ghp_" + "a" * 36}},
            "argsir": {"command": sys.executable, "args": ["--token", "abc"]},
            "yok": {"command": "boyle-bir-komut-yok-123"},
            "sse": {"type": "sse", "url": "http://127.0.0.1:9/sse"}}}), encoding="utf-8")
        del py

    def test_sync(self):
        cdir = _TMP / "goose-config"
        exts, rep = gui_esitle.sync(cdir, 7777, root=self.home)
        mcp = {r["ad"]: r for r in rep["mcp"]}
        self.assertEqual(mcp["ikiz"]["durum"], "yerleşik")
        self.assertEqual(mcp["yerel"]["durum"], "aktarıldı")
        self.assertEqual(exts["cc-yerel"]["env_keys"], ["BENIM_ANAHTAR"])
        self.assertEqual(exts["cc-yerel"]["envs"].get("API_KEY"), "${BENIM_ANAHTAR}")
        self.assertNotIn("ghp_", json.dumps(exts))
        self.assertIn("sır", mcp["sirli"]["neden"])
        self.assertIn("sır", mcp["argsir"]["neden"])
        self.assertIn("komut", mcp["yok"]["neden"])
        self.assertIn("SSE", mcp["sse"]["neden"])
        self.assertTrue(mcp["uzak"]["neden"].startswith("OAuth"))
        self.assertIn("adres yok", mcp["baglayici"]["neden"])
        sk = {r["ad"]: r for r in rep["skill"]}
        self.assertEqual(sk["benim-skill"]["durum"], "doğrudan")
        self.assertEqual(sk["computer-use"]["durum"], "gizlendi")
        self.assertEqual(sk["rapor"]["durum"], "aktarıldı")
        self.assertEqual(sk["ekran-kontrolu"]["durum"], "ikiz")
        self.assertTrue((cdir / "skills" / "claude-eklenti" / "eklentim" / "rapor" / "SKILL.md").is_file())
        stub = (cdir / "skills" / "claude-golge" / "computer-use" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: computer-use", stub)
        self.assertIn("ekran-kontrolu", stub)
        self.assertTrue((cdir / "skills" / "ikiz" / "ekran-kontrolu" / "SKILL.md").is_file())


class EnvArgsTest(unittest.TestCase):
    def test_extensions_carry_settings_as_arguments(self):
        from ikiz import llm, mcp_env
        m = {"id": "deneme", "name": "Deneme"}
        exts = gui_ajan._extensions(m, "http://127.0.0.1:1/llm/x", {"cc-a": {
            "type": "stdio", "name": "cc-a", "cmd": "a.exe", "args": ["-x"], "envs": {"DIL": "tr"}}})
        args = exts["ikiz"]["args"]
        self.assertTrue(args[0].endswith("mcp_gui.py"))
        self.assertIn("--env", args)
        self.assertTrue(any(a.startswith("IKIZ_CONFIG_FILE=") for a in args))
        self.assertTrue(exts["cc-a"]["args"][0].endswith("mcp_env.py"))
        env, cmd = mcp_env.split(exts["cc-a"]["args"][1:])
        self.assertEqual(env, {"DIL": "tr"})
        self.assertEqual(cmd, ["a.exe", "-x"])
        del llm


class EkranGuardTest(unittest.TestCase):
    def test_irreversible(self):
        self.assertTrue(ekran.irreversible_word({"ad": "Gönder", "ust": []}))
        self.assertTrue(ekran.irreversible_word({"ad": "SİL", "ust": []}))
        self.assertTrue(ekran.irreversible_word({"ad": "Place order", "ust": []}))
        self.assertTrue(ekran.irreversible_word({"ad": "", "ust": [{"ad": "Satın al"}]}))
        self.assertTrue(ekran.irreversible_word({"ad": "Evet", "ust": [], "pencere": "Dosyayı sil"}))
        self.assertIsNone(ekran.irreversible_word({"ad": "Evet", "ust": [], "pencere": "Kaydedilsin mi?"}))
        self.assertIsNone(ekran.irreversible_word({"ad": "Dosya", "ust": [], "pencere": "Not Defteri"}))
        self.assertIsNone(ekran.irreversible_word({"ad": "Silgi", "ust": []}))

    def test_sensitive_fields(self):
        self.assertTrue(ekran.sensitive_field({"sifre": True}))
        self.assertTrue(ekran.sensitive_field({"ad": "Şifre"}))
        self.assertTrue(ekran.sensitive_field({"ad": "", "etiket": "Kart numarası"}))
        self.assertTrue(ekran.sensitive_field({"ad": "Doğrulama kodu"}))
        self.assertTrue(ekran.sensitive_field({"aid": "otp-input"}))
        self.assertTrue(ekran.sensitive_field(None))  # cannot read the field: refuse
        self.assertIsNone(ekran.sensitive_field({"ad": "Metin düzenleyicisi", "tur": "ControlType.Document"}))

    def test_risky_text(self):
        self.assertTrue(ekran.risky_text("kart: 4111 1111 1111 1111", {}))
        self.assertTrue(ekran.risky_text("482913", {"tur": "ControlType.Edit"}))
        self.assertIsNone(ekran.risky_text("482913", {"tur": "ControlType.Document"}))
        self.assertIsNone(ekran.risky_text("Merhaba ikiz 2026", {}))
        self.assertFalse(ekran.card_number_in("1234 5678 9012 3456"))

    def test_keys(self):
        self.assertEqual(ekran.parse_keys("ctrl+s"), [0x11, 0x53])
        self.assertEqual(ekran.parse_keys("Enter"), [0x0D])
        for bad in ("win+r", "ctrl+shift+esc", "ctrl+alt+delete"):
            with self.assertRaises(PermissionError):
                ekran.parse_keys(bad)
        with self.assertRaises(ValueError):
            ekran.parse_keys("ç")

    def test_png_and_shrink(self):
        import numpy as np
        img = (np.arange(30 * 40 * 3) % 256).astype(np.uint8).reshape(30, 40, 3)
        small = ekran._shrink(img, 20)
        self.assertEqual(small.shape, (15, 20, 3))
        png = ekran._png(small)
        self.assertTrue(png.startswith(b"\x89PNG"))
        import struct
        import zlib
        idat = png[png.index(b"IDAT") + 4: png.index(b"IEND") - 8]
        raw = zlib.decompress(idat)
        self.assertEqual(len(raw), 15 * (1 + 20 * 3))
        row0 = np.frombuffer(raw[1:61], np.uint8).reshape(20, 3).astype(int)
        self.assertTrue((np.cumsum(row0, axis=0) % 256 == small[0]).all())  # Sub filter round trip
        del struct

    def test_forbidden_and_grants(self):
        with self.assertRaises(PermissionError):
            ekran.ekran_uygulama_izni("powershell", oturum="t")
        r = ekran.ekran_uygulama_izni("notepad", oturum="t")
        self.assertIn("notepad.exe", r["izinli"])
        key, s = ekran._session("t")
        with self.assertRaises(PermissionError):
            ekran._allowed(s, {"uygulama": "calc.exe", "baslik": ""}, "tıklama")
        self.assertEqual(ekran._allowed(s, {"uygulama": "notepad.exe", "baslik": "a"}, "tıklama"), "notepad.exe")
        s["apps"].add("msedge.exe")
        with self.assertRaises(PermissionError):  # the panel's own tab
            ekran._allowed(s, {"uygulama": "msedge.exe", "baslik": "ikiz - Microsoft Edge"}, "tıklama")

    def test_stop_and_blockers(self):
        ekran.stop("test")
        with self.assertRaises(PermissionError):
            ekran._check_act()
        ekran.resume()
        ekran._check_act()
        ekran._cfg()["engelli"] = [os.path.basename(sys.executable)]  # this test's own python counts as "the game"
        try:
            with self.assertRaises(PermissionError):
                ekran._check_on()
        finally:
            ekran._cfg()["engelli"] = ["deadlock.exe"]


if __name__ == "__main__":
    unittest.main()
