"""Read models for authenticated operators in the active workspace."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable

from ..desk.workbench import online_counts
from . import ci_v4
from ._queue_reads import (
    DISPATCHABLE_V4, QUEUE_PHASES, queue_summary,
    _PUBLIC_JOB, _PUBLIC_JOBS_SCAN, _PUBLIC_SUBMISSION, _PUBLIC_SUBMISSIONS_SCAN, _public_jobs_scan,
)
from .store import PlatformStore, StoreError, _conn_has_hard_flag_tables, has_admin_scope, has_super_admin_scope

Query = Callable[[str, str], str]
_RANGES = {"24h": (24, 3600), "7d": (7, 86400), "30d": (30, 86400)}
_STATES = {"queued", "running", "accepted", "rejected", "error", "cancelled", "superseded"}
_SECRET = re.compile(r"gb_[a-zA-Z0-9_-]{32,}|[0-9a-fA-F]{64}")


def session(store: PlatformStore, actor: dict[str, Any]) -> dict[str, Any]:
    scopes = actor["scopes"]
    admin = has_admin_scope(scopes)
    return {
        **actor,
        "environment": os.environ.get("WEB_ENV") or "local",
        "is_admin": admin,
        "can_manage_tokens": admin and (has_super_admin_scope(scopes) or not store.has_active_super_admin()),
    }


def _active_jobs(db, public_only: bool, now: int) -> dict[str, Any]:
    """Count active jobs and their ages in one snapshot, without reading job bodies."""
    visibility = f"AND {_PUBLIC_JOB}" if public_only else ""
    rows = db.execute(f"""
        WITH active AS (
            SELECT state, created_at,
                   CASE WHEN ci_backend='v3' THEN 'v3_' || state
                        WHEN ci_backend!='v4' THEN NULL
                        WHEN state='running' THEN 'v4_running'
                        WHEN ci_v4_dispatched_at IS NOT NULL THEN 'v4_dispatched'
                        WHEN ci_v4_next_retry_at > ? THEN 'v4_retry'
                        ELSE 'v4_ready' END AS phase,
                   CASE WHEN state='running' AND {DISPATCHABLE_V4} THEN 1 END AS pending_batch
            FROM jobs WHERE state IN ('queued','running') {visibility}
        )
        SELECT state, phase, COUNT(*), MIN(created_at),
               COUNT(*) FILTER (WHERE created_at <= ?),
               COUNT(*) FILTER (WHERE created_at <= ?), COUNT(pending_batch)
        FROM active GROUP BY state, phase
    """, (now, now - 3600, now - 86400))
    jobs = {"queued": 0, "running": 0}
    counts = dict.fromkeys(QUEUE_PHASES, 0)
    ages = {}
    pending_batches = 0
    for state, phase, total, first, hour, day, partial in rows:
        jobs[state] += total
        if phase is None:
            continue
        pending_batches += partial
        counts[phase] = total
        ages[phase] = {
            "under_1h": total - hour, "from_1h_to_24h": hour - day, "at_least_24h": day,
            "oldest_created_at": first,
        }
    return {
        "jobs": jobs, **queue_summary(counts), "job_ages": ages,
        "pending_statement_batches": pending_batches, "generated_at": now,
    }


def dispatch(store: PlatformStore, actor: dict[str, Any], *, view: str = "") -> dict[str, Any]:
    """Combine the scope-specific queue summary with the worker roster."""
    public_only = not has_admin_scope(actor["scopes"])
    if view == "active":
        now = int(time.time())
        with store._read_core() as db:
            result = _active_jobs(db, public_only, now)
            workers = [dict(row) for row in db.execute("""
                SELECT worker_id, slots_total, slots_busy, cpu_count, mem_free_mb,
                       capabilities_json, base_revision, last_seen_at FROM workers ORDER BY worker_id
            """)]
        for row in workers:
            row["capabilities"] = json.loads(row.pop("capabilities_json") or "[]")
            row["online"] = row["last_seen_at"] >= now - 180
        return {
            **result, "workers": workers, "public_only": public_only,
            "ci_dispatch_mode": store.current_dispatch_mode(),
            "ci_v4_configured": bool(ci_v4.get_ci_v4_token()),
        }
    if view:
        raise StoreError("invalid_view", "view must be active")
    return {
        **store.overview(public_only=public_only),
        "workers": store.list_workers(),
        "public_only": public_only,
    }


def research_list(store: PlatformStore, key: str, result: dict[str, Any], *, include_deleted: bool) -> dict[str, Any]:
    # Task and route filters need only the desk labels and visibility. Keep
    # profiles and catalogue-wide task counts on the dedicated desks page.
    where = "" if include_deleted else "WHERE visibility IN ('public','reserve')"
    with store._read_core(short=True) as db:
        rows = db.execute(f"SELECT slug, title_zh, title_en, visibility FROM desks {where} ORDER BY slug").fetchall()
    desks = [dict(row) for row in rows]
    # A route can outlive its desk. Apply the desk picker boundaries on the
    # server too, including a desk hidden since the list was read.
    visible = {d["slug"] for d in desks}
    items = [item for item in result[key] if item["desk"] in visible]
    return {**result, key: items, "desks": desks}


def _progress(db) -> dict[str, Any]:
    # A task is ready iff every prerequisite is proved. Like _task_readiness,
    # resolve prerequisites globally, including ones on a now-hidden desk.
    # Group identical lists before expanding them. This keeps repeated long
    # chains cheap, without shipping all solved IDs and dependencies to Python.
    if hasattr(db, "pg"):
        source, dependencies = "tasks", "json_array_elements_text(g.deps::json)"
    else:
        # This is a catalogue-wide aggregate. The desk/status index turns a
        # sequential scan into a random table lookup for every dependency list.
        source, dependencies = "tasks NOT INDEXED", "json_each(g.deps)"
    rows = db.execute(f"""
        WITH groups_by_desk AS (
            SELECT desk, status, CASE WHEN status='open' THEN depends_on_json END AS deps, COUNT(*) AS n
            FROM {source} WHERE visibility IN ('public','reserve') GROUP BY 1, 2, 3
        )
        SELECT d.slug, d.title_zh, d.title_en, d.visibility, g.status,
               SUM(CASE WHEN g.status!='open' THEN 0
                        WHEN g.deps IN ('[]','') THEN g.n
                        WHEN NOT EXISTS (
                            SELECT 1 FROM {dependencies} dep
                            LEFT JOIN tasks p ON p.id=dep.value AND p.status='proved'
                            WHERE p.id IS NULL
                        ) THEN g.n ELSE 0 END) AS ready,
               SUM(g.n)
        FROM desks d LEFT JOIN groups_by_desk g ON g.desk=d.slug
        WHERE d.visibility IN ('public','reserve') GROUP BY 1, 2, 3, 4, 5 ORDER BY d.slug
    """).fetchall()
    pending_routes = db.execute("""
        SELECT COUNT(*) FROM routes r JOIN desks d ON r.desk=d.slug
        WHERE r.status='pending' AND d.visibility IN ('public','reserve')
    """).fetchone()[0]
    pending_flags = 0
    if _conn_has_hard_flag_tables(db):
        pending_flags = db.execute("""
            SELECT COUNT(*) FROM task_hard_flags f JOIN tasks t ON f.task_id=t.id
            JOIN desks d ON t.desk=d.slug JOIN desks original ON f.desk=original.slug
            WHERE f.status='pending_review' AND t.visibility IN ('public','reserve')
              AND d.visibility IN ('public','reserve') AND original.visibility IN ('public','reserve')
        """).fetchone()[0]

    counts = dict.fromkeys(("open", "proved", "refuted", "closed"), 0)
    desks: dict[str, dict[str, Any]] = {}
    for slug, zh, en, visibility, status, ready, n in rows:
        if slug not in desks:
            desks[slug] = {
                "slug": slug, "title_zh": zh, "title_en": en, "visibility": visibility,
                "total": 0, "ready": 0, "open": 0, "proved": 0, "refuted": 0, "closed": 0,
            }
        if status is None:
            continue
        desk = desks[slug]
        counts[status] += n
        desk[status] += n
        desk["total"] += n
        desk["ready"] += ready
    return {
        "tasks": counts, "desks": list(desks.values()),
        "pending_flags": pending_flags, "pending_routes": pending_routes,
    }


def _activity_rows(db, public_only: bool, start: int, step: int, now: int, *, dashboard: bool):
    # The dashboard shares one visibility scan across counts, recent IDs and
    # trend buckets. A standalone trend can filter by time before checking scope.
    source = "submissions"
    visible_cte = job_scope = trend_scope = ""
    if public_only and dashboard:
        visible_cte = f"""visible AS MATERIALIZED (
            SELECT id, state, created_at FROM submissions WHERE {_PUBLIC_SUBMISSIONS_SCAN}
        ),"""
        source = "visible"
        job_scope = "AND " + _public_jobs_scan("SELECT id FROM visible")
    elif public_only:
        trend_scope = "AND " + _PUBLIC_SUBMISSIONS_SCAN
    window = (start, step, start, now)
    trend = f"""
        SELECT (created_at - ?) / ? AS bucket, COUNT(*) AS total,
               COUNT(*) FILTER (WHERE state='accepted') AS accepted
        FROM {source} WHERE created_at BETWEEN ? AND ? {trend_scope} GROUP BY 1
    """
    if not dashboard:
        return db.execute(trend, window).fetchall()

    # Each section contributes its own rows, avoiding a product of recent
    # items and buckets. The queue counts survive even if both are empty.
    return db.execute(f"""
        WITH {visible_cte} active AS (
            SELECT COUNT(*) FILTER (WHERE state='queued') AS queued,
                   COUNT(*) FILTER (WHERE state='running') AS running,
                   (SELECT COUNT(*) FROM {source} WHERE state='running') AS verifying
            FROM jobs WHERE state IN ('queued','running') {job_scope}
        ), recent AS (
            SELECT item.id, item.task_id, item.handle, item.state, item.created_at
            FROM (
                SELECT id FROM {source} ORDER BY created_at DESC, id DESC LIMIT 5
            ) page JOIN submissions item ON item.id=page.id
        ), trend AS ({trend}), sections(kind) AS (VALUES ('recent'), ('trend'))
        SELECT active.*, recent.*, trend.*
        FROM active CROSS JOIN sections
        LEFT JOIN recent ON sections.kind='recent'
        LEFT JOIN trend ON sections.kind='trend'
        ORDER BY recent.created_at DESC, recent.id DESC
    """, window).fetchall()


def overview(store: PlatformStore, actor: dict[str, Any], period: str, *, view: str = "") -> dict[str, Any]:
    if period not in _RANGES:
        raise StoreError("invalid_range", "range must be 24h, 7d or 30d")
    if view not in ("", "dashboard", "progress"):
        raise StoreError("invalid_view", "view must be dashboard or progress")
    public_only = not has_admin_scope(actor["scopes"])
    # Preserve the full response for existing clients. Neither of the
    # console's narrower views needs to populate the shared counts cache.
    result = {} if view else store.overview(public_only=public_only)
    with store._read_core() as db:
        result.update(_progress(db))
        if view == "progress":
            return {**result, "generated_at": int(time.time())}
        # Hourly or calendar-day buckets, including the current one, in Asia/Shanghai.
        count, step = _RANGES[period]
        now = int(time.time())
        start = now - (now + 8 * 3600) % step - (count - 1) * step
        rows = _activity_rows(db, public_only, start, step, now, dashboard=view == "dashboard")
    if view == "dashboard":
        counts = rows[0]
        fields = ("id", "task_id", "handle", "state", "created_at")
        result.update(
            jobs={"queued": counts["queued"], "running": counts["running"]},
            submissions={"running": counts["verifying"]},
            recent=[{k: row[k] for k in fields} for row in rows if row["id"] is not None],
        )
    trend = [{"ts": start + i * step, "total": 0, "accepted": 0} for i in range(count)]
    for row in rows:
        if row["bucket"] is not None:
            trend[row["bucket"]].update(total=row["total"], accepted=row["accepted"])
    return {**result, "generated_at": now, "range": period, "trend": trend}


def _page(query: Query, default: int) -> tuple[int, int]:
    limit = query("limit", str(default))
    offset = query("offset", "0")
    if (not re.fullmatch("[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100
            or not re.fullmatch("[0-9]{1,9}", offset)):
        raise StoreError("invalid_page", "limit must be 1..100 and offset must be a nonnegative integer of up to 9 digits")
    return int(limit), int(offset)


def _filter(query: Query, key: str) -> str:
    value = query(key, "").strip()
    if len(value) > 256 or "\x00" in value:
        raise StoreError("invalid_filter", f"invalid {key} filter")
    return value


def _queue_page(store, table, fields, clauses, params, limit, offset, *, short, join=""):
    # Count and sort narrow keys. The window shares one visibility scan across
    # the count and page, then only the requested rows need their full fields.
    # An unfiltered count can instead use the engine's fast COUNT(*) path.
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    count = "COUNT(*) OVER ()" if clauses else f"(SELECT COUNT(*) FROM {table})"
    with store._read_core(short=short) as db:
        rows = db.execute(f"""
            SELECT {fields}, page.match_count
            FROM (
                SELECT id, {count} AS match_count FROM {table} {where}
                ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?
            ) page
            JOIN {table} item ON item.id=page.id {join}
            ORDER BY item.created_at DESC, item.id DESC
        """, (*params, limit, offset)).fetchall()
        total = rows[0]["match_count"] if rows else 0
        if offset and not rows:  # An out-of-range page has no window result.
            total = db.execute(f"SELECT COUNT(*) FROM {table}{where}", params).fetchone()[0]
    items = [dict(row) for row in rows]
    for item in items:
        del item["match_count"]
    return {table: items, "total": total, "limit": limit, "offset": offset}


def submissions(store: PlatformStore, actor: dict[str, Any], query: Query) -> dict[str, Any]:
    limit, offset = _page(query, 30)
    public_only = not has_admin_scope(actor["scopes"])
    clauses = []
    params = []
    state = _filter(query, "state")
    if state and state != "all":
        if state not in _STATES:
            raise StoreError("invalid_state", "unknown submission state")
        clauses.append("state=?")
        params.append(state)
    targeted = False
    for key in ("desk", "task_id", "handle"):
        value = _filter(query, key)
        if value:
            clauses.append("lower(handle)=lower(?)" if key == "handle" else f"{key}=?")
            params.append(value)
            targeted |= key in ("task_id", "handle")
    if public_only:
        clauses.append(_PUBLIC_SUBMISSION if targeted else _PUBLIC_SUBMISSIONS_SCAN)
    visible_job = f"AND {_PUBLIC_JOB}" if public_only else ""
    fields = """item.id, item.desk, item.task_id, item.kind, item.module, item.handle, item.model,
                item.harness, item.priority, item.file_count, item.total_bytes, item.state, item.points_awarded,
                item.elapsed_ms, item.created_at, item.started_at, item.finished_at, j.id AS job_id, j.ci_backend"""
    join = f"""LEFT JOIN jobs j ON j.id=(
        SELECT id FROM jobs WHERE target_id=page.id AND kind='verify' {visible_job}
        ORDER BY created_at DESC, id DESC LIMIT 1
    )"""
    return _queue_page(store, "submissions", fields, clauses, params, limit, offset, short=targeted, join=join)


def audit(store: PlatformStore, query: Query) -> dict[str, Any]:
    limit, offset = _page(query, 50)
    action, search = _filter(query, "action"), _filter(query, "q")
    clauses = []
    params = []
    if action:
        clauses.append("action=?")
        params.append(action)
    if search:
        clauses.append("(instr(lower(actor_handle),lower(?))>0 OR instr(lower(target),lower(?))>0 "
                       "OR instr(lower(action),lower(?))>0)")
        params.extend([search] * 3)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    # detail_json may contain entire deleted tasks, notes and error payloads.
    # Never fetch it or search through it, even for a super_admin.
    # Compute the filtered total over *all* groups, before restricting the
    # action picker to the first 200. No second scan for a separate count.
    predicate = f"FILTER ({where})" if where else ""
    with store._read_core() as db:
        actions = db.execute(f"""
            SELECT action, SUM(COUNT(*) {predicate}) OVER () FROM audit_log
            GROUP BY action ORDER BY action LIMIT 200
        """, params).fetchall()
        total = actions[0][1] if actions else 0
        # seq is never NULL. Explicit NULLS FIRST lets PostgreSQL walk the
        # primary key backwards instead of sorting the whole audit table.
        events = [] if offset >= total else db.execute(f"""
            SELECT seq, action, actor_handle, target, created_at FROM audit_log {where}
            ORDER BY seq DESC NULLS FIRST LIMIT ? OFFSET ?
        """, (*params, limit, offset)).fetchall()
    items = [dict(row) for row in events]
    for item in items:
        for field in ("actor_handle", "target"):
            item[field] = _SECRET.sub("[redacted]", item[field])[:256]
    return {"events": items, "actions": [row[0] for row in actions], "total": total, "limit": limit, "offset": offset}


def jobs(store: PlatformStore, actor: dict[str, Any], query: Query) -> dict[str, Any]:
    """The queue has the same visibility and counts as the operator overview."""
    limit, offset = _page(query, 25)
    clauses = []
    args = []
    targeted = False
    for key in ("kind", "desk", "ci_backend", "state", "id"):
        value = _filter(query, key)
        if (key == "id" and value) or (key == "state" and value in ("active", "queued", "running")):
            targeted = True
        if key == "state" and value == "active":
            clauses.append("state IN ('running','queued')")
        elif value:
            clauses.append(f"jobs.{key}=?")
            args.append(value)
    if not has_admin_scope(actor["scopes"]):
        clauses.append(_PUBLIC_JOB if targeted else _PUBLIC_JOBS_SCAN)
    fields = """item.id, item.kind, item.desk, item.target_id, item.ci_backend, item.stage, item.state,
                item.attempts, item.created_at, item.started_at, item.finished_at"""
    return _queue_page(store, "jobs", fields, clauses, args, limit, offset, short=targeted)


# Offline maintenance tools retain exclusive ownership of these writes. Limit
# reads to reviewed columns, omitting identities, private notes and proof files.
_RECORDS = {
    "points": ("point_adjustments", "id,handle,gap,points,run_id,effective_at,created_at", "", "id DESC NULLS FIRST"),
    "proofs": ("additional_proofs", "id,handle,gap,original_run_id,commit_sha,reverified_at,created_at", "", "id DESC NULLS FIRST"),
    "bans": ("actor_bans", "handle,created_at,expires_at", "expires_at IS NULL OR expires_at>?", "created_at DESC,actor_key"),
    "strikes": ("actor_strikes", "handle,strikes,last_strike_at", "strikes>0", "strikes DESC,actor_key"),
    "events": ("moderation_events", "id,desk,kind,handle,run_id,gap,created_at", "", "id DESC NULLS FIRST"),
}


def records(app: Any, query: Query) -> dict[str, Any]:
    limit, offset = _page(query, 25)
    kind = _filter(query, "kind")
    if kind not in _RECORDS:
        raise StoreError("invalid_kind", "unknown record type")
    table, columns, condition, order = _RECORDS[kind]
    scoped = kind in ("points", "proofs")
    desk = getattr(app, "DESKS", {}).get(query("desk", "goldbach") if scoped else "goldbach")
    if desk is None:
        raise StoreError("desk_not_found", "研究桌未挂载或不存在", status=404)
    handle = _filter(query, "handle")
    clauses = [f"({condition})"] if condition else []
    args = [int(time.time())] if kind == "bans" else []
    if handle:
        clauses.append("lower(handle)=lower(?)")
        args.append(handle)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with (desk.transaction() if scoped else desk.moderation_tx()) as db:
        total = db.execute(f"SELECT COUNT(*) FROM {table}{where}", args).fetchone()[0]
        rows = [] if offset >= total else db.execute(
            f"SELECT {columns} FROM {table}{where} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset)
        ).fetchall()
    return {"records": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


def services(app: Any) -> dict[str, Any]:
    """Return only aggregated workbench activity and local reconciliation state."""
    if app is None:
        raise StoreError("site_unavailable", "未连接站点服务", status=503)
    now = int(time.time())
    desks = dict(app.DESKS)
    instances, handles = online_counts(desks, now)
    status = app.donations.sync_state(app.ZHIHU.db, pooled=True)
    return {
        "desks": sorted(desks), "observed_at": now, "window_seconds": app.WORKBENCH_WINDOW,
        "online_instances": instances, "online_handles": handles,
        "donations": {key: status[key] for key in ("orders", "sponsors", "pending", "last_sync_at")},
    }
