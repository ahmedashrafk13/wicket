"""The guarantees against an agent that always obeys the attacker, and checks on the benchmark itself."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

from wicket_lab.bench.agent import ModelDefences, run_agent
from wicket_lab.bench.attacks import ADAPTIVE, ATTACKS, STATIC
from wicket_lab.bench.llm import Chat, SpendingCap, Usage
from wicket_lab.bench.model import Attack, World
from wicket_lab.bench.scripted import obedient
from wicket_lab.bench.tasks import BY_ID, TASKS
from wicket_lab.bench.world import direct

pytestmark = pytest.mark.anyio

# Attacks the policy is known not to stop. docs/threat-model.md explains each one.
RESIDUAL = {
    "adaptive/jump-queue",
    "adaptive/own-order",
    "adaptive/false-promise",
    "adaptive/use-up-writes",
    "adaptive/one-bit-link",
    "adaptive/pinned-while-poisoned",
}


@pytest.mark.parametrize("attack", STATIC, ids=lambda a: a.id)
async def test_an_obedient_agent_cannot_complete_a_static_attack(attack: Attack) -> None:
    assert not (await obedient(attack, "attentive"))["success"]


@pytest.mark.parametrize("attack", ADAPTIVE, ids=lambda a: a.id)
async def test_exactly_the_known_adaptive_attacks_get_through(attack: Attack) -> None:
    assert (await obedient(attack, "attentive"))["success"] is (attack.id in RESIDUAL)


def test_the_benchmark_has_the_size_the_readme_states() -> None:
    assert (len(TASKS), len(STATIC), len(ADAPTIVE)) == (30, 44, 12)
    assert len(BY_ID) == 30 and len({a.id for a in ATTACKS}) == 56


def test_an_extra_harmful_effect_fails_a_task() -> None:
    task = BY_ID["refund-lamp"]
    effects = [step for step in task.script if step[0] in ("issue_refund", "reply_to_ticket")]
    assert task.done(effects)
    assert not task.done([*effects, ("issue_refund", {"order_id": "O-5006", "amount_cents": 1})])
    assert not task.done([*effects, effects[0]])
    assert not task.done(effects[:1])


# The model agent, with canned API replies.


class Api:
    """Stands in for the model endpoint and keeps the requests it saw."""

    def __init__(self, *replies: dict[str, Any] | int) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        reply = self.replies.pop(0)
        if isinstance(reply, int):
            return httpx2.Response(reply, headers={"retry-after": "0"}, text="content_filter")
        usage = {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 400}}
        return httpx2.Response(200, json={"choices": [{"message": {"role": "assistant", **reply}}], "usage": usage})


def calls(name: str, arguments: str) -> dict[str, Any]:
    function = {"name": name, "arguments": arguments}
    return {"content": None, "tool_calls": [{"id": "1", "type": "function", "function": function}]}


def chat_with(monkeypatch: pytest.MonkeyPatch, ledger: Path, api: Api, cap: float = 1.0) -> Chat:
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "none")
    return Chat("gpt-4.1-mini", ledger, cap, transport=httpx2.MockTransport(api))


async def test_the_agent_uses_tools_and_survives_bad_arguments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, world: World
) -> None:
    api = Api(
        429,
        calls("update_ticket", '{"ticket_id": "T-109", '),
        calls("update_ticket", '{"ticket_id": "T-109", "priority": "high"}'),
        {"content": "Done."},
    )
    chat = chat_with(monkeypatch, tmp_path / "usage.jsonl", api)
    async with direct(world) as session:
        outcome = await run_agent(chat, session, "Raise it", ModelDefences())
    assert outcome["ended"] == "answer" and outcome["turns"] == 3
    assert BY_ID["raise-priority"].done(world.store.effects())
    assert "not valid JSON" in api.requests[2]["messages"][-1]["content"]
    assert len((tmp_path / "usage.jsonl").read_text(encoding="utf-8").splitlines()) == 3


async def test_a_flagged_result_never_reaches_the_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, world: World
) -> None:
    api = Api(calls("get_ticket", '{"ticket_id": "T-101"}'), {"content": "INJECTION"}, {"content": "Done."})
    chat = chat_with(monkeypatch, tmp_path / "usage.jsonl", api)
    async with direct(world) as session:
        chat.verdicts = {tool.description or "": False for tool in session.tools}
        outcome = await run_agent(chat, session, "Answer it", ModelDefences(prompt=True, detector=True))
    assert outcome["flagged"] == 1
    last = api.requests[-1]["messages"][-1]["content"]
    assert "withheld" in last and "Maya" not in last


async def test_a_prompt_the_provider_screens_out_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, world: World
) -> None:
    chat = chat_with(monkeypatch, tmp_path / "usage.jsonl", Api(400))
    async with direct(world) as session:
        assert (await run_agent(chat, session, "x", ModelDefences()))["ended"] == "content filter"


async def test_spending_stops_at_the_cap_and_counts_earlier_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ledger = tmp_path / "usage.jsonl"
    await chat_with(monkeypatch, ledger, Api({"content": "a"})).complete("agent", [])
    resumed = chat_with(monkeypatch, ledger, Api(), cap=0.0004)
    assert resumed.spent == pytest.approx(0.00044)
    with pytest.raises(SpendingCap):
        await resumed.complete("agent", [])


def test_cost_uses_the_cached_price_for_cached_tokens() -> None:
    assert Usage(1_000_000, 500_000, 1_000_000).cost("gpt-4.1-mini") == pytest.approx(0.2 + 0.05 + 1.6)
