"""An append-only audit log in which every record commits to the one before it.

The chain makes edits, deletions, insertions and reordering detectable. Two things it cannot do
alone: notice that the newest records were cut off, and stop someone who can write the file from
recomputing the whole chain. Compare against a head stored elsewhere for the first, and set a key
for the second.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


class AuditError(Exception):
    """The log is damaged, or a record could not be written."""


@dataclass(frozen=True, slots=True)
class Head:
    seq: int
    hash: str


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _seal(record: Mapping[str, Any], key: bytes | None) -> str:
    body = _canonical(record)
    return hmac.new(key, body, hashlib.sha256).hexdigest() if key else hashlib.sha256(body).hexdigest()


def verify(path: Path, key: bytes | None = None, expect: Head | None = None) -> Head:
    """Check the whole chain and return its head, or raise AuditError naming the first bad record."""
    head = Head(0, GENESIS)
    expected_found = expect is None or expect == head
    data = path.read_bytes()
    if data and not data.endswith(b"\n"):
        raise AuditError("the last record is incomplete")
    for number, line in enumerate(data.split(b"\n")[:-1], start=1):
        try:
            record = json.loads(line)
            claimed = record.pop("hash")
            intact = (
                record["seq"] == number
                and record["prev"] == head.hash
                and hmac.compare_digest(claimed, _seal(record, key))
                # Two spellings of one JSON value would hash the same, so insist on the canonical one.
                and line == _canonical({**record, "hash": claimed})
            )
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise AuditError(f"record {number} is not a valid entry") from exc
        if not intact:
            raise AuditError(f"record {number} does not match the chain")
        head = Head(number, claimed)
        expected_found = expected_found or head == expect
    if not expected_found:
        raise AuditError("the expected head is not in this log: records were removed or rewritten")
    return head


class AuditLog:
    """Writer for one log file. Each proxy process starts its own, so two can never interleave."""

    def __init__(self, path: Path, key: bytes | None = None) -> None:
        self.path = path
        self._key = key
        self._broken = False
        self.head = Head(0, GENESIS)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("xb")

    def append(self, entry: Mapping[str, Any]) -> Head:
        """Write a record and flush it to disk. The caller must not act if this raises."""
        if self._broken:
            raise AuditError("an earlier audit write failed, so the log is closed to new records")
        record = {**entry, "seq": self.head.seq + 1, "prev": self.head.hash}
        seal = _seal(record, self._key)
        try:
            self._file.write(_canonical({**record, "hash": seal}) + b"\n")
            self._file.flush()
            os.fsync(self._file.fileno())
        except (OSError, ValueError) as exc:
            # The record may be half written. Appending after it would hide where the damage began.
            self._broken = True
            raise AuditError("could not write the audit record") from exc
        self.head = Head(record["seq"], seal)
        return self.head

    def close(self) -> None:
        self._file.close()


def new_log(directory: Path, key: bytes | None = None) -> AuditLog:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    return AuditLog(directory / f"{stamp}-{os.getpid()}-{secrets.token_hex(3)}.audit.jsonl", key)
