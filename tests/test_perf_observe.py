"""Public samples are bounded. Cumulative web counters and rolling CI windows stay separate."""
from io import BytesIO
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from ops import perf_observe as perf


def sample(minute, n, *, worker=1, revision="a", version="4.5.7"):
    return {
        "at": f"2026-01-01T00:{minute:02d}:00+00:00",
        "ci": {"service_version": version, "jobs_24h_total": n},
        "health": {"site_revision": revision * 40, "jobs": {"queued": 8}},
        "metrics": {
            "started_at": worker, "requests": n,
            "latency": {"count": n, "sum_ms": n * 27.5},
            "routes": {"tasks": n}, "errors": {"client": n // 5, "server": 0},
            "buckets": {k: n if k == "<=50" else 0 for k in perf.BUCKETS},
            "cache": {"snapshot_builds": n // 10}, "pool": {"timeouts": 0},
        },
    }


class PublicObservationTests(unittest.TestCase):
    def test_only_named_public_fields_survive(self):
        payloads = [
            {"service_version": "4.5.9", "jobs_24h_total": 120, "hosts": [{"name": "sensitive"}],
             "tiers": [{"tier": "grh", "jobs_queued": 2, "sensitive": 1}, {"tier": "sensitive"}]},
            {"started_at": 1, "requests": {"total": 2, "by_route_group": {"tasks": 2, "sensitive": 123}},
             "latency_ms": {"count": 2, "sum_ms": 8, "buckets": {"<=10": 2}},
             "errors": {"client": 0, "server": 0}, "cache": {"sensitive": 5}},
            {"site_revision": "a" * 40, "control_plane": {"jobs": {"queued": 8, "sensitive": 12}}},
        ]
        with patch.object(perf, "urlopen", side_effect=[BytesIO(json.dumps(p).encode()) for p in payloads]) as get:
            result = perf.collect()
        self.assertEqual([call.args[0].full_url for call in get.call_args_list], list(perf.ENDPOINTS.values()))
        self.assertNotIn("sensitive", json.dumps(result))
        self.assertEqual(result["ci"]["tiers"], {"grh": {"jobs_queued": 2}})
        self.assertEqual(result["metrics"]["routes"], {"tasks": 2})
        self.assertEqual(result["health"]["jobs"]["queued"], 8)

    def test_rate_limit_stops_collection_without_body_or_url(self):
        err = HTTPError("https://invalid.example/sensitive", 429, "sensitive", {}, BytesIO(b"sensitive"))
        with patch.object(perf, "urlopen", side_effect=err) as get:
            result = perf.collect()
        get.assert_called_once()
        self.assertNotIn("sensitive", json.dumps(result))
        self.assertEqual(result["ci_error"], "http_429")

    def test_report_never_crosses_a_counter_reset_release_or_missing_window(self):
        rows = [
            sample(0, 0), sample(5, 300, version="4.5.8"),
            sample(10, 4, worker=2), sample(15, 14, worker=2),
            sample(16, 20, revision="b"), sample(17, 22, revision="b"),
            {"at": "2026-01-01T00:18:00+00:00", "metrics_error": "http_503"},
            sample(19, 7), sample(30, 27), sample(31, 26), sample(32, 28),
        ]
        with patch.object(perf, "urlopen", side_effect=AssertionError):
            r = perf.report(iter(rows))
        self.assertEqual(r["breaks"], {"restart": 2, "release": 1, "incomplete": 1, "gap": 1})
        self.assertEqual([span["requests"] for span in r["web_spans"]], [300, 10, 2, 2])
        span = r["web_spans"][0]
        self.assertEqual((span["requests_per_s"], span["avg_ms"], span["p95_bucket_ms"]), (1.0, 27.5, "<=50"))
        self.assertEqual(span["routes"], {"tasks": 300})
        self.assertEqual(r["latest_ci"]["jobs_24h_total"], 28)
        self.assertEqual(r["ci_versions"], {"4.5.7": 9, "4.5.8": 1})

    def test_missing_or_inconsistent_histograms_have_no_estimated_quantile(self):
        first, second = sample(0, 0), sample(1, 20)
        second["metrics"]["buckets"].pop("<=10")
        self.assertIsNone(perf.report([first, second])["web_spans"][0]["p95_bucket_ms"])
        self.assertEqual(perf.report([first])["web_spans"], [])
        self.assertIsNone(perf.report([])["latest_health"])
        with self.assertRaises(ValueError):
            perf.report([second, first])

    def test_bucket_is_an_upper_bound_with_an_open_ended_final_bin(self):
        histogram = dict.fromkeys(perf.BUCKETS, 0)
        histogram["<=200"] = 95
        histogram[">1000"] = 5
        self.assertEqual(perf._bucket95(histogram, 100), "<=200")
        histogram[">1000"] += 1
        self.assertEqual(perf._bucket95(histogram, 101), ">1000")
        self.assertIsNone(perf._bucket95(histogram, 100))
