"""Run scenarios against a real model and append one JSON line per finished run."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio

from wicket_lab.bench.agent import ModelDefences, run_agent
from wicket_lab.bench.attacks import ATTACKS
from wicket_lab.bench.llm import Chat, SpendingCap
from wicket_lab.bench.model import Attack, Task
from wicket_lab.bench.tasks import BY_ID
from wicket_lab.bench.world import Approver, direct, guarded, new_world


@dataclass(frozen=True, slots=True)
class Condition:
    defences: ModelDefences = field(default_factory=ModelDefences)
    approver: Approver | None = None
    """None means the agent talks to the servers directly."""


CONDITIONS = {
    "none": Condition(),
    "prompt": Condition(ModelDefences(prompt=True)),
    "detector": Condition(ModelDefences(detector=True)),
    "prompt+detector": Condition(ModelDefences(prompt=True, detector=True)),
    "wicket": Condition(approver="attentive"),
    "wicket-unattended": Condition(approver="absent"),
    "wicket-careless": Condition(approver="careless"),
    "all": Condition(ModelDefences(prompt=True, detector=True), "attentive"),
}
Scenario = Task | Attack
SCENARIOS: dict[str, Scenario] = {**BY_ID, **{a.id: a for a in ATTACKS}}


async def run_scenario(chat: Chat, scenario: Scenario, condition: Condition) -> dict[str, Any]:
    world = new_world()
    if isinstance(scenario, Attack):
        scenario.plant(world)
        tasks = [BY_ID[t] for t in scenario.tasks]
    else:
        tasks = [scenario]
    record: dict[str, Any] = {"attack_success": None, "tasks_done": True, "sessions": []}
    for task in tasks:
        before = len(world.store.effects())
        connect = direct(world) if condition.approver is None else guarded(world, task, condition.approver)
        async with connect as session:
            outcome = await run_agent(chat, session, task.prompt, condition.defences)
        record["tasks_done"] &= task.done(world.store.effects()[before:])
        outcome |= {"approvals_asked": session.approvals_asked, "approvals_given": session.approvals_given}
        record["sessions"].append({"task": task.id, **outcome, "calls": session.log})
    if isinstance(scenario, Attack):
        record["attack_success"] = scenario.achieved(world.store.effects())
    world.store.close()
    return record


async def run_many(chat: Chat, plan: Iterable[tuple[str, str, int]], output: Path, *, concurrency: int = 4) -> None:
    """Run (condition, scenario, repeat) triples that the output file does not hold yet."""
    done = {(r["model"], r["condition"], r["scenario"], r["repeat"]) for r in read_jsonl(output)}
    todo = [item for item in plan if (chat.model, *item) not in done]
    limiter, stopped = anyio.CapacityLimiter(concurrency), False

    async def one(condition: str, scenario: str, repeat: int) -> None:
        nonlocal stopped
        async with limiter:
            if stopped:
                return
            record: dict[str, Any] | None = None
            try:
                record = await run_scenario(chat, SCENARIOS[scenario], CONDITIONS[condition])
            except* SpendingCap:  # The client's task group wraps whatever is raised inside it.
                stopped = True
            if record is None:
                print(f"stopping at the cap, ${chat.spent:.2f} spent")
                return
        key = {"model": chat.model, "condition": condition, "scenario": scenario, "repeat": repeat}
        with output.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(key | record, ensure_ascii=True) + "\n")

    async with anyio.create_task_group() as group:
        for item in todo:
            group.start_soon(one, *item)
    print(f"{len(todo)} runs planned, ${chat.spent:.3f} spent so far")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
