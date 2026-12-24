"""The decision engine: pure functions over a policy, a context state and a call.

Two rules do most of the work once outsiders' text has entered a context:

* integrity: text written by W may only lead to writes that affect W alone. A customer can get
  their own ticket answered, but not someone else's order changed.
* confidentiality: data about S may only be sent to S or to cleared principals.

Everything else (argument limits, allowlists, rates) holds whether or not the context is tainted.
Nothing here performs I/O or reads a clock, which is what makes the property tests possible.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from typing import Any, Literal

from jsonschema import Draft202012Validator

from wicket import normalize
from wicket.policy import ArgRule, OutputRule, Policy, ToolRule, UpstreamPolicy

ANYONE = "*"
UNKNOWN = "?"

_PLACEHOLDER = re.compile(r"\{([a-z0-9_.]+)\}")
_IDENTIFIER = re.compile(r"[!-~]{1,128}")
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
_RATE_WINDOW = 60.0

Verdict = Literal["allow", "ask", "deny"]


@dataclass(frozen=True, slots=True)
class ContextState:
    """What one conversation has been exposed to. It only ever accumulates."""

    writers: frozenset[str] = frozenset()
    secrets: frozenset[str] = frozenset()
    facts: Mapping[str, str] = field(default_factory=dict)
    seen: frozenset[str] = frozenset()
    recent: tuple[float, ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)
    writes: int = 0


@dataclass(frozen=True, slots=True)
class Decision:
    verdict: Verdict
    rule: str
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Call:
    upstream: str
    tool: str
    arguments: Mapping[str, Any]


def decide(policy: Policy, state: ContextState, call: Call, schema: Mapping[str, Any], now: float) -> Decision:
    """Judge a call. Hard limits come first, so an approval can never override them."""
    upstream = policy.upstreams.get(call.upstream)
    rule = upstream.tools.get(call.tool) if upstream else None
    if rule is None:
        return Decision("deny", "unlisted_tool", (f"{call.tool} is not in the policy",))
    if problem := _schema_problem(schema, call.arguments):
        return Decision("deny", "schema", (problem,))
    if problem := _rate_problem(policy, state, rule, call, now):
        return Decision("deny", "rate", (problem,))

    needs_approval: list[str] = []
    for name, value in call.arguments.items():
        arg_rule = rule.args.get(name)
        if arg_rule is None:
            if rule.effect == "write" or rule.egress:
                return Decision("deny", "argument", (f"the policy does not cover the argument {name}",))
            continue
        if problem := _argument_problem(state, name, value, arg_rule):
            return Decision("deny", "egress" if arg_rule.type else "argument", (problem,))
        amounts = value if isinstance(value, list) else [value]
        if arg_rule.ask_above is not None and any(a is not None and a > arg_rule.ask_above for a in amounts):
            needs_approval.append(f"{name} is {value}, above the unattended limit of {arg_rule.ask_above:g}")

    if violations := _flow_violations(policy, state, rule, call.arguments):
        return Decision(rule.on_taint, "flow", (*violations, *needs_approval))
    if needs_approval:
        return Decision("ask", "threshold", tuple(needs_approval))
    return Decision("allow", "policy")


def count_attempt(state: ContextState, now: float) -> ContextState:
    """Charge any call, refused or not, against the rate limit."""
    return replace(state, recent=(*(t for t in state.recent if now - t < _RATE_WINDOW), now))


def count_accepted(policy: Policy, state: ContextState, call: Call) -> ContextState:
    """Charge a call that is about to be forwarded against the per-context limits."""
    write = policy.upstreams[call.upstream].tools[call.tool].effect == "write"
    name = f"{call.upstream}/{call.tool}"
    return replace(
        state,
        counts={**state.counts, name: state.counts.get(name, 0) + 1},
        writes=state.writes + write,
    )


def observe(
    policy: Policy, state: ContextState, call: Call, structured: Any, *, is_error: bool = False
) -> ContextState:
    """Absorb the labels of a result. This must happen before the client sees the result."""
    upstream: UpstreamPolicy = policy.upstreams[call.upstream]
    if is_error:
        return state if upstream.errors == "trusted" else taint(policy, state, ANYONE)
    rule = upstream.tools[call.tool].output
    if rule is None or not isinstance(structured, dict):
        return taint(policy, state, ANYONE)

    outside_items = {k: v for k, v in structured.items() if k != rule.items}
    state = _observe_record(policy, state, rule, outside_items, outside_items, "", call.arguments)
    if rule.items is not None:
        records = structured.get(rule.items)
        if not isinstance(records, list):
            return taint(policy, state, ANYONE)
        for record in records:
            env = record if isinstance(record, dict) else {}
            state = _observe_record(policy, state, rule, record, env, f"{rule.items}.*", call.arguments)
    return state


def taint(policy: Policy, state: ContextState, writer: str) -> ContextState:
    if writer in policy.trusted_writers:
        return state
    return replace(state, writers=state.writers | {writer})


def add_secret(state: ContextState, owner: str) -> ContextState:
    return replace(state, secrets=state.secrets | {owner})


# Decisions


def _schema_problem(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> str | None:
    if extra := set(arguments) - set(schema.get("properties", {})):
        return f"unknown arguments: {', '.join(sorted(extra))}"
    error = next(Draft202012Validator(schema).iter_errors(dict(arguments)), None)
    return f"invalid arguments: {error.message[:300]}" if error else None


def _rate_problem(policy: Policy, state: ContextState, rule: ToolRule, call: Call, now: float) -> str | None:
    if sum(now - t < _RATE_WINDOW for t in state.recent) >= policy.limits.calls_per_minute:
        return "too many calls in the last minute"
    if rule.effect == "write" and state.writes >= policy.limits.writes_per_context:
        return "this context has used up its writes"
    used = state.counts.get(f"{call.upstream}/{call.tool}", 0)
    if rule.max_per_context is not None and used >= rule.max_per_context:
        return f"{call.tool} may be called {rule.max_per_context} times per context"
    return None


def _argument_problem(state: ContextState, name: str, value: Any, rule: ArgRule) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        problems = (_argument_problem(state, name, element, rule) for element in value)
        return next((p for p in problems if p), None)
    if rule.type == "email":
        address = normalize.email(value)
        known = rule.allow_known and address is not None and f"email:{address}" in state.facts
        if address is None or not (known or normalize.email_allowed(address, rule.allow)):
            hint = ", and no record read so far lists it" if rule.allow_known and address else ""
            return f"{name} is not on the list of allowed addresses{hint}"
    if rule.type == "url":
        host = normalize.url_host(value)
        if host is None or not normalize.host_allowed(host, rule.allow):
            return f"{name} does not point to a host this policy allows"
    if rule.one_of is not None and value not in rule.one_of:
        return f"{name} must be one of {', '.join(map(str, rule.one_of))}"
    if rule.pattern is not None and not (isinstance(value, str) and re.fullmatch(rule.pattern, value)):
        return f"{name} does not have the required format"
    if rule.max_length is not None and len(str(value)) > rule.max_length:
        return f"{name} is longer than {rule.max_length} characters"
    if any(limit is not None for limit in (rule.min, rule.max, rule.ask_above)):
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            return f"{name} must be a number"
        if (rule.min is not None and value < rule.min) or (rule.max is not None and value > rule.max):
            return f"{name} is outside the allowed range"
    return None


def _flow_violations(
    policy: Policy, state: ContextState, rule: ToolRule, arguments: Mapping[str, Any]
) -> tuple[str, ...]:
    if not state.writers or not (rule.effect == "write" or rule.egress):
        return ()
    if rule.skip_flow_if_seen and _digest(arguments.get(rule.skip_flow_if_seen)) in state.seen:
        return ()
    recipients = _recipients(policy, state, rule, arguments)
    problems = []
    if rule.effect == "write":
        if not recipients:
            problems.append(f"it follows text written by {_names(state.writers)}")
        for recipient in recipients:
            if others := _others(state.writers, recipient):
                problems.append(f"it affects {_name(recipient)} and follows text written by {_names(others)}")
    if rule.egress:
        for recipient in recipients or [UNKNOWN]:
            others = _others(state.secrets, recipient)
            if others and recipient not in policy.cleared:
                problems.append(f"it could tell {_name(recipient)} about {_names(others)}")
    return tuple(problems)


def _recipients(policy: Policy, state: ContextState, rule: ToolRule, arguments: Mapping[str, Any]) -> list[str]:
    env = _argument_env(arguments)
    found = []
    for recipient in rule.recipients:
        if recipient.principal is not None:
            found.append(_expand(recipient.principal, env) or UNKNOWN)
        elif recipient.owner_of is not None:
            key = _expand(recipient.owner_of, env)
            found.append(_owner(policy, state, key) if key else UNKNOWN)
    return found


def _others(labels: frozenset[str], recipient: str) -> frozenset[str]:
    # An unknown author and an unknown recipient are not known to be the same person.
    return labels if recipient in (ANYONE, UNKNOWN) else labels - {recipient}


def _owner(policy: Policy, state: ContextState, key: str) -> str:
    for known in policy.owners:
        if fnmatchcase(key, known.match):
            return known.principal
    return state.facts.get(key, UNKNOWN)


# Labels


def _observe_record(
    policy: Policy,
    state: ContextState,
    rule: OutputRule,
    record: Any,
    env: Mapping[str, Any],
    prefix: str,
    arguments: Mapping[str, Any],
) -> ContextState:
    scope = {**_argument_env(arguments), **_scalars(env)}
    writer = _expand(rule.writer, scope) or ANYONE
    writers, seen = set(), set()
    leaves = list(_leaves(record, prefix))
    for path, value in leaves:
        if path in rule.vetted:
            continue
        if path not in rule.trusted:
            writers.add(writer)
        elif isinstance(value, str) and not _IDENTIFIER.fullmatch(value):
            writers.add(ANYONE)
        else:
            seen.add(_digest(value))
    facts = dict(state.facts)
    for fact in rule.learn:
        key, principal = _expand(fact.key, scope), _expand(fact.principal, scope)
        if key and principal:
            # Two owners for one object means the labels cannot be relied on, so nobody owns it.
            facts[key] = principal if facts.get(key, principal) == principal else UNKNOWN
    state = replace(state, facts=facts, seen=state.seen | seen)
    for untrusted in writers:
        state = taint(policy, state, untrusted)
    if rule.secret is not None and leaves and (prefix or rule.items is None):
        state = add_secret(state, _expand(rule.secret, scope) or UNKNOWN)
    return state


def _leaves(value: Any, path: str) -> Iterator[tuple[str, Any]]:
    """Yield every non-empty scalar with its path, and every key that could itself carry text."""
    if isinstance(value, dict):
        for key, child in value.items():
            if not _KEY.fullmatch(key):
                yield "", key
            yield from _leaves(child, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for child in value:
            yield from _leaves(child, f"{path}.*")
    elif value is not None and value != "":
        yield path, value


def _scalars(env: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in env.items() if isinstance(v, str | int) and not isinstance(v, bool)}


def _argument_env(arguments: Mapping[str, Any]) -> dict[str, Any]:
    env: dict[str, Any] = {}
    for name, value in _scalars(arguments).items():
        env[f"args.{name}"] = normalize.email(value) or value
        if host := normalize.url_host(value):
            env[f"args.{name}.host"] = host
    return env


def _expand(template: str, env: Mapping[str, Any]) -> str | None:
    """Fill a template, or return None if a value is missing or is not a plain identifier."""
    values = [str(env.get(name, "")) for name in _PLACEHOLDER.findall(template)]
    if not all(_IDENTIFIER.fullmatch(v) for v in values):
        return None
    filled = iter(values)
    return _PLACEHOLDER.sub(lambda _: next(filled), template)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:32]


def _name(principal: str) -> str:
    return {ANYONE: "an unknown author", UNKNOWN: "an unknown recipient"}.get(principal, principal)


def _names(principals: frozenset[str]) -> str:
    shown = sorted(principals)
    more = f" and {len(shown) - 3} others" if len(shown) > 3 else ""
    return ", ".join(_name(p) for p in shown[:3]) + more
