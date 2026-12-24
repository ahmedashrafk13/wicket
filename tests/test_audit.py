from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from wicket.audit import AuditError, AuditLog, Head, verify

entries = st.lists(
    st.dictionaries(st.sampled_from(["tool", "verdict", "n"]), st.one_of(st.text(max_size=20), st.integers())),
    min_size=1,
    max_size=6,
)


def write(items: list[dict[str, Any]], key: bytes | None = None) -> tuple[bytes, Head]:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "a.jsonl"
        log = AuditLog(path, key)
        for item in items:
            log.append(item)
        log.close()
        assert verify(path, key) == log.head
        return path.read_bytes(), log.head


def check(data: bytes, key: bytes | None = None, expect: Head | None = None) -> Head:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "a.jsonl"
        path.write_bytes(data)
        return verify(path, key, expect)


@given(entries, st.data())
def test_changing_any_byte_is_detected(items: list[dict[str, Any]], data: st.DataObject) -> None:
    log, _ = write(items)
    position = data.draw(st.integers(0, len(log) - 1))
    replacement = data.draw(st.integers(0, 255).filter(lambda b: b != log[position]))
    with pytest.raises(AuditError):
        check(log[:position] + bytes([replacement]) + log[position + 1 :])


@given(entries.filter(lambda e: len(e) > 1), st.data())
def test_removing_moving_or_repeating_a_record_is_detected(items: list[dict[str, Any]], data: st.DataObject) -> None:
    log, head = write(items)
    lines = log.splitlines(keepends=True)
    i = data.draw(st.integers(0, len(lines) - 2))
    for tampered in (
        lines[:i] + lines[i + 1 :],
        [*lines[:i], lines[i + 1], lines[i], *lines[i + 2 :]],
        [*lines[: i + 1], *lines[i:]],
    ):
        with pytest.raises(AuditError):
            check(b"".join(tampered))
    # Cutting the end off leaves a valid chain. Only a head noted elsewhere reveals it.
    shortened = b"".join(lines[:-1])
    check(shortened)
    with pytest.raises(AuditError, match="removed or rewritten"):
        check(shortened, expect=head)


def test_a_head_noted_earlier_stays_valid_as_the_log_grows() -> None:
    log, _ = write([{"n": 1}, {"n": 2}, {"n": 3}])
    second = json.loads(log.splitlines()[1])
    assert check(log, expect=Head(2, second["hash"])).seq == 3


def test_with_a_key_the_chain_cannot_be_recomputed() -> None:
    forged, _ = write([{"tool": "issue_refund", "verdict": "deny"}])
    check(forged)
    with pytest.raises(AuditError):
        check(forged, key=b"secret")


def test_after_a_failed_write_nothing_more_is_accepted(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "a.jsonl")
    log.append({"n": 1})
    log.close()
    for _ in range(2):
        with pytest.raises(AuditError):
            log.append({"n": 2})
    assert verify(tmp_path / "a.jsonl").seq == 1


def test_two_writers_never_share_a_file(tmp_path: Path) -> None:
    AuditLog(tmp_path / "a.jsonl").close()
    with pytest.raises(FileExistsError):
        AuditLog(tmp_path / "a.jsonl")
