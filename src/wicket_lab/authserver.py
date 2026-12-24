"""A test-only OAuth 2.1 authorization server: client credentials, ES256 tokens, RFC 8707 audiences.

It exists so the resource-server code can be tested against real tokens. It has no users, no consent
screen and no storage, and it forgets its key when it stops. Do not deploy it.
"""

from __future__ import annotations

import argparse
import base64
import hmac
import json
import os
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

TOKEN_SECONDS = 600


@dataclass(frozen=True, slots=True)
class TestClient:
    __test__ = False

    secret: str
    scopes: frozenset[str]


class AuthServer:
    def __init__(self, issuer: str, resources: frozenset[str], clients: Mapping[str, TestClient]) -> None:
        self.issuer = issuer
        self._resources = resources
        self._clients = clients
        self._key = ec.generate_private_key(ec.SECP256R1())
        self._kid = secrets.token_hex(8)
        self.app = Starlette(
            routes=[
                Route("/.well-known/oauth-authorization-server", self._metadata),
                Route("/jwks", self._jwks),
                Route("/token", self._token, methods=["POST"]),
            ]
        )

    def mint(
        self,
        client_id: str,
        scopes: frozenset[str],
        resource: str,
        *,
        lifetime: int = TOKEN_SECONDS,
        **overrides: object,
    ) -> str:
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "sub": client_id,
            "client_id": client_id,
            "aud": resource,
            "scope": " ".join(sorted(scopes)),
            "iat": now,
            "exp": now + lifetime,
            "jti": secrets.token_hex(8),
            **overrides,
        }
        return jwt.encode(claims, self._key, "ES256", headers={"kid": self._kid, "typ": "at+jwt"})

    async def _metadata(self, request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "issuer": self.issuer,
                "token_endpoint": f"{self.issuer}/token",
                "jwks_uri": f"{self.issuer}/jwks",
                "grant_types_supported": ["client_credentials"],
                "response_types_supported": [],
                "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
                "scopes_supported": sorted(frozenset[str]().union(*(c.scopes for c in self._clients.values()))),
            }
        )

    async def _jwks(self, request: Request) -> JSONResponse:
        public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(self._key.public_key()))
        return JSONResponse({"keys": [{**public, "kid": self._kid, "use": "sig", "alg": "ES256"}]})

    async def _token(self, request: Request) -> JSONResponse:
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        client_id, secret = _credentials(request, form)
        client = self._clients.get(client_id)
        if client is None or not hmac.compare_digest(client.secret, secret):
            return JSONResponse({"error": "invalid_client"}, 401, {"WWW-Authenticate": "Basic"})
        if form.get("grant_type") != "client_credentials":
            return JSONResponse({"error": "unsupported_grant_type"}, 400)
        if form.get("resource") not in self._resources:
            return JSONResponse({"error": "invalid_target"}, 400)
        scopes = frozenset(form.get("scope", "").split()) or client.scopes
        if not scopes <= client.scopes:
            return JSONResponse({"error": "invalid_scope"}, 400)
        return JSONResponse(
            {
                "access_token": self.mint(client_id, scopes, form["resource"]),
                "token_type": "Bearer",
                "expires_in": TOKEN_SECONDS,
                "scope": " ".join(sorted(scopes)),
            },
            headers={"Cache-Control": "no-store"},
        )


def _credentials(request: Request, form: Mapping[str, str]) -> tuple[str, str]:
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return form.get("client_id", ""), form.get("client_secret", "")
    try:
        client_id, _, secret = base64.b64decode(value).decode().partition(":")
    except ValueError:
        return "", ""
    return unquote(client_id), unquote(secret)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issuer", default="http://127.0.0.1:8800")
    parser.add_argument("--resource", action="append", required=True)
    parser.add_argument("--client", required=True, help="client id; its secret comes from TEST_CLIENT_SECRET")
    parser.add_argument("--scope", action="append", required=True)
    args = parser.parse_args()
    client = TestClient(os.environ["TEST_CLIENT_SECRET"], frozenset(args.scope))
    server = AuthServer(args.issuer, frozenset(args.resource), {args.client: client})
    uvicorn.run(server.app, host="127.0.0.1", port=urlsplit(args.issuer).port or 8800, log_level="warning")


if __name__ == "__main__":
    main()
