"""Read models for authenticated operators, on the active PlatformStore connection."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable

from .store import PlatformStore, StoreError, _PUBLIC_JOB, _PUBLIC_SUBMISSION, has_admin_scope, has_super_admin_scope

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


def _progress(store: PlatformStore) -> dict[str, Any]:
    # Group equivalent open tasks before checking dependencies. Keep statement
    # bodies and metadata out of this query and decode dependencies off the lock.
    with store._lock:
        db = store._conn
        proved, refuted = store._task_status_sets_locked()
        rows = db.execute("""
            WITH groups_by_desk AS (
                SELECT desk, status, CASE WHEN status='open' THEN depends_on_json END AS deps, COUNT(*) AS n
                FROM tasks WHERE visibility IN ('public','reserve') GROUP BY 1, 2, 3
            )
            SELECT d.slug, d.title_zh, d.title_en, d.visibility, g.status, g.deps, g.n
            FROM desks d LEFT JOIN groups_by_desk g ON g.desk=d.slug
            WHERE d.visibility IN ('public','reserve') ORDER BY d.slug
        """).fetchall()
        pending_routes = db.execute("""
            SELECT COUNT(*) FROM routes r JOIN desks d ON r.desk=d.slug
            WHERE r.status='pending' AND d.visibility IN ('public','reserve')
        """).fetchone()[0]
        pending_flags = 0
        if store._has_hard_flag_tables_locked():
            pending_flags = db.execute("""
                SELECT COUNT(*) FROM task_hard_flags f JOIN tasks t ON f.task_id=t.id
                JOIN desks d ON t.desk=d.slug JOIN desks original ON f.desk=original.slug
                WHERE f.status='pending_review' AND t.visibility IN ('public','reserve')
                  AND d.visibility IN ('public','reserve') AND original.visibility IN ('public','reserve')
            """).fetchone()[0]

    counts = dict.fromkeys(("open", "proved", "refuted", "closed"), 0)
    desks: dict[str, dict[str, Any]] = {}
    for slug, zh, en, visibility, status, deps, n in rows:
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
        if status == "open" and store._task_readiness(json.loads(deps or "[]"), proved, refuted) == "ready":
            desk["ready"] += n
    return {
        "tasks": counts, "desks": list(desks.values()),
        "pending_flags": pending_flags, "pending_routes": pending_routes,
    }


def overview(store: PlatformStore, actor: dict[str, Any], period: str) -> dict[str, Any]:
    if period not in _RANGES:
        raise StoreError("invalid_range", "range must be 24h, 7d or 30d")
    public_only = not has_admin_scope(actor["scopes"])
    result = store.overview(public_only=public_only)
    result.update(_progress(store))

    # Hourly or calendar-day buckets, including the current one, in Asia/Shanghai.
    now = int(time.time())
    count, step = _RANGES[period]
    start = now - (now + 8 * 3600) % step - (count - 1) * step
    trend = [{"ts": start + i * step, "total": 0, "accepted": 0} for i in range(count)]
    visibility = f"AND {_PUBLIC_SUBMISSION}" if public_only else ""
    with store._lock:
        rows = store._conn.execute(f"""
            SELECT (created_at - ?) / ?, COUNT(*), SUM(CASE WHEN state='accepted' THEN 1 ELSE 0 END)
            FROM submissions WHERE created_at BETWEEN ? AND ? {visibility} GROUP BY 1
        """, (start, step, start, now)).fetchall()
    for index, total, accepted in rows:
        trend[index].update(total=total, accepted=accepted)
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


def submissions(store: PlatformStore, actor: dict[str, Any], query: Query) -> dict[str, Any]:
    limit, offset = _page(query, 30)
    public_only = not has_admin_scope(actor["scopes"])
    clauses = [_PUBLIC_SUBMISSION] if public_only else []
    params = []
    state = _filter(query, "state")
    if state and state != "all":
        if state not in _STATES:
            raise StoreError("invalid_state", "unknown submission state")
        clauses.append("state=?")
        params.append(state)
    for key in ("desk", "task_id", "handle"):
        value = _filter(query, key)
        if value:
            clauses.append("lower(handle)=lower(?)" if key == "handle" else f"{key}=?")
            params.append(value)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    visible_job = f"AND {_PUBLIC_JOB}" if public_only else ""
    with store._lock:
        total = store._conn.execute(f"SELECT COUNT(*) FROM submissions {where}", params).fetchone()[0]
        # Look up one job per page entry only, without fetching job payloads, logs or files.
        rows = store._conn.execute(f"""
            SELECT page.*, j.id AS job_id, j.ci_backend
            FROM (
                SELECT id, desk, task_id, kind, module, handle, model, harness, priority,
                       file_count, total_bytes, state, points_awarded, elapsed_ms,
                       created_at, started_at, finished_at
                FROM submissions {where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?
            ) page
            LEFT JOIN jobs j ON j.id=(
                SELECT id FROM jobs WHERE target_id=page.id AND kind='verify' {visible_job}
                ORDER BY created_at DESC, id DESC LIMIT 1
            )
            ORDER BY page.created_at DESC, page.id DESC
        """, (*params, limit, offset)).fetchall()
    return {"submissions": [dict(row) for row in rows], "total": total, "limit": limit, "offset": offset}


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
    with store._lock:
        db = store._conn
        actions = db.execute("SELECT DISTINCT action FROM audit_log ORDER BY action LIMIT 200").fetchall()
        total = db.execute(f"SELECT COUNT(*) FROM audit_log {where}", params).fetchone()[0]
        events = db.execute(f"""
            SELECT seq, action, actor_handle, target, created_at FROM audit_log {where}
            ORDER BY seq DESC LIMIT ? OFFSET ?
        """, (*params, limit, offset)).fetchall()
    items = [dict(row) for row in events]
    for item in items:
        for field in ("actor_handle", "target"):
            item[field] = _SECRET.sub("[redacted]", item[field])[:256]
    return {"events": items, "actions": [row[0] for row in actions], "total": total, "limit": limit, "offset": offset}


def jobs(store: PlatformStore, actor: dict[str, Any], query: Query) -> dict[str, Any]:
    """The queue has the same visibility and counts as the operator overview."""
    limit, offset = _page(query, 25)
    clauses = [] if has_admin_scope(actor["scopes"]) else [_PUBLIC_JOB]
    args = []
    for key in ("kind", "desk", "ci_backend", "state", "id"):
        value = _filter(query, key)
        if key == "state" and value == "active":
            clauses.append("state IN ('running','queued')")
        elif value:
            clauses.append(f"jobs.{key}=?")
            args.append(value)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with store._lock:
        db = store._conn
        total = db.execute("SELECT COUNT(*) FROM jobs" + where, args).fetchone()[0]
        rows = db.execute(f"""
            SELECT id,kind,desk,target_id,ci_backend,stage,state,attempts,created_at,started_at,finished_at
            FROM jobs {where} ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?
        """, (*args, limit, offset)).fetchall()
    return {"jobs": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


# Offline maintenance tools retain exclusive ownership of these writes. Limit
# reads to reviewed columns, omitting identities, private notes and proof files.
_RECORDS = {
    "points": ("point_adjustments", "id,handle,gap,points,run_id,effective_at,created_at", "", "id DESC"),
    "proofs": ("additional_proofs", "id,handle,gap,original_run_id,commit_sha,reverified_at,created_at", "", "id DESC"),
    "bans": ("actor_bans", "handle,created_at,expires_at", "expires_at IS NULL OR expires_at>?", "created_at DESC,actor_key"),
    "strikes": ("actor_strikes", "handle,strikes,last_strike_at", "strikes>0", "strikes DESC,actor_key"),
    "events": ("moderation_events", "id,desk,kind,handle,run_id,gap,created_at", "", "id DESC"),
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
        rows = db.execute(f"SELECT {columns} FROM {table}{where} ORDER BY {order} LIMIT ? OFFSET ?",
                          (*args, limit, offset)).fetchall()
    return {"records": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


def services(app: Any) -> dict[str, Any]:
    """Return only aggregated workbench activity and local reconciliation state."""
    if app is None:
        raise StoreError("site_unavailable", "未连接站点服务", status=503)
    now = int(time.time())
    desks = dict(app.DESKS)
    workers = {(handle, instance) for desk in desks.values() for handle, instance in desk.online_workers(now)}
    status = app.donations.sync_state(app.ZHIHU.db)
    return {
        "desks": sorted(desks), "observed_at": now, "window_seconds": app.WORKBENCH_WINDOW,
        "online_instances": len(workers), "online_handles": len({handle for handle, _ in workers}),
        "donations": {key: status[key] for key in ("orders", "sponsors", "pending", "last_sync_at")},
    }
