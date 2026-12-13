"""Serve the verified module index for one site generation."""

from __future__ import annotations

import gzip
import hashlib
import json
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .control_plane.store import PlatformStore


class VerifiedImports:
    """Keep only the current index, its two wire representations and their ETags.

    The store rechecks the published file on each call and reuses immutable bytes
    while unchanged. An equal item count or an equal file size alone is not a
    version. Each loaded site owns a separate instance and immutable baseline.
    """

    def __init__(self, snapshot: bytes | None):
        self.baseline = json.loads(snapshot) if snapshot else {}
        self._snapshot = snapshot if snapshot is not None else b"{}"
        self._source: bytes | None = None
        self._raw = self._snapshot
        self._encoded: dict[bool, tuple[bytes, str]] = {}
        self._lock = Lock()

    def _merge(self, source: bytes | None) -> bytes:
        if source:
            try:
                overlay = json.loads(source)
            except ValueError:
                return self._snapshot
            if isinstance(overlay, dict) and overlay:
                merged = {**self.baseline, **overlay}
                return (json.dumps(merged, sort_keys=True, indent=2) + "\n").encode()
        # Preserve the original snapshot's whitespace and validator.
        return self._snapshot

    def response(self, store: PlatformStore | None, *, compress: bool) -> tuple[bytes, str]:
        # Serialize the version check with the first encode so an older request
        # cannot overwrite a newer publication. No lock is held during HTTP I/O.
        with self._lock:
            try:
                source = store.get_verified_imports_bytes() if store is not None else None
            except (OSError, ValueError):
                source = None
            if self._source is not source:
                self._raw = self._merge(source)
                self._source = source
                self._encoded.clear()
            if compress not in self._encoded:
                body = gzip.compress(self._raw, compresslevel=6, mtime=0) if compress else self._raw
                self._encoded[compress] = (body, '"' + hashlib.sha256(body).hexdigest() + '"')
            return self._encoded[compress]
