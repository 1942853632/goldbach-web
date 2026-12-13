"""Regression tests for desk counts in public status and progress reads."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy.desk import Desk


class AssignmentSummaryTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.desk = Desk(Path(folder) / "desk.sqlite3", [], b"test")

    def check_summary(self, now, sessions, active, assignments):
        with patch("deploy.web.desk.scoring.time.time", return_value=now):
            status = self.desk.public_status()
        self.assertIs(type(status["sessions"]), int)
        self.assertIs(type(status["active"]), int)
        self.assertEqual((status["sessions"], status["active"], status["assignments"]),
                         (sessions, active, assignments))
        with self.desk.transaction() as db:
            self.assertEqual(self.desk.active_assignments(db, now), assignments)

    def test_empty_and_expired_desks_keep_integer_totals(self):
        self.check_summary(100, 0, 0, {})
        with self.desk.transaction(write=True) as db:
            db.execute("""INSERT INTO goldbach_leases(token_hash,gap,statement_sha256,handle,
                          ip_key,claimed_at,expires_at,absolute_expires_at)
                          VALUES ('t','g','sha','user','ip',1,100,100)""")
        self.check_summary(99, 1, 1, {"g": "working"})
        self.check_summary(100, 1, 0, {})

    def test_one_read_counts_each_live_lease_and_keeps_the_highest_phase_per_gap(self):
        with self.desk.transaction(write=True) as db:
            db.executemany("""
                INSERT INTO goldbach_leases(token_hash,gap,statement_sha256,handle,ip_key,
                    claimed_at,absolute_expires_at,expires_at,submitted_at,run_id,
                    reward_pool_id,received_at,released_at,finished_at)
                VALUES (?,?,'sha','user','ip',1,500,?,?,?,?,?,?,?)
            """, [
                ("working", "g", 110, None, None, None, None, None, None),
                ("submitted", "g", 110, 0, None, None, None, None, None),
                ("checking", "g", 110, 1, 0, 1, 1, None, None),
                ("received", "h", 100, 0, None, 2, 0, None, None),
                ("no-receipt", "i", 99, 1, None, 3, None, None, None),
                ("no-pool", "j", 99, 1, None, None, 1, None, None),
                ("released", "k", 110, 1, None, 4, 1, 0, None),
                ("finished", "l", 99, 1, None, 5, 1, None, 0),
            ])
        self.check_summary(100, 8, 4, {"g": "checking", "h": "submitted"})
        self.check_summary(110, 8, 2, {"g": "checking", "h": "submitted"})
        with self.desk.transaction() as db:
            statements = []
            db.set_trace_callback(statements.append)
            self.desk._assignment_summary(db, 100)
            db.set_trace_callback(None)
        self.assertEqual(len(statements), 1)
