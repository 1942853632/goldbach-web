"""Desk-scoped PostgreSQL projections. Validate application SELECTs against their public columns."""
from functools import lru_cache
import re
import sqlite3
from threading import Lock
from time import monotonic
from weakref import finalize

from .three_db import DeskConnection, _TABLES, _VIEWS, _physical


class _ProjectionModel:
    """Prepare SQL only. This database contains neither user data nor cross-desk tables."""

    def __init__(self, fields):
        self.lock = Lock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        # Eviction can race a validation still using the model. Close only
        # when the cache and the last caller have both released it.
        finalize(self, self.db.close)
        for table, columns in fields:
            self.db.execute(f'CREATE TABLE "{table}" (' + ",".join(f'"{c}"' for c in columns) + ")")
        self.db.execute("PRAGMA query_only=ON")

    def check(self, sql, nparams):
        with self.lock:
            self.db.execute("EXPLAIN " + sql, [None] * nparams).close()


@lru_cache(maxsize=8)
def model(schema, fields):
    return _ProjectionModel(fields)


@lru_cache(maxsize=1024)
def validate_select(schema, fields, sql, nparams):
    model(schema, fields).check(sql, nparams)


class PostgresDesk(DeskConnection):
    def __init__(self, db, desk, write):
        if not isinstance(desk, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*",desk):
            raise ValueError("Invalid desk slug")
        scope = "scope_" + db.schema.removeprefix("core_")
        # Bind both settings only for an existing desk. Pool release resets the session.
        if not db.execute("""
            SELECT pg_catalog.set_config('goldbach.desk', slug, false),
                   pg_catalog.set_config('search_path', ?, false)
            FROM main.desks WHERE slug=?
        """, (f"{scope}, {db.schema}, pg_catalog", desk)).fetchone():
            raise ValueError("Unknown desk")
        self._db, self.desk_slug, self._literal, self._write = db, desk, "'" + desk + "'", write
        self._versioned = True
        db.read_schema = scope
        # A checked-out session is exclusive and bound to a single schema.
        # Only immutable column names are shared across desks, never query results.
        cached = db.session.projection if db.session is not None else None
        if cached is not None and cached[0] > monotonic():
            self.model_fields = cached[1]
        else:
            with db.pg.cursor() as cursor:
                cursor.execute("""SELECT table_name,column_name FROM information_schema.columns
                                  WHERE table_schema=%s ORDER BY table_name,ordinal_position""", (scope,))
                fields = {}
                for table, column in cursor:
                    fields.setdefault(table, []).append(column)
            if set(fields) != _TABLES | _VIEWS:
                raise ValueError("Incomplete PostgreSQL desk projections")
            self.model_fields = tuple((k,tuple(v)) for k,v in fields.items())
            if db.session is not None:
                db.session.projection = (monotonic() + 60, self.model_fields)
        self._fields = {k:[c for c in v if c != "rowid"] for k,v in self.model_fields}

    def _execute(self, cursor, sql, args):
        if sql.lstrip().split(None,1)[0].upper() in ("SELECT","WITH"):
            validate_select(self._db.schema,self.model_fields,sql,len(args))
        return super()._execute(cursor,sql,args)

    def resolution_ids(self):
        """Fetch both sets for one desk without loading full refutation records."""
        proved, refuted = set(), set()
        for gap, is_refutation in self.execute("""
            WITH proofs AS (
                SELECT gap FROM assembled_proofs
                UNION ALL
                SELECT DISTINCT json_extract(CAST(body AS TEXT), '$.lemma_id')
                FROM verdicts
                WHERE json_extract(CAST(body AS TEXT), '$.verdict') = 'ACCEPTED'
                  AND COALESCE(json_extract(CAST(body AS TEXT), '$.kind'), 'prove') = 'prove'
            )
            SELECT gap, 0 FROM proofs
            WHERE EXISTS (SELECT 1 FROM sqlite_master WHERE type='table' AND name='verdicts')
            UNION ALL
            SELECT gap, 1 FROM goldbach_leases WHERE kind='refute' AND verdict='ACCEPTED'
        """):
            (refuted if is_refutation else proved).add(gap)
        return proved, refuted

    def indexed_verdicts(self, hidden):
        """Parse each scoped verdict once. Keep the SELECT valid for projection checks."""
        where = ""
        if hidden:
            marks = ",".join("?" for _ in hidden)
            where = f"WHERE coalesce(lemma NOT IN ({marks}), 1)"
        # PostgreSQL's unbounded LIMIT NULL OFFSET 0 keeps the planner from
        # flattening these projections. Decode once per row, then discard the
        # manifest before sorting, without spooling all decoded documents.
        # The full window includes earlier proofs even when the newest run failed.
        return self.execute(f"""
            WITH parsed AS (
                SELECT run_id, attempt, json(CAST(body AS TEXT)) AS doc FROM verdicts
                LIMIT NULL OFFSET 0
            ), runs AS (
                SELECT run_id, attempt, doc ->> 'lemma_id' AS lemma,
                       coalesce(doc ->> 'kind', 'prove') AS kind, doc ->> 'verdict' AS verdict,
                       doc -> 'check_id' AS check_id, doc ->> 'head_sha' AS head_sha
                FROM parsed
                LIMIT NULL OFFSET 0
            ), ranked AS (
                SELECT *, ROW_NUMBER() OVER history AS position,
                       MAX(verdict = 'ACCEPTED' AND kind = 'prove') OVER history AS proved,
                       COUNT(*) OVER history AS attempts
                FROM runs {where}
                WINDOW history AS (PARTITION BY lemma ORDER BY run_id DESC, attempt DESC
                                   ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
            )
            SELECT lemma, json_object(
                       'lemma_id', lemma, 'kind', kind, 'verdict', verdict, 'run_id', run_id,
                       'run_attempt', attempt, 'check_id', check_id, 'head_sha', head_sha
                   ), proved, attempts
            FROM ranked WHERE position = 1
        """, hidden)
