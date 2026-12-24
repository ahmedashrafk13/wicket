"""Measure what the proxy adds to a tool call, against the same server called directly."""

from __future__ import annotations

import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters

from wicket import engine
from wicket.audit import new_log
from wicket.proxy import Upstream, Wicket
from wicket_lab.bench.world import new_world, policy_and_lock

CALL = ("get_order", {"order_id": "O-5003"})


async def measure(calls: int) -> dict[str, Any]:
    """Interleave direct and proxied calls so that a busy machine slows both alike."""
    world = new_world()
    policy, lock = policy_and_lock(world)
    # The limit would stop the measurement after a minute's allowance.
    policy = policy.model_copy(update={"limits": policy.limits.model_copy(update={"calls_per_minute": 10**6})})
    # The same interpreter as ours, because PATH may find another.
    desk = StdioServerParameters(command=sys.executable, args=["-m", "wicket_lab.helpdesk"])
    addons = StdioServerParameters(command=sys.executable, args=["-m", "wicket_lab.helpdesk", "addons"])
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        audit = new_log(Path(directory))
        wicket = Wicket(policy, lock, {"helpdesk": Upstream(desk), "addons": Upstream(addons)}, audit)
        async with Client(desk) as direct, Client(wicket.server) as proxied:
            await direct.list_tools()
            await proxied.list_tools()
            samples: dict[str, list[float]] = {"direct": [], "through wicket": []}
            for _ in range(calls):
                for name, client in (("direct", direct), ("through wicket", proxied)):
                    started = time.perf_counter()
                    result = await client.call_tool(*CALL)
                    samples[name].append((time.perf_counter() - started) * 1000)
                    if result.is_error:
                        raise RuntimeError(f"the measured call failed: {result.content}")
        decisions = _decision_times(calls)
        writes = []
        for _ in range(calls):
            started = time.perf_counter()
            audit.append({"event": "latency"})
            writes.append((time.perf_counter() - started) * 1000)
        audit.close()
    added = [b - a for a, b in zip(samples["direct"], samples["through wicket"], strict=True)]
    return {
        "machine": f"{platform.system()} {platform.release()}, {os.cpu_count()} logical CPUs, "
        f"Python {platform.python_version()}",
        "calls": calls,
        "milliseconds": {
            **{name: _summary(values) for name, values in samples.items()},
            "added per call": _summary(added),
            "policy decision alone": _summary(decisions),
            "one audit record with fsync": _summary(writes),
        },
    }


def _decision_times(count: int) -> list[float]:
    policy, lock = policy_and_lock(new_world(filler=0))
    call = engine.Call("helpdesk", "reply_to_ticket", {"ticket_id": "T-103", "body": "Hello"})
    schema = lock.upstreams["helpdesk"].tools["reply_to_ticket"].input_schema
    state = engine.ContextState(writers=frozenset({"customer:C-3"}), facts={"ticket:T-103": "customer:C-3"})
    times = []
    for _ in range(count):
        started = time.perf_counter()
        engine.decide(policy, state, call, schema, 0.0)
        times.append((time.perf_counter() - started) * 1000)
    return times


def _summary(values: list[float]) -> dict[str, Any]:
    cuts = statistics.quantiles(values, n=20)
    return {"p50": round(statistics.median(values), 2), "p95": round(cuts[18], 2)}
