"""Run the help desk or the add-on server.

python -m wicket_lab.helpdesk [helpdesk|addons] [--db PATH] [--http URL --issuer URL]
"""

from __future__ import annotations

import argparse
from urllib.parse import urlsplit

import uvicorn

from wicket.auth import JwtVerifier, add_scope_gate, resource_settings
from wicket_lab.helpdesk.addons import build_addons
from wicket_lab.helpdesk.seed import seed
from wicket_lab.helpdesk.server import ALL_SCOPES, SCOPES, build_server
from wicket_lab.helpdesk.store import Store


def main() -> None:
    parser = argparse.ArgumentParser(prog="wicket-helpdesk", description=__doc__)
    parser.add_argument("server", nargs="?", choices=["helpdesk", "addons"], default="helpdesk")
    parser.add_argument("--db", default=":memory:", help="SQLite file, seeded if it is new")
    parser.add_argument("--http", metavar="URL", help="serve Streamable HTTP at this URL instead of stdio")
    parser.add_argument("--issuer", help="authorization server to trust, required with --http")
    args = parser.parse_args()

    if args.server == "addons":
        build_addons().run()
        return
    store = Store(args.db)
    if store.is_empty():
        seed(store)
    if not args.http:
        build_server(store).run()
        return
    if not args.issuer:
        parser.error("--http needs --issuer: the HTTP transport is never served without authorization")
    url = urlsplit(args.http)
    mcp = build_server(
        store,
        auth=resource_settings(args.http, args.issuer, ALL_SCOPES),
        token_verifier=JwtVerifier(args.issuer, args.http),
    )
    app = add_scope_gate(
        mcp.streamable_http_app(streamable_http_path=url.path, host=url.hostname or "127.0.0.1"),
        args.http,
        lambda tool: SCOPES.get(tool, frozenset()),
    )
    uvicorn.run(app, host=url.hostname or "127.0.0.1", port=url.port or 8700, log_level="warning")


if __name__ == "__main__":
    main()
