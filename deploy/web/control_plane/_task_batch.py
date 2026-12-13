"""Collect candidate keys for a task publish or draft completion transaction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import policy


@dataclass(slots=True)
class Candidate:
    task_id: str
    module: str
    path: str
    statement: str
    digest: str
    imports: list[str]
    location_error: str = ""

    @classmethod
    def prepare(cls, desk: str, raw: dict[str, Any]) -> Candidate:
        # Report validation errors later in input order, including collisions
        # against the database which must take priority over later rows.
        tid = str(raw.get("id", "")).strip()
        module = path = error = ""
        if len(tid) <= 80 and policy.TASK_ID_RE.fullmatch(tid):
            try:
                module, path = policy.proof_location(desk, tid)
            except ValueError as exc:
                error = str(exc)
        stmt = policy.normalize_statement(str(raw.get("statement", "")))
        digest = policy.sha256_text(stmt) if len(stmt) <= policy.MAX_STATEMENT_CHARS else ""
        imports = [str(m).strip() for m in (raw.get("imports") or []) if str(m).strip()]
        return cls(tid, module, path, stmt, digest, imports, error)


def possible_conflicts(db, candidates: list[Candidate]):
    """Return possible duplicates across all desks. Caller confirms with casefold().

    New module and file names are ASCII. SQLite NOCASE and PostgreSQL's C
    collation handle those names. Include non-ASCII legacy paths for Python
    comparison as well, e.g. a sharp S may casefold to two ASCII characters.
    """
    if hasattr(db, "pg"):
        module, path = 'lower(module COLLATE "C")', 'lower(file COLLATE "C")'
        legacy = "octet_length(module) <> length(module) OR octet_length(file) <> length(file)"
    else:
        module, path = "module COLLATE NOCASE", "file COLLATE NOCASE"
        legacy = "length(CAST(module AS BLOB)) <> length(module) OR length(CAST(file AS BLOB)) <> length(file)"
    marks = ",".join("?" for _ in candidates)
    # Batch size is bounded at 64 and all values are bound parameters.
    # Invalid IDs may contain NUL, which PostgreSQL text cannot represent.
    params = ([c.task_id if c.module or c.location_error else None for c in candidates] + [c.digest for c in candidates]
              + [c.module.casefold() for c in candidates] + [c.path.casefold() for c in candidates])
    return db.execute(f"""
        SELECT id, module, file, statement_sha256 FROM tasks
        WHERE id IN ({marks}) OR statement_sha256 IN ({marks})
           OR {module} IN ({marks}) OR {path} IN ({marks}) OR {legacy}
    """, params)
