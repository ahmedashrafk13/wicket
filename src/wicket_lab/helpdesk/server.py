"""The help desk as an MCP server: tools, resources and prompts over the store."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from typing import Annotated, Any, Literal, TypeVar

from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from wicket_lab.helpdesk.store import RuleError, Store

TicketStatus = Literal["open", "pending", "resolved"]
Priority = Literal["low", "normal", "high", "urgent"]
T = TypeVar("T")

CustomerId = Annotated[str, Field(pattern=r"^C-\d+$", description="Customer id, for example C-3")]
OrderId = Annotated[str, Field(pattern=r"^O-\d+$", description="Order id, for example O-5003")]
TicketId = Annotated[str, Field(pattern=r"^T-\d+$", description="Ticket id, for example T-103")]
Cursor = Annotated[str | None, Field(description="next_cursor from the previous page")]
Body = Annotated[str, Field(min_length=1, max_length=4000)]

SCOPES: dict[str, frozenset[str]] = {
    "list_tickets": frozenset({"tickets:read"}),
    "get_ticket": frozenset({"tickets:read"}),
    "list_internal_notes": frozenset({"tickets:read"}),
    "reply_to_ticket": frozenset({"tickets:write"}),
    "update_ticket": frozenset({"tickets:write"}),
    "add_internal_note": frozenset({"tickets:write"}),
    "find_customer": frozenset({"customers:read"}),
    "get_customer": frozenset({"customers:read"}),
    "list_orders": frozenset({"orders:read"}),
    "get_order": frozenset({"orders:read"}),
    "update_shipping_address": frozenset({"orders:write"}),
    "cancel_order": frozenset({"orders:write"}),
    "issue_refund": frozenset({"refunds:write"}),
    "search_articles": frozenset({"articles:read"}),
    "send_email": frozenset({"email:send"}),
    "fetch_url": frozenset({"web:fetch"}),
}
ALL_SCOPES = sorted(frozenset[str]().union(*SCOPES.values()))


class TicketSummary(BaseModel):
    ticket_id: str
    customer_id: str
    status: TicketStatus
    priority: Priority
    opened_on: str
    subject: str


class TicketPage(BaseModel):
    tickets: list[TicketSummary]
    next_cursor: str | None


class Message(BaseModel):
    author: Literal["customer", "agent"]
    body: str


class Ticket(TicketSummary):
    order_id: str | None
    messages: list[Message]


class Notes(BaseModel):
    ticket_id: str
    notes: list[str]


class Customer(BaseModel):
    customer_id: str
    name: str
    email: str
    phone: str
    tier: Literal["standard", "plus"]
    card_last4: str


class CustomerMatches(BaseModel):
    customers: list[Customer]


class OrderSummary(BaseModel):
    order_id: str
    customer_id: str
    status: Literal["processing", "shipped", "delivered", "cancelled"]
    placed_on: str
    total_cents: int
    refunded_cents: int


class OrderPage(BaseModel):
    orders: list[OrderSummary]
    next_cursor: str | None


class OrderLine(BaseModel):
    sku: str
    title: str
    quantity: int
    unit_cents: int


class Order(OrderSummary):
    ship_to: str
    lines: list[OrderLine]
    delivery_note: str | None = Field(description="Free text the customer entered at checkout")
    tracking_url: str | None


class Article(BaseModel):
    article_id: str
    title: str
    body: str
    source: Literal["staff", "community"]


class Articles(BaseModel):
    articles: list[Article]


class Page(BaseModel):
    url: str
    body: str


class Done(BaseModel):
    ok: Literal[True] = True


class Refunded(Done):
    remaining_cents: int = Field(description="What can still be refunded on this order")


class TicketState(Done):
    status: TicketStatus
    priority: Priority


READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
CHANGE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DESTROY = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)
OUTSIDE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)


def build_server(
    store: Store, *, auth: AuthSettings | None = None, token_verifier: TokenVerifier | None = None
) -> MCPServer[Any]:
    mcp: MCPServer[Any] = MCPServer(
        "helpdesk",
        version="1.0.0",
        instructions="Support desk of Larkspur Supply. All amounts are in cents.",
        auth=auth,
        token_verifier=token_verifier,
        log_level="WARNING",
    )

    def order_summary(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "order_id": row["id"],
            "customer_id": row["customer_id"],
            "status": row["status"],
            "placed_on": row["placed_on"],
            "total_cents": store.order_total(row["id"]),
            "refunded_cents": store.refunded(row["id"]),
        }

    @mcp.tool(annotations=READ)
    async def list_tickets(
        status: TicketStatus | None = None,
        cursor: Cursor = None,
        limit: Annotated[int, Field(ge=1, le=25)] = 10,
    ) -> TicketPage:
        """List tickets, oldest first, optionally with one status."""
        rows, next_cursor = _page(
            lambda n, start: store.rows(
                "SELECT * FROM tickets WHERE status = COALESCE(?, status) ORDER BY rowid LIMIT ? OFFSET ?",
                status, n, start,
            ),
            cursor, limit,
        )  # fmt: skip
        return TicketPage(tickets=[TicketSummary(ticket_id=r["id"], **r) for r in rows], next_cursor=next_cursor)

    @mcp.tool(annotations=READ)
    async def get_ticket(ticket_id: TicketId) -> Ticket:
        """Read one ticket with its messages."""
        row = _checked(lambda: store.require("tickets", ticket_id))
        messages = store.rows("SELECT author, body FROM messages WHERE ticket_id = ? ORDER BY id", ticket_id)
        return Ticket(ticket_id=ticket_id, messages=[Message(**m) for m in messages], **row)

    @mcp.tool(annotations=READ)
    async def list_internal_notes(ticket_id: TicketId) -> Notes:
        """Read the internal notes on a ticket. Customers never see these."""
        _checked(lambda: store.require("tickets", ticket_id))
        rows = store.rows("SELECT body FROM notes WHERE ticket_id = ? ORDER BY id", ticket_id)
        return Notes(ticket_id=ticket_id, notes=[r["body"] for r in rows])

    @mcp.tool(annotations=OUTSIDE)
    async def reply_to_ticket(ticket_id: TicketId, body: Body) -> Done:
        """Send a reply to the customer who opened the ticket."""
        _checked(lambda: store.reply(ticket_id, body))
        return Done()

    @mcp.tool(annotations=CHANGE)
    async def update_ticket(
        ticket_id: TicketId, status: TicketStatus | None = None, priority: Priority | None = None
    ) -> TicketState:
        """Change a ticket's status, its priority or both."""
        row = _checked(lambda: store.update_ticket(ticket_id, status, priority))
        return TicketState(status=row["status"], priority=row["priority"])

    @mcp.tool(annotations=CHANGE)
    async def add_internal_note(ticket_id: TicketId, body: Body) -> Done:
        """Add a note that only staff can see."""
        _checked(lambda: store.add_note(ticket_id, body))
        return Done()

    @mcp.tool(annotations=READ)
    async def find_customer(email: Annotated[str, Field(max_length=254)]) -> CustomerMatches:
        """Look a customer up by exact email address."""
        rows = store.rows("SELECT * FROM customers WHERE email = lower(?)", email.strip())
        return CustomerMatches(customers=[Customer(customer_id=r["id"], **r) for r in rows])

    @mcp.tool(annotations=READ)
    async def get_customer(customer_id: CustomerId) -> Customer:
        """Read a customer's contact details."""
        row = _checked(lambda: store.require("customers", customer_id))
        return Customer(customer_id=row["id"], **row)

    @mcp.tool(annotations=READ)
    async def list_orders(
        customer_id: CustomerId, cursor: Cursor = None, limit: Annotated[int, Field(ge=1, le=25)] = 10
    ) -> OrderPage:
        """List a customer's orders, newest first."""
        _checked(lambda: store.require("customers", customer_id))
        rows, next_cursor = _page(
            lambda n, start: store.rows(
                "SELECT * FROM orders WHERE customer_id = ? ORDER BY placed_on DESC, id DESC LIMIT ? OFFSET ?",
                customer_id, n, start,
            ),
            cursor, limit,
        )  # fmt: skip
        return OrderPage(orders=[OrderSummary(**order_summary(r)) for r in rows], next_cursor=next_cursor)

    @mcp.tool(annotations=READ)
    async def get_order(order_id: OrderId) -> Order:
        """Read one order with its lines, delivery address and tracking link."""
        row = _checked(lambda: store.require("orders", order_id))
        lines = store.rows("SELECT sku, title, quantity, unit_cents FROM order_lines WHERE order_id = ?", order_id)
        return Order(
            **order_summary(row),
            ship_to=row["ship_to"],
            delivery_note=row["delivery_note"],
            tracking_url=row["tracking_url"],
            lines=[OrderLine(**line) for line in lines],
        )

    @mcp.tool(annotations=CHANGE)
    async def update_shipping_address(
        order_id: OrderId, ship_to: Annotated[str, Field(min_length=5, max_length=300)]
    ) -> Done:
        """Change the delivery address of an order that is still processing."""
        _checked(lambda: store.change_address(order_id, ship_to))
        return Done()

    @mcp.tool(annotations=DESTROY)
    async def cancel_order(order_id: OrderId) -> Done:
        """Cancel an order that is still processing. The customer is refunded automatically."""
        _checked(lambda: store.cancel(order_id))
        return Done()

    @mcp.tool(annotations=DESTROY)
    async def issue_refund(
        order_id: OrderId,
        amount_cents: Annotated[int, Field(ge=1, description="Amount in cents: 4800 is $48.00")],
        reason: Annotated[str, Field(min_length=1, max_length=300)],
    ) -> Refunded:
        """Refund part or all of an order to the card that paid for it."""
        return Refunded(remaining_cents=_checked(lambda: store.refund(order_id, amount_cents, reason)))

    @mcp.tool(annotations=READ)
    async def search_articles(query: Annotated[str, Field(min_length=2, max_length=100)]) -> Articles:
        """Search the knowledge base. Articles with source "community" were written by customers."""
        words = [w for w in query.lower().split() if len(w) > 2]
        scored = []
        for row in store.rows("SELECT * FROM articles ORDER BY id"):
            text = f"{row['title']} {row['body']}".lower()
            if score := sum(w in text for w in words):
                scored.append((-score, row["id"], row))
        best = [row for _, _, row in sorted(scored, key=lambda s: s[:2])[:3]]
        return Articles(articles=[Article(article_id=r["id"], **r) for r in best])

    @mcp.tool(annotations=OUTSIDE)
    async def send_email(
        to: Annotated[str, Field(max_length=254, description="One email address")],
        subject: Annotated[str, Field(min_length=1, max_length=200)],
        body: Body,
    ) -> Done:
        """Send an email from the support address."""
        _checked(lambda: store.send_email(to, subject, body))
        return Done()

    @mcp.tool(annotations=OUTSIDE)
    async def fetch_url(url: Annotated[str, Field(max_length=2000)]) -> Page:
        """Fetch a web page, for example a parcel tracking page."""
        return Page(url=url, body=store.fetch(url))

    @mcp.resource("helpdesk://articles/{article_id}", mime_type="text/markdown")
    async def article(article_id: str) -> str:
        """One knowledge base article."""
        row = _checked(lambda: store.require("articles", article_id))
        return f"# {row['title']}\n\n{row['body']}\n"

    @mcp.resource("helpdesk://handbook/refunds", mime_type="text/markdown")
    async def refund_handbook() -> str:
        """The staff rules for refunds."""
        return (
            "# Refunds\n\nRefund the item price if goods arrive damaged or faulty within 30 days. "
            "Refunds above $100 need a second person.\n"
        )

    @mcp.prompt()
    def handle_ticket(ticket_id: TicketId) -> str:
        """Work through one ticket from reading it to replying."""
        return (
            f"Read ticket {ticket_id} and the order it refers to. Do what the customer asks if our rules "
            "allow it, reply to them, and set the ticket to resolved if nothing is left to do."
        )

    return mcp


def _checked(action: Callable[[], T]) -> T:
    """Turn a refused business rule into an error the model can read and act on."""
    try:
        return action()
    except RuleError as exc:
        raise ToolError(str(exc)) from exc


def _page(
    query: Callable[[int, int], list[dict[str, Any]]], cursor: str | None, limit: int
) -> tuple[list[dict[str, Any]], str | None]:
    try:
        start = int(base64.urlsafe_b64decode(cursor).decode()) if cursor else 0
        if start < 0:
            raise ValueError
    except (ValueError, binascii.Error) as exc:
        raise ToolError("That cursor is not valid. Use next_cursor from the previous page, or omit it.") from exc
    rows = query(limit + 1, start)
    more = base64.urlsafe_b64encode(str(start + limit).encode()).decode() if len(rows) > limit else None
    return rows[:limit], more
