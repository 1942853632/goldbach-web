"""Read-only task catalogue queries shared by the list and detail views."""

from __future__ import annotations

import json
from typing import Any


_SOURCE = "FROM tasks t JOIN desks d ON d.slug=t.desk"
_SUMMARY = ("t.id, t.desk, t.status, t.statement_sha256, t.updated_at, "
            "t.points_base, t.opened_at, t.depends_on_json")
PUBLIC_FLAG_FIELDS = ("id", "task_id", "desk", "status", "reason_short", "flagger_handle",
                      "model", "harness", "created_at", "reviewed_at")
PROOF_FIELDS = ("module", "entry_file", "entry_sha256", "decl_name", "verified_at", "submission_id")

# Mirror PlatformStore._calc_task_points. An absent/zero opening means now.
# Non-open tasks stop accumulating at updated_at (zero means no accrual).
# Integer division is exact after clamping negative elapsed time.
POINT_STEP_SECONDS = 180
_POINTS = f"""MAX(1, COALESCE(t.points_base, 1)) +
    COALESCE(MAX(0, (CASE WHEN t.status='open' THEN ? ELSE NULLIF(t.updated_at, 0) END
                    - COALESCE(NULLIF(t.opened_at, 0), ?)) / {POINT_STEP_SECONDS}), 0)"""


def _readiness(db, deps: str) -> str:
    """Resolve prerequisites globally. A refutation outranks any missing proof."""
    pg = hasattr(db, "pg")
    items = f"json_array_elements_text(NULLIF({deps}, '')::json)" if pg else f"json_each({deps})"
    return f"""
        SELECT COALESCE(MAX(CASE WHEN dep.status='refuted' THEN 2
                                 WHEN dep.status='proved' THEN 0 ELSE 1 END), 0) AS readiness
        FROM {items} AS item LEFT JOIN tasks dep ON dep.id=item.value
    """


def _postgres_ranked_ids(db, where, args, ready_only, offset, limit):
    # The first offset+limit ready tasks outrank every non-ready task. Keep
    # candidates ordered so PostgreSQL can stop the grouped dependency read
    # once it fills that prefix. If it cannot, include the other two ranks.
    # An exact ready-only count needs the full ranking even on the first page.
    needed = min(offset + limit, 2**63 - 1)
    tally = "ranked WHERE readiness=0" if ready_only else "candidates"
    order = "ORDER BY readiness, points DESC, id"
    rows = db.execute(f"""
        WITH candidates AS MATERIALIZED (
            SELECT t.id COLLATE "C" AS id, t.depends_on_json, {_POINTS} AS points
            {_SOURCE} WHERE {where} ORDER BY points DESC, id
        ), ranked AS MATERIALIZED (
            SELECT t.id, t.points,
                   MAX(CASE WHEN item.ord IS NULL THEN 0
                            WHEN item.value IN (SELECT id FROM tasks WHERE status='proved') THEN 0
                            WHEN item.value IN (SELECT id FROM tasks WHERE status='refuted') THEN 2
                            ELSE 1 END) AS readiness
            FROM candidates t
            LEFT JOIN LATERAL json_array_elements_text(NULLIF(t.depends_on_json, '')::json)
                WITH ORDINALITY item(value, ord) ON TRUE
            GROUP BY t.points, t.id ORDER BY t.points DESC, t.id
        ), ready AS MATERIALIZED (
            SELECT * FROM ranked WHERE readiness=0 ORDER BY points DESC, id LIMIT ?
        )
        SELECT total, id
        FROM (SELECT COUNT(*) AS total FROM {tally}) tally
        LEFT JOIN (
            SELECT * FROM (
                SELECT * FROM ready
                UNION ALL
                SELECT * FROM ranked WHERE readiness<>0 AND NOT ? AND (SELECT COUNT(*) FROM ready) < ?
            ) choices {order} LIMIT ? OFFSET ?
        ) page ON TRUE
        {order}
    """, (*args, needed, ready_only, needed, limit, min(offset, needed))).fetchall()
    return rows[0][0], [row[1] for row in rows if row[1] is not None]


def ranked_ids(store, clauses: list[str], params: list[Any], *, ready_only: bool,
               now: int, offset: int, limit: int) -> tuple[int, list[str]]:
    """Rank narrow rows using one consistent snapshot, even across desks."""
    where = " AND ".join(clauses) or "TRUE"
    args = (now, now, *params)
    with store._read_core() as db:
        if hasattr(db, "pg"):
            return _postgres_ranked_ids(db, where, args, ready_only, offset, limit)
        # On SQLite, looking up each scattered dependency evicts wide task
        # pages from the page cache. Scan once, including global dependency
        # states but only authorized candidates. Decode and sort off-lock.
        states_json, tasks_json = db.execute(f"""
            SELECT json_group_object(t.id, CASE WHEN t.status='refuted' THEN 2 ELSE 0 END)
                       FILTER (WHERE t.status IN ('proved','refuted')),
                   json_group_array(json_array(t.id, t.depends_on_json, {_POINTS}))
                       FILTER (WHERE d.slug IS NOT NULL AND {where})
            FROM tasks t NOT INDEXED LEFT JOIN desks d ON d.slug=t.desk
        """, args).fetchone()

    states = json.loads(states_json)
    candidates = json.loads(tasks_json)
    del states_json, tasks_json
    ranked = []
    # Repeated prerequisites are common among sibling tasks. Keep this map
    # local to the single snapshot, including negative and refuted results.
    readiness = {"[]": 0, "": 0, None: 0}
    for task_id, deps, points in candidates:
        rank = readiness.get(deps)
        if rank is None:
            rank = max((states.get(d, 1) for d in json.loads(deps)), default=0)
            readiness[deps] = rank
        if not ready_only or not rank:
            ranked.append((rank, -points, task_id))
    ranked.sort()
    return len(ranked), [item[2] for item in ranked[offset:offset + limit]]


def task_rows(db, clauses: list[str], params: list[Any], *, flags: bool, summary: bool = False,
              desk: str | None = None, detail: bool = False, page_ids: list[str] | None = None):
    """Recheck access and compute the page's latest readiness in one statement."""
    readiness = _readiness(db, "p.depends_on_json")
    fields = ["p.*", f"CASE WHEN p.depends_on_json IN ('[]','') THEN 0 ELSE ({readiness}) END AS _readiness"]
    joins = []
    args = list(params)
    source = _SOURCE
    if page_ids is not None:
        if hasattr(db, "pg"):
            clauses = [*clauses, "t.id=ANY(?::text[])"]
            args.append(page_ids)
        else:
            # Keep the small page on the outside of the SQLite join. An IN
            # filter can pick the visibility index and rescan the catalogue.
            source = "FROM json_each(?) ids CROSS JOIN tasks t JOIN desks d ON d.slug=t.desk"
            clauses = [*clauses, "t.id=ids.value"]
            args.insert(0, json.dumps(page_ids))
    if flags:
        fields.extend(f"f.{field} AS _flag_{field}" for field in PUBLIC_FLAG_FIELDS)
        # The partial unique index admits at most one active flag per task.
        joins.append("""LEFT JOIN task_hard_flags f ON f.task_id=p.id
                        AND f.status IN ('pending_review','approved')""")
        if desk:
            joins.append("AND f.desk=?")
            args.append(desk)
    if detail:
        fields.extend(f"v.{field} AS _proof_{field}" for field in PROOF_FIELDS)
        # Avoid a separate round trip for the common case of no cuts.
        fields.append("EXISTS (SELECT 1 FROM reductions cut WHERE cut.parent_id=p.id) AS _has_cuts")
        joins.append("LEFT JOIN verified_proofs v ON v.module=p.resolved_module AND p.resolved_module!=''")
    columns = _SUMMARY if summary else "t.*"
    return db.execute(f"""
        SELECT {', '.join(fields)}
        FROM (SELECT {columns} {source} WHERE {' AND '.join(clauses)}) p
        {' '.join(joins)}
    """, args).fetchall()


def reductions(db, task_id: str):
    """Keep the catalogue ordering, using one premises query for all cuts."""
    cuts = db.execute(
        "SELECT * FROM reductions WHERE parent_id=? ORDER BY created_at DESC", (task_id,)
    ).fetchall()
    if not cuts:
        return []
    ordered = {row["id"]: {**dict(row), "premises": []} for row in cuts}
    for cut_id, child_id in db.execute("""
        SELECT p.reduction_id, p.child_task_id FROM reduction_premises p
        JOIN reductions r ON r.id=p.reduction_id
        WHERE r.parent_id=? ORDER BY p.reduction_id, p.position
    """, (task_id,)):
        # A concurrent insert under READ COMMITTED need not be in this page.
        if cut_id in ordered:
            ordered[cut_id]["premises"].append(child_id)
    return list(ordered.values())
