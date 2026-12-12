"""Public index representations belong to one immutable catalogue and one live overlay."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from deploy.web.control_plane.store import PlatformStore
from deploy.web.verified_imports import VerifiedImports


class VerifiedImportsTests(unittest.TestCase):
    def assert_representation(self, response, expected, *, compressed=False):
        raw, etag = response
        self.assertEqual(etag, '"' + hashlib.sha256(raw).hexdigest() + '"')
        self.assertEqual(gzip.decompress(raw) if compressed else raw, expected)

    def test_preserve_snapshot_without_overlay(self):
        for snapshot in (None, b'{ "Old": "base" }\n'):
            cache = VerifiedImports(snapshot)
            store = Mock()
            store.get_verified_imports_bytes.return_value = b"{}\n"
            for service in (None, store):
                for compress in (False, True):
                    self.assert_representation(cache.response(service, compress=compress),
                                               snapshot or b"{}", compressed=compress)
            store.overview.assert_not_called()

    def test_replacement_and_removal_refresh_gzip_and_raw_immediately(self):
        with TemporaryDirectory() as tmp, closing(PlatformStore(Path(tmp))) as store:
            base = b'{"A":"s","X":"initial"}'
            cache = VerifiedImports(base)
            self.assert_representation(cache.response(store, compress=False), base)
            for number, value in enumerate(("abc", "different")):
                overlay = {"X": value, "Y": str(number)}
                expected = (json.dumps({"A": "s", **overlay}, sort_keys=True, indent=2) + "\n").encode()
                replacement = Path(tmp) / "overlay.next"
                replacement.write_text(json.dumps(overlay), encoding="utf-8")
                replacement.replace(store.verified_index_path)
                zipped = cache.response(store, compress=True)
                self.assert_representation(zipped, expected, compressed=True)
                self.assertIs(zipped, cache.response(store, compress=True))
                plain = cache.response(store, compress=False)
                self.assert_representation(plain, expected)
                self.assertNotEqual(plain[1], zipped[1])
            store._rebuild_verified_index()
            self.assert_representation(cache.response(store, compress=True), base, compressed=True)

    def test_generations_and_error_fallback_do_not_leak_or_pin_stale_entries(self):
        left, right = VerifiedImports(b'{"L":"a"}'), VerifiedImports(b'{"R":"b"}')
        store = Mock()
        read = store.get_verified_imports_bytes
        read.side_effect = [b'{"X":"1"}', b'{"X":"1"}', b'{"X":"2"}', OSError(), b"{", b'{"X":"3"}']
        results = [json.loads(site.response(store, compress=False)[0])
                   for site in [left, right, left, left, left, left]]
        self.assertEqual(results, [{"L": "a", "X": "1"}, {"R": "b", "X": "1"},
                                   {"L": "a", "X": "2"}, {"L": "a"}, {"L": "a"}, {"L": "a", "X": "3"}])

    def test_concurrent_readers_share_only_one_encode_per_version(self):
        cache = VerifiedImports(b'{"B":"baseline"}')
        store = Mock()
        with patch("deploy.web.verified_imports.gzip.compress", wraps=gzip.compress) as encode:
            with ThreadPoolExecutor(12) as pool:
                for i in range(3):
                    store.get_verified_imports_bytes.return_value = json.dumps({"K": str(i)}).encode()
                    results = list(pool.map(lambda _: cache.response(store, compress=True), range(36)))
                    self.assertTrue(all(r is results[0] for r in results))
                    self.assertEqual(encode.call_count, i + 1)
                    self.assertEqual(json.loads(gzip.decompress(results[0][0])), {"K": str(i), "B": "baseline"})
        self.assertEqual(store.get_verified_imports_bytes.call_count, 108)
