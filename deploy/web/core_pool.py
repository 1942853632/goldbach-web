"""Bound short-lived PostgreSQL sessions across all desks and access modes."""
from dataclasses import dataclass
import sqlite3
from threading import Condition, Thread
from time import monotonic


class NoSpareSession(Exception):
    """A short read must use its original connection instead of waiting for a slot."""


@dataclass
class Session:
    key: tuple
    pg: object
    created: float
    idle_since: float = 0
    projection: tuple | None = None


class SessionPool:
    def __init__(self, size, wait, idle, lifetime):
        self.size, self.wait = size, wait
        self.idle, self.lifetime = idle, lifetime
        self._condition = Condition()
        self._free = []
        self._busy = 0  # Includes reservations while opening sockets outside the lock.
        self._closed = False
        self._reaper = None
        self._stats = dict(opened=0, reused=0, discarded=0, timeouts=0, wait_ms=0)

    def stats(self):
        with self._condition:
            return dict(self._stats, busy=self._busy, idle=len(self._free), limit=self.size)

    def _expires(self, session):
        return min(session.idle_since + self.idle, session.created + self.lifetime)

    def _expire(self):
        with self._condition:
            while not self._closed and (self._free or self._busy):
                if not self._free:
                    self._condition.wait()
                    continue
                oldest = min(self._free, key=self._expires)
                remaining = self._expires(oldest) - monotonic()
                if remaining > 0:
                    self._condition.wait(remaining)
                else:
                    self._free.remove(oldest)
                    oldest.pg.close()
            self._reaper = None

    def checkout(self, key, create, check, *, spare_only=False):
        start = monotonic()
        with self._condition:
            # Keep one slot for ordinary work. Test and reserve under the same lock.
            if spare_only and not self._closed and self._busy + 1 >= self.size:
                raise NoSpareSession
            if not self._condition.wait_for(lambda: self._closed or self._busy < self.size, self.wait):
                self._stats["timeouts"] += 1
                raise sqlite3.OperationalError("PostgreSQL pool checkout timed out")
            if self._closed:
                raise sqlite3.OperationalError("PostgreSQL pool is closed")
            now = monotonic()
            self._stats["wait_ms"] += round((now - start) * 1000, 2)
            session = next((s for s in reversed(self._free) if s.key == key), None)
            if session is not None:
                self._free.remove(session)
                if self._expires(session) <= now:
                    session.pg.close()
                    session = None
            elif len(self._free) + self._busy >= self.size:
                # A different workspace, role or credential cannot consume this slot indefinitely.
                self._free.pop(0).pg.close()
            self._busy += 1
        try:
            if session is not None and not check(session.pg):
                session.pg.close()
                session = None
            reused = session is not None
            if not reused:
                session = Session(key, create(), monotonic())
            with self._condition:
                if self._closed:
                    raise sqlite3.OperationalError("PostgreSQL pool is closed")
                self._stats["reused" if reused else "opened"] += 1
            return session
        except BaseException:
            if session is not None:
                session.pg.close()
            with self._condition:
                self._busy -= 1
                self._condition.notify_all()
            raise

    def release(self, session):
        from psycopg import Error
        from psycopg.pq import TransactionStatus
        pg = session.pg
        clean = False
        try:
            if not pg.closed and pg.autocommit:
                if pg.info.transaction_status in (TransactionStatus.INTRANS, TransactionStatus.INERROR):
                    pg.execute("ROLLBACK")
                if pg.info.transaction_status == TransactionStatus.IDLE:
                    # Reset session GUCs (including desk and search_path), locks, temp
                    # objects and role to the startup options before another checkout.
                    pg.execute("DISCARD ALL")
                    clean = pg.info.transaction_status == TransactionStatus.IDLE
        except Error:
            # Never retry a caller's transaction or mask its outcome on cleanup.
            pass
        finally:
            with self._condition:
                self._busy -= 1
                session.idle_since = monotonic()
                if clean and not self._closed and self._expires(session) > session.idle_since:
                    self._free.append(session)
                    if self._reaper is None:
                        self._reaper = Thread(target=self._expire, name="core-pg-idle", daemon=True)
                        self._reaper.start()
                else:
                    self._stats["discarded"] += 1
                    pg.close()
                self._condition.notify_all()

    def close(self):
        with self._condition:
            self._closed = True
            while self._free:
                self._free.pop().pg.close()
            self._condition.notify_all()
