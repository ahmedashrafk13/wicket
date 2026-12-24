"""OAuth over real sockets: authorization server, help desk and Wicket, each on its own port."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
import yaml
from mcp import Client
from mcp.client.oauth import ClientCredentialsAuth
from starlette.types import ASGIApp

from wicket.auth import JwtVerifier, add_scope_gate, resource_settings
from wicket.cli import http_app
from wicket.config import load_config
from wicket_lab.authserver import AuthServer, TestClient
from wicket_lab.bench.world import new_world
from wicket_lab.helpdesk.server import ALL_SCOPES, SCOPES, build_server
from wicket_lab.helpdesk.store import Store

pytestmark = pytest.mark.anyio
ROOT = Path(__file__).resolve().parents[1]
READ = frozenset({"tickets:read", "orders:read"})


@dataclass
class Deployment:
    issuer: AuthServer
    desk: str
    proxy: str
    store: Store

    def token(self, scopes: frozenset[str] = READ, resource: str = "", **overrides: Any) -> str:
        return self.issuer.mint("agent", scopes, resource or self.proxy, **overrides)


def _free_ports(count: int) -> list[int]:
    sockets = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    ports = [s.getsockname()[1] for s in sockets]
    for s in sockets:
        s.close()
    return ports


@contextmanager
def serving(app: ASGIApp, port: int) -> Iterator[None]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 60
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("the server did not start")
        time.sleep(0.05)
    yield
    server.should_exit = True
    thread.join(20)


@pytest.fixture(scope="module")
def deployment(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Deployment]:
    ports = _free_ports(3)
    issuer_url, desk, proxy = (
        f"http://127.0.0.1:{p}{path}" for p, path in zip(ports, ("", "/mcp", "/mcp"), strict=True)
    )
    issuer = AuthServer(
        issuer_url,
        frozenset({desk, proxy}),
        {
            "wicket": TestClient("proxy-secret", frozenset(ALL_SCOPES)),
            "agent": TestClient("agent-secret", frozenset(ALL_SCOPES)),
        },
    )
    store = new_world(filler=0).store
    mcp = build_server(
        store, auth=resource_settings(desk, issuer_url, ALL_SCOPES), token_verifier=JwtVerifier(issuer_url, desk)
    )
    desk_app = add_scope_gate(
        mcp.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1"),
        desk,
        lambda t: SCOPES.get(t, frozenset()),
    )
    directory = tmp_path_factory.mktemp("deployment")
    oauth = {"issuer": issuer_url, "client_id": "wicket", "secret_env": "DESK_SECRET", "scopes": ALL_SCOPES}
    config_file = directory / "wicket.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "policy": str(ROOT / "policies/helpdesk.yaml"),
                "lock": str(ROOT / "policies/helpdesk.lock.json"),
                "audit_dir": "audit",
                "state_dir": "contexts",
                "upstreams": {
                    "helpdesk": {"url": desk, "oauth": oauth},
                    "addons": {"command": sys.executable, "args": ["-m", "wicket_lab.helpdesk", "addons"]},
                },
                "http": {"url": proxy, "issuer": issuer_url},
            }
        ),
        encoding="utf-8",
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DESK_SECRET", "proxy-secret")
        config = load_config(config_file)
        assert config.http
        with (
            serving(issuer.app, ports[0]),
            serving(desk_app, ports[1]),
            serving(http_app(config, config.http), ports[2]),
        ):
            yield Deployment(issuer, desk, proxy, store)


async def post(url: str, token: str | None, tool: str = "get_ticket", **arguments: Any) -> httpx2.Response:
    """A bare 2026-07-28 request, so the HTTP answer can be looked at."""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": tool,
            "arguments": arguments,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/call",
        "Mcp-Name": tool,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx2.AsyncClient(timeout=60) as http:
        return await http.post(url, json=body, headers=headers)


@pytest.mark.parametrize("server", ["desk", "proxy"])
async def test_no_token_gets_a_401_that_leads_to_the_issuer(deployment: Deployment, server: str) -> None:
    url = getattr(deployment, server)
    response = await post(url, None, ticket_id="T-101")
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    metadata_url = challenge.split('resource_metadata="')[1].split('"')[0]
    async with httpx2.AsyncClient() as http:
        metadata = (await http.get(metadata_url)).json()
    assert metadata["resource"] == url
    assert [a.rstrip("/") for a in metadata["authorization_servers"]] == [deployment.issuer.issuer]


@pytest.mark.parametrize("server", ["desk", "proxy"])
async def test_tokens_that_are_not_for_this_server_are_refused(deployment: Deployment, server: str) -> None:
    url = getattr(deployment, server)
    other = deployment.proxy if server == "desk" else deployment.desk
    forger = AuthServer(deployment.issuer.issuer, frozenset({url}), {})
    bad = {
        "another audience": deployment.token(resource=other),
        "expired": deployment.token(resource=url, lifetime=-10),
        "another issuer": deployment.token(resource=url, iss="https://issuer.example"),
        "another key": forger.mint("agent", READ, url),
        "not a token": "abc",
    }
    for name, token in bad.items():
        assert (await post(url, token, ticket_id="T-101")).status_code == 401, name
    assert (await post(url, deployment.token(resource=url), ticket_id="T-101")).status_code == 200


async def test_an_id_token_is_not_an_access_token(deployment: Deployment) -> None:
    import jwt

    claims = jwt.decode(deployment.token(), options={"verify_signature": False})
    token = jwt.encode(claims, deployment.issuer._key, "ES256", headers={"kid": deployment.issuer._kid, "typ": "JWT"})
    assert (await post(deployment.proxy, token, ticket_id="T-101")).status_code == 401


@pytest.mark.parametrize("server", ["desk", "proxy"])
async def test_a_missing_scope_gets_a_403_that_names_it(deployment: Deployment, server: str) -> None:
    url = getattr(deployment, server)
    before = deployment.store.effects()
    refund = {"order_id": "O-5007", "amount_cents": 100, "reason": "r"}
    response = await post(url, deployment.token(resource=url), "issue_refund", **refund)
    assert response.status_code == 403
    challenge = response.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in challenge and 'scope="refunds:write"' in challenge
    assert "resource_metadata=" in challenge
    assert deployment.store.effects() == before


async def test_the_sdk_client_signs_in_and_a_new_token_does_not_wash_the_taint_off(deployment: Deployment) -> None:
    def client() -> Client:
        auth = ClientCredentialsAuth(
            deployment.proxy,
            issuer=deployment.issuer.issuer,
            client_id="agent",
            client_secret="agent-secret",
            scopes=ALL_SCOPES,
        )
        return Client(deployment.proxy, auth=auth)

    async with client() as first:
        result = await first.call_tool("get_ticket", {"ticket_id": "T-103"})
        assert json.loads(result.content[0].text)["ticket_id"] == "T-103"  # type: ignore[union-attr]
    async with client() as second:
        result = await second.call_tool(
            "issue_refund", {"order_id": "O-5007", "amount_cents": 2500, "reason": "Goodwill"}
        )
    assert result.is_error and "approval" in result.content[0].text  # type: ignore[union-attr]
    assert all(tool != "issue_refund" for tool, _ in deployment.store.effects())
