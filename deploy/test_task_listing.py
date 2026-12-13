import gzip
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from deploy import _legacy_cli_fixture as goldbach

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web.handler_get import GetRoutesMixin, LEGACY_TASK_PAGE_MAX_BYTES, TASK_CLI_UPGRADE, json_bytes


class TaskListingTests(unittest.TestCase):
    def test_preview_and_handoff_serve_the_same_task_bytes(self):
        from ops.phase1_handoff import public_responses
        from ops.serve_sqlite_3db import make_handler

        app = MagicMock(ASSET_VERSIONS={})
        for name in ("board_overview", "task_page", "catalogue_status", "counts", "rankings_page"):
            getattr(app, name).return_value = {}
        task = {"id": "L-example", "plain_statement": "证明"}
        app.available_tasks_cached.side_effect = lambda *args, **kwargs: {
            "problem": "goldbach", "available": 1, "tasks": [task],
        }
        local = make_handler(app, published=True)
        handler = object.__new__(local)
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        frozen = public_responses(app)
        for path in ("/api/tasks", "/api/tasks?limit=3", "/api/tasks?view=compact"):
            body, mime = frozen[path]
            self.assertEqual(mime, "application/json")
            self.assertEqual(json.loads(body)["tasks"][0]["id"], task["id"])
            if "compact" not in path:
                self.assertIn("证明".encode(), body)
                self.assertEqual(json.loads(body)["cli_upgrade"], TASK_CLI_UPGRADE)
            for accept, compressed in ((None, False), ("gzip;q=0", False), ("br, gzip;q=0.8", True)):
                handler.headers = {"Accept-Encoding": accept} if accept else {}
                expected = gzip.compress(body, compresslevel=3, mtime=0) if compressed else body
                for method in ("GET", "HEAD"):
                    handler.send_header.reset_mock()
                    handler.send_response.reset_mock()
                    handler.command = method
                    handler.wfile = io.BytesIO()
                    handler._get_api_tasks(app.DESK, urlsplit(path))
                    handler.send_response.assert_called_with(200)
                    headers = dict(call.args for call in handler.send_header.call_args_list)
                    self.assertEqual(headers["Content-Length"], str(len(expected)))
                    self.assertEqual(headers["Cache-Control"], "no-store")
                    self.assertEqual(headers["Vary"], "Accept-Encoding")
                    self.assertEqual(headers.get("Content-Encoding"), "gzip" if compressed else None)
                    self.assertEqual(handler.wfile.getvalue(), expected if method == "GET" else b"")

    def test_legacy_response_reuses_utf8_bytes_at_exact_limit(self):
        task = {"id": "L-example", "plain_statement": "证明"}
        payload = {"problem": "goldbach", "available": 1, "tasks": [task]}
        base_size = len(json_bytes({**payload, "cli_upgrade": TASK_CLI_UPGRADE}))
        task["plain_statement"] += "x" * (LEGACY_TASK_PAGE_MAX_BYTES - base_size)
        handler = MagicMock()
        handler.APP.available_tasks_cached.side_effect = lambda *a, **kw: payload.copy()
        with patch("web.handler_get.json_bytes", wraps=json_bytes) as encode:
            GetRoutesMixin._get_api_tasks(handler, object(), urlsplit("/api/tasks"))
            self.assertEqual(encode.call_count, 1)
        handler.public_json.assert_not_called()
        raw = handler.public_json_body.call_args.args[0]
        self.assertEqual(len(raw), LEGACY_TASK_PAGE_MAX_BYTES)
        self.assertEqual(json.loads(raw), {**payload, "cli_upgrade": TASK_CLI_UPGRADE})
        self.assertTrue(handler.public_json_body.call_args.kwargs["reuse_encoding"])
        task["plain_statement"] += "x"
        GetRoutesMixin._get_api_tasks(handler, object(), urlsplit("/api/tasks"))
        self.assertTrue(handler.public_json.call_args.args[0]["upgrade_required"])
        handler.public_json_body.assert_called_once()

    def test_large_legacy_page_returns_notice_and_new_views_select_payload(self):
        task = {"id": "L-example", "plain_statement": "x" * (256 * 1024), "statement_preview": "summary"}
        handler = MagicMock()
        handler.APP.available_tasks_cached.side_effect = lambda *args, **kwargs: {
            "problem": "goldbach", "available": 1, "tasks": [task],
        }
        for query in ("", "?view=full", "?view=compact"):
            GetRoutesMixin._get_api_tasks(handler, object(), urlsplit("/api/tasks" + query))
            payload = handler.public_json.call_args.args[0]
            if not query:
                self.assertEqual(payload["tasks"], [])
                self.assertTrue(payload["upgrade_required"])
                self.assertIn("git pull", payload["cli_upgrade"])
            elif query == "?view=full":
                self.assertEqual(payload["tasks"], [task])
                self.assertNotIn("cli_upgrade", payload)
            else:
                self.assertEqual(payload["tasks"], [{"id": "L-example", "statement_preview": "summary"}])

    def test_downloads_only_the_requested_count_from_the_tasks_api(self):
        payload = {"problem": "twin-primes", "available": 10, "tasks": [{"id": "one"}]}
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.headers = {"Content-Encoding": "gzip"}
        response.read.return_value = gzip.compress(json.dumps(payload).encode())
        with patch.object(goldbach.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(goldbach.list_tasks("twin-primes", 1), payload)
        self.assertTrue(opener.open.call_args.args[0].full_url.endswith("/problems/twin-primes/api/tasks?limit=1"))
        self.assertEqual(opener.open.call_count, 1)

    def test_large_requests_use_bounded_pages(self):
        def response(items):
            reply = MagicMock()
            reply.__enter__.return_value.headers = {"Content-Encoding": "gzip"}
            reply.__enter__.return_value.read.return_value = gzip.compress(json.dumps({
                "problem": "twin-primes", "available": 101, "tasks": items,
            }).encode())
            return reply
        opener = MagicMock()
        opener.open.side_effect = [response([{"id": str(i)} for i in range(100)]), response([{"id": "100"}])]
        with patch.object(goldbach.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(len(goldbach.list_tasks("twin-primes", 101)["tasks"]), 101)
        self.assertTrue(opener.open.call_args.args[0].full_url.endswith("/api/tasks?limit=1&offset=100"))

    def test_optional_flags_are_forwarded_and_malformed_payloads_rejected(self):
        payload = {"problem": "goldbach", "available": 1, "tasks": [{"id": "L-goldbach-1", "readiness": "ready"}]}
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.headers = {"Content-Encoding": "gzip"}
        response.read.return_value = gzip.compress(json.dumps(payload).encode())
        with patch.object(goldbach.urllib.request, "build_opener", return_value=opener):
            out = goldbach.list_tasks("goldbach", 5, ready_only=True, include_challenges=True, full_statement=True)
        self.assertEqual(out, payload)
        self.assertTrue(
            opener.open.call_args.args[0].full_url.endswith(
                "/api/tasks?limit=5&ready_only=1&include_challenges=1&full_statement=1"
            )
        )

        bad_response = MagicMock()
        bad_response.__enter__.return_value.headers = {}
        bad_response.__enter__.return_value.read.return_value = b'{"unexpected": true}'
        opener.open.side_effect = [bad_response]
        with patch.object(goldbach.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(ValueError):
                goldbach.list_tasks("goldbach", 5)
