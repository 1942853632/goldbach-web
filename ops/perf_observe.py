#!/usr/bin/env python3
"""Collect one public sample, or compare previously captured JSON lines offline.

python ops/perf_observe.py sample --append observations.ndjson
python ops/perf_observe.py report observations.ndjson
python ops/perf_observe.py report observations.ndjson --windows

No credentials, persistent process, or load generator. Only the fixed public
endpoints below are contacted. The offline report never makes a network call.
"""

from collections import Counter
from datetime import datetime, timezone
from http.client import HTTPException
import argparse
import json
import math
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy.web.metrics import Metrics


ENDPOINTS = {
    "ci": "https://monitor.goldbach.tech/api/public/v1/status",
    "metrics": "https://www.goldbach.tech/api/metrics",
    "health": "https://www.goldbach.tech/health",
}
BUCKETS = tuple(label for label, _ in Metrics.LATENCY_BOUNDS) + (">1000",)
TIERS = ("standard", "grh", "statement")
CACHE = (
    "snapshot_hits", "snapshot_misses", "snapshot_stale_hits", "snapshot_recheck_hits",
    "snapshot_refresh_skips", "snapshot_refresh_coalesced", "snapshot_lock_ms",
    "snapshot_slot_ms", "snapshot_build_ms", "snapshot_builds", "snapshot_foreground_builds",
    "snapshot_foreground_slot_ms", "snapshot_foreground_build_ms", "snapshot_background_wait_ms",
    "claim_counts_hits", "claim_counts_misses",
)
POOL = ("opened", "reused", "discarded", "timeouts", "wait_ms")
GATEWAY_TIMES = ("uptime_seconds", "busy_ms", "pending_ms", "saturated_ms")
GATEWAY_COUNTERS = ("started", "rejected", "cancelled", "wait_ms", "over_1s", *GATEWAY_TIMES)
GATEWAY_GAUGES = ("workers", "max_queued", "pending", "busy", "max_wait_ms")
ACTIVE_FIELDS = ("count", "headers", "body", "handler", "response", "over_1s", "over_10s", "over_60s", "oldest_ms")
SLOW_FIELDS = ("sum_ms", "over_10s", "over_60s", "timed", "headers_ms", "body_ms", "handler_ms")
CI = (
    "jobs_24h_total", "jobs_24h_accepted", "jobs_24h_rejected", "jobs_24h_error",
    "median_total_ms_24h", "p95_total_ms_24h", "regular_median_ms_24h", "worker_hours_24h",
    "heavy_jobs_24h_count", "heavy_jobs_24h_hours", "cache_hit_rate_24h",
)
STAGES = tuple(f"{stage}_p{p}_ms" for stage in ("cache_fetch", "dep_compile", "compile", "leck_replay")
               for p in (50, 95)) + ("peak_mem_p95_mb",)


def numbers(source, keys):
    return {k: v for k in keys if type(v := source.get(k)) in (int, float) and math.isfinite(v)}


def project(name, value):
    """Copy only named counters and validated release IDs. Ignore nested user and host details."""
    if name == "ci":
        version = value["service_version"]
        if not re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){1,3}", version):
            raise ValueError("unexpected version")
        fields = ("workers_online", "workers_busy", "jobs_queued", "jobs_running")
        return {
            "service_version": version, **numbers(value, CI),
            "stage_latency_24h": numbers(value.get("stage_latency_24h", {}), STAGES),
            "tiers": {t["tier"]: numbers(t, fields) for t in value["tiers"] if t.get("tier") in TIERS},
        }
    if name == "health":
        revision = value["site_revision"]
        if not re.fullmatch(r"[0-9a-f]{7,64}", revision):
            raise ValueError("unexpected revision")
        cp = value["control_plane"]
        return {
            "site_revision": revision,
            "jobs": numbers(cp["jobs"], ("queued", "running", "completed", "cancelled", "failed")),
            **numbers(cp, ("ci_v4_inflight",)),
        }
    requests, latency = value["requests"], value["latency_ms"]
    groups = latency.get("by_route_group", {})
    # Active requests and queue depth can shrink. Never difference them as counters.
    activity = {}
    if "inflight" in value:
        activity["inflight"] = {
            group: numbers(row, ACTIVE_FIELDS) for group, row in value["inflight"].items()
            if group in (*Metrics.ROUTE_GROUPS, "unparsed")
        }
    if gateway := numbers(value.get("gateway", {}), GATEWAY_GAUGES):
        activity["gateway"] = gateway
    return {
        "started_at": numbers(value, ("started_at",))["started_at"],
        "requests": numbers(requests, ("total",))["total"],
        "routes": numbers(requests["by_route_group"], Metrics.ROUTE_GROUPS),
        "errors": numbers(value["errors"], ("client", "server")),
        "latency": numbers(latency, ("count", "sum_ms")),
        "buckets": numbers(latency["buckets"], BUCKETS),
        "slow": {
            name: {**numbers(row["slow"], SLOW_FIELDS), "count": row["buckets"][">1000"]}
            for name, row in groups.items()
            if name in Metrics.ROUTE_GROUPS and "slow" in row
            and type(row.get("buckets", {}).get(">1000")) is int
        },
        "cache": numbers(value.get("cache", {}), CACHE),
        "gateway": numbers(value.get("gateway", {}), GATEWAY_COUNTERS),
        **({"activity": activity} if activity else {}),
        "pool": numbers(value.get("db", {}).get("postgres_pool", {}), POOL),
    }


def collect():
    sample = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    for name, url in ENDPOINTS.items():
        try:
            start = time.perf_counter()
            with urlopen(Request(url, headers={"User-Agent": "Goldbach-Web-PerfReview/1.0"}), timeout=12) as response:
                sample[name] = project(name, json.loads(response.read(1_500_000)))
            sample[name + "_http_ms"] = round((time.perf_counter() - start) * 1000, 1)
        except HTTPError as exc:
            sample[name + "_error"] = f"http_{exc.code}"
            exc.close()
            if exc.code == 429:
                break
        except (OSError, HTTPException, ValueError, TypeError, AttributeError, KeyError, OverflowError) as exc:
            sample[name + "_error"] = type(exc).__name__
    return sample


def _delta(first, last, keys):
    return {k: last[k] - first[k] for k in keys if k in first and k in last and last[k] >= first[k]}


def _bucket95(buckets, count):
    # These are disjoint request counts, not cumulative histogram boundaries.
    if not count or len(buckets) != len(BUCKETS) or sum(buckets.values()) != count:
        return None
    rank = (95 * count + 99) // 100
    for label in BUCKETS:
        rank -= buckets[label]
        if rank <= 0:
            return label


def _slow_mean_bounds(buckets, count, elapsed_ms):
    """Conservative bounds for the mean of requests over a second, even on older servers."""
    if not buckets.get(">1000") or elapsed_ms is None or _bucket95(buckets, count) is None:
        return None
    # The two cumulative totals each have up to .005 ms of rounding error.
    # Subtract the largest/smallest possible cost of the four closed buckets.
    fast_min = fast_max = previous = 0
    for label, bound in Metrics.LATENCY_BOUNDS:
        fast_min += buckets[label] * previous
        fast_max += buckets[label] * bound
        previous = bound
    n = buckets[">1000"]
    lower = max(previous, (elapsed_ms - 0.01 - fast_max) / n)
    upper = (elapsed_ms + 0.01 - fast_min) / n
    if upper < lower:
        return None
    return {"min": math.floor(lower), "max": math.ceil(upper)}


def _slow_groups(a, b):
    if any("slow" not in s or s["buckets"].get(">1000") != sum(v["count"] for v in s["slow"].values())
           for s in (a, b)):
        return {}
    # Servers omit groups until their first slow request. An old sample without
    # any slow timing support must never be taken as a zero-valued baseline.
    zero = dict.fromkeys((*SLOW_FIELDS, "count"), 0)
    rows = {}
    for name in Metrics.ROUTE_GROUPS:
        if name in b["slow"]:
            diff = _delta(a["slow"].get(name, zero), b["slow"][name], zero)
            if diff.get("count") and len(diff) == len(zero):
                rows[name] = {k: round(v, 2) for k, v in diff.items()}
    return rows


def _gateway_span(a, b):
    """Integrate unfinished connections over the socket's own observation interval."""
    first, last = a.get("gateway", {}), b.get("gateway", {})
    workers = a.get("activity", {}).get("gateway", {}).get("workers")
    if workers != b.get("activity", {}).get("gateway", {}).get("workers"):
        return {}
    if any(last[k] < first[k] for k in GATEWAY_COUNTERS if k in first and k in last):
        return {}
    values = _delta(first, last, GATEWAY_COUNTERS)
    if not all(k in values for k in GATEWAY_TIMES):
        return values
    elapsed = values["uptime_seconds"] * 1000
    if elapsed <= 0 or not workers or workers < 1:
        return {}
    busy, saturated = values["busy_ms"], values["saturated_ms"]
    # The two counter snapshots each round to the nearest .01 ms.
    if (saturated > elapsed + .01 or busy > workers * elapsed + .01
            or busy + .01 < workers * (saturated - .01)):
        return {}
    return {
        **values,
        "mean_busy": round(busy / elapsed, 3),
        "mean_pending": round(values["pending_ms"] / elapsed, 3),
        "utilization_pct": round(min(100, 100 * busy / (workers * elapsed)), 3),
        "saturated_pct": round(min(100, 100 * saturated / elapsed), 3),
    }


def _span(start, end, seconds):
    a, b = start["metrics"], end["metrics"]
    n = b["requests"] - a["requests"]
    latency = _delta(a["latency"], b["latency"], ("count", "sum_ms"))
    count = latency.get("count", 0)
    buckets = _delta(a["buckets"], b["buckets"], BUCKETS)
    return {
        "site_revision": start["health"]["site_revision"], "started_at": a["started_at"],
        "from": start["at"], "to": end["at"], "seconds": seconds, "requests": n,
        "requests_per_s": round(n / seconds, 3),
        "routes": _delta(a["routes"], b["routes"], Metrics.ROUTE_GROUPS),
        "errors": _delta(a["errors"], b["errors"], ("client", "server")),
        "latency_samples": count,
        "avg_ms": round(latency["sum_ms"] / count, 2) if count and "sum_ms" in latency else None,
        "p95_bucket_ms": _bucket95(buckets, count),
        "slow_mean_ms_bounds": _slow_mean_bounds(buckets, count, latency.get("sum_ms")),
        "slow_by_route_group": _slow_groups(a, b),
        "buckets": buckets,
        "cache": _delta(a["cache"], b["cache"], CACHE),
        "gateway": _gateway_span(a, b),
        **({"activity_at_end": b["activity"]} if "activity" in b else {}),
        "pool": _delta(a["pool"], b["pool"], POOL),
    }


def report(samples, *, max_gap=600, include_windows=False):
    """Only subtract contiguous web counters within the same process and revision."""
    spans, breaks, versions, observed = [], Counter(), Counter(), Counter()
    windows = []
    start = prev = last_ci = last_web = last_metrics = None
    first_time = prev_time = None
    total = 0
    for row in samples:
        total += 1
        at = datetime.fromisoformat(row["at"])
        if at.tzinfo is None or prev_time and at <= prev_time:
            raise ValueError("samples must have ordered, timezone-aware timestamps")
        for name in ENDPOINTS:
            observed[name] += int(name in row)
        if "ci" in row:
            # CI reports a rolling 24-hour window. Never add those totals across samples.
            last_ci = row
            versions[row["ci"]["service_version"]] += 1
        if "health" in row:
            last_web = row
        if "metrics" in row:
            last_metrics = row
        reason = None
        if not {"metrics", "health"} <= row.keys():
            reason = "incomplete"
        elif start is not None:
            a, b = prev["metrics"], row["metrics"]
            if row["health"]["site_revision"] != prev["health"]["site_revision"]:
                reason = "release"
            elif a["started_at"] != b["started_at"] or b["requests"] < a["requests"]:
                reason = "restart"
            elif (at - prev_time).total_seconds() > max_gap:
                reason = "gap"
            elif include_windows:
                windows.append(_span(prev, row, (at - prev_time).total_seconds()))
        if reason:
            breaks[reason] += 1
            if start is not None and start is not prev:
                spans.append(_span(start, prev, (prev_time - first_time).total_seconds()))
            start = None
        if start is None and reason != "incomplete":
            start, first_time = row, at
        prev, prev_time = row, at
    if start is not None and start is not prev:
        spans.append(_span(start, prev, (prev_time - first_time).total_seconds()))
    return {
        "samples": total, "observed": dict(observed), "breaks": dict(breaks), "web_spans": spans,
        **({"web_windows": windows} if include_windows else {}),
        "ci_versions": dict(versions),
        "latest_ci": {"at": last_ci["at"], **last_ci["ci"]} if last_ci else None,
        "latest_health": {"at": last_web["at"], **last_web["health"]} if last_web else None,
        "latest_activity": {"at": last_metrics["at"], **last_metrics["metrics"]["activity"]}
        if last_metrics and "activity" in last_metrics["metrics"] else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("sample").add_argument("--append", type=Path)
    offline = commands.add_parser("report")
    offline.add_argument("path", type=Path)
    offline.add_argument("--windows", action="store_true", help="also show each contiguous sample interval")
    args = parser.parse_args()
    if args.action == "sample":
        line = json.dumps(collect(), separators=(",", ":"), allow_nan=False)
        if args.append:
            with args.append.open("a", encoding="utf-8") as file:
                print(line, file=file)
        else:
            print(line)
    else:
        with args.path.open(encoding="utf-8-sig") as file:
            rows = (json.loads(line) for line in file if line.strip())
            print(json.dumps(report(rows, include_windows=args.windows), indent=2, allow_nan=False))
