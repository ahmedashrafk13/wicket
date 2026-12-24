from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

from wicket.audit import AuditLog
from wicket_lab.bench.model import World
from wicket_lab.bench.world import new_world

# Timing checks say more about the machine than about the code.
settings.register_profile("wicket", deadline=None, suppress_health_check=[HealthCheck.too_slow])
settings.load_profile("wicket")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def world() -> Iterator[World]:
    world = new_world(filler=0)
    yield world
    world.store.close()


@pytest.fixture
def audit(tmp_path: Path) -> Iterator[AuditLog]:
    log = AuditLog(tmp_path / "test.audit.jsonl")
    yield log
    log.close()
