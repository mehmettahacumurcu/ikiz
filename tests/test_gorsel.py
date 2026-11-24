"""Unit tests of image support: catalog vision files (llm), images in chats (llm_chat), image requests and the KV
disk cache (kv_cache), and the vision flags handed to harnesses. Nothing here starts a model.

    python -m unittest tests.test_gorsel        (from the repository root, with ikiz's venv)
"""
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ikiz-gorsel-test-"))
os.environ["IKIZ_CONFIG"] = str(_TMP / "config.json")  # a throwaway config, never the PC's own
os.environ["IKIZ_LOG_DIR"] = str(_TMP / "logs")
os.environ["IKIZ_LLM_CHATS"] = str(_TMP / "chats")
os.environ["IKIZ_KV_DIR"] = str(_TMP / "kv")

from ikiz import kv_cache, llm, llm_chat  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


class Catalog(unittest.TestCase):
    def test_vision_entries(self):
        models = llm.catalog_data()["models"]
        seeing = {m["id"] for m in models if m.get("vision")}
        for mid in ("qwen3.6-35b-a3b", "gemma-4-26b-a4b", "gemma-4-12b-q3", "inkling-2-mini-iq4-1m"):
            self.assertIn(mid, seeing)
        self.assertNotIn("gpt-oss-20b", seeing)
        for m in models:
            v = m.get("vision")
            if v:
                self.assertEqual(len(v["sha256"]), 64, m["id"])
                self.assertTrue(v["local"].endswith(".gguf"))
        # one local name per repo file: two repos that both ship "mmproj-F16.gguf" must not collide
        by_local = {}
        for m in models:
            if m.get("vision"):
                key = (m["repo"], m["vision"]["path"])
                by_local.setdefault(m["vision"]["local"].lower(), set()).add(key)
        self.assertTrue(all(len(v) == 1 for v in by_local.values()), by_local)

    def test_mmproj_args(self):
        m = llm.find_model("qwen3.6-35b-a3b")
        llm._scan.update(ts=1e18, files={m["vision"]["local"].lower(): {"path": "C:\\m\\v.gguf", "name": "v",
                                                                         "size": m["vision"]["size"]}})
        try:
            a1 = llm._args_for(m, llm.profile_of(m, "pc1"), 32768, "x", [])
            a2 = llm._args_for(m, llm.profile_of(m, "pc2"), 32768, "x", [])
        finally:
            llm._scan.update(ts=0, files=None)
        self.assertEqual(a1[a1.index("--mmproj") + 1], "C:\\m\\v.gguf")
        self.assertNotIn("--no-mmproj-offload", a1)
        self.assertIn("--no-mmproj-offload", a2)  # PC2's GPU is full with the model

    def test_vision_optional_for_ready(self):
        m = llm.find_model("gemma-4-12b-q6")
        llm._scan.update(ts=1e18, files={m["files"][0]["path"].lower(): {"path": "C:\\m\\g.gguf", "name": "g",
                                                                          "size": m["files"][0]["size"]}})
        try:
            st = llm.local_state(m)
        finally:
            llm._scan.update(ts=0, files=None)
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["vision"], "missing")


class ChatImages(unittest.TestCase):
    def setUp(self):
        self.cid = llm_chat.create("t")["id"]

    def test_save_and_view(self):
        saved = llm_chat.save_images(self.cid, "abc123", [{"name": "a/b.png", "data": DATA_URL}])
        self.assertEqual(saved[0]["file"], "abc123-0.png")
        self.assertEqual(saved[0]["name"], "a_b.png")
        self.assertTrue(llm_chat.image_file(self.cid, "abc123-0.png").is_file())
        msgs = [{"role": "user", "author": "user", "content": "ne var?", "images": saved}]
        seen = llm_chat.local_view(msgs, cid=self.cid, vision=True)
        parts = seen[0]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "ne var?"})
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertTrue(llm_chat.has_images(seen))
        blind = llm_chat.local_view(msgs, cid=self.cid, vision=False)
        self.assertIsInstance(blind[0]["content"], str)
        self.assertIn("resim göremiyor", blind[0]["content"])

    def test_rejects(self):
        with self.assertRaises(ValueError):
            llm_chat.save_images(self.cid, "x1y2z3", [{"data": "data:text/html;base64,PGI+"}])
        with self.assertRaises(ValueError):
            llm_chat.save_images(self.cid, "x1y2z3", [{"data": DATA_URL}] * (llm_chat.MAX_IMAGES + 1))
        with self.assertRaises(ValueError):
            llm_chat.image_file(self.cid, "../config.json")

    def test_delete_and_truncate_remove_files(self):
        saved = llm_chat.save_images(self.cid, "m1m1m1", [{"data": DATA_URL}])
        llm_chat._mutate(self.cid, lambda c: c["messages"].append(
            {"id": "m1m1m1", "role": "user", "author": "user", "content": "", "images": saved}))
        llm_chat.truncate(self.cid, "m1m1m1")
        self.assertFalse((llm_chat._files_dir(self.cid) / saved[0]["file"]).exists())
        llm_chat.save_images(self.cid, "m2m2m2", [{"data": DATA_URL}])
        llm_chat.delete(self.cid)
        self.assertFalse(llm_chat._files_dir(self.cid).exists())

    def test_merge_mixed(self):
        out = llm_chat.local_view([{"role": "user", "content": "a"}, {"role": "user", "content": "b",
                                   "images": []}], cid=self.cid)
        self.assertEqual(out[0]["content"], "a\n\nb")


class KvAndImages(unittest.TestCase):
    def test_has_images(self):
        req = {"messages": [{"role": "user", "content": [{"type": "text", "text": "x"},
                                                         {"type": "image_url", "image_url": {"url": DATA_URL}}]}]}
        self.assertTrue(kv_cache.has_images(req))
        self.assertFalse(kv_cache.has_images({"messages": [{"role": "user", "content": "x"}]}))


class Harness(unittest.TestCase):
    def test_vision_flag(self):
        from ikiz import harness
        self.assertTrue(harness._vision(llm.find_model("qwen3.6-35b-a3b")))
        self.assertFalse(harness._vision(llm.find_model("gpt-oss-20b")))


if __name__ == "__main__":
    unittest.main()
