"""Offline tests for the short-lived CI log cache used by /api/desk/status polls."""

import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from deploy.web.control_plane import router


class DeskStatusLogCacheTests(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.enterContext(patch.object(router, "time", SimpleNamespace(monotonic=lambda: self.now[0], time=time.time)))
        self.store = Mock()
        self.store.get_ci_v4_job_for_desk_submission.return_value = {
            "id": "job-1", "stage": "compiling", "ci_v4_dispatched_at": 1,
        }
        self.entry = {"ci_log": "hello", "ci_log_bytes": 5, "ci_log_truncated": False}
        self.fetch = Mock(return_value=dict(self.entry))
        self.client = SimpleNamespace(token="ci-token", fetch_job_log_tail=self.fetch)
        self.cp = router.ControlPlane.__new__(router.ControlPlane)
        self.cp.store = self.store
        self.cp.ci_v4_dispatcher = SimpleNamespace(client=self.client)
        self.cp._ci_log_cache = {}
        self.cp._ci_log_cache_lock = threading.Lock()

    def call(self):
        return router.ControlPlane.fetch_ci_v4_log_fields(
            self.cp, desk_submission_id="desk-sub", include_stage=True, use_cache=True
        )

    def test_successful_log_is_reused_briefly(self):
        first = self.call()
        second = self.call()
        self.assertEqual(first.get("ci_log"), "hello")
        self.assertEqual(second.get("ci_log"), "hello")
        self.assertEqual(self.fetch.call_count, 1)
        self.now[0] += 3.1
        self.call()
        self.assertEqual(self.fetch.call_count, 2)

    def test_failed_log_fetch_is_negatively_cached_but_stage_stays_fresh(self):
        self.fetch.return_value = None
        first = self.call()
        self.assertNotIn("ci_log", first)
        self.assertEqual(first.get("ci_stage"), "compiling")
        self.store.get_ci_v4_job_for_desk_submission.return_value = {
            "id": "job-1", "stage": "replaying", "ci_v4_dispatched_at": 1,
        }
        second = self.call()
        self.assertNotIn("ci_log", second)
        self.assertEqual(second.get("ci_stage"), "replaying")
        self.assertEqual(self.fetch.call_count, 1)
        self.now[0] += 12.1
        self.call()
        self.assertEqual(self.fetch.call_count, 2)

    def test_missing_token_is_not_negatively_cached(self):
        self.client.token = ""
        self.fetch.return_value = None
        self.call()
        self.call()
        self.assertEqual(self.fetch.call_count, 2)

    def test_cache_can_be_bypassed_for_direct_owner_reads(self):
        self.call()
        router.ControlPlane.fetch_ci_v4_log_fields(
            self.cp, desk_submission_id="desk-sub", include_stage=True, use_cache=False
        )
        self.assertEqual(self.fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
