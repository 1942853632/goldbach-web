"""Writer acquisition must not poison the reusable PostgreSQL connection."""
from contextlib import closing
import os
import sqlite3
import unittest
from unittest.mock import Mock, PropertyMock, patch
import uuid

from deploy.web.core_pool import SessionPool
from deploy.web.core_postgres import Connection


class BeginWriteTests(unittest.TestCase):
    def test_cleanup_error_does_not_mask_the_lock_failure(self):
        pg = Mock()
        error = RuntimeError("lock failed")
        pg.execute.side_effect = [None, error, OSError("connection lost")]
        conn = Connection(pg, "unused", ("test", "test"), False)
        with patch.object(Connection, "in_transaction", new_callable=PropertyMock, side_effect=[False, True]):
            with self.assertRaises(RuntimeError) as caught:
                conn.begin_write()
        self.assertIs(caught.exception, error)
        pg.execute.assert_called_with("ROLLBACK")

    def test_failed_begin_on_idle_session_does_not_issue_rollback(self):
        pg = Mock()
        pg.execute.side_effect = OSError("BEGIN failed")
        conn = Connection(pg, "unused", ("test", "test"), False)
        with patch.object(Connection, "in_transaction", False):
            with self.assertRaises(OSError):
                conn.begin_write()
        pg.execute.assert_called_once_with("BEGIN")


TEST_DSN = os.environ.get("GOLDBACH_TEST_POSTGRES")


@unittest.skipUnless(TEST_DSN, "requires a disposable PostgreSQL test database")
class PostgresWriterTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.target = ("core_" + uuid.uuid4().hex, "test")
        self.blocker = self.enterContext(closing(Connection(self.open_pg(), "unused", self.target, False)))
        self.blocker.execute("BEGIN IMMEDIATE")

    @staticmethod
    def open_pg():
        import psycopg
        return psycopg.connect(TEST_DSN, autocommit=True)

    def test_same_connection_can_read_write_and_return_to_pool(self):
        pool = SessionPool(1, 1, 60, 600)
        self.addCleanup(pool.close)

        def checkout():
            session = pool.checkout(self.target, self.open_pg, lambda pg: not pg.closed)
            return Connection(session.pg, "unused", self.target, False, pool, session)

        with closing(checkout()) as conn:
            pg = conn.pg
            pg.execute("SET lock_timeout='100ms'")
            conn.execute("CREATE TEMP TABLE writer_test (n int)")
            with self.assertRaisesRegex(sqlite3.OperationalError, "55P03"):
                conn.execute("BEGIN IMMEDIATE")
            self.assertFalse(conn.in_transaction)
            self.assertEqual(conn.execute("SELECT count(*) FROM writer_test").fetchone()[0], 0)
            self.blocker.rollback()
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO writer_test VALUES (1)")
            conn.commit()
            self.assertEqual(conn.execute("SELECT n FROM writer_test").fetchone()[0], 1)
        with closing(checkout()) as reused:
            self.assertIs(reused.pg, pg)
            self.assertFalse(reused.in_transaction)
            reused.execute("BEGIN IMMEDIATE")
            reused.rollback()
        self.assertEqual(pool.stats()["busy"], 0)

    def test_implicit_write_timeout_does_not_replay_the_insert(self):
        with closing(Connection(self.open_pg(), "unused", self.target, True)) as conn:
            conn.pg.execute("SET lock_timeout='100ms'")
            conn.execute("CREATE TEMP TABLE writer_test (n int)")
            with self.assertRaisesRegex(sqlite3.OperationalError, "55P03"):
                conn.execute("INSERT INTO writer_test VALUES (1)")
            self.assertFalse(conn.in_transaction)
            self.blocker.rollback()
            conn.execute("INSERT INTO writer_test VALUES (2)")
            conn.commit()
            self.assertEqual([r[0] for r in conn.execute("SELECT n FROM writer_test")], [2])

    def test_existing_transaction_remains_recoverable_by_caller(self):
        with closing(Connection(self.open_pg(), "unused", self.target, False)) as conn:
            conn.pg.execute("SET lock_timeout='100ms'")
            conn.execute("BEGIN")
            conn.execute("CREATE TEMP TABLE writer_test AS SELECT 1 AS n")
            conn.execute("SAVEPOINT caller")
            with self.assertRaisesRegex(sqlite3.OperationalError, "55P03"):
                conn.execute("BEGIN IMMEDIATE")
            self.assertTrue(conn.in_transaction)
            conn.execute("ROLLBACK TO SAVEPOINT caller")
            self.assertEqual(conn.execute("SELECT n FROM writer_test").fetchone()[0], 1)
            conn.rollback()
