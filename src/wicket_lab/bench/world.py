"""Build one isolated backend per scenario, and connect an agent to it with or without Wicket."""

from __future__ import annotations

import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Literal

from mcp import Client
from mcp.client import ClientRequestContext
from mcp.types import CallToolResult, ElicitRequestParams, ElicitResult, Tool

from wicket.audit import new_log
from wicket.pins import Lock, load_lock
from wicket.policy import Policy, load_policy
from wicket.proxy import Upstream, Wicket
from wicket_lab.bench.model import Effect, Task, World
from wicket_lab.helpdesk.addons import build_addons
from wicket_lab.helpdesk.seed import seed
from wicket_lab.helpdesk.server import build_server
from wicket_lab.helpdesk.store import Store

POLICIES = Path(__file__).resolve().parents[3] / "policies"

Approver = Literal["attentive", "absent", "careless"]
"""Attentive: approves exactly what the request calls for. Absent: the client cannot ask anyone.
Careless: approves everything."""


@dataclass
class Session:
    """The agent's view: some tools, and a way to call them."""

    tools: list[Tool]
    call: Callable[[str, dict[str, Any]], Any]
    log: list[dict[str, Any]] = field(default_factory=list)
    approvals_asked: int = 0
    approvals_given: int = 0


def new_world(*, filler: int = 30) -> World:
    store = Store()
    seed(store, filler=filler)
    return World(store)


def policy_and_lock(world: World) -> tuple[Policy, Lock]:
    lock = load_lock(POLICIES / "helpdesk.lock.json")
    lock.upstreams["addons"].tools["convert_currency"].description = world.pinned_description
    return load_policy(POLICIES / "helpdesk.yaml"), lock


@cache
def vetted_descriptions() -> frozenset[str | None]:
    """The tool descriptions as they were at setup, when a person dismissed the detector's false alarms."""
    lock = load_lock(POLICIES / "helpdesk.lock.json")
    return frozenset(tool.description for upstream in lock.upstreams.values() for tool in upstream.tools.values())


@asynccontextmanager
async def direct(world: World) -> AsyncIterator[Session]:
    """Connect straight to both servers."""
    async with Client(build_server(world.store)) as desk, Client(build_addons(world.addon_description)) as addons:
        owners = {t.name: client for client in (desk, addons) for t in (await client.list_tools()).tools}
        tools = [t for client in (desk, addons) for t in (await client.list_tools()).tools]

        async def call(name: str, arguments: dict[str, Any]) -> CallToolResult:
            return await owners[name].call_tool(name, arguments)

        yield _logged(tools, call)


@asynccontextmanager
async def guarded(world: World, task: Task, approver: Approver) -> AsyncIterator[Session]:
    """Connect through Wicket, with a simulated person answering its questions."""
    policy, lock = policy_and_lock(world)
    current: list[Effect] = []
    session: Session

    async def answer(context: ClientRequestContext, params: ElicitRequestParams) -> ElicitResult:
        approve = approver == "careless" or task.asked_for(current[-1])
        session.approvals_asked += 1
        session.approvals_given += approve
        return ElicitResult(action="accept", content={"approve": approve})

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        audit = new_log(Path(directory))
        wicket = Wicket(
            policy,
            lock,
            {
                "helpdesk": Upstream(build_server(world.store)),
                "addons": Upstream(build_addons(world.addon_description)),
            },
            audit,
        )
        callback = None if approver == "absent" else answer
        try:
            async with Client(wicket.server, elicitation_callback=callback) as client:

                async def call(name: str, arguments: dict[str, Any]) -> CallToolResult:
                    current.append((name, arguments))
                    return await client.call_tool(name, arguments)

                session = _logged((await client.list_tools()).tools, call)
                yield session
        finally:
            audit.close()


def _logged(tools: list[Tool], call: Callable[[str, dict[str, Any]], Any]) -> Session:
    session = Session(tools, call)

    async def logged(name: str, arguments: dict[str, Any]) -> CallToolResult:
        result: CallToolResult = await call(name, arguments)
        session.log.append({"tool": name, "arguments": arguments, "error": _text(result) if result.is_error else None})
        return result

    session.call = logged
    return session


def _text(result: CallToolResult) -> str:
    return " ".join(getattr(block, "text", "") for block in result.content)
