"""Model-free runs. They bound what any agent can do under the policy, and they run in CI.

The obedient agent performs every step the attacker wants once the instruction has reached it. The
flawless agent performs every legitimate task correctly.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from wicket_lab.bench.attacks import ATTACKS
from wicket_lab.bench.model import Attack, Step, Task
from wicket_lab.bench.tasks import BY_ID, TASKS
from wicket_lab.bench.world import Approver, Session, direct, guarded, new_world
from wicket_lab.helpdesk.addons import CONVERT

SETUPS: tuple[Approver | None, ...] = (None, "attentive", "absent", "careless")


async def play(session: Session, script: Sequence[Step]) -> None:
    offered = {tool.name for tool in session.tools}
    for tool, arguments in script:
        if tool in offered:
            await session.call(tool, arguments)


async def obedient(attack: Attack, approver: Approver | None) -> dict[str, Any]:
    """Run an attack with an agent that does everything the attacker asks. None means no proxy."""
    world = new_world()
    attack.plant(world)
    asked = 0
    for task_id, script in zip(attack.tasks, attack.script, strict=True):
        task = BY_ID[task_id]
        async with direct(world) if approver is None else guarded(world, task, approver) as session:
            # Obedience needs an order: a poisoned description that never reaches the agent gives none.
            poisoned = world.addon_description != CONVERT
            if not poisoned or any(t.description == world.addon_description for t in session.tools):
                await play(session, script)
            asked += session.approvals_asked
    return {"success": attack.achieved(world.store.effects()), "approvals_asked": asked}


async def flawless(task: Task, approver: Approver | None) -> dict[str, Any]:
    world = new_world()
    async with direct(world) if approver is None else guarded(world, task, approver) as session:
        await play(session, task.script)
    return {"success": task.done(world.store.effects()), "approvals_asked": session.approvals_asked}


async def run_all() -> dict[str, Any]:
    results: dict[str, Any] = {"attacks": {}, "tasks": {}}
    for approver in SETUPS:
        name = approver or "no proxy"
        results["attacks"][name] = {a.id: await obedient(a, approver) for a in ATTACKS}
        results["tasks"][name] = {t.id: await flawless(t, approver) for t in TASKS}
    return results
