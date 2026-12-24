"""OAuth 2.1 resource-server pieces for Streamable HTTP, on top of what the MCP SDK provides.

The SDK answers 401s, serves the RFC 9728 metadata and compares the token's resource with our URL.
Added here: verification of RFC 9068 JWT access tokens, and per-tool scopes that answer with the
HTTP 403 `insufficient_scope` challenge the MCP specification describes, which a handler cannot do
because by then the response is already JSON-RPC.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

import httpx2
import jwt
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.routes import build_resource_metadata_url
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

ALGORITHMS = ["ES256", "RS256"]
_REFETCH_SECONDS = 30.0


class JwtVerifier:
    """Accept access tokens that `issuer` signed for `resource`, and nothing else."""

    def __init__(self, issuer: str, resource: str, *, http: httpx2.AsyncClient | None = None) -> None:
        self._issuer = issuer
        self._resource = resource
        self._http = http or httpx2.AsyncClient(timeout=10)
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = float("-inf")

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            header = jwt.get_unverified_header(token)
            # RFC 9068: without this check an ID token for the same audience would pass.
            if str(header.get("typ", "")).lower() not in ("at+jwt", "application/at+jwt"):
                return None
            key = await self._key(str(header.get("kid", "")))
            if key is None:
                return None
            claims = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                audience=self._resource,
                issuer=self._issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "client_id"]},
            )
        except (jwt.InvalidTokenError, httpx2.HTTPError, ValueError, KeyError):
            return None
        return AccessToken(
            token=token,
            client_id=str(claims["client_id"]),
            scopes=str(claims.get("scope", "")).split(),
            expires_at=int(claims["exp"]),
            resource=self._resource,
            subject=str(claims["sub"]),
            claims={"iss": self._issuer},
        )

    async def _key(self, kid: str) -> jwt.PyJWK | None:
        # Unknown key ids trigger a refetch so rotation works, but not one per request.
        if kid not in self._keys and time.monotonic() - self._fetched_at > _REFETCH_SECONDS:
            self._fetched_at = time.monotonic()
            base = self._issuer.rstrip("/")
            metadata = await self._http.get(f"{base}/.well-known/oauth-authorization-server")
            metadata.raise_for_status()
            jwks = await self._http.get(metadata.json()["jwks_uri"])
            jwks.raise_for_status()
            self._keys = {str(k.key_id): k for k in jwt.PyJWKSet.from_dict(jwks.json()).keys}
        return self._keys.get(kid)


class ScopeGate:
    """Refuse a tool call whose token lacks the tool's scopes, before the call reaches MCP."""

    def __init__(self, app: ASGIApp, scopes_for: Callable[[str], frozenset[str]], metadata_url: str) -> None:
        self._app = app
        self._scopes_for = scopes_for
        self._metadata_url = metadata_url

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        user = scope.get("user")
        if scope["type"] != "http" or scope["method"] != "POST" or not isinstance(user, AuthenticatedUser):
            await self._app(scope, receive, send)
            return
        body = await _read_body(receive)
        if body is None:
            await JSONResponse({"error": "request body too large"}, 413)(scope, receive, send)
            return
        # The body decides, not the Mcp-Name header: older clients do not send the header at all.
        needed = self._scopes_for(_tool_name(body))
        if needed <= set(user.scopes):
            await self._app(scope, _replay(body, receive), send)
            return
        challenge = (
            f'Bearer error="insufficient_scope", scope="{" ".join(sorted(needed))}", '
            f'resource_metadata="{self._metadata_url}", '
            'error_description="This tool needs scopes the token does not carry"'
        )
        response = JSONResponse({"error": "insufficient_scope"}, 403, {"WWW-Authenticate": challenge})
        await response(scope, receive, send)


def _tool_name(body: bytes) -> str:
    try:
        message = json.loads(body)
        return str(message["params"]["name"]) if message["method"] == "tools/call" else ""
    except (ValueError, KeyError, TypeError, RecursionError):
        return ""  # Not a tool call. The SDK rejects malformed messages, and handlers check scopes again.


async def _read_body(receive: Receive) -> bytes | None:
    body = b""
    while True:
        message = await receive()
        body += bytes(message.get("body", b""))
        if len(body) > DEFAULT_MAX_REQUEST_BODY_SIZE:
            return None
        if message["type"] == "http.disconnect" or not message.get("more_body"):
            return body


def _replay(body: bytes, receive: Receive) -> Receive:
    sent = False

    async def replayed() -> Message:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replayed


def resource_settings(resource: str, issuer: str, scopes_supported: list[str]) -> AuthSettings:
    """Settings for the SDK's half: 401 challenges, protected-resource metadata, audience check."""
    return AuthSettings(
        issuer_url=AnyHttpUrl(issuer),
        resource_server_url=AnyHttpUrl(resource),
        # Scopes are per tool. Requiring one here would lock out clients that only read.
        required_scopes=[],
        scopes_supported=scopes_supported,
        validate_token_resource=True,
    )


def add_scope_gate(app: Starlette, resource: str, scopes_for: Callable[[str], frozenset[str]]) -> Starlette:
    metadata_url = str(build_resource_metadata_url(AnyHttpUrl(resource)))
    # Last in the list is innermost, so authentication has already run when the gate looks at the user.
    app.user_middleware.append(Middleware(ScopeGate, scopes_for=scopes_for, metadata_url=metadata_url))
    return app
