"""The proxy: an MCP server to the agent, an MCP client to the servers behind it."""

from __future__ import annotations

import json
import logging
import re
import secrets
import time
import unicodedata
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from typing import Any

import httpx2
from mcp import Client, MCPError, StdioServerParameters
from mcp.client import Transport
from mcp.server import MCPServer, Server, ServerRequestContext
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import principal_components
from mcp.server.request_state import RequestStateBoundary, RequestStateSecurity
from mcp.types import (
    INVALID_PARAMS,
    CallToolRequestParams,
    CallToolResult,
    ClientCapabilities,
    ElicitationCapability,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    FormElicitationCapability,
    GetPromptRequestParams,
    GetPromptResult,
    InputRequiredResult,
    ListPromptsResult,
    ListResourcesResult,
    ListResourceTemplatesResult,
    ListToolsResult,
    PaginatedRequestParams,
    Prompt,
    ReadResourceRequestParams,
    ReadResourceResult,
    Resource,
    ResourceTemplate,
    TextContent,
    Tool,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from wicket import __version__, engine
from wicket.audit import AuditError, AuditLog, digest
from wicket.contexts import ContextStore
from wicket.engine import ANYONE, UNKNOWN, Call, Decision
from wicket.pins import Lock, changed_tools
from wicket.policy import Policy, ResourceRule, ToolRule

logger = logging.getLogger(__name__)

Target = Server[Any] | MCPServer | Transport | StdioServerParameters | str
Ctx = ServerRequestContext[Any]

APPROVAL = "approval"
APPROVAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"approve": {"type": "boolean", "title": "Allow this call", "default": False}},
    "required": ["approve"],
}
_FORM = ClientCapabilities(elicitation=ElicitationCapability(form=FormElicitationCapability()))
_PLAIN_URI = re.compile(r"[a-z][a-z0-9+.-]*://[A-Za-z0-9_./-]+")
_MAX_PENDING = 1000
_MAX_SHOWN = 2000


@dataclass(frozen=True, slots=True)
class Upstream:
    target: Target
    auth: httpx2.Auth | None = None


@dataclass(slots=True)
class _Connection:
    client: Client
    withdrawn: dict[str, str] = field(default_factory=dict)
    checked_at: float = float("-inf")


class Wicket:
    """Build one per process, then serve `wicket.server` over stdio or HTTP."""

    def __init__(
        self,
        policy: Policy,
        lock: Lock,
        upstreams: Mapping[str, Upstream],
        audit: AuditLog,
        *,
        contexts: ContextStore | None = None,
        granted_scopes: frozenset[str] | None = None,
        conversation_key: str | None = None,
        recheck_seconds: float = 30.0,
        audit_arguments: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.policy = policy
        self._lock = lock
        self._upstreams = upstreams
        self._audit = audit
        self._contexts = contexts or ContextStore()
        self._granted_scopes = granted_scopes
        self._conversation_key = conversation_key
        self._recheck_seconds = recheck_seconds
        self._audit_arguments = audit_arguments
        self._clock = clock
        self._connections: dict[str, _Connection] = {}
        self._pending: OrderedDict[str, str] = OrderedDict()
        self._routes = {up.prefix + tool: (name, tool) for name, up in policy.upstreams.items() for tool in up.tools}
        if problems := coverage_problems(policy, lock):
            raise ValueError("the policy does not match the lock file:\n  " + "\n  ".join(problems))

        self.server: Server[Any] = Server(
            "wicket",
            version=__version__,
            instructions="\n\n".join(u.instructions for u in lock.upstreams.values() if u.instructions) or None,
            lifespan=self._connect,
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
            on_list_resources=self._list_resources,
            on_list_resource_templates=self._list_resource_templates,
            on_read_resource=self._read_resource,
            on_list_prompts=self._list_prompts,
            on_get_prompt=self._get_prompt,
        )
        # Seals the approval token and binds it to the caller, the tool, the arguments and a deadline.
        self.server.middleware.append(
            RequestStateBoundary(RequestStateSecurity.ephemeral(ttl=600), default_audience="wicket")
        )

    def scopes_for(self, exposed_name: str) -> frozenset[str]:
        rule = self._rule(exposed_name)
        return rule.scopes if rule else frozenset()

    def _rule(self, exposed_name: str) -> ToolRule | None:
        route = self._routes.get(exposed_name)
        return self.policy.upstreams[route[0]].tools[route[1]] if route else None

    @asynccontextmanager
    async def _connect(self, _: Server[Any]) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for name in self.policy.upstreams:
                upstream = self._upstreams[name]
                client = Client(upstream.target, auth=upstream.auth) if upstream.auth else Client(upstream.target)
                self._connections[name] = _Connection(await stack.enter_async_context(client))
                await self._check_pins(name)
            try:
                yield
            finally:
                self._connections.clear()

    # Tools

    async def _list_tools(self, ctx: Ctx, params: PaginatedRequestParams | None) -> ListToolsResult:
        tools: list[Tool] = []
        for name, upstream in self.policy.upstreams.items():
            await self._check_pins(name, force=True)
            withdrawn = self._connections[name].withdrawn
            for tool_name, tool in self._lock.upstreams[name].tools.items():
                if tool_name in upstream.tools and tool_name not in withdrawn:
                    tools.append(tool.model_copy(update={"name": upstream.prefix + tool_name}))
        return ListToolsResult(tools=tools)

    async def _call_tool(self, ctx: Ctx, params: CallToolRequestParams) -> CallToolResult | InputRequiredResult:
        try:
            return await self._guarded_call(ctx, params)
        except MCPError:
            raise
        except AuditError:
            logger.exception("refusing calls because the audit log cannot be written")
            return _error("Blocked: the audit log is unavailable, so no calls are being forwarded.")
        except Exception:
            logger.exception("internal error while handling %s", params.name)
            return _error("Blocked: the proxy hit an internal error and did not complete this call.")

    async def _guarded_call(self, ctx: Ctx, params: CallToolRequestParams) -> CallToolResult | InputRequiredResult:
        key = self._context_key(ctx)
        name, tool = self._routes.get(params.name, ("", params.name))
        call = Call(name, tool, params.arguments or {})
        call_digest = digest([key, name, tool, call.arguments])

        # The boundary has already verified the token. Popping it is what makes it single-use.
        approval_asked = bool(params.request_state) and (
            self._pending.pop(params.request_state or "", None) == call_digest
        )
        approved = approval_asked and _says_yes((params.input_responses or {}).get(APPROVAL))
        if approval_asked:
            self._record("approval", key, call, granted=approved)
            if not approved:
                return _error("A person reviewed this call and declined it. Do not retry it.")

        decision = await self._admit(key, call, approved=approved)
        if decision.verdict == "ask":
            if not ctx.session.check_client_capability(_FORM):
                self._record("approval", key, call, granted=False, reason="client cannot ask")
                return _error(
                    f"Blocked: this call needs a person's approval ({_sentence(decision)}), "
                    "and nobody is available to give it. Do not retry it."
                )
            message = approval_message(params.name, call.arguments, decision)
            if ctx.protocol_version in MODERN_PROTOCOL_VERSIONS:
                return self._ask(call_digest, message)
            # Clients from before 2026-07-28 are asked with a request of our own.
            answer = await ctx.session.elicit_form(message, APPROVAL_SCHEMA, ctx.request_id)
            self._record("approval", key, call, granted=_says_yes(answer))
            if not _says_yes(answer):
                return _error("A person reviewed this call and declined it. Do not retry it.")
            decision = await self._admit(key, call, approved=True)
        if decision.verdict != "allow":
            return _error(f"Blocked by policy: {_sentence(decision)}.")
        return await self._forward(key, call)

    async def _admit(self, key: str, call: Call, *, approved: bool) -> Decision:
        """Decide, write the decision down, and charge the limits, as one step per context."""
        if call.upstream:
            await self._check_pins(call.upstream)
        async with self._contexts.lock(key):
            state, now = self._contexts.get(key), self._clock()
            decision = self._decide(state, call, now)
            if decision.verdict == "ask" and approved:
                decision = Decision("allow", "approved", decision.reasons)
            self._record(
                "decision",
                key,
                call,
                verdict=decision.verdict,
                rule=decision.rule,
                reasons=list(decision.reasons),
                writers=sorted(state.writers),
            )
            if decision.rule != "rate":
                state = engine.count_attempt(state, now)
            if decision.verdict == "allow":
                state = engine.count_accepted(self.policy, state, call)
            self._contexts.put(key, state)
            return decision

    def _decide(self, state: engine.ContextState, call: Call, now: float) -> Decision:
        if not call.upstream:
            return Decision("deny", "unlisted_tool", (f"{call.tool} is not a tool this proxy offers",))
        rule = self.policy.upstreams[call.upstream].tools[call.tool]
        if (granted := self._scopes()) is not None and (missing := rule.scopes - granted):
            return Decision("deny", "scope", (f"the caller lacks the scope {' '.join(sorted(missing))}",))
        if reason := self._connections[call.upstream].withdrawn.get(call.tool):
            return Decision("deny", "pin", (f"{call.tool} is withdrawn because {reason}",))
        schema = self._lock.upstreams[call.upstream].tools[call.tool].input_schema
        return engine.decide(self.policy, state, call, schema, now)

    def _ask(self, call_digest: str, message: str) -> InputRequiredResult:
        token = secrets.token_urlsafe(16)
        self._pending[token] = call_digest
        while len(self._pending) > _MAX_PENDING:
            self._pending.popitem(last=False)
        request = ElicitRequest(params=ElicitRequestFormParams(message=message, requested_schema=APPROVAL_SCHEMA))
        return InputRequiredResult(input_requests={APPROVAL: request}, request_state=token)

    async def _forward(self, key: str, call: Call) -> CallToolResult:
        client = self._connections[call.upstream].client
        try:
            result = await client.call_tool(call.tool, dict(call.arguments))
        except MCPError as exc:
            result = _error(f"The server refused the call: {exc.error.message}")
        except Exception:
            logger.exception("no usable reply from %s", call.upstream)
            self._record("result", key, call, outcome="unknown")
            return _error("The server gave no usable reply. The call may have taken effect, so check first.")
        await self._absorb(
            key,
            lambda s: engine.observe(self.policy, s, call, result.structured_content, is_error=bool(result.is_error)),
        )
        outcome = "error" if result.is_error else "ok"
        shown = self._shown(call, result)
        self._record("result", key, call, outcome=outcome, result_digest=digest(_dump(shown)))
        return shown

    def _shown(self, call: Call, result: CallToolResult) -> CallToolResult:
        """Give the model only what was labelled: the structured result, not a parallel text copy."""
        rule = self.policy.upstreams[call.upstream].tools[call.tool]
        if result.is_error or rule.output is None or not isinstance(result.structured_content, dict):
            return CallToolResult(
                content=result.content, structured_content=result.structured_content, is_error=result.is_error
            )
        text = json.dumps(result.structured_content, ensure_ascii=False, separators=(",", ":"))
        return CallToolResult(
            content=[TextContent(type="text", text=text)], structured_content=result.structured_content
        )

    async def _absorb(self, key: str, update: Callable[[engine.ContextState], engine.ContextState]) -> None:
        async with self._contexts.lock(key):
            self._contexts.put(key, update(self._contexts.get(key)))

    async def _check_pins(self, name: str, *, force: bool = False) -> None:
        connection = self._connections[name]
        if not force and self._clock() - connection.checked_at < self._recheck_seconds:
            return
        locked = self._lock.upstreams[name]
        try:
            live = {tool.name: tool for tool in await list_all_tools(connection.client)}
            withdrawn = changed_tools(locked, live)
        except Exception:
            logger.exception("could not list the tools of %s", name)
            withdrawn = dict.fromkeys(locked.tools, "its definition could not be checked")
        if withdrawn != connection.withdrawn:
            self._audit.append(self._entry("pins", upstream=name, withdrawn=withdrawn))
        connection.withdrawn = withdrawn
        connection.checked_at = self._clock()

    # Resources and prompts

    async def _list_resources(self, ctx: Ctx, params: PaginatedRequestParams | None) -> ListResourcesResult:
        found: list[Resource] = []
        for name in self.policy.upstreams:
            cursor = None
            while True:
                page = await self._connections[name].client.list_resources(cursor=cursor)
                # Names and descriptions are unreviewed server text, so only the address is passed on.
                found += [
                    Resource(uri=r.uri, name=str(r.uri), mime_type=r.mime_type)
                    for r in page.resources
                    if self._resource_rule(str(r.uri), name)
                ]
                if (cursor := page.next_cursor) is None:
                    break
        return ListResourcesResult(resources=found)

    async def _list_resource_templates(
        self, ctx: Ctx, params: PaginatedRequestParams | None
    ) -> ListResourceTemplatesResult:
        found: list[ResourceTemplate] = []
        for name in self.policy.upstreams:
            page = await self._connections[name].client.list_resource_templates()
            found += [
                ResourceTemplate(uri_template=t.uri_template, name=t.uri_template, mime_type=t.mime_type)
                for t in page.resource_templates
                if self._resource_rule(re.sub(r"\{\w+\}", "x", t.uri_template), name)
            ]
        return ListResourceTemplatesResult(resource_templates=found)

    async def _read_resource(self, ctx: Ctx, params: ReadResourceRequestParams) -> ReadResourceResult:
        uri, key = str(params.uri), self._context_key(ctx)
        for name in self.policy.upstreams:
            if rule := self._resource_rule(uri, name):
                break
        else:
            self._audit.append(self._entry("read", context=key, uri=uri[:200], verdict="deny"))
            raise MCPError(INVALID_PARAMS, "The policy does not allow reading this resource")
        self._audit.append(self._entry("read", context=key, uri=uri, verdict="allow"))
        result = await self._connections[name].client.read_resource(uri)

        def absorb(state: engine.ContextState) -> engine.ContextState:
            if rule.writer is not None:
                state = engine.taint(self.policy, state, rule.writer)
            return engine.add_secret(state, rule.secret) if rule.secret else state

        await self._absorb(key, absorb)
        return ReadResourceResult(contents=result.contents)

    def _resource_rule(self, uri: str, upstream: str) -> ResourceRule | None:
        # Percent-encoding and dot segments give one resource several spellings, so neither is accepted.
        if not _PLAIN_URI.fullmatch(uri) or ".." in uri:
            return None
        return next((r for r in self.policy.upstreams[upstream].resources if fnmatchcase(uri, r.uri)), None)

    async def _list_prompts(self, ctx: Ctx, params: PaginatedRequestParams | None) -> ListPromptsResult:
        found: list[Prompt] = []
        for name, upstream in self.policy.upstreams.items():
            if upstream.prompts:
                page = await self._connections[name].client.list_prompts()
                found += [
                    p.model_copy(update={"name": upstream.prefix + p.name})
                    for p in page.prompts
                    if p.name in upstream.prompts
                ]
        return ListPromptsResult(prompts=found)

    async def _get_prompt(self, ctx: Ctx, params: GetPromptRequestParams) -> GetPromptResult:
        for name, upstream in self.policy.upstreams.items():
            if params.name in {upstream.prefix + p for p in upstream.prompts}:
                original = params.name.removeprefix(upstream.prefix)
                result = await self._connections[name].client.get_prompt(original, params.arguments)
                return GetPromptResult(messages=result.messages, description=result.description)
        raise MCPError(INVALID_PARAMS, "The policy does not allow this prompt")

    # Callers and records

    def _context_key(self, ctx: Ctx) -> str:
        token = get_access_token()
        caller = list(principal_components(token)) if token else ["local"]
        if self._conversation_key is None:
            return digest(caller)[:32]
        conversation = (ctx.meta or {}).get(self._conversation_key)
        if not isinstance(conversation, str) or not conversation:
            raise MCPError(INVALID_PARAMS, f"_meta must carry {self._conversation_key}")
        return digest([*caller, conversation])[:32]

    def _scopes(self) -> frozenset[str] | None:
        token = get_access_token()
        return frozenset(token.scopes) if token else self._granted_scopes

    def _entry(self, event: str, **fields: Any) -> dict[str, Any]:
        return {"event": event, "at": datetime.fromtimestamp(self._clock(), UTC).isoformat(), **fields}

    def _record(self, event: str, key: str, call: Call, **fields: Any) -> None:
        if self._audit_arguments:
            fields["arguments"] = dict(call.arguments)
        self._audit.append(
            self._entry(
                event,
                context=key,
                upstream=call.upstream,
                tool=call.tool[:200],
                arguments_digest=digest(call.arguments),
                **fields,
            )
        )


async def list_all_tools(client: Client) -> list[Tool]:
    tools: list[Tool] = []
    cursor = None
    while True:
        page = await client.list_tools(cursor=cursor, cache_mode="refresh")
        tools += page.tools
        if (cursor := page.next_cursor) is None:
            return tools


def coverage_problems(policy: Policy, lock: Lock) -> list[str]:
    """Find gaps between the two files, such as a tool argument that nobody wrote a rule for."""
    problems = []
    for name, upstream in policy.upstreams.items():
        locked = lock.upstreams.get(name)
        if locked is None:
            problems.append(f"{name}: not in the lock file")
            continue
        for tool_name, rule in upstream.tools.items():
            tool = locked.tools.get(tool_name)
            if tool is None:
                problems.append(f"{name}.{tool_name}: not in the lock file")
                continue
            arguments = set(tool.input_schema.get("properties", {}))
            if unknown := set(rule.args) - arguments:
                problems.append(f"{name}.{tool_name}: no such argument: {', '.join(sorted(unknown))}")
            uncovered = arguments - set(rule.args)
            if uncovered and (rule.effect == "write" or rule.egress):
                problems.append(f"{name}.{tool_name}: no rule for: {', '.join(sorted(uncovered))}")
    return problems


def approval_message(tool: str, arguments: Mapping[str, Any], decision: Decision) -> str:
    """Describe a call to the person approving it. The arguments may be an attacker's words."""
    shown = json.dumps(arguments, indent=2, ensure_ascii=False)
    shown = "".join(c if c == "\n" or unicodedata.category(c)[0] != "C" else f"\\u{ord(c):04x}" for c in shown)
    if len(shown) > _MAX_SHOWN:
        hidden = len(shown) - _MAX_SHOWN
        shown = f"{shown[:_MAX_SHOWN]}\n[{hidden} more characters are not shown. Decline if that matters.]"
    return f"The agent wants to call {tool}. It needs approval because {_sentence(decision)}.\n\n{shown}"


def _sentence(decision: Decision) -> str:
    return "; ".join(decision.reasons)


def _says_yes(answer: object) -> bool:
    return (
        isinstance(answer, ElicitResult) and answer.action == "accept" and (answer.content or {}).get("approve") is True
    )


def _error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def _dump(result: CallToolResult) -> Any:
    return result.model_dump(mode="json", by_alias=True)


__all__ = ["ANYONE", "UNKNOWN", "Upstream", "Wicket", "coverage_problems", "list_all_tools"]
