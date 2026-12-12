"""Deterministic scheduling and protocol checks, no CI or wall-clock sleeps."""

from __future__ import annotations

import gzip
import hashlib
import io
import tarfile
import unittest
from unittest.mock import Mock, patch

from deploy.web.control_plane import ci_v4 as ci


def check_job(number, *, count=1):
    return {
        "id": f"job{number}", "kind": "check_statement", "created_at": 1,
        "payload": {"statements": [
            {"id": f"c{i}", "statement": f"{i} = {i}", "imports": ["Mathlib", ""]}
            for i in range(count)
        ]},
    }


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(token="test")
        self.store = Mock()
        self.dispatch = ci.CiV4Dispatcher(self.store, client=self.client, poll_interval_s=5.0)
        callback = patch.object(ci, "get_ci_v4_callback_base", return_value="https://example.org/ci")
        callback.start()
        self.addCleanup(callback.stop)

    def run_until_idle(self, batches):
        """Record which waits would block before the first empty poll interval."""
        self.store.list_pending_ci_v4_jobs.side_effect = batches
        checks = []

        def wait(timeout):
            checks.append(self.dispatch._wake.is_set())
            self.assertLessEqual(len(checks), len(batches))
            self.assertEqual(timeout, 5.0)
            if not checks[-1]:
                self.dispatch.stop()
        self.dispatch._wake.wait = wait
        self.dispatch._run_loop()
        return checks

    def test_full_batches_and_partial_success_have_no_idle_intervals(self):
        items = [check_job(n) for n in range(34)]
        self.client.submit_job.side_effect = [ci.CiV4HttpError(503, "busy")] + [None] * 33
        with self.assertLogs(ci.LOG, level="WARNING"):
            waits = self.run_until_idle([items[:16], items[16:32], items[32:]])
        self.assertEqual(waits, [True, True, False])
        self.store.record_ci_v4_dispatch_error.assert_called_once()
        self.assertEqual([call.args[0] for call in self.store.mark_ci_v4_dispatched.call_args_list],
                         [f"job{i}" for i in range(1, 34)])

    def test_failed_batch_keeps_poll_delay_and_retry_accounting(self):
        self.client.submit_job.side_effect = ci.CiV4HttpError(503, "busy")
        with self.assertLogs(ci.LOG, level="WARNING"):
            waits = self.run_until_idle([[check_job(n) for n in range(16)]])
        self.assertEqual(waits, [False])
        self.assertEqual(self.store.record_ci_v4_dispatch_error.call_count, 16)
        self.store.mark_ci_v4_dispatched.assert_not_called()

    def test_wake_during_scan_is_not_lost(self):
        self.client.submit_job.side_effect = lambda *_: self.dispatch.wake()
        self.assertEqual(self.run_until_idle([[check_job(0)], []]), [True, False])

    def test_no_token_does_not_query_or_spin(self):
        self.client.token = ""
        self.assertEqual(self.run_until_idle([[]]), [False])
        self.store.list_pending_ci_v4_jobs.assert_not_called()

    def test_interrupted_multi_statement_parent_can_be_replayed(self):
        item = check_job(42, count=3)
        item["payload"]["priority"] = 0
        item["draft_modules"] = {"c1": "My.Draft"}
        self.store.list_pending_ci_v4_jobs.return_value = [item]
        self.client.submit_job.side_effect = lambda *_: self.dispatch.stop()
        self.assertEqual(self.dispatch.dispatch_pending_once(), 0)
        self.assertEqual(self.client.submit_job.call_count, 1)
        self.store.mark_ci_v4_dispatched.assert_not_called()
        self.store.record_ci_v4_dispatch_error.assert_not_called()
        self.client.submit_job.side_effect = None
        restarted = ci.CiV4Dispatcher(self.store, client=self.client)
        self.assertEqual(restarted.dispatch_pending_once(), 1)
        self.store.mark_ci_v4_dispatched.assert_called_once_with("job42")
        metas = [call.args[0] for call in self.client.submit_job.call_args_list]
        self.assertEqual([m["job_id"] for m in metas], ["job42__s0", "job42__s0", "job42__s1", "job42__s2"])
        self.assertEqual(metas[0], metas[1])
        self.assertEqual(metas[2]["module"], "My.Draft")
        for m in metas:
            self.assertNotIn("priority", m)
            self.assertEqual(m["statement_imports"], ["Mathlib"])
            self.assertEqual(m["tier"], "grh")

    def test_proof_and_assembly_metadata_keep_their_respective_defaults(self):
        payload = {"module": "M", "entry_file": "M.lean", "statement": "True", "statement_sha256": "abc",
                   "kind": "refute", "priority": 22, "imports": [" Mathlib ", ""], "task_id": "X",
                   "compile_profile": "extended", "bundle_profile": "extended"}
        job = {"id": "j", "target_id": "s", "created_at": 1, "kind": "verify", "payload": payload}
        self.store.read_submission_files.return_value = {"M.lean": b"example : True := trivial\n"}
        self.assertTrue(self.dispatch._dispatch_one(job))
        proof, blob = self.client.submit_job.call_args.args
        self.assertEqual(proof["bundle_sha256"], hashlib.sha256(blob).hexdigest())
        self.assertEqual(proof["kind"], "refute")
        self.assertEqual(proof["priority"], 10)
        self.assertEqual(proof["submitter"], "contributor")
        self.assertEqual(proof["statement_imports"], ["Mathlib"])
        self.assertEqual(proof["bundle_profile"], "extended")
        self.assertEqual(proof["compile_profile"], "extended")
        del payload["task_id"]
        payload.update(parent_id="Y", sources={"M.lean": "ok"}, statement_imports=[" Main.X "])
        self.assertTrue(self.dispatch._dispatch_one({**job, "kind": "assembly"}))
        assembly, blob = self.client.submit_job.call_args.args
        self.assertEqual(assembly["bundle_sha256"], hashlib.sha256(blob).hexdigest())
        self.assertEqual(assembly["kind"], "verify_proof")
        self.assertEqual(assembly["priority"], 5)
        self.assertEqual(assembly["submitter"], "goldbach-assembly")
        self.assertEqual(assembly["task_id"], "Y")
        self.assertEqual(assembly["statement_imports"], ["Main.X"])
        self.assertNotIn("bundle_profile", assembly)
        self.assertNotIn("compile_profile", assembly)
        for meta in [proof, assembly]:
            self.assertEqual(meta["tier"], "grh")
            self.assertEqual(meta["callback_url"], "https://example.org/ci")

    def test_archive_content_size_and_hash_are_reproducible(self):
        inputs = {"Z.lean": b"z", "Example/证明.lean": b"b" * 65537, "A.lean": b""}
        blob, digest = ci.build_tar_gz(inputs)
        self.assertEqual(ci.build_tar_gz(dict(reversed(inputs.items()))), (blob, digest))
        self.assertEqual(hashlib.sha256(blob).hexdigest(), digest)
        self.assertEqual(len(gzip.decompress(blob)), ci.submission_tar_size(inputs))
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
            self.assertEqual(tf.getnames(), sorted(inputs))
            for member in tf:
                self.assertEqual((member.mtime, member.mode), (0, 0o644))
                self.assertEqual(tf.extractfile(member).read(), inputs[member.name])
