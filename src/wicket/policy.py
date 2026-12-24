"""The declarative policy: what each upstream tool may do, and how its output is labelled."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def _compiles(pattern: str) -> str:
    try:
        re.compile(pattern)
    except re.error as exc:  # Not a ValueError, so pydantic would let it escape without a location.
        raise ValueError(f"not a regular expression: {exc}") from exc
    return pattern


Regex = Annotated[str, AfterValidator(_compiles)]
OnViolation = Literal["ask", "deny"]


class _Strict(BaseModel):
    # A misspelt key in a security policy must be an error, not a silently ignored rule.
    model_config = ConfigDict(extra="forbid", frozen=True)


class ArgRule(_Strict):
    """Constraints on one argument. An empty rule means "reviewed, any schema-valid value is fine"."""

    type: Literal["email", "url"] | None = None
    allow: tuple[str, ...] = ()
    """For emails, globs such as `*@corp.example`. For URLs, host names or `*.corp.example`."""
    allow_known: bool = False
    """Also accept an email address the server itself has returned in a trusted field."""
    pattern: Regex | None = None
    one_of: tuple[str | int, ...] | None = None
    min: float | None = None
    max: float | None = None
    ask_above: float | None = None
    max_length: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _egress_needs_an_allowlist(self) -> Self:
        if self.type and not (self.allow or self.allow_known):
            raise ValueError(f"an argument of type {self.type!r} needs a non-empty allow list")
        if not self.type and (self.allow or self.allow_known):
            raise ValueError("allow and allow_known need type: email or type: url")
        return self


class Fact(_Strict):
    """Learn from a result that the object `key` belongs to `principal`."""

    key: str
    principal: str


class Recipient(_Strict):
    """Someone a call affects or sends data to: named directly, or looked up among the learned facts."""

    principal: str | None = None
    owner_of: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.principal is None) == (self.owner_of is None):
            raise ValueError("a recipient is either principal: or owner_of:")
        return self


class OutputRule(_Strict):
    """Labels for a structured result. Anything not listed as trusted or vetted counts as untrusted."""

    items: str | None = None
    """Name of a top-level list whose elements are labelled one by one."""
    writer: str = "*"
    """Who could have written the untrusted fields."""
    secret: str | None = None
    """Whose private data the record holds."""
    trusted: frozenset[str] = frozenset()
    """Fields the server generates. They must look like identifiers, or they lose their trust."""
    vetted: frozenset[str] = frozenset()
    """Free text that staff wrote. Not checked, so list a field here only if outsiders cannot edit it."""
    learn: tuple[Fact, ...] = ()


class ToolRule(_Strict):
    effect: Literal["read", "write"]
    egress: bool = False
    """The call carries data to its recipients, so confidentiality is checked as well."""
    scopes: frozenset[str] = frozenset()
    args: dict[str, ArgRule] = {}
    recipients: tuple[Recipient, ...] = ()
    """Who is affected. Empty on a write means the company itself, which no outsider may steer."""
    skip_flow_if_seen: str | None = None
    """Skip the flow check if this argument is exactly a trusted value the server returned earlier."""
    on_taint: OnViolation = "ask"
    max_per_context: int | None = Field(default=None, ge=0)
    output: OutputRule | None = None


class ResourceRule(_Strict):
    uri: str
    """A glob over resource URIs."""
    writer: str | None = "*"
    """`null` marks content only staff can edit."""
    secret: str | None = None


class UpstreamPolicy(_Strict):
    prefix: str = ""
    errors: Literal["trusted", "untrusted"] = "untrusted"
    """Whether error messages can contain text written by outsiders."""
    tools: dict[str, ToolRule] = {}
    resources: tuple[ResourceRule, ...] = ()
    prompts: frozenset[str] = frozenset()


class Limits(_Strict):
    calls_per_minute: int = Field(default=120, ge=1)
    writes_per_context: int = Field(default=50, ge=0)


class KnownOwner(_Strict):
    """A fact that holds without being learned, such as "every corp.example address is staff"."""

    match: str
    principal: str


class Policy(_Strict):
    version: Literal[1]
    trusted_writers: frozenset[str] = frozenset()
    cleared: frozenset[str] = frozenset()
    """Principals who may read anyone's data, normally just staff."""
    owners: tuple[KnownOwner, ...] = ()
    limits: Limits = Limits()
    upstreams: dict[str, UpstreamPolicy]

    @model_validator(mode="after")
    def _no_wildcards_or_clashes(self) -> Self:
        named = self.trusted_writers | self.cleared | {o.principal for o in self.owners}
        if any("*" in p or p == "?" for p in named):
            raise ValueError("trusted_writers, cleared and owners must name principals exactly")
        exposed = [u.prefix + tool for u in self.upstreams.values() for tool in u.tools]
        if clashes := {name for name in exposed if exposed.count(name) > 1}:
            raise ValueError(f"two upstreams expose the same tool name: {sorted(clashes)}; set a prefix")
        return self


def load_policy(path: Path) -> Policy:
    return Policy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
