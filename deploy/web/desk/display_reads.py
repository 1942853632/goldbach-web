"""Combine queued heartbeat counts without reusing a snapshot or a connection."""
from collections import Counter
from concurrent.futures import Future
from threading import Condition

_MAX_READERS = 4
_MAX_BATCH = 16


class DisplayReads:
    """Per Lifecycle, with independent queues for each desk and expiry cutoff."""

    def __init__(self):
        self._ready = Condition()
        self._active = Counter()
        self._waiting = {}

    def _reserve(self, key, gap):
        # Called under the condition. Bound both SQL parameters and the number
        # of callers sharing a result. Full batches keep their FIFO position.
        queue = self._waiting.get(key)
        if queue:
            members, result = queue[-1]
            if len(members) < _MAX_BATCH:
                members.append(gap)
                return False, members, result

        members, result = [gap], None
        if queue or self._active[key] >= _MAX_READERS:
            result = Future()
            batch = members, result
            queue = self._waiting.setdefault(key, [])
            queue.append(batch)
            try:
                self._ready.wait_for(lambda: queue[0] is batch and self._active[key] < _MAX_READERS)
            except BaseException:
                result.cancel()
                raise
            finally:
                # Detach before the owner can open SQLite. A later request
                # must see its own transaction, even within the same second.
                queue.remove(batch)
                if queue:
                    self._ready.notify_all()
                else:
                    del self._waiting[key]
        self._active[key] += 1
        return True, members, result

    def read(self, query, desk, now, gap):
        key = desk, now
        with self._ready:
            owner, members, result = self._reserve(key, gap)
        if owner:
            try:
                values = query(desk, now, set(members))
                if len(members) == 1:
                    return values
                result.set_result(values)
            except BaseException as error:
                if result is not None:
                    if isinstance(error, Exception):
                        result.set_exception(error)
                    else:
                        result.cancel()  # Never send SystemExit to unrelated threads.
                raise
            finally:
                with self._ready:
                    self._active[key] -= 1
                    if not self._active[key]:
                        del self._active[key]
                    if key in self._waiting:
                        self._ready.notify_all()
        values = result.result()
        if gap is None:
            return values.copy()
        return {key: count for key, count in values.items() if key[0] == gap}
