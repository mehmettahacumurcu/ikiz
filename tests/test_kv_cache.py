"""Unit tests of the conversations' KV caches on disk (ikiz/kv_cache.py): keys, the turn boundary of the priming
prefix, the compatibility signature and the space limits. Nothing here starts llama-server.

    python -m unittest tests.test_kv_cache        (from the repository root, with ikiz's venv)
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-kv-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")  # a throwaway config, never the PC's own
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")
os.environ["IKIZ_KV_DIR"] = str(_TMP / "kv")

from ikiz import kv_cache, llm  # noqa: E402
from ikiz.config import CFG  # noqa: E402


class Keys(unittest.TestCase):
    def test_panel_key(self):
        self.assertEqual(kv_cache.conv_key({}, "PC1-abc123"), "c-PC1-abc123")
        self.assertEqual(kv_cache.conv_key({}, "PC 1/abc"), "c-PC_1_abc")

    def test_harness_key_is_the_conversation_start(self):
        base = [{"role": "system", "content": "s"}, {"role": "user", "content": "ilk"}]
        a = kv_cache.conv_key({"messages": base})
        b = kv_cache.conv_key({"messages": base + [{"role": "assistant", "content": "x"},
                                                   {"role": "user", "content": "ikinci"}]})
        c = kv_cache.conv_key({"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "başka"}]})
        self.assertEqual(a, b)  # later turns of the same conversation
        self.assertNotEqual(a, c)
        self.assertTrue(a.startswith("h-"))
        self.assertIsNone(kv_cache.conv_key({"messages": []}))

    def test_prefix_key_is_system_and_tools(self):
        """New sessions of one harness share it (another first message), another tool list does not."""
        tools = [{"type": "function", "function": {"name": "list_pcs", "parameters": {}}}]
        sys_ = {"role": "system", "content": "harness sistemi"}
        a = kv_cache.prefix_key({"messages": [sys_, {"role": "user", "content": "ilk"}], "tools": tools})
        b = kv_cache.prefix_key({"messages": [sys_, {"role": "user", "content": "başka bir soru"}], "tools": tools})
        c = kv_cache.prefix_key({"messages": [sys_, {"role": "user", "content": "ilk"}], "tools": tools[:0]})
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertTrue(a.startswith("p-") and kv_cache.KEY_RE.match(a))
        self.assertIsNone(kv_cache.prefix_key({"messages": [{"role": "user", "content": "sistem yok"}]}))


class Prefix(unittest.TestCase):
    def test_cut_at_end_of_turn(self):
        head = "<|im_start|>user\nsoru<|im_end|>\n<|im_start|>assistant\ncevap<|im_end|>\n<|im_start|>user\n"
        a, b = (head + ph for ph in kv_cache.PLACEHOLDER)
        p = kv_cache.cut_turn(kv_cache.common_prefix(a, b))
        self.assertTrue(p.endswith("cevap<|im_end|>\n"))

    def test_no_newline_template_kept(self):
        self.assertEqual(kv_cache.cut_turn("<s>[INST]x[/INST]y</s>[INST]"), "<s>[INST]x[/INST]y</s>[INST]")


class Signature(unittest.TestCase):
    def test_opts(self):
        o = kv_cache._opts(["-m", "C:\\m.gguf", "--host", "0.0.0.0", "-c", "65536", "--jinja", "--cache-type-k",
                            "q4_0", "--no-op-offload", "--slot-save-path", "C:\\kv"])
        self.assertEqual(o["m"], ["C:\\m.gguf"])
        self.assertEqual(o["c"], ["65536"])
        self.assertEqual(o["cache-type-k"], ["q4_0"])
        self.assertEqual(o["jinja"], [True])
        self.assertEqual(o["slot-save-path"], ["C:\\kv"])

    def test_server_args_follow_setting(self):
        CFG["llm"]["kv_cache"] = {"on": False}
        self.assertEqual(kv_cache.server_args(), [])
        CFG["llm"]["kv_cache"] = {"on": True}
        self.assertEqual(kv_cache.server_args(), ["--slot-save-path", str(kv_cache.KV_DIR)])

    def test_signature_changes_with_kv_type(self):
        f = _TMP / "model.gguf"
        f.write_bytes(b"x" * 10)
        saved = dict(llm.procs)
        alive = llm._alive
        try:
            llm._alive = lambda key: True
            sigs = []
            for kt in ("q8_0", "q4_0"):
                llm.procs["server"] = {"pid": len(sigs) + 1, "model_id": "yok", "ctx": 65536, "engine": "llama",
                                       "args": ["-m", str(f), "-c", "65536", "--cache-type-k", kt]}
                sigs.append(kv_cache.signature())
            self.assertNotEqual(sigs[0][0], sigs[1][0])
            self.assertEqual(sigs[1][1]["kv"]["cache-type-k"], "q4_0")
            self.assertEqual(sigs[1][1]["files"][0]["name"], "model.gguf")
        finally:
            llm.procs.clear()
            llm.procs.update(saved)
            llm._alive = alive


class NoReuse(unittest.TestCase):
    """Models whose server re-reads whole prompts (llama-inkling's Inkling) get no slot saving: off in the catalog,
    and switched off for the running server when a prime turns out to be read from the start."""

    def test_catalog_flag_keeps_slot_path_out(self):
        CFG["llm"]["kv_cache"] = {"on": True}
        qwen = llm.find_model("qwen3.6-35b-a3b")
        args = llm._args_for(qwen, llm.profile_of(qwen, "pc1"), 65536, "C:\\m.gguf", [])
        self.assertIn("--slot-save-path", args)
        off = {**qwen, "kv_cache": False}
        args = llm._args_for(off, llm.profile_of(qwen, "pc1"), 65536, "C:\\m.gguf", [])
        self.assertNotIn("--slot-save-path", args)

    def test_inkling_thinking_only_in_kwargs(self):
        """llama-inkling reads a top-level reasoning_effort its own way; it must not be sent (prompt prefix stays the
        same for the panel's requests and kv_cache's prime)."""
        from ikiz import llm_chat
        ink = llm.find_model("inkling-2-mini-iq4-1m")
        extra, _, _ = llm_chat._thinking_params(ink, "off", None)
        self.assertEqual(extra, {"chat_template_kwargs": {"reasoning_effort": "none"}})
        q38 = next(m for m in llm.catalog_data()["models"] if (m.get("thinking") or {}).get("type") == "effort"
                   and (m.get("thinking") or {}).get("top_level", True))
        extra, _, _ = llm_chat._thinking_params(q38, "low", None)
        self.assertIn("reasoning_effort", extra)

    def test_no_reuse_turns_it_off(self):
        saved, alive = dict(llm.procs), llm._alive
        try:
            llm._alive = lambda key: True
            llm.procs["server"] = {"pid": 4242, "args": ["--slot-save-path", "C:\kv", "--parallel", "1"]}
            CFG["llm"]["kv_cache"] = {"on": True}
            self.assertTrue(kv_cache.active())
            kv_cache._slot["no_reuse"] = 4242
            self.assertFalse(kv_cache.active())
            llm.procs["server"]["pid"] = 4243  # a new server process starts with it on again
            self.assertTrue(kv_cache.active())
        finally:
            kv_cache._slot.pop("no_reuse", None)
            llm.procs.clear()
            llm.procs.update(saved)
            llm._alive = alive


class Space(unittest.TestCase):
    def setUp(self):
        kv_cache.KV_DIR.mkdir(parents=True, exist_ok=True)
        for p in kv_cache.KV_DIR.iterdir():
            p.unlink()

    def _put(self, key, size, used):
        (kv_cache.KV_DIR / f"{key}.bin").write_bytes(b"\0" * size)
        (kv_cache.KV_DIR / f"{key}.json").write_text(json.dumps({"key": key, "used": used}), encoding="utf-8")

    def test_oldest_go_first(self):
        CFG["llm"]["kv_cache"] = {"on": True, "cap_gb": 2500 / 1024 ** 3}  # 2500 bytes
        self._put("c-eski", 1000, 1)
        self._put("c-orta", 1000, 2)
        self._put("c-yeni", 1000, 3)
        kv_cache.enforce_limits()
        left = sorted(x["key"] for x in kv_cache.entries())
        self.assertEqual(left, ["c-orta", "c-yeni"])

    def test_forget_and_clear(self):
        CFG["llm"]["kv_cache"] = {"on": True, "cap_gb": 20}
        self._put("c-PC1-abcdef", 10, 1)
        self._put("c-PC1-ghijkl", 10, 2)
        kv_cache.forget("c-PC1-abcdef")
        self.assertEqual([x["key"] for x in kv_cache.entries()], ["c-PC1-ghijkl"])
        with self.assertRaises(ValueError):
            kv_cache.forget("../x")
        kv_cache.clear()
        self.assertEqual(kv_cache.entries(), [])

    def test_settings_validate(self):
        with self.assertRaises(ValueError):
            kv_cache.update_settings({"cap_gb": 0})


class MemoryPin(unittest.TestCase):
    """The memory summary at the start of a chat's system prompt stays the same through the chat (llm_chat), so
    the conversation's KV prefix (in memory and on disk) stays usable when the vault's summary changes."""

    def test_pinned_until_switches_change(self):
        from ikiz import llm_chat
        conv = {}
        self.assertEqual(llm_chat._pin_memory(conv, "özet 1", "11"), "özet 1")
        self.assertEqual(llm_chat._pin_memory(conv, "özet 2", "11"), "özet 1")  # same chat: kept
        self.assertEqual(llm_chat._pin_memory(conv, "özet 2", "01"), "özet 2")  # switches changed: taken again
        self.assertEqual(llm_chat._pin_memory(conv, "", "00"), "")  # memory off: nothing, and the pin goes
        self.assertNotIn("hafiza_blok", conv)

    def test_failed_summary_not_kept(self):
        from ikiz import llm_chat
        conv = {}
        llm_chat._pin_memory(conv, "(Hafıza özeti alınamadı: kapalı)", "11")
        self.assertEqual(llm_chat._pin_memory(conv, "özet", "11"), "özet")


if __name__ == "__main__":
    unittest.main()
