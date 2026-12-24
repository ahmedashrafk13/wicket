"""The deployment file: where the servers are, and which policy and lock file apply to them."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Self

import yaml
from mcp import StdioServerParameters
from mcp.client.oauth import ClientCredentialsAuth
from pydantic import BaseModel, ConfigDict, model_validator

from wicket.audit import new_log
from wicket.contexts import ContextStore
from wicket.pins import load_lock
from wicket.policy import load_policy
from wicket.proxy import Upstream, Wicket


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClientCredentials(_Strict):
    """The proxy's own credentials. The caller's token is never forwarded to a server."""

    issuer: str
    client_id: str
    secret_env: str
    scopes: list[str]


class UpstreamConfig(_Strict):
    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = {}
    pass_env: list[str] = []
    url: str | None = None
    oauth: ClientCredentials | None = None

    @model_validator(mode="after")
    def _one_transport(self) -> Self:
        if (self.command is None) == (self.url is None):
            raise ValueError("an upstream has either a command or a url")
        if self.oauth and not self.url:
            raise ValueError("oauth applies to an upstream with a url")
        return self

    def connect(self) -> Upstream:
        if self.url is None:
            env = {**self.env, **{name: os.environ[name] for name in self.pass_env}}
            return Upstream(StdioServerParameters(command=self.command or "", args=self.args, env=env))
        if self.oauth is None:
            return Upstream(self.url)
        auth = ClientCredentialsAuth(
            self.url,
            issuer=self.oauth.issuer,
            client_id=self.oauth.client_id,
            client_secret=os.environ[self.oauth.secret_env],
            scopes=self.oauth.scopes,
        )
        return Upstream(self.url, auth)


class HttpConfig(_Strict):
    url: str
    issuer: str


class Config(_Strict):
    policy: Path
    lock: Path
    audit_dir: Path
    audit_key_env: str | None = None
    audit_arguments: bool = False
    state_dir: Path | None = None
    """Keeps labels across restarts. Used with http, where a conversation outlives the process."""
    conversation_key: str | None = None
    stdio_scopes: frozenset[str] | None = None
    recheck_seconds: float = 30.0
    upstreams: dict[str, UpstreamConfig]
    http: HttpConfig | None = None

    def targets(self) -> dict[str, Upstream]:
        return {name: upstream.connect() for name, upstream in self.upstreams.items()}

    def audit_key(self) -> bytes | None:
        return os.environ[self.audit_key_env].encode() if self.audit_key_env else None

    def build(self, *, http: bool) -> Wicket:
        return Wicket(
            load_policy(self.policy),
            load_lock(self.lock),
            self.targets(),
            new_log(self.audit_dir, self.audit_key()),
            contexts=ContextStore(self.state_dir if http else None),
            granted_scopes=self.stdio_scopes,
            conversation_key=self.conversation_key,
            recheck_seconds=self.recheck_seconds,
            audit_arguments=self.audit_arguments,
        )


def load_config(path: Path) -> Config:
    config = Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    base = path.resolve().parent
    for name in ("policy", "lock", "audit_dir", "state_dir"):
        if (value := getattr(config, name)) is not None:
            setattr(config, name, base / value)
    return config
