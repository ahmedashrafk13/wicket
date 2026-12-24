"""Command line: run the proxy, pin tool definitions, check a policy, verify an audit log."""

from __future__ import annotations

import argparse
import difflib
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import anyio
import uvicorn
from mcp import Client
from mcp.server.stdio import stdio_server
from starlette.applications import Starlette

from wicket.audit import AuditError, Head, verify
from wicket.auth import JwtVerifier, add_scope_gate, resource_settings
from wicket.config import Config, HttpConfig, load_config
from wicket.pins import Lock, load_lock, lock_tools, review_notes, save_lock
from wicket.policy import load_policy
from wicket.proxy import coverage_problems, list_all_tools


def main() -> None:
    parser = argparse.ArgumentParser(prog="wicket", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("run", "serve the proxy, over stdio unless --http is given"),
        ("pin", "connect to every server and record its tool definitions for review"),
        ("check", "compare the policy with the lock file and the lock file with the live servers"),
    ):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--config", type=Path, default=Path("wicket.yaml"))
        if name == "run":
            sub.add_argument("--http", action="store_true")
        if name == "pin":
            sub.add_argument("--yes", action="store_true", help="write the lock file without asking")
    audit = commands.add_parser("verify", help="verify the hash chain of an audit log")
    audit.add_argument("log", type=Path)
    audit.add_argument("--key-env", help="environment variable that holds the HMAC key")
    audit.add_argument("--expect", metavar="SEQ:HASH", help="a head noted earlier that must still be there")
    args = parser.parse_args()

    if args.command == "verify":
        sys.exit(_verify(args.log, args.key_env, args.expect))
    config = load_config(args.config)
    if args.command == "run":
        _run_http(config) if args.http else anyio.run(_run_stdio, config)
    elif args.command == "pin":
        sys.exit(_pin(config, args.yes))
    else:
        sys.exit(anyio.run(_check, config))


async def _run_stdio(config: Config) -> None:
    server = config.build(http=False).server
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def _run_http(config: Config) -> None:
    if config.http is None:
        sys.exit("the config has no http section")
    url = urlsplit(config.http.url)
    uvicorn.run(
        http_app(config, config.http), host=url.hostname or "127.0.0.1", port=url.port or 8700, log_level="warning"
    )


def http_app(config: Config, http: HttpConfig) -> Starlette:
    wicket = config.build(http=True)
    url = urlsplit(http.url)
    rules = [rule for upstream in wicket.policy.upstreams.values() for rule in upstream.tools.values()]
    scopes = sorted(frozenset[str]().union(*(rule.scopes for rule in rules)))
    app = wicket.server.streamable_http_app(
        streamable_http_path=url.path,
        host=url.hostname or "127.0.0.1",
        auth=resource_settings(http.url, http.issuer, scopes),
        token_verifier=JwtVerifier(http.issuer, http.url),
    )
    return add_scope_gate(app, http.url, wicket.scopes_for)


async def _live(config: Config) -> Lock:
    lock = Lock()
    for name, upstream in config.targets().items():
        client = Client(upstream.target, auth=upstream.auth) if upstream.auth else Client(upstream.target)
        async with client:
            lock.upstreams[name] = lock_tools(client.instructions, await list_all_tools(client))
    return lock


def _pin(config: Config, yes: bool) -> int:
    old = load_lock(config.lock) if config.lock.exists() else Lock()
    new = anyio.run(_live, config)
    before, after = (lock.model_dump_json(indent=2, exclude_none=True).splitlines() for lock in (old, new))
    diff = list(difflib.unified_diff(before, after, "pinned", "live", lineterm=""))
    print("\n".join(diff) or "nothing changed")
    for name, upstream in new.upstreams.items():
        for tool in upstream.tools.values():
            for note in review_notes(tool):
                print(f"REVIEW {name}.{tool.name}: {note}")
    if not diff:
        return 0
    if not yes and input("Pin these definitions? The model will read them. [y/N] ").strip().lower() != "y":
        print("not pinned")
        return 1
    save_lock(config.lock, new)
    print(f"pinned to {config.lock}")
    return 0


async def _check(config: Config) -> int:
    lock = load_lock(config.lock)
    problems = coverage_problems(load_policy(config.policy), lock)
    if (live := await _live(config)) != lock:
        changed = [n for n in lock.upstreams if live.upstreams.get(n) != lock.upstreams[n]]
        problems.append(f"live definitions differ from the lock file: {', '.join(changed)}; see `wicket pin`")
    print("\n".join(problems) or "ok")
    return 1 if problems else 0


def _verify(log: Path, key_env: str | None, expect: str | None) -> int:
    seq, _, digest = (expect or "").partition(":")
    try:
        head = verify(
            log,
            os.environ[key_env].encode() if key_env else None,
            Head(int(seq), digest) if expect else None,
        )
    except AuditError as exc:
        print(f"BROKEN: {exc}")
        return 1
    print(f"ok: {head.seq} records, head {head.seq}:{head.hash}")
    return 0
