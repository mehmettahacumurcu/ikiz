"""Unit tests of the messaging gateway's settings, Hermes config, environment and secret handling (ikiz/gateway.py,
ikiz/wincred.py). Nothing here starts Hermes or talks to Telegram/WhatsApp.

    python -m unittest tests.test_gateway        (from the repository root, with ikiz's venv)
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-gw-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")  # a throwaway config, never the PC's own
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")

from ikiz import gateway, wincred  # noqa: E402
from ikiz.config import CFG  # noqa: E402

TOKEN = "123456789:" + "A" * 35  # shaped like a bot token, not a real one
MODEL = next(m["id"] for m in __import__("ikiz.llm", fromlist=["x"]).catalog_data()["models"])


class Base(unittest.TestCase):
    def setUp(self):
        CFG.pop("gateway", None)
        self.home = Path(tempfile.mkdtemp(dir=_TMP))
        self._home, gateway.home = gateway.home, lambda: self.home


    def tearDown(self):
        gateway.home = self._home


class Settings(Base):
    def test_defaults_are_safe(self):
        s = gateway.settings()
        self.assertFalse(s["telegram"]["enabled"] or s["whatsapp"]["enabled"] or s["autostart"])
        self.assertEqual(s["tools"], ["memory", "todo", "session_search", "clarify", "ikiz-hafiza", "ikiz-okuma"])

    def test_ids(self):
        self.assertEqual(gateway._ids(" 123456, +905321234567 ;123456", "x", 4, 15), "123456,905321234567")
        with self.assertRaises(ValueError):
            gateway._ids("12ab34", "x", 4, 15)

    def test_update_validates(self):
        with self.assertRaises(ValueError):
            gateway.update_settings({"ctx": 32768})
        with self.assertRaises(ValueError):
            gateway.update_settings({"tools": ["memory", "terminal"]})
        with self.assertRaises(ValueError):
            gateway.update_settings({"whatsapp": {"number": "905321234567, 905551112233"}})
        with self.assertRaises(LookupError):
            gateway.update_settings({"model_id": "no-such-model"})

    def test_update_saves(self):
        st = gateway.update_settings({"model_pc": "PC1", "model_id": MODEL, "ctx": 65536,
                                      "telegram": {"enabled": True, "users": "123456789"},
                                      "whatsapp": {"enabled": True, "mode": "bot", "number": "+905321234567"},
                                      "tools": ["memory", "web"], "autostart": True})
        s = st["settings"]
        self.assertEqual(s["whatsapp"]["number"], "905321234567")
        self.assertEqual(s["tools"], ["memory", "web"])
        self.assertTrue(CFG["gateway"]["autostart"])
        locked_on = [t for t in st["tools"] if t["locked"] and t["on"]]
        self.assertEqual(locked_on, [])


class HermesConfig(Base):
    def _s(self, **kw):
        s = gateway.settings()
        s.update(model_id=MODEL, ctx=65536, **kw)
        s["telegram"]["enabled"] = s["whatsapp"]["enabled"] = True
        return s

    def test_disabled_platform_is_off(self):
        s = self._s()
        s["whatsapp"]["enabled"] = False
        text = gateway.config_text(s, "http://x", "k", Path(r"C:\t\bridge.js"))
        self.assertIn("  whatsapp:\n    enabled: false", text)
        self.assertNotIn("\nwhatsapp:", text)  # no top-level block: it would create the platform again
        self.assertNotIn("bridge_script", text)
        self.assertIn("\ntelegram:\n  unauthorized_dm_behavior: ignore", text)

    def test_config_has_only_safe_tools(self):
        text = gateway.config_text(self._s(tools=["memory", "clarify"]), "http://pc1:7777/llm/x", "k")
        self.assertIn('telegram: ["memory", "clarify"]', text)
        self.assertIn('whatsapp: ["memory", "clarify"]', text)
        for bad in ("terminal", "file", "code_execution", "browser", "delegation", "cronjob", "mcp_servers"):
            self.assertNotIn(bad, text)
        self.assertIn("mode: manual", text)
        self.assertIn(f'allow_admin_from: ["{gateway.NO_ADMIN}"]', text)
        self.assertIn("unauthorized_dm_behavior: ignore", text)
        self.assertIn('base_url: "http://pc1:7777/llm/x/v1"', text)
        self.assertNotIn("bridge_script", text)
        try:
            import yaml
        except ImportError:
            return
        y = yaml.safe_load(text)
        self.assertEqual(y["platform_toolsets"]["telegram"], ["memory", "clarify"])
        self.assertEqual(y["whatsapp"]["user_allowed_commands"], gateway.USER_COMMANDS)
        self.assertIs(y["platforms"]["discord"]["enabled"], False)
        self.assertNotIn("telegram", y["platforms"])

    def test_shared_memory_is_its_own_small_server(self):
        CFG["hafiza"] = {"path": str(_TMP / "kasa"), "owner": ""}
        text = gateway.config_text(self._s(tools=["memory", "ikiz-hafiza"]), "http://x", "k")
        self.assertIn('telegram: ["memory", "mcp-ikiz-hafiza"]', text)
        self.assertIn("mcp_servers:\n  ikiz-hafiza:", text)
        self.assertIn('IKIZ_MCP_TOOLS: "hafiza"', text)  # memory tools only: no ask_claude from the phone
        self.assertEqual(text.count("\n  ikiz-"), 1)  # no other MCP server
        self.assertIn("environment_hint:", text)
        for bad in ("terminal", "code_execution", "browser", "delegation", "cronjob"):
            self.assertNotIn(bad, text)
        try:
            import yaml
        except ImportError:
            return
        y = yaml.safe_load(text)
        self.assertEqual(list(y["mcp_servers"]), ["ikiz-hafiza"])
        self.assertIn("hafiza_yaz", y["agent"]["environment_hint"])

    def test_bridge_script(self):
        text = gateway.config_text(self._s(), "http://x", "k", Path(r"C:\t\hermes-wa\bridge.js"))
        self.assertIn('bridge_script: "C:\\\\t\\\\hermes-wa\\\\bridge.js"', text)
        self.assertEqual(text.count("\nplatforms:"), 1)  # one platforms: block (YAML keeps only the last duplicate)
        self.assertIn("  discord:\n    enabled: false", text)

    def test_env(self):
        os.environ["GATEWAY_ALLOW_ALL_USERS"] = "true"
        os.environ["WHATSAPP_ALLOWED_USERS"] = "*"
        os.environ["TELEGRAM_BOT_TOKEN"] = "leak"
        try:
            s = self._s()
            s["telegram"].update(enabled=False, users="1234")
            s["whatsapp"]["enabled"] = False
            env = gateway.gateway_env(s, TOKEN)
            self.assertNotIn("TELEGRAM_BOT_TOKEN", env)
            self.assertNotIn("GATEWAY_ALLOW_ALL_USERS", env)
            self.assertEqual(env["WHATSAPP_ENABLED"], "false")
            self.assertNotIn("WHATSAPP_ALLOWED_USERS", env)
            self.assertEqual(env["HERMES_HOME"], str(self.home))
            s["telegram"]["enabled"] = True
            s["whatsapp"].update(enabled=True, mode="self-chat", number="905321234567")
            env = gateway.gateway_env(s, TOKEN, Path(r"C:\node"))
            self.assertEqual(env["TELEGRAM_BOT_TOKEN"], TOKEN)
            self.assertEqual(env["TELEGRAM_ALLOWED_USERS"], "1234")
            self.assertEqual(env["WHATSAPP_ALLOWED_USERS"], "905321234567")
            self.assertEqual(env["WHATSAPP_DM_POLICY"], "allowlist")
            self.assertEqual(env["WHATSAPP_GROUP_POLICY"], "disabled")
            self.assertTrue(env["PATH"].startswith("C:\\node" + os.pathsep))
        finally:
            for k in ("GATEWAY_ALLOW_ALL_USERS", "WHATSAPP_ALLOWED_USERS", "TELEGRAM_BOT_TOKEN"):
                os.environ.pop(k, None)

    def test_bridge_stamp(self):
        d = self.home / "wa"
        (d / "node_modules").mkdir(parents=True)
        (d / "package.json").write_text('{"name": "x"}')
        gateway._bridge_stamp(d / "bridge.js")
        import hashlib
        want = hashlib.sha256(b'{"name": "x"}').hexdigest()[:16]
        self.assertEqual((d / "node_modules" / ".hermes-pkg-hash").read_text(), want)

    def test_checks(self):
        s = self._s()
        s["telegram"].update(enabled=True, users="")
        problems = " ".join(gateway._checks(s))
        self.assertIn("kullanıcı kimliğini", problems)

    def test_not_running_without_state(self):
        gateway.STATE_PATH.unlink(missing_ok=True)
        self.assertFalse(gateway.running())
        self.assertIsNone(gateway.status()["pid"])

    def test_secret_name_of_test_instance(self):
        self.assertTrue(gateway.TG_SECRET.startswith("ikiz/hermes-gateway/telegram-bot-token@"))


class Secrets(Base):
    def test_mask(self):
        line = f"connect https://api.telegram.org/bot{TOKEN}/getMe and 987654321:{'b' * 40} and key"
        out = gateway.mask(line, ["key"])
        self.assertNotIn(TOKEN, out)
        self.assertNotIn("b" * 40, out)
        self.assertNotIn(" key", out)

    def test_bad_token_not_echoed(self):
        with self.assertRaises(ValueError) as cm:
            gateway.set_telegram_token("not-a-token-secret-value")
        self.assertNotIn("secret-value", str(cm.exception))

    @unittest.skipUnless(sys.platform == "win32", "Windows Credential Manager")
    def test_wincred_roundtrip(self):
        target = "ikiz/test/gateway-unit-test"
        try:
            self.assertIsNone(wincred.read(target))
            wincred.write(target, "değer-ü-1")
            self.assertEqual(wincred.read(target), "değer-ü-1")
            self.assertTrue(wincred.exists(target))
        finally:
            wincred.delete(target)
        self.assertIsNone(wincred.read(target))
        wincred.delete(target)  # deleting a missing one is fine


if __name__ == "__main__":
    unittest.main()
