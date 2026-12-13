"""PostgreSQL connections for a business core named in the signed workspace receipt."""
from contextlib import suppress
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import Lock
from types import MappingProxyType

from .core_pool import NoSpareSession, SessionPool


def _version(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


@lru_cache(maxsize=4)
def _read_receipt(path, version):
    doc = json.loads(path.read_bytes())
    if _version(path) != version:
        raise ValueError("Workspace changed during receipt read")
    schema = doc.get("postgres_schema")
    if schema is None:
        return None
    if not isinstance(schema, str) or not re.fullmatch(r"core_[0-9a-f]{32}", schema):
        raise ValueError("Invalid core PostgreSQL binding")
    return (schema, doc["workspace_id"]), bool(doc.get("postgres_preview"))


def _receipt(path):
    path = Path(path)
    if path.name != "goldbach.sqlite3":
        return None
    receipt = path.parent / "workspace.json"
    try:
        version = _version(receipt)
    except FileNotFoundError:
        return None
    return _read_receipt(receipt, version)


def binding(path):
    receipt = _receipt(path)
    return receipt[0] if receipt else None


_pool_lock = Lock()
_pool = None


def _session_pool():
    global _pool
    with _pool_lock:
        if _pool is None:
            size = int(os.getenv("GOLDBACH_PG_POOL_SIZE", "32"))
            if size <= 0:
                return None
            _pool = SessionPool(size, wait=float(os.getenv("GOLDBACH_PG_POOL_WAIT", "3")),
                                idle=float(os.getenv("GOLDBACH_PG_POOL_IDLE", "60")),
                                lifetime=float(os.getenv("GOLDBACH_PG_POOL_LIFETIME", "600")))
        return _pool


def pool_stats():
    with _pool_lock:
        return _pool.stats() if _pool is not None else None


def close_pools(*, expected=None):
    global _pool
    with _pool_lock:
        if _pool is not None and (expected is None or _pool is expected):
            _pool.close()
            _pool = None
        _read_receipt.cache_clear()
        _read_dsn.cache_clear()


class Record(tuple):
    """Tuple values with shared column metadata, also addressable by name."""

    __slots__ = ()

    def __new__(cls, values, names):
        return tuple.__new__(_record_type(tuple(names)), values)

    def keys(self):
        return self.names

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return tuple.__getitem__(self, self._indices[key])
            except (KeyError, TypeError):
                pass
            # Preserve tuple.index's ValueError and support unhashable str subclasses.
            key = self.names.index(key)
        return tuple.__getitem__(self, key)


@lru_cache(maxsize=128)
def _record_type(columns):
    # Share just the ordered column names and lookup map. Keeping these on
    # the type avoids a per-row __dict__ on large catalogue reads.
    indices = {}
    for i, name in enumerate(columns):
        indices.setdefault(name, i)  # As with tuple.index, the first duplicate wins.

    class Row(Record):
        __slots__ = ()
        __new__ = tuple.__new__
        names = columns
        _indices = MappingProxyType(indices)

    return Row


def records(cursor):
    # Only names and type OIDs are needed. cursor.description also builds
    # Column objects and resolves type metadata for every field.
    result = cursor.pgresult
    if result is None or not result.nfields:
        return _record_type(())
    encoding = cursor.connection.info.encoding
    fields = range(result.nfields)
    names = tuple(name.decode(encoding) if (name := result.fname(i)) else f"column_{i + 1}" for i in fields)
    row = _record_type(names)
    numeric_oid = cursor.adapters.types.get_oid("numeric")
    numeric = tuple(i for i in fields if result.ftype(i) == numeric_oid)
    if not numeric:
        return row

    def make_row(values):
        values = list(values)
        for i in numeric:
            v = values[i]
            if isinstance(v, Decimal):
                values[i] = int(v) if v == v.to_integral_value() else float(v)
        return row(values)
    return make_row


def _validate(pg, target, check_authority):
    # Read the workspace and its authority in the same statement. Some service
    # reads (site-admin checks) require the live writer even on a read-only socket.
    active = ", (SELECT writable FROM core_authority WHERE singleton)" if check_authority else ""
    row = pg.execute(f"SELECT current_schema(), workspace_id{active} FROM lifecycle_workspace WHERE protocol=%s",
                     ("desk.lifecycle.v1",)).fetchone()
    if not row or row[:2] != target:
        raise ValueError("Core database and workspace receipt disagree")
    if check_authority and not row[2]:
        raise ValueError("PostgreSQL core writer has been retired")


def _open(dsn, target, read_only, platform, timeout, *, check_authority):
    import psycopg
    schema, _ = target
    pg = psycopg.connect(dsn, autocommit=True, connect_timeout=timeout, prepare_threshold=None,
                         options=f"-c search_path={schema},pg_catalog -c synchronous_commit=on "
                                 f"-c lock_timeout={int(timeout * 1000)} -c TimeZone=UTC "
                                 f"-c default_transaction_read_only={'on' if read_only else 'off'}")
    from psycopg.types.json import set_json_loads
    set_json_loads(lambda data: bytes(data).decode("utf-8"), pg)
    try:
        _validate(pg, target, check_authority)
        if platform:
            pg.execute("SET goldbach.platform_writer = 'on'")
        return pg
    except BaseException:
        pg.close()
        raise


@lru_cache(maxsize=1)
def _read_dsn(path, version):
    dsn = path.read_text().strip()
    if _version(path) != version:
        raise ValueError("PostgreSQL credentials changed during read")
    return dsn


def _dsn():
    path = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "core-postgres"
    return _read_dsn(path, _version(path))


def raw_connection(path, target, *, read_only=False, platform=False, timeout=10):
    current = _receipt(path)
    if not current or current[0] != target:
        raise ValueError("Core database and workspace receipt disagree")
    read_only = read_only or current[1]
    return _open(_dsn(), target, read_only, platform, timeout, check_authority=not read_only)


def connect(path, *, read_only=False, implicit=False, platform=False, timeout=10, pooled=False,
            require_active=False, before_checkout=None, spare_for=None):
    receipt = _receipt(path)
    if spare_for is not None and (not receipt or receipt[0] != spare_for):
        raise ValueError("PostgreSQL reader and platform workspace disagree")
    if receipt is None:
        return None
    if before_checkout is not None:
        before_checkout()
        if _receipt(path) != receipt:
            raise ValueError("Workspace changed while waiting for PostgreSQL writer lock")
    target, preview = receipt
    check_authority = not preview and (require_active or not read_only)
    read_only = read_only or preview
    # PlatformStore owns a persistent connection. Operator and implicit sessions
    # also retain their original ownership and never enter the transaction pool.
    pool = _session_pool() if pooled and not (platform or implicit or preview) else None
    if spare_for is not None and pool is None:
        raise NoSpareSession
    dsn = _dsn()

    def create():
        return _open(dsn, target, read_only, platform, timeout, check_authority=check_authority)

    if pool is None:
        return Connection(create(), path, target, implicit)

    def check(pg):
        import psycopg
        try:
            _validate(pg, target, check_authority)
            return True
        except (psycopg.OperationalError, psycopg.InterfaceError):
            return False  # Only reconnect before handing the session to any business SQL.

    key = (sha256(dsn.encode()).digest(), target, read_only, timeout)
    try:
        session = pool.checkout(key, create, check, spare_only=spare_for is not None)
    except ValueError:
        # A retired authority or mismatched workspace invalidates the entire generation.
        close_pools(expected=pool)
        raise
    try:
        if _receipt(path) != receipt or _dsn() != dsn:
            close_pools(expected=pool)
            raise ValueError("Workspace or credentials changed during PostgreSQL checkout")
        return Connection(session.pg, path, target, implicit, pool, session)
    except BaseException:
        pool.release(session)
        raise


_ORDER_TOKENS = re.compile(r"""'(?:[^']|'')*'|"(?:""|[^"])*"|\border\s+by\b|[\w]+|[^\s]""", re.I)


def ordered_nulls(statement):
    """SQLite places NULL below values. Preserve that ordering for lists and windows on PG."""
    if "order" not in statement.lower():
        return statement
    levels = {}
    inserts = []
    depth = 0
    for token in _ORDER_TOKENS.finditer(statement):
        word = token[0].upper()
        if depth in levels and word in {",",")","ROWS","RANGE","GROUPS","LIMIT","OFFSET","UNION",
                                        "INTERSECT","EXCEPT","FETCH","FOR",";"}:
            last = levels.pop(depth)
            if last[0].upper() not in {"FIRST","LAST"}:
                inserts.append((last.end()," NULLS LAST" if last[0].upper()=="DESC" else " NULLS FIRST"))
            if word == ",":
                levels[depth] = token
        if word == ")":
            depth -= 1
        if depth in levels and word != ",":
            levels[depth] = token
        if word.startswith("ORDER") and word.split() == ["ORDER","BY"]:
            levels[depth] = token
        if word == "(":
            depth += 1
    if 0 in levels:
        last = levels[0]
        if last[0].upper() not in {"FIRST","LAST"}:
            inserts.append((last.end()," NULLS LAST" if last[0].upper()=="DESC" else " NULLS FIRST"))
    for index, suffix in reversed(inserts):
        statement = statement[:index] + suffix + statement[index:]
    return statement


@lru_cache(maxsize=2048)
def translate(sql, schema):
    # All inputs are application-owned statements. User-supplied values stay bound.
    sql = sql.strip().removesuffix(";").replace("main.", schema + ".")
    sql = re.sub(r'\bsqlite_(?:master|schema)\b', "core_catalog", sql, flags=re.I)
    sql = re.sub(r"CAST\(([\w.]*body) AS TEXT\)", r"convert_from(\1,'UTF8')", sql, flags=re.I)
    # The scoped verdict index extracts fields from one decoded document per row.
    sql = sql.replace("json(convert_from(body,'UTF8'))", "convert_from(body,'UTF8')::jsonb")
    sql = re.sub(r"CAST\((json_set\(.*?\)) AS BLOB\)", r"convert_to(\1,'UTF8')", sql, flags=re.I | re.S)
    sql = re.sub(r"\bjson_object\(", "json_build_object(", sql, flags=re.I)
    sql = sql.replace("SELECT value FROM json_each(?)", "SELECT value FROM json_array_elements_text(?::json)")
    sql = re.sub(r"json_extract\((convert_from\([\w.]+,'UTF8'\)),\s*'\$\.check_id'\)",
                 r"(\1::jsonb->'check_id')",sql,flags=re.I)
    sql = re.sub(r"\bjson_extract\(\s*convert_from\(([\w.]*body),'UTF8'\)\s*,",
                 r"core_json_bytea(\1,", sql, flags=re.I)
    sql = sql.replace("coalesce(json_type(convert_from(v.body,'UTF8'), '$.manifest') != 'null', 0)",
                      "coalesce(json_type(convert_from(v.body,'UTF8'), '$.manifest') != 'null', false)")
    sql = re.sub(r"\?(?=\s+IS\s+(?:NOT\s+)?NULL\b)", "?::text", sql, flags=re.I)
    sql = sql.replace("lower(hex(randomblob(16)))", "replace(gen_random_uuid()::text,'-','')")
    sql = re.sub(r"\binstr\(", "strpos(", sql, flags=re.I)
    sql = re.sub(r"\bLIKE\b", "ILIKE", sql, flags=re.I)
    sql = re.sub(r"\bIS\s+(NOT\s+)?(?=\?|'|[a-z]+\.)",
                 lambda m: "IS DISTINCT FROM " if m[1] else "IS NOT DISTINCT FROM ", sql, flags=re.I)
    sql = re.sub(r"(\w+)\s*=\s*\?\s+COLLATE NOCASE",
                 r'lower(\1 COLLATE "C")=lower(?::text COLLATE "C")', sql, flags=re.I)
    sql = re.sub(r"\b(MAX|MIN)\(\s*(?=(?:\d+|\w+|\?)\s*,)", lambda m:
                 "greatest(" if m[1].upper()=="MAX" else "least(", sql, flags=re.I)
    sql = re.sub(r"\bMAX\((\w+\s+IS\s+NOT\s+NULL|verdict = 'ACCEPTED' AND kind = 'prove')\)",
                 r"bool_or(\1)", sql, flags=re.I)
    sql = re.sub(r"(json_type\([^)]*(?:\)[^)]*)?\)\s*!=\s*'null'),\s*0\)",r"\1, false)",sql)
    sql = re.sub(r"(NOT IN \([?,\s]+\)),\s*1\)",r"\1, true)",sql,flags=re.I)
    if re.match(r"INSERT\s+OR\s+IGNORE\b", sql, re.I):
        sql = re.sub(r"^INSERT\s+OR\s+IGNORE\b","INSERT",sql,flags=re.I) + " ON CONFLICT DO NOTHING"
    replace = re.match(r"INSERT\s+OR\s+REPLACE\s+INTO\s+(\w+)\s*(?:\(([^)]+)\))?",sql,re.I)
    if replace:
        table = replace[1]
        defaults = {"actor_bans":"actor_key,github_uid,handle,reason,created_at,expires_at",
                    "actor_identities":"github_uid,handle,updated_at"}
        cols = [s.strip() for s in (replace[2] or defaults[table]).split(",")]
        if table not in {"actor_bans","actor_identities","verified_proofs"}:
            raise ValueError("Unsupported conflict target")
        assigns = [f"{c}=excluded.{c}" for c in cols[1:]]
        if table == "verified_proofs":
            assigns.extend(f"{c}=DEFAULT" for c in ("archived_at","archived_pr_url","archived_commit_sha") if c not in cols)
        sql = re.sub(r"^INSERT\s+OR\s+REPLACE\b","INSERT",sql,flags=re.I)
        sql += f" ON CONFLICT ({cols[0]}) DO UPDATE SET " + ",".join(assigns)
    sql = re.sub(r"(WHERE\s+)instance=excluded\.instance",r"\1workbench_sessions.instance=excluded.instance",sql,flags=re.I)
    sql = re.sub(r"INSERT INTO device_starts\s+VALUES","INSERT INTO device_starts(network,started) VALUES",sql,flags=re.I)
    sql = ordered_nulls(sql).replace("%","%%")
    return re.sub(r"'(?:[^']|'')*'|\?",lambda m: "%s" if m[0]=="?" else m[0], sql)


class Cursor:
    def __init__(self, db):
        self.db = db
        self.cur = db.pg.cursor(row_factory=records)
        self.lastrowid = None
        self.row_factory = db.row_factory

    @property
    def description(self):
        return self.cur.description

    @property
    def rowcount(self):
        return self.cur.rowcount

    def execute(self, sql, args=()):
        if self.db.pg is None:
            raise sqlite3.ProgrammingError("Closed PostgreSQL connection")
        import psycopg
        sql = sql.strip().rstrip(";")
        cmd = " ".join(sql.upper().split())
        try:
            if cmd.startswith("PRAGMA "):
                return self.pragma(cmd[7:])
            if cmd == "BEGIN IMMEDIATE":
                self.db.begin_write()
                return self
            if self.db.implicit and not self.db.in_transaction and cmd.split()[0] in ("INSERT","UPDATE","DELETE"):
                self.db.begin_write()
            statement = translate(sql,self.db.schema)
            insert = re.match(r"INSERT\s+INTO\s+(actors|community_works|task_hard_flags|device_starts)\b",
                              statement,re.I)
            returning = bool(insert and " RETURNING " not in statement.upper())
            if returning:
                statement += " RETURNING " + ("rowid" if insert[1]=="device_starts" else "id")
            self.cur.execute(statement,tuple(args))
            if returning:
                row = self.cur.fetchone()
                self.lastrowid = row[0] if row else None
            return self
        except psycopg.IntegrityError as exc:
            raise sqlite3.IntegrityError(exc.diag.message_primary) from None
        except psycopg.Error as exc:
            # Diagnostics can contain signed payloads or tokens. Log the SQLSTATE and type only.
            raise sqlite3.OperationalError(f"PostgreSQL {type(exc).__name__} ({exc.sqlstate})") from None

    def pragma(self, cmd):
        if cmd in ("FOREIGN_KEYS","FOREIGN_KEYS=ON"):
            self.cur.execute("SELECT (current_setting('session_replication_role')='origin')::int")
        elif cmd == "QUERY_ONLY":
            self.cur.execute("SELECT (current_setting('transaction_read_only')='on')::int")
        elif cmd == "QUERY_ONLY=ON":
            self.cur.execute("SET default_transaction_read_only=on")
        elif cmd in ("SYNCHRONOUS=FULL","SYNCHRONOUS=NORMAL"):
            self.cur.execute("SET synchronous_commit=on")
        elif re.fullmatch(r"BUSY_TIMEOUT\s*=\s*[0-9]+",cmd):
            self.cur.execute("SELECT set_config('lock_timeout',%s,false)", (cmd.split("=")[1].strip()+"ms",))
        elif m := re.fullmatch(r"(?:MAIN\.)?TABLE_INFO\((\w+)\)", cmd):
            self.cur.execute("""SELECT ordinal_position-1 AS cid,column_name AS name,data_type AS type,
                (is_nullable='NO')::int AS notnull,column_default AS dflt_value
                FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position""",
                (self.db.schema if cmd.startswith("MAIN.") else self.db.read_schema,m[1].lower()))
        else:
            raise ValueError("Unsupported core PRAGMA " + cmd)
        return self

    def executemany(self, sql, rows):
        for row in rows:
            self.execute(sql,row)
        return self

    def __iter__(self):
        return iter(self.cur)

    def fetchone(self):
        return self.cur.fetchone()

    def fetchmany(self, size=0):
        return self.cur.fetchmany(size)

    def fetchall(self):
        return self.cur.fetchall()

    def close(self):
        self.cur.close()


def _begin_write_statement(schema):
    from psycopg import sql
    # Send both commands in one simple query. Keep business reads in a later
    # statement so their snapshot includes the previous writer's commit.
    return sql.SQL("BEGIN; SELECT pg_advisory_xact_lock(hashtextextended({},0))").format(sql.Literal(schema))


class Connection:
    def __init__(self, pg, path, target, implicit, pool=None, session=None):
        self.pg, self.path, self.implicit = pg, Path(path).resolve(), implicit
        self._pool, self.session = pool, session
        self.schema, self.workspace = target
        self.read_schema = self.schema
        self.row_factory = sqlite3.Row

    @property
    def in_transaction(self):
        from psycopg.pq import TransactionStatus
        return self.pg.info.transaction_status != TransactionStatus.IDLE

    def check_pooled_transaction(self, path, workspace):
        """Recheck the binding before a nested read reuses this transaction."""
        from psycopg.pq import TransactionStatus
        if self.session is None or self.pg is None or self.pg.info.transaction_status != TransactionStatus.INTRANS:
            raise ValueError("Expected an active pooled PostgreSQL transaction")
        target = (self.schema, workspace)
        if (self.path != path or self.workspace != workspace or _receipt(path) != (target, False)
                or self.session.key[:2] != (sha256(_dsn().encode()).digest(), target)):
            raise ValueError("Workspace or credentials changed during PostgreSQL transaction")

    def begin_write(self):
        owns_transaction = not self.in_transaction
        try:
            self.pg.execute(_begin_write_statement(self.schema), prepare=False)
        except BaseException:
            # A lock timeout aborts the transaction before the caller's rollback guard starts.
            # Preserve the original failure and leave any outer transaction to its owner.
            if owns_transaction:
                with suppress(Exception):
                    if self.in_transaction:
                        self.rollback()
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.in_transaction:
            self.rollback() if exc_type else self.commit()

    def cursor(self):
        return Cursor(self)

    def commit(self):
        self.pg.execute("COMMIT")

    def rollback(self):
        self.pg.execute("ROLLBACK")

    def close(self):
        if self.pg is None:
            return
        pg, self.pg = self.pg, None
        if self._pool is None:
            pg.close()
        else:
            session, self.session = self.session, None
            self._pool.release(session)

    def execute(self, sql, args=()):
        return self.cursor().execute(sql,args)

    def executemany(self, sql, rows):
        return self.cursor().executemany(sql,rows)
