"""Unit tests of asking Codex (ikiz/llm_codex.py) and of choosing Claude or Codex in chats (ikiz/llm_chat.py).
The Codex CLI is replaced by a fake process: nothing here talks to OpenAI.

    python -m unittest tests.test_codex        (from the repository root, with ikiz's venv)
"""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-codex-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")  # a throwaway config, never the PC's own
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")
os.environ["IKIZ_LLM_CHATS"] = str(_TMP / "chats")
os.environ["CODEX_HOME"] = str(_TMP / "codex-home")  # never the user's real login folder

from ikiz import llm_chat, llm_codex  # noqa: E402


class FakeProc:
    seen = {}

    def __init__(self, argv, **kw):
        FakeProc.seen = {"argv": argv, "cwd": kw.get("cwd")}
        self.argv, self.returncode, self.pid = argv, 0, 1

    def communicate(self, data):
        FakeProc.seen["stdin"] = data.decode("utf-8")
        out = Path(self.argv[self.argv.index("--output-last-message") + 1])
        out.write_text("Codex cevabı: 42", encoding="utf-8")
        return b"", b""


class Codex(unittest.TestCase):
    def setUp(self):
        self.exe = _TMP / "codex.exe"
        self.exe.write_bytes(b"")
        self._orig = (llm_codex.exe, llm_codex.subprocess.Popen)
        llm_codex.exe = lambda: self.exe
        llm_codex.subprocess.Popen = FakeProc

    def tearDown(self):
        llm_codex.exe, llm_codex.subprocess.Popen = self._orig

    def test_not_logged_in(self):
        ok, why = llm_codex.available()
        self.assertFalse(ok)
        self.assertEqual(why, llm_codex.NOT_LOGGED_IN)
        with self.assertRaises(PermissionError):
            asyncio.run(llm_codex.ask("soru"))

    def test_ask_read_only(self):
        home = _TMP / "codex-home"
        home.mkdir(exist_ok=True)
        (home / "auth.json").write_text("{}")  # only its existence is checked
        try:
            r = asyncio.run(llm_codex.ask("Hangi sayı?", system="Kısa cevap ver."))
        finally:
            (home / "auth.json").unlink()
        self.assertEqual(r["text"], "Codex cevabı: 42")
        argv = FakeProc.seen["argv"]
        self.assertEqual(argv[1], "exec")
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        for flag in ("--ephemeral", "--skip-git-repo-check"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[-1], "-")  # the prompt comes on stdin, never on the command line
        self.assertNotIn("Hangi sayı?", " ".join(argv))
        self.assertIn("Kısa cevap ver.", FakeProc.seen["stdin"])
        self.assertIn("Hangi sayı?", FakeProc.seen["stdin"])
        self.assertFalse(any(llm_codex.WORK_DIR.glob("cevap-*")))  # the answer file is removed

    def test_usage_limit_message(self):
        class Limited(FakeProc):
            def communicate(self, data):
                self.returncode = 1
                return b"", ("ERROR: You've hit your usage limit. Upgrade to Pro, or try again at Nov 26th, "
                             "2026 12:08 AM.").encode()
        llm_codex.subprocess.Popen = Limited
        home = _TMP / "codex-home"
        home.mkdir(exist_ok=True)
        (home / "auth.json").write_text("{}")
        try:
            with self.assertRaises(RuntimeError) as cm:
                asyncio.run(llm_codex.ask("soru"))
        finally:
            (home / "auth.json").unlink()
        self.assertIn("kullanım sınırı", str(cm.exception))
        self.assertIn("Nov 26th, 2026 12:08 AM", str(cm.exception))


class ChatConsultant(unittest.TestCase):
    def test_tool_and_labels(self):
        self.assertEqual(llm_chat.consult_tool("codex")[0]["function"]["name"], "ask_codex")
        self.assertEqual(llm_chat.consult_tool("claude")[0]["function"]["name"], "ask_claude")
        self.assertEqual(llm_chat._consultant_of("ask_codex"), "codex")
        view = llm_chat.local_view([{"role": "user", "author": "user", "content": "soru"},
                                    {"role": "assistant", "author": "codex", "content": "cevap"}])
        self.assertIn("[Codex]: cevap", view[0]["content"])

    def test_debate_asks_the_chosen_consultant(self):
        """The debate loop must not lose the consultant (a loop variable once shadowed it: Codex debates asked Claude)."""
        asked = []

        async def fake_consult(who, prompt, settings=None, system=None):
            asked.append(who)
            return {"text": f"{who} cevabı", "model": who, "cost_usd": None, "seconds": 0.1}

        async def fake_complete(*a, **kw):
            yield {"t": "c", "d": "yerel cevap"}
            yield {"t": "done", "stats": {}}

        orig = (llm_chat._ask_consultant, llm_chat.complete, llm_chat._model_of)
        llm_chat._ask_consultant, llm_chat.complete = fake_consult, fake_complete
        llm_chat._model_of = lambda mid: {"id": mid, "name": "Test modeli"}
        try:
            cid = llm_chat.create("tartışma")["id"]

            async def run():
                return [ev async for ev in llm_chat.debate(cid, "konu", {"pc": "PC1", "model_id": "m"}, 1, "local",
                                                           "sonnet", "", "", {}, who="codex")]
            evs = asyncio.run(run())
        finally:
            llm_chat._ask_consultant, llm_chat.complete, llm_chat._model_of = orig
        self.assertEqual(asked, ["codex"])
        turn = [e for e in evs if e.get("t") == "turn" and e.get("who") == "claude"][0]
        self.assertEqual((turn["by"], turn["name"]), ("codex", "Codex"))
        self.assertEqual(llm_chat.get(cid)["messages"][-1]["author"], "codex")

    def test_setting_kept(self):
        conv = {}
        llm_chat._save_settings(conv, {"consultant": "codex", "other": 1})
        self.assertEqual(conv["settings"], {"consultant": "codex"})


if __name__ == "__main__":
    unittest.main()
