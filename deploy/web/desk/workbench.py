"""Cross-desk workbench counts for the two authenticated operations views."""

from .protocol import WORKBENCH_WINDOW
from .submissions import SubmissionsMixin


def _shared_core(desks):
    core = None
    for slug, desk in desks.items():
        current = getattr(desk, "three_db_lifecycle", None)
        if (current is None or getattr(desk, "slug", None) != slug
                or getattr(desk.online_workers, "__func__", None) is not SubmissionsMixin.online_workers):
            return None
        if core is None:
            core = current
        elif core.core_path != current.core_path or core._workspace != current._workspace:
            return None
    return core


def online_counts(desks, now):
    """Return distinct (handle, instance) and handle counts across mounted desks."""
    desks = dict(desks)
    core = _shared_core(desks)
    if core is None:
        pairs = {(h, i) for desk in desks.values() for h, i in desk.online_workers(now)}
        return len(pairs), len({h for h, _ in pairs})

    # Use one validated read transaction, not one scoped connection per desk.
    # A token hash is unique only within its desk. Keep both sides of the join
    # scoped, and de-duplicate the resulting pairs globally like online_workers.
    marks = ",".join("?" for _ in desks)
    with core._db(core.core_path) as db:
        instances, handles, mounted = db.execute(f"""
            WITH mounted AS (SELECT slug FROM desks WHERE slug IN ({marks})),
            active AS (
                SELECT DISTINCT lower(l.handle) AS handle, s.instance
                FROM workbench_sessions s JOIN mounted m ON m.slug=s.desk
                JOIN goldbach_leases l ON l.desk=s.desk AND l.token_hash=s.token_hash
                WHERE s.last_seen>? AND l.expires_at>? AND l.submitted_at IS NULL
                  AND l.finished_at IS NULL AND l.released_at IS NULL
            )
            SELECT COUNT(*), COUNT(DISTINCT handle), (SELECT COUNT(*) FROM mounted) FROM active
        """, (*desks, now - WORKBENCH_WINDOW, now)).fetchone()
    if mounted != len(desks):
        raise ValueError("Unknown desk")
    return instances, handles
