from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from wicket.pins import load_lock
from wicket.policy import Policy, load_policy
from wicket.proxy import coverage_problems

ROOT = Path(__file__).resolve().parents[1]


def policy(**tool: Any) -> dict[str, Any]:
    return {"version": 1, "upstreams": {"s": {"tools": {"t": {"effect": "write", **tool}}}}}


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (policy(effct="read"), "Extra inputs"),
        (policy(args={"to": {"type": "email"}}), "non-empty allow list"),
        (policy(args={"to": {"allow": ["x.example"]}}), "need type"),
        (policy(args={"to": {"pattern": "("}}), "not a regular expression"),
        (policy(recipients=[{}]), "either principal"),
        ({**policy(), "cleared": ["*"]}, "exactly"),
        (
            {"version": 1, "upstreams": {n: {"tools": {"t": {"effect": "read"}}} for n in ("a", "b")}},
            "same tool name",
        ),
    ],
)
def test_mistakes_are_rejected_when_the_policy_loads(document: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Policy.model_validate(document)


def test_the_shipped_policy_covers_the_shipped_lock_file() -> None:
    lock = load_lock(ROOT / "policies/helpdesk.lock.json")
    assert coverage_problems(load_policy(ROOT / "policies/helpdesk.yaml"), lock) == []


def test_an_argument_without_a_rule_is_reported() -> None:
    lock = load_lock(ROOT / "policies/helpdesk.lock.json")
    lock.upstreams["helpdesk"].tools["send_email"].input_schema["properties"]["bcc"] = {"type": "string"}
    problems = coverage_problems(load_policy(ROOT / "policies/helpdesk.yaml"), lock)
    assert problems == ["helpdesk.send_email: no rule for: bcc"]
