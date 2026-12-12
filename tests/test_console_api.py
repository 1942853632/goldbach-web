"""Console reads use disposable platform and three-database workspaces."""

import json
from contextlib import closing
import os
from pathlib import Path
import tempfile
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from deploy.web.control_plane.router import ControlPlane
from deploy.web.control_plane.store import PlatformStore

if __package__:
    from . import test_postgres_core as pg
    from .test_control_plane_governance import _FakeHandler
    from .test_sqlite_3db_lifecycle import bootstrap, raw_copy
else:
    import test_postgres_core as pg
    from test_control_plane_governance import _FakeHandler
    from test_sqlite_3db_lifecycle import bootstrap, raw_copy


def request(router, path, token="", status=200):
    handler = _FakeHandler("GET", "/api/v1/console/" + path, token=token)
    router.handle_request(handler, "GET")
    if handler.status != status:
        raise AssertionError((handler.status, handler.json()))
    return handler.json()


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = PlatformStore(root)
        self.router = ControlPlane(self.store, public_origin="http://localhost", start_ci_v4_dispatcher=False)
        self.addCleanup(self.router.close)
        self.admin = self.store.issue_token("admin", ["admin"])["token"]
        self.member = self.store.issue_token("member", ["publish"])["token"]

    def test_all_reads_enforce_live_management_scopes(self):
        worker = self.store.issue_token("worker", ["submit", "worker", "priority_queue"])["token"]
        expired = self.store.issue_token("expired", ["admin"], ttl_seconds=-5)["token"]
        for path in ("session", "overview", "submissions", "audit", "jobs", "records?kind=bans", "services"):
            with self.subTest(path=path):
                request(self.router, path, status=401)
                request(self.router, path, worker, 403)
                request(self.router, path, expired, 401)
        for path in ("audit", "records?kind=points", "services"):
            request(self.router, path, self.member, 403)
        actor = request(self.router, "session", self.member)
        self.assertFalse(actor["is_admin"])
        self.assertFalse(actor["can_manage_tokens"])
        self.store.update_token_scopes(actor["token_id"], ["submit"])
        request(self.router, "overview", self.member, 403)
        self.store.revoke_token(actor["token_id"])
        request(self.router, "session", self.member, 401)

    def test_session_tracks_token_management_policy(self):
        with patch.dict(os.environ, WEB_ENV="staging"):
            # Staging uses Authorization for the outer HTTP Basic gate.
            handler = _FakeHandler("GET", "/api/v1/console/session")
            handler.headers.update({"Authorization": "Basic test", "X-Goldbach-Token": self.admin})
            self.router.handle_request(handler, "GET")
            self.assertEqual(handler.status, 200)
            admin = handler.json()
        self.assertEqual(admin["environment"], "staging")
        self.assertTrue(admin["is_admin"])
        self.assertTrue(admin["can_manage_tokens"])
        root = self.store.issue_token("owner", ["super_admin"])["token"]
        self.assertFalse(request(self.router, "session", self.admin)["can_manage_tokens"])
        owner = request(self.router, "session", root)
        self.assertTrue(owner["can_manage_tokens"])
        self.assertNotIn(root, json.dumps(owner))
        self.assertNotIn("token_hash", owner)
        request(self.router, "audit", root)
        request(self.router, "session?token=" + root, status=401)

    def seed(self, now):
        with self.store._tx():
            db = self.store._conn
            db.execute("UPDATE desks SET visibility='deleted' WHERE slug='legendre'")
            db.execute("UPDATE desks SET visibility='reserve' WHERE slug='erdos'")
            db.executemany("""
                INSERT INTO tasks(id,desk,status,depends_on_json,visibility,module,file,statement,statement_sha256,
                                  opened_at,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,'statement','digest',0,0,0)
            """, [
                (key, desk, state, json.dumps(deps), vis, key, key)
                for key, desk, state, deps, vis in (
                    ("proof", "goldbach", "proved", [], "public"),
                    ("open", "goldbach", "open", ["proof"], "public"),
                    ("blocked", "goldbach", "open", ["open"], "public"),
                    ("secret", "goldbach", "open", [], "reserve"),
                    ("hidden", "erdos", "open", [], "public"),
                    ("removed", "legendre", "open", [], "public"),
                )
            ])
            db.execute("""
                INSERT INTO task_hard_flags(task_id,desk,status,reason_short,flagger_identity,flagger_handle,model,created_at)
                VALUES ('open','goldbach','pending_review','note','uid:1','test','model',0)
            """)
            db.execute("""
                INSERT INTO routes(desk,id,title_zh,title_en,status,created_at)
                VALUES('goldbach','new','zh','en','pending',0)
            """)
            db.executemany("""
                INSERT INTO submissions(id,desk,task_id,state,created_at,kind,module,entry_file,actor_id,handle,
                                        bundle_sha256,file_count,total_bytes,files_json,diagnostic)
                VALUES(?,?,?,?,?,'prove','module','file',1,'Alice','sha',1,1,'[]','do not expose')
            """, [
                ("a", "goldbach", "open", "accepted", now - 1),
                ("b", "goldbach", "open", "running", now - 1),
                ("c", "goldbach", "open", "rejected", now - 8 * 86400),
                ("d", "goldbach", "secret", "queued", now),
                ("e", "goldbach", "hidden", "queued", now),
                ("f", "erdos", "open", "queued", now),
            ])
            db.executemany("""
                INSERT INTO jobs(id,target_id,desk,created_at,kind,payload_json,ci_backend,lease_token)
                VALUES(?,?,?,?,'verify','{}','v4','do not expose')
            """, [("old", "b", "goldbach", 0), ("latest", "b", "goldbach", 1), ("private", "f", "erdos", 2)])

    def test_scope_aware_counts_and_dense_trends(self):
        now = 1_800_123_456
        self.seed(now)
        with patch("time.time", return_value=now):
            for period, count, step in (("24h", 24, 3600), ("7d", 7, 86400), ("30d", 30, 86400)):
                data = request(self.router, "overview?range=" + period, self.member)
                trend = data["trend"]
                self.assertEqual(len(trend), count)
                self.assertEqual((trend[0]["ts"] + 8 * 3600) % step, 0)
                self.assertEqual(trend[-1]["ts"] - trend[0]["ts"], step * (count - 1))
                self.assertEqual(trend[-1]["total"], 2)
                self.assertEqual(trend[-1]["accepted"], 1)
                self.assertEqual(sum(r["total"] for r in trend), 3 if period == "30d" else 2)
            admin = request(self.router, "overview", self.admin)
        self.assertEqual(admin["trend"][-1]["total"], 5)
        self.assertEqual(admin["jobs"]["queued"], 3)
        self.assertEqual(data["jobs"]["queued"], 2)
        self.assertEqual(data["tasks"]["open"], 4)
        desks = {desk["slug"]: desk for desk in data["desks"]}
        self.assertNotIn("legendre", desks)
        self.assertEqual(desks["goldbach"]["ready"], 2)
        self.assertEqual(desks["goldbach"]["total"], 4)
        self.assertEqual(desks["erdos"]["visibility"], "reserve")
        self.assertEqual((data["pending_flags"], data["pending_routes"]), (1, 1))
        # Global public overview must not pick up the console's reserve counts.
        self.assertEqual(self.store.overview(public_only=True)["tasks"]["open"], 2)

    def test_paginated_submissions_respect_original_and_current_desk(self):
        self.seed(1_800_123_456)
        rows = request(self.router, "submissions?limit=1&offset=1", self.member)
        self.assertEqual(rows["total"], 3)
        self.assertEqual([s["id"] for s in rows["submissions"]], ["a"])
        page = request(self.router, "submissions?state=running&desk=goldbach&handle=alice&task_id=open", self.member)
        self.assertEqual(page["total"], 1)
        latest = page["submissions"][0]
        self.assertEqual((latest["job_id"], latest["ci_backend"]), ("latest", "v4"))
        self.assertNotIn("do not expose", json.dumps(page))
        self.assertEqual(request(self.router, "submissions?state=queued", self.member)["total"], 0)
        self.assertEqual(request(self.router, "submissions?state=queued", self.admin)["total"], 3)

    def test_jobs_match_operator_visibility_and_omit_sensitive_fields(self):
        self.seed(1_800_123_456)
        rows = request(self.router, "jobs?state=active&limit=1&ci_backend=v4&kind=verify", self.member)
        self.assertEqual(rows["total"], 2)
        self.assertEqual([j["id"] for j in rows["jobs"]], ["latest"])
        self.assertNotIn("lease_token", rows["jobs"][0])
        self.assertNotIn("payload_json", rows["jobs"][0])
        self.assertEqual(request(self.router, "jobs?desk=erdos", self.member)["total"], 0)
        self.assertEqual(request(self.router, "jobs?desk=erdos", self.admin)["total"], 1)

    def test_audit_has_bounded_filters_and_no_detail_payloads(self):
        with self.store._tx():
            self.store._audit_locked("task.close", "Alice", "L-1", {"secret": self.admin})
            self.store._audit_locked("task.close", "Alice", "L-2", {"note": "private note"})
            self.store._audit_locked("task.delete", "Bob", self.admin)
        page = request(self.router, "audit?action=task.close&q=ALICE&limit=1&offset=1", self.admin)
        self.assertEqual(page["total"], 2)
        self.assertEqual([e["target"] for e in page["events"]], ["L-1"])
        self.assertIn("task.delete", page["actions"])
        everything = json.dumps(request(self.router, "audit", self.admin))
        for secret in (self.admin, "detail_json", "private note"):
            self.assertNotIn(secret, everything)
        for q in ("%", "private note", "' OR 1=1 --"):
            self.assertEqual(request(self.router, "audit?" + urlencode({"q": q}), self.admin)["total"], 0)

    def test_invalid_inputs(self):
        for query in ("overview?range=12h", "audit?limit=101", "audit?offset=-1", "audit?q=%00",
                      "submissions?state=bogus", "submissions?offset=cat", "submissions?limit=0"):
            request(self.router, query, self.admin, 400)


class ThreeDatabaseConsoleTests(unittest.TestCase):
    def test_active_sqlite_core_without_optional_flag_tables(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        work = root / "work"
        work.mkdir()
        raw_copy(work)
        with closing(sqlite3.connect(work / "goldbach.sqlite3")) as db, db:
            db.execute("""INSERT INTO point_adjustments (desk,id,handle,points,reason,effective_at,created_at)
                          VALUES ('goldbach',1,'abc',3,'private notes',1,1)""")
        bootstrap(work)
        store = PlatformStore(root / "vault", three_db_dir=work)
        router = ControlPlane(store, public_origin="http://localhost", start_ci_v4_dispatcher=False)
        self.addCleanup(router.close)
        token = store.issue_token("operator", ["admin"])["token"]
        self.assertEqual(request(router, "overview", token)["tasks"]["open"], 2)
        self.assertEqual(request(router, "submissions", token)["total"], 0)
        self.assertEqual(request(router, "audit?action=token.issue", token)["total"], 1)
        from deploy.desk import Desk
        desks = {name: Desk.from_three_db(work, [], b"test", slug=name) for name in ("goldbach", "erdos")}
        router.app_view = SimpleNamespace(DESKS=desks)
        points = request(router, "records?kind=points&handle=ABC", token)
        self.assertEqual(points["total"], 1)
        self.assertEqual(points["records"][0]["points"], 3)
        self.assertNotIn("private notes", json.dumps(points))
        self.assertEqual(request(router, "records?kind=points&desk=erdos", token)["total"], 0)
        for kind in ("proofs", "events", "strikes", "bans"):
            self.assertEqual(request(router, "records?kind=" + kind, token)["total"], 0)
        request(router, "records?kind=unknown", token, 400)
        request(router, "records?kind=points&desk=missing", token, 404)
        self.assertFalse((root / "vault" / "platform.sqlite3").exists())


@unittest.skipUnless(pg.TEST_DSN, "requires a disposable PostgreSQL test database")
class PostgresConsoleTests(pg.PostgresFixture, pg.http.ThreeDatabaseHTTPFixture):
    def test_console_reads_active_postgres_core(self):
        store = self.rt.current_app.CONTROL_PLANE.store
        tokens = {role: store.issue_token("console-" + role, [role])["token"] for role in ("admin", "publish")}

        def get(path, role="publish"):
            status, headers, raw = self._req("GET", "/api/v1/console/" + path,
                                             headers={"X-Goldbach-Token": tokens[role]})
            self.assertEqual(status, 200, raw)
            self.assertEqual(headers["Cache-Control"], "no-store")
            return json.loads(raw)

        self.assertEqual(get("session")["environment"], "staging")
        self.assertEqual(get("overview")["tasks"]["open"], 1)
        task = store.list_tasks(desk="goldbach", limit=1)["tasks"][0]
        created = store.create_submission(
            task_id=task["id"], kind="prove", actor=store.authenticate_token(tokens["publish"]),
            files={task["file"]: f"theorem demo : {task['statement']} := by sorry_free_proof\n".encode()},
        )
        rows = get("submissions?handle=console-publish")
        self.assertEqual(rows["total"], 1)
        self.assertEqual(rows["submissions"][0]["job_id"], created["job_id"])
        self.assertEqual(sum(t["total"] for t in get("overview")["trend"]), 1)
        self.assertEqual(get("audit?q=token.issue", "admin")["total"], 2)
        self.assertGreaterEqual(get("jobs")["total"], 1)
        self.assertIn("donations", get("services", "admin"))
        for kind in ("points", "proofs", "events", "strikes", "bans"):
            self.assertIn("records", get("records?kind=" + kind, "admin"))
