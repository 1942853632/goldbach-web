"""An explicit claim and a resume must not rank unrelated tasks."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deploy.desk import Desk
from deploy.web.desk.claim import reductions


class ExplicitClaimTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        tasks = [
            {"id": f"L-goldbach-{i}", "statement": f"True {i}", "role": "lemma"}
            for i in range(40)
        ]
        self.desk = Desk(root / "verdicts.sqlite3", tasks, b"claim-test")
        self.task = tasks[0]["id"]
        self.remote = "L-other-consumer"
        catalogue = {**self.desk.gaps, self.remote: {"role": "target", "depends_on": [self.task]}}
        index = reductions.DependencyIndex(catalogue)
        self.desk.global_graph_fn = lambda: (catalogue, index)

    def request(self, **body):
        return self.desk.claim({"handle": "alice", **body}, "10.0.0.1", 1_000_000)

    def test_explicit_read_and_resume_resolve_once_without_ranking(self):
        with patch.object(self.desk, "dispatch_context", side_effect=AssertionError("unexpected ranking")), \
                patch.object(self.desk, "resolution_sets", wraps=self.desk.resolution_sets) as resolutions, \
                patch.object(reductions, "live_cut_children", side_effect=AssertionError("unexpected ranking")):
            code, receipt = self.request(gap=self.task)
            self.assertEqual(code, 201, receipt)
            self.assertEqual(resolutions.call_count, 1)
            lease = receipt["lease"]["token"]
            code, replay = self.request(gap=self.task, token=lease)
            self.assertEqual(code, 201, replay)
            self.assertEqual(replay["lease"], receipt["lease"])
            self.assertEqual(resolutions.call_count, 2)
            code, err = self.request(gap="L-unknown", token=lease)
            self.assertEqual((code, err["error"]), (409, "lease_token_reused"))
            code, err = self.request(gap="L-unknown")
            self.assertEqual((code, err["error"]), (404, "unknown_gap"))
            self.assertEqual(resolutions.call_count, 2)

    def test_external_resolution_and_refutation_are_evaluated_per_request(self):
        self.desk.external_resolved_fn = lambda: {self.remote}
        with patch.object(self.desk, "dispatch_context", side_effect=AssertionError("unexpected ranking")):
            code, err = self.request(gap=self.task)
            self.assertEqual((code, err["error"]), (409, "superseded_by_parent"))
            self.desk.external_refuted_fn = lambda: {self.remote}
            code, receipt = self.request(gap=self.task)
            self.assertEqual(code, 201, receipt)

    def test_shortlists_still_apply_full_ranking(self):
        with patch.object(self.desk, "dispatch_context", wraps=self.desk.dispatch_context) as rank:
            code, receipt = self.request(candidates=[self.task, "L-goldbach-1"])
            self.assertEqual(code, 201, receipt)
            rank.assert_called_once()
