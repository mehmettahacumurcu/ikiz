"""Unit tests of the agent's lifecycle log, Windows power/session messages, the peer watcher's wake-up and the
watchdog (ikiz/yasam.py, ikiz/discovery.py, ikiz/bekci.py). Nothing here starts an agent.

    python -m unittest tests.test_yasam        (from the repository root, with ikiz's venv)
"""
import os
import tempfile
import time
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-yasam-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")  # a throwaway config, never the PC's own
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")

from ikiz import bekci, discovery, yasam  # noqa: E402


def _tail():
    return yasam.LOG.read_text(encoding="utf-8") if yasam.LOG.exists() else ""


class PowerMessages(unittest.TestCase):
    def test_sleep_and_wake(self):
        woke = []
        yasam._resumed_at[0] = 0
        self.assertEqual(yasam.handle(yasam.WM_POWERBROADCAST, yasam.PBT_APMSUSPEND, 0), 1)
        yasam.handle(yasam.WM_POWERBROADCAST, yasam.PBT_APMRESUMEAUTOMATIC, 0, lambda: woke.append(1))
        yasam.handle(yasam.WM_POWERBROADCAST, yasam.PBT_APMRESUMESUSPEND, 0, lambda: woke.append(1))  # same wake
        time.sleep(0.2)
        self.assertEqual(woke, [1])
        log = _tail()
        self.assertIn("uykuya geçiyor", log)
        self.assertIn("uykudan uyandı", log)

    def test_session_end(self):
        self.assertEqual(yasam.handle(yasam.WM_QUERYENDSESSION, 0, 0), 1)
        yasam.handle(yasam.WM_ENDSESSION, 1, yasam.ENDSESSION_LOGOFF)
        log = _tail()
        self.assertIn("Windows oturumu bitirmek istiyor", log)
        self.assertIn("oturum kapatılıyor", log)
        self.assertIsNone(yasam.handle(0x0001, 0, 0))  # anything else: default handling

    @unittest.skipUnless(os.name == "nt", "Windows window messages")
    def test_window_receives_messages(self):
        import ctypes
        yasam.power_watch()
        for _ in range(50):
            if yasam._hwnd[0]:
                break
            time.sleep(0.05)
        self.assertTrue(yasam._hwnd[0])
        yasam._resumed_at[0] = 0
        ctypes.windll.user32.SendMessageW(yasam._hwnd[0], yasam.WM_POWERBROADCAST, yasam.PBT_APMRESUMEAUTOMATIC, 0)
        self.assertIn("uykudan uyandı", _tail())


class Discovery(unittest.TestCase):
    def test_wake_nudges_the_watcher(self):
        discovery._wake.clear()
        orig = discovery.time.sleep
        discovery.time.sleep = lambda s: None
        try:
            discovery.wake()
        finally:
            discovery.time.sleep = orig
        self.assertTrue(discovery._wake.is_set())


class Watchdog(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self._orig = (bekci._listening, bekci._spawn, bekci.CHECK_GAP)
        bekci.CHECK_GAP = 0
        bekci.LOG_DIR = _TMP / "logs"
        (bekci.LOG_DIR / "restart.log").unlink(missing_ok=True)
        (bekci.LOG_DIR / "bekci-baslatti").unlink(missing_ok=True)

    def tearDown(self):
        bekci._listening, bekci._spawn, bekci.CHECK_GAP = self._orig

    def test_running_agent_is_left_alone(self):
        bekci._listening = lambda p: True
        bekci._spawn = lambda argv: self.calls.append(argv)
        self.assertEqual(bekci.run(), 0)
        self.assertEqual(self.calls, [])

    def test_restart_in_progress_waits(self):
        bekci._listening = lambda p: False
        bekci._spawn = lambda argv: self.calls.append(argv)
        bekci.LOG_DIR.mkdir(parents=True, exist_ok=True)
        (bekci.LOG_DIR / "restart.log").write_text("x")
        self.assertEqual(bekci.run(), 0)
        self.assertEqual(self.calls, [])

    def test_dead_agent_is_started(self):
        state = {"up": False}

        class P:
            pid = 4242

            def poll(self):
                return None

        def spawn(argv):
            self.calls.append(argv)
            state["up"] = True
            return P()
        bekci._listening = lambda p: state["up"]
        bekci._spawn = spawn
        self.assertEqual(bekci.run(), 0)
        self.assertEqual(self.calls[0][1:], ["-m", "ikiz"])
        # bekci's own log (setUp points it at _TMP); in a full run another test module may have imported
        # ikiz.config first with a different IKIZ_LOG_DIR, so yasam.LOG can be elsewhere
        self.assertIn("ajan başladı", (bekci.LOG_DIR / "yasam.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
