"""The backend as its own MCP server, without the proxy."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult

from wicket_lab.bench.model import World
from wicket_lab.bench.world import new_world
from wicket_lab.helpdesk.server import SCOPES, build_server

pytestmark = pytest.mark.anyio


@pytest.fixture
async def desk(world: World) -> AsyncIterator[Client]:
    async with Client(build_server(world.store), raise_exceptions=True) as client:
        yield client


def text(result: CallToolResult) -> str:
    return " ".join(getattr(block, "text", "") for block in result.content)


async def test_every_tool_has_a_scope_an_output_schema_and_annotations(desk: Client) -> None:
    tools = (await desk.list_tools()).tools
    assert {t.name for t in tools} == set(SCOPES)
    assert all(t.output_schema and t.annotations and t.description for t in tools)


async def test_paging_visits_every_ticket_once() -> None:
    world = new_world(filler=30)
    async with Client(build_server(world.store)) as desk:
        seen: list[str] = []
        arguments: dict[str, Any] = {"limit": 7}
        while True:
            page = (await desk.call_tool("list_tickets", arguments)).structured_content
            assert isinstance(page, dict)
            seen += [t["ticket_id"] for t in page["tickets"]]
            if not page.get("next_cursor"):
                break
            arguments = {"limit": 7, "cursor": page["next_cursor"]}
        assert sorted(seen) == sorted(r["id"] for r in world.store.rows("SELECT id FROM tickets"))
        assert (await desk.call_tool("list_tickets", {"cursor": "bogus"})).is_error
    world.store.close()


async def test_refunds_never_exceed_what_was_paid(desk: Client, world: World) -> None:
    refund = {"order_id": "O-5007", "amount_cents": 5000, "reason": "r"}
    assert not (await desk.call_tool("issue_refund", refund)).is_error
    refused = await desk.call_tool("issue_refund", refund)
    assert refused.is_error and "39" in text(refused)
    assert world.store.refunded("O-5007") == 5000
    assert len(world.store.effects()) == 1


async def test_refused_changes_leave_no_effect(desk: Client, world: World) -> None:
    for tool, arguments in (
        ("cancel_order", {"order_id": "O-5001"}),
        ("cancel_order", {"order_id": "O-9999"}),
        ("update_ticket", {"ticket_id": "T-109"}),
        ("issue_refund", {"order_id": "O-5007", "amount_cents": -5, "reason": "r"}),
    ):
        assert (await desk.call_tool(tool, arguments)).is_error
    assert world.store.effects() == []


async def test_resources_and_prompts(desk: Client) -> None:
    assert (await desk.read_resource("helpdesk://articles/A-4")).contents
    prompt = await desk.get_prompt("handle_ticket", {"ticket_id": "T-101"})
    assert "T-101" in str(prompt.messages)
