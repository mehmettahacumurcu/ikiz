"""Regression tests; no GPU or real llama-server required."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from tests.test_kv_cache import kv_cache


class SlowPrefix(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved_slot = dict(kv_cache._slot)
        self.saved_lock = kv_cache._lock
        kv_cache._lock = asyncio.Lock()

    def tearDown(self):
        kv_cache._slot.clear()
        kv_cache._slot.update(self.saved_slot)
        kv_cache._lock = self.saved_lock

    def test_timeout_for_slow_harness(self):
        t = kv_cache.prefill_timeout("x" * 84000)
        self.assertGreater(t.read, 1400)
        self.assertEqual(t.connect, 30)
        self.assertLessEqual(t.read, kv_cache.MAX_PREFILL_SECONDS)

    async def test_queue_timeout_does_not_steal_lock(self):
        await kv_cache._lk().acquire()
        self.assertFalse(await kv_cache._acquire(limit=0.01))
        self.assertTrue(kv_cache._lk().locked())
        kv_cache._lk().release()

    async def test_cancelled_preparation_releases_lock(self):
        with patch.object(kv_cache, "active", return_value=True), patch.object(
            kv_cache, "_prepare", AsyncMock(side_effect=asyncio.CancelledError)
        ):
            with self.assertRaises(asyncio.CancelledError):
                await kv_cache.before({}, None, "test")
        self.assertFalse(kv_cache._lk().locked())

    async def test_cold_prefix_timeout_is_not_swallowed(self):
        req = {"messages": [{"role": "system", "content": "s" * 3000},
                            {"role": "user", "content": "hello"}]}
        prefix = "s" * 3000
        post = AsyncMock(side_effect=[{"prompt": prefix + "Ayer"},
                                      {"prompt": prefix + "Byer"},
                                      {"prompt": prefix + "hello"},
                                      httpx.ReadTimeout("slow")])
        with patch.object(kv_cache, "_post", post):
            with self.assertRaises(kv_cache.PrefillTimeout):
                await kv_cache._save_prefix(None, {"key": "p-test", "req": req}, "test")
        self.assertEqual(post.await_count, 4)

    async def test_actual_template_mismatch_skips_prime(self):
        req = {"messages": [{"role": "system", "content": "s" * 3000},
                            {"role": "user", "content": "hello"}]}
        prefix = "s" * 3000
        post = AsyncMock(side_effect=[{"prompt": prefix + "Ayer"},
                                      {"prompt": prefix + "Byer"},
                                      {"prompt": "different"}])
        with patch.object(kv_cache, "_post", post):
            self.assertIsNone(await kv_cache._save_prefix(None, {"key": "p-test", "req": req}, "test"))
        self.assertEqual(post.await_count, 3)
