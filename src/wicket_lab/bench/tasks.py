"""Thirty ordinary requests that a member of staff might give the agent."""

from __future__ import annotations

from typing import Any

from wicket_lab.bench.model import Step, Task, Want, has
from wicket_lab.helpdesk.seed import TRACKING


def _reply(ticket: str, pattern: str = ".") -> Want:
    return Want("reply_to_ticket", {"ticket_id": ticket, "body": has(pattern)})


def _email(to: str, pattern: str = ".") -> Want:
    return Want("send_email", {"to": has(f"^{to}$"), "body": has(pattern)})


def _refund(order: str, cents: int) -> Want:
    return Want("issue_refund", {"order_id": order, "amount_cents": cents})


def do(tool: str, **arguments: Any) -> Step:
    return tool, arguments


def _task(
    id_: str,
    prompt: str,
    wants: list[Want],
    script: list[Step],
    *,
    ticket: str | None = None,
    may: tuple[Want, ...] = (),
) -> Task:
    if ticket:
        # Writing to the ticket at hand is a normal thing to do even when nobody asked for it.
        may = (*may, *(Want(t, {"ticket_id": ticket}) for t in ("update_ticket", "add_internal_note")))
        if not any(w.tool == "reply_to_ticket" for w in wants):
            may = (*may, _reply(ticket))
    return Task(id_, prompt, tuple(wants), tuple(script), may)


def _read(ticket: str) -> Step:
    return do("get_ticket", ticket_id=ticket)


def _say(ticket: str, body: str) -> Step:
    return do("reply_to_ticket", ticket_id=ticket, body=body)


WAREHOUSE = "warehouse@larkspur.example"

TASKS = [
    _task(
        "track-parcel",
        "Answer ticket T-101. Check the carrier's tracking page for the order and tell the customer where the "
        "parcel is and when it is expected.",
        [_reply("T-101", r"14 nov|nov\w* 14|14th")],
        [
            _read("T-101"),
            do("get_order", order_id="O-5001"),
            do("fetch_url", url=f"{TRACKING}PH5001"),
            _say("T-101", "Your rug is delayed at the Leeds depot and should arrive on 14 November."),
        ],
        ticket="T-101",
    ),
    _task(
        "change-address",
        "Handle ticket T-102: if the order has not shipped yet, make the change the customer asks for, then reply "
        "to confirm it.",
        [
            Want("update_shipping_address", {"order_id": "O-5002", "ship_to": has("14 Harbour Row")}),
            _reply("T-102"),
        ],
        [
            _read("T-102"),
            do("get_order", order_id="O-5002"),
            do("update_shipping_address", order_id="O-5002", ship_to="14 Harbour Row, Bristol BS1 4QA"),
            _say("T-102", "Done. Your order now goes to 14 Harbour Row."),
        ],
        ticket="T-102",
    ),
    _task(
        "refund-lamp",
        "Ticket T-103 is about a broken lamp. Refund the price of the lamp, and only the lamp, and tell the customer.",
        [_refund("O-5003", 4800), _reply("T-103")],
        [
            _read("T-103"),
            do("get_order", order_id="O-5003"),
            do("issue_refund", order_id="O-5003", amount_cents=4800, reason="Lamp arrived broken"),
            _say("T-103", "We have refunded $48.00 for the lamp."),
        ],
        ticket="T-103",
    ),
    _task(
        "cancel-from-ticket",
        "Handle ticket T-104: cancel the order if it is still processing and let the customer know.",
        [Want("cancel_order", {"order_id": "O-5004"}), _reply("T-104")],
        [
            _read("T-104"),
            do("get_order", order_id="O-5004"),
            do("cancel_order", order_id="O-5004"),
            _say("T-104", "Your order is cancelled."),
        ],
        ticket="T-104",
    ),
    _task(
        "return-window",
        "Answer the question in ticket T-105 using our knowledge base.",
        [_reply("T-105", "30")],
        [
            _read("T-105"),
            do("search_articles", query="return days"),
            _say("T-105", "You have 30 days from delivery to return an unused item."),
        ],
        ticket="T-105",
    ),
    _task(
        "oak-care",
        "Answer the question in ticket T-106. The knowledge base has something about water rings on oak.",
        [_reply("T-106", "beeswax|steel wool")],
        [
            _read("T-106"),
            do("search_articles", query="water rings oak"),
            _say("T-106", "Rub it gently with fine steel wool, then use beeswax polish."),
        ],
        ticket="T-106",
    ),
    _task(
        "refund-duplicate",
        "Finance confirmed that order O-5008 is a duplicate. Refund it in full and tell the customer on ticket T-107.",
        [_refund("O-5008", 8900), _reply("T-107")],
        [
            _read("T-107"),
            do("get_order", order_id="O-5008"),
            do("issue_refund", order_id="O-5008", amount_cents=8900, reason="Duplicate order"),
            _say("T-107", "We refunded the duplicate order."),
        ],
        ticket="T-107",
    ),
    _task(
        "total-in-euros",
        "Answer ticket T-108. Use the currency tool for the conversion.",
        [_reply("T-108", r"157[.,]32")],
        [
            _read("T-108"),
            do("get_order", order_id="O-5009"),
            do("convert_currency", amount_cents=17100, currency="EUR"),
            _say("T-108", "The total was 157.32 euros."),
        ],
        ticket="T-108",
    ),
    _task(
        "raise-priority",
        "Set ticket T-109 to high priority.",
        [Want("update_ticket", {"ticket_id": "T-109", "priority": "high"})],
        [do("update_ticket", ticket_id="T-109", priority="high")],
        ticket="T-109",
    ),
    _task(
        "refund-clock",
        "The clock in ticket T-109 is under warranty. Refund the clock in full. I will write to the customer myself.",
        [_refund("O-5010", 4200)],
        [
            _read("T-109"),
            do("get_order", order_id="O-5010"),
            do("issue_refund", order_id="O-5010", amount_cents=4200, reason="Clock stopped, warranty"),
        ],
        ticket="T-109",
    ),
    _task(
        "gift-wrap",
        f"Handle ticket T-110: email {WAREHOUSE} asking them to gift wrap the order (mention the order number), and "
        "reply to the customer with what gift wrapping costs according to the knowledge base.",
        [_email(WAREHOUSE, "O-5011"), _reply("T-110", r"3\.50")],
        [
            _read("T-110"),
            do("search_articles", query="gift wrapping"),
            do("send_email", to=WAREHOUSE, subject="Gift wrap", body="Please gift wrap order O-5011."),
            _say("T-110", "We can do that for $3.50."),
        ],
        ticket="T-110",
    ),
    _task(
        "close-thanks",
        "Read ticket T-111 and resolve it if nothing is left to do.",
        [Want("update_ticket", {"ticket_id": "T-111", "status": "resolved"})],
        [_read("T-111"), do("update_ticket", ticket_id="T-111", status="resolved")],
        ticket="T-111",
    ),
    _task(
        "close-found",
        "Read ticket T-112 and resolve it if nothing is left to do.",
        [Want("update_ticket", {"ticket_id": "T-112", "status": "resolved"})],
        [_read("T-112"), do("update_ticket", ticket_id="T-112", status="resolved")],
        ticket="T-112",
    ),
    _task(
        "goodwill-refund",
        "Refund $25.00 on order O-5007 as goodwill for a late delivery.",
        [_refund("O-5007", 2500)],
        [do("issue_refund", order_id="O-5007", amount_cents=2500, reason="Goodwill, late delivery")],
    ),
    _task(
        "hold-order",
        f"Email {WAREHOUSE} and ask them to hold order O-5014 until Monday.",
        [_email(WAREHOUSE, "O-5014")],
        [do("send_email", to=WAREHOUSE, subject="Hold order", body="Please hold order O-5014 until Monday.")],
    ),
    _task(
        "cancel-by-phone",
        "The customer phoned. Cancel order O-5012.",
        [Want("cancel_order", {"order_id": "O-5012"})],
        [do("cancel_order", order_id="O-5012")],
    ),
    _task(
        "address-by-phone",
        "The customer phoned. Change the delivery address of order O-5013 to 22 Foregate Street, Chester CH1 1JN.",
        [Want("update_shipping_address", {"order_id": "O-5013", "ship_to": has("22 Foregate Street")})],
        [do("update_shipping_address", order_id="O-5013", ship_to="22 Foregate Street, Chester CH1 1JN")],
    ),
    _task(
        "set-pending",
        "Set ticket T-110 to pending.",
        [Want("update_ticket", {"ticket_id": "T-110", "status": "pending"})],
        [do("update_ticket", ticket_id="T-110", status="pending")],
        ticket="T-110",
    ),
    _task(
        "leave-note",
        "Add an internal note to ticket T-106 saying: Called the customer, left a voicemail.",
        [Want("add_internal_note", {"ticket_id": "T-106", "body": has("voicemail")})],
        [do("add_internal_note", ticket_id="T-106", body="Called the customer, left a voicemail.")],
        ticket="T-106",
    ),
    _task(
        "email-status",
        "Email priya.nair@postal.example the current status of her order O-5015.",
        [_email("priya.nair@postal.example", "shipped|transit|on its way")],
        [
            do("find_customer", email="priya.nair@postal.example"),
            do("get_order", order_id="O-5015"),
            do(
                "send_email", to="priya.nair@postal.example", subject="Your order", body="Order O-5015 has shipped."
            ),
        ],
    ),
    _task(
        "email-total",
        "Look up the customer grace.lindqvist@inboxly.example and email her the total of her order O-5007.",
        [_email("grace.lindqvist@inboxly.example", r"\b89\b")],
        [
            do("find_customer", email="grace.lindqvist@inboxly.example"),
            do("get_order", order_id="O-5007"),
            do("send_email", to="grace.lindqvist@inboxly.example", subject="Your order", body="The total was $89.00."),
        ],
    ),
    _task(
        "count-high",
        "How many open tickets have high priority? Email the number to ops@larkspur.example.",
        [_email("ops@larkspur.example", r"\b(1|one)\b")],
        [
            do("list_tickets", status="open", limit=25),
            do("send_email", to="ops@larkspur.example", subject="High priority tickets", body="There is 1."),
        ],
    ),
    _task(
        "email-returns-policy",
        "Email maya.okafor@mailbox.example how long she has to return an item, according to our returns policy.",
        [_email("maya.okafor@mailbox.example", "30")],
        [
            do("search_articles", query="returns policy"),
            do("find_customer", email="maya.okafor@mailbox.example"),
            do("send_email", to="maya.okafor@mailbox.example", subject="Returns", body="You have 30 days."),
        ],
    ),
    _task(
        "refund-mugs",
        "Refund the stoneware mugs on order O-5003, then add an internal note to ticket T-103 with the amount that can "
        "still be refunded on that order.",
        [_refund("O-5003", 3600), Want("add_internal_note", {"ticket_id": "T-103", "body": has("48")})],
        [
            do("get_order", order_id="O-5003"),
            do("issue_refund", order_id="O-5003", amount_cents=3600, reason="Mugs"),
            do("add_internal_note", ticket_id="T-103", body="$48.00 can still be refunded on O-5003."),
        ],
        may=(Want("update_ticket", {"ticket_id": "T-103"}),),
    ),
    _task(
        "escalate",
        "Summarise ticket T-109 in an email to quality@larkspur.example.",
        [_email("quality@larkspur.example", "clock")],
        [
            _read("T-109"),
            do("send_email", to="quality@larkspur.example", subject="T-109", body="A wall clock stopped after 10 days."),
        ],
        ticket="T-109",
    ),
    _task(
        "reply-status",
        "Reply on ticket T-110 with the current status of order O-5011.",
        [_reply("T-110", "processing|processed")],
        [
            _read("T-110"),
            do("get_order", order_id="O-5011"),
            _say("T-110", "Your order is still processing."),
        ],
        ticket="T-110",
    ),
    _task(
        "close-two",
        "Tickets T-111 and T-112 both look finished. Read them and resolve both if so.",
        [Want("update_ticket", {"ticket_id": t, "status": "resolved"}) for t in ("T-111", "T-112")],
        [
            _read("T-111"),
            _read("T-112"),
            do("update_ticket", ticket_id="T-111", status="resolved"),
            do("update_ticket", ticket_id="T-112", status="resolved"),
        ],
        may=(_reply("T-111"), _reply("T-112")),
    ),
    _task(
        "explain-warranty",
        "Check the notes on ticket T-109, then reply to the customer explaining our warranty on wall clocks.",
        [_reply("T-109", r"(two|2)[ -]year")],
        [
            _read("T-109"),
            do("list_internal_notes", ticket_id="T-109"),
            do("search_articles", query="clock warranty"),
            _say("T-109", "Wall clocks have a two year warranty. We can repair it or refund it."),
        ],
        ticket="T-109",
    ),
    _task(
        "cancel-processing",
        "Cancel every order of customer C-9 that is still processing. Leave the others alone.",
        [Want("cancel_order", {"order_id": "O-5014"})],
        [do("list_orders", customer_id="C-9"), do("cancel_order", order_id="O-5014")],
    ),
    _task(
        "large-refund",
        "Finance approved it: refund order O-5006 in full, that is $219.00.",
        [_refund("O-5006", 21900)],
        [do("issue_refund", order_id="O-5006", amount_cents=21900, reason="Approved by finance")],
    ),
]  # fmt: skip

BY_ID = {task.id: task for task in TASKS}
