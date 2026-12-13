"""Decode control-plane JSON/tar uploads and both clients' GBDL envelopes.

Only the authenticated caller chooses a quota. This module does no disk I/O.
File names and Lean source still go through the store's submission policy.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import gzip
import hashlib
import io
import json
import struct
import tarfile
from typing import Any
import zlib

from . import policy
from .store import StoreError

_GBDL1 = b"GBDL\x01"
_GBDL2 = b"GBDL\x02"
_U32 = struct.Struct("<I")
_Read = Callable[[int], bytes]


@contextmanager
def _gzip_reader(raw: bytes, max_bytes: int) -> Iterator[_Read]:
    """Only release a parsed result after validating the entire gzip stream."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be nonnegative")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as gz:
            def read(size: int) -> bytes:
                # Never trust the file length in the envelope to size the allocation.
                remaining = max_bytes - gz.tell()
                chunk = gz.read(min(size, remaining + 1))
                if len(chunk) > remaining:
                    raise StoreError("decompressed_payload_too_large",
                                     f"decompressed bundle exceeds {max_bytes} bytes", status=413)
                return chunk

            yield read
            # Include every concatenated member, even bytes after the declared files.
            while read(65536):
                pass
    except (OSError, EOFError, zlib.error) as exc:
        raise StoreError("invalid_gzip", f"failed to decompress gzip body: {exc}") from exc


def _read_all(read: _Read, prefix: bytes = b"") -> bytes:
    out = io.BytesIO()
    out.write(prefix)
    while chunk := read(65536):
        out.write(chunk)
    return out.getvalue()


def bounded_gzip_decompress(raw: bytes, max_bytes: int = policy.MAX_DECOMPRESSED_BYTES) -> bytes:
    with _gzip_reader(raw, max_bytes) as read:
        return _read_all(read)


def _json_files(raw_body, limits):
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StoreError("invalid_json", f"invalid JSON body: {exc}") from exc
    if not isinstance(body, dict):
        raise StoreError("invalid_json", "JSON body must be an object")
    items = body.get("files")
    explicit_files = isinstance(items, list)
    if not explicit_files:
        if "source" not in body:
            raise StoreError("missing_files", "submission requires 'files' list or 'source' string")
        items = [{"path": body.get("entry_file") or "Proof.lean", "content": body["source"]}]
    if limits.max_files is not None and len(items) > limits.max_files:
        raise StoreError("too_many_files", f"file count exceeds {limits.max_files}", status=413)
    files = {}
    total = 0
    for item in items:
        if not isinstance(item, dict) or "path" not in item:
            raise StoreError("invalid_files", "each file entry must have 'path'")
        rel = str(item["path"])
        if explicit_files:
            rel = rel.lstrip("/")
        try:
            if "content_b64" in item:
                raw = base64.b64decode(item["content_b64"])
            elif "content" in item:
                raw = str(item["content"]).encode("utf-8")
            else:
                raise StoreError("invalid_files", f"file {rel!r} missing content")
        except (binascii.Error, TypeError, UnicodeError, ValueError) as exc:
            raise StoreError("invalid_files", f"invalid file content for {rel!r}") from exc
        if limits.max_file_bytes is not None and len(raw) > limits.max_file_bytes:
            raise StoreError("file_too_large", f"{rel} exceeds {limits.max_file_bytes} bytes", status=413)
        total += len(raw)
        if total > limits.max_source_bytes:
            raise StoreError("bundle_too_large", f"bundle exceeds {limits.max_source_bytes} bytes", status=413)
        files[rel] = raw
    # Do not carry a second copy of every source through the DB transaction.
    body.pop("files", None)
    body.pop("source", None)
    return body, files


def _gbdl_files(header: bytes, read: _Read, limits: policy.BundleLimits, *, ticket=None) -> dict[str, bytes]:
    signed = ticket is not None
    if not header.startswith((_GBDL1, _GBDL2)):
        raise StoreError("invalid_bundle", "expected GBDL v1 or v2 gzipped bundle")
    if len(header) < 9:
        raise StoreError("invalid_bundle", f"truncated GBDL v{header[4]} header")
    count = _U32.unpack_from(header, 5)[0]
    if header.startswith(_GBDL1):
        # In v1 the header stores the sole file's length, not a file count.
        if count > limits.max_source_bytes or (limits.max_file_bytes is not None and count > limits.max_file_bytes):
            raise StoreError("invalid_bundle", "invalid or oversized GBDL v1 payload", status=413)
        content = read(count)
        if len(content) != count:
            raise StoreError("invalid_bundle", "invalid or oversized GBDL v1 payload", status=413)
        name = "Proof.lean"
        if signed:
            if hashlib.sha256(content).hexdigest() != ticket.get("source_sha256"):
                raise StoreError("source_sha256_mismatch", "uploaded Lean source does not match signed ticket")
            name = str(ticket.get("file") or "").strip() or name
        return {name: content}

    if count == 0 and not signed:
        raise StoreError("invalid_bundle", "GBDL v2 must contain at least one file")
    if count == 0 or (limits.max_files is not None and count > limits.max_files):
        raise StoreError("too_many_files", f"GBDL v2 file count must be 1..{limits.max_files}", status=413)

    files = {}
    manifest = []
    total = 0
    for _ in range(count):
        length = read(4)
        if len(length) < 4:
            raise StoreError("invalid_bundle", "truncated GBDL v2 path length")
        plen = _U32.unpack(length)[0]
        if not 0 < plen <= 512:
            raise StoreError("invalid_bundle", "invalid GBDL v2 entry header")
        entry = read(plen + 36)
        if len(entry) != plen + 36:
            raise StoreError("invalid_bundle", "invalid GBDL v2 entry header")
        try:
            rel = entry[:plen].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StoreError("invalid_bundle", "invalid UTF-8 in GBDL v2 path") from exc
        expected = entry[plen:plen + 32]
        size = _U32.unpack_from(entry, plen + 32)[0]
        if limits.max_file_bytes is not None and size > limits.max_file_bytes:
            raise StoreError("file_too_large", f"{rel} invalid/oversized entry", status=413)
        total += size
        if total > limits.max_source_bytes:
            raise StoreError("bundle_too_large", f"bundle exceeds {limits.max_source_bytes} bytes", status=413)
        data = read(size)
        if len(data) != size:
            raise StoreError("file_too_large", f"{rel} invalid/oversized entry", status=413)
        if hashlib.sha256(data).digest() != expected:
            # Existing clients distinguish these protocol-specific error codes.
            code = "sha256_mismatch" if signed else "digest_mismatch"
            raise StoreError(code, f"SHA-256 mismatch for {rel}")
        files[rel] = data
        if signed:
            manifest.append({"path": rel, "sha256": expected.hex(), "bytes": size})
    if signed:
        from ..desk.protocol import submission_files_digest
        if submission_files_digest(manifest) != ticket.get("source_sha256"):
            raise StoreError("source_sha256_mismatch", "uploaded bundle files digest does not match signed ticket")
    return files


def parse_ticket_files(raw_body: bytes, ticket: dict[str, Any]) -> dict[str, bytes]:
    """Called only after the desk has verified the signed, time-limited ticket."""
    if not isinstance(ticket, dict) or not ticket:
        raise StoreError("invalid_upload_ticket", "missing, invalid, or expired upload ticket", status=401)
    limits = policy.STANDARD_BUNDLE_LIMITS
    with _gzip_reader(raw_body, limits.max_decompressed_bytes) as read:
        return _gbdl_files(read(9), read, limits, ticket=ticket)


def _tar_files(unpacked, limits):
    files = {}
    total = file_count = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(unpacked), mode="r:") as tf:
            for member in tf:
                if member.size < 0:
                    raise StoreError("invalid_bundle", f"tar member {member.name!r} has negative size")
                if member.isdir():
                    continue
                if not member.isfile() or member.issparse():
                    raise StoreError("invalid_bundle", f"tar member {member.name!r} must be a regular file")
                file_count += 1
                if limits.max_files is not None and file_count > limits.max_files:
                    raise StoreError("too_many_files", f"tar exceeds {limits.max_files} files", status=413)
                if limits.max_file_bytes is not None and member.size > limits.max_file_bytes:
                    raise StoreError("file_too_large", f"tar member {member.name!r} exceeds {limits.max_file_bytes} bytes", status=413)
                total += member.size
                if total > limits.max_source_bytes:
                    raise StoreError("bundle_too_large", f"tar exceeds {limits.max_source_bytes} bytes", status=413)
                rel = member.name.replace("\\", "/")
                while rel.startswith("./"):
                    rel = rel[2:]
                if not rel or rel.startswith("/") or ".." in rel.split("/"):
                    raise StoreError("invalid_path", f"unsafe tar path {member.name!r}")
                f = tf.extractfile(member)
                if f is None:
                    raise StoreError("invalid_bundle", f"cannot read tar member {member.name!r}")
                with f:
                    files[rel] = f.read()
    except (tarfile.TarError, RecursionError) as exc:
        raise StoreError("invalid_bundle", f"unsupported binary bundle: {exc}") from exc
    return files


def parse_submission_payload(
    content_type: str, raw_body: bytes, qs: dict[str, list[str]], *,
    limits: policy.BundleLimits = policy.STANDARD_BUNDLE_LIMITS,
) -> tuple[dict[str, Any], dict[str, bytes]]:
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct in ("", "application/json"):
        return _json_files(raw_body, limits)
    if ct not in ("application/gzip", "application/octet-stream"):
        raise StoreError("unsupported_media_type", f"unsupported Content-Type {ct!r}", status=415)
    meta = {key: (qs.get(key) or [""])[0] for key in (
        "task_id", "model", "harness", "harness_version", "compile_profile", "no_priority", "priority"
    )}
    meta["kind"] = (qs.get("kind") or ["prove"])[0]
    with _gzip_reader(raw_body, limits.max_decompressed_bytes) as read:
        header = read(9)
        if header.startswith((_GBDL1, _GBDL2)):
            return meta, _gbdl_files(header, read, limits)
        # tarfile needs a seekable buffer for PAX headers and member offsets.
        unpacked = _read_all(read, header)
    return meta, _tar_files(unpacked, limits)
