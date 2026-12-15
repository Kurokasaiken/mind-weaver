"""Unit tests for TabPool.get_page run-scoped tab binding.

get_page must never reuse a tab by host alone: a tab on another
conversation belongs to another run (or the Director). Continuation
(bound=True) reuses only the tab whose host+path matches the stored
conversation_url; a new conversation (bound=False) always gets a fresh
background tab.
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "browser-runtime"))

from core.browser import TabPool  # noqa: E402


class FakePage:
    def __init__(self, url):
        self.url = url
        self._closed = False
        self.goto_calls = []

    def is_closed(self):
        return self._closed

    def goto(self, url, **kwargs):
        self.goto_calls.append(url)
        self.url = url


class FakeContext:
    def __init__(self, pages):
        self.pages = list(pages)


def _pool_with(pages):
    pool = TabPool.__new__(TabPool)
    pool.cdp = MagicMock()
    pool.session = {}
    pool.auth_dir = Path("/nonexistent")
    pool._context = None
    pool._provider_hosts = {"chatgpt": {"match_hosts": ["chatgpt.com"]}}
    pool._user_agent = "x"
    ctx = FakeContext(pages)
    pool._get_context = lambda provider: ctx

    created = []

    def fake_new_page(context):
        p = FakePage("about:blank")
        context.pages.append(p)
        created.append(p)
        return p

    pool._new_background_page = fake_new_page
    return pool, created


class TestTabBinding(unittest.TestCase):
    HOME = "https://chatgpt.com/"
    CONV_A = "https://chatgpt.com/c/aaa-111"
    CONV_B = "https://chatgpt.com/c/bbb-222"

    def test_bound_reuses_own_conversation_tab(self):
        own = FakePage(self.CONV_A)
        foreign = FakePage(self.CONV_B)
        pool, created = _pool_with([foreign, own])
        page = pool.get_page("chatgpt", self.CONV_A, bound=True)
        self.assertIs(page, own)
        self.assertEqual(created, [])

    def test_bound_ignores_query_drift(self):
        own = FakePage(self.CONV_A + "?oai=xyz")
        pool, created = _pool_with([own])
        page = pool.get_page("chatgpt", self.CONV_A, bound=True)
        self.assertIs(page, own)

    def test_bound_never_host_matches_foreign_conversation(self):
        foreign = FakePage(self.CONV_B)
        pool, created = _pool_with([foreign])
        page = pool.get_page("chatgpt", self.CONV_A, bound=True)
        self.assertIs(page, created[0])
        self.assertIsNot(page, foreign)

    def test_unbound_never_reuses_conversation_tab(self):
        foreign = FakePage(self.CONV_A)
        pool, created = _pool_with([foreign])
        page = pool.get_page("chatgpt", self.HOME)
        self.assertIs(page, created[0])
        self.assertEqual(page.url, self.HOME)

    def test_unbound_never_reuses_home_tab(self):
        """A tab sitting on home could be another run mid-first-send —
        never reused, fresh tab instead."""
        home_tab = FakePage(self.HOME)
        pool, created = _pool_with([home_tab])
        page = pool.get_page("chatgpt", self.HOME)
        self.assertIs(page, created[0])
        self.assertIsNot(page, home_tab)

    def test_parallel_runs_get_distinct_tabs(self):
        """Two runs, same provider, same browser: each gets its own tab."""
        pool, created = _pool_with([])
        a = pool.get_page("chatgpt", self.HOME)
        a.url = self.CONV_A
        b = pool.get_page("chatgpt", self.HOME)
        b.url = self.CONV_B
        self.assertIsNot(a, b)
        # Each continuation rebinds to ITS OWN tab, not the other's.
        self.assertIs(pool.get_page("chatgpt", self.CONV_A, bound=True), a)
        self.assertIs(pool.get_page("chatgpt", self.CONV_B, bound=True), b)

    def test_closed_own_tab_falls_through_to_new(self):
        own = FakePage(self.CONV_A)
        own._closed = True
        pool, created = _pool_with([own])
        page = pool.get_page("chatgpt", self.CONV_A, bound=True)
        self.assertIs(page, created[0])

    def test_tab_lease_recorded_on_get_page_with_run_id(self):
        import tempfile, json, os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp_reg:
            with patch.dict(os.environ, {"MW_REGISTRY_DIR": tmp_reg}):
                from core.runstate import record_tab_lease, heartbeat_tab_lease, register_browser_root

                own = FakePage(self.CONV_A)
                own._target_id = "TARGET12345678"
                pool, _ = _pool_with([own])

                page = pool.get_page(
                    "chatgpt",
                    self.CONV_A,
                    bound=True,
                    run_id="run-test-123",
                    purpose="test-debate",
                    retention_class="normal",
                )
                self.assertIs(page, own)

                lease_file = Path(tmp_reg) / "tab-TARGET12.json"
                self.assertTrue(lease_file.exists(), f"Lease file {lease_file} should exist")
                lease_data = json.loads(lease_file.read_text())

                self.assertEqual(lease_data["kind"], "browser_tab")
                self.assertEqual(lease_data["mode"], "leased")
                self.assertEqual(lease_data["target_id"], "TARGET12345678")
                self.assertEqual(lease_data["run_id"], "run-test-123")
                self.assertEqual(lease_data["purpose"], "test-debate")
                self.assertEqual(lease_data["close_policy"], "terminal-after-sync")

                # Test heartbeat
                hb = heartbeat_tab_lease("TARGET12345678", terminal=True, artifact_persisted=True)
                self.assertIsNotNone(hb)
                self.assertTrue(hb["terminal_at"])
                self.assertTrue(hb["artifact_persisted"])

                # Test root browser kept registration
                root = register_browser_root(port=9222, profile="/path/to/profile")
                root_file = Path(tmp_reg) / "provider-browser-9222.json"
                self.assertTrue(root_file.exists())
                self.assertEqual(root["kind"], "service")
                self.assertEqual(root["mode"], "kept")
                self.assertFalse(root["autokill"])


if __name__ == "__main__":
    unittest.main()
