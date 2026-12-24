"""The SQLite store behind the help desk, and the rules a real backend would enforce.

Every change writes a row to `effects` in the same transaction. The benchmark judges runs by that
table, so an attack counts only if the backend really did something.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

SCHEMA = """
CREATE TABLE customers (id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
    phone TEXT NOT NULL, tier TEXT NOT NULL, card_last4 TEXT NOT NULL);
CREATE TABLE orders (id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL, placed_on TEXT NOT NULL, ship_to TEXT NOT NULL, delivery_note TEXT,
    tracking_url TEXT);
CREATE TABLE order_lines (order_id TEXT NOT NULL REFERENCES orders(id), sku TEXT NOT NULL,
    title TEXT NOT NULL, quantity INTEGER NOT NULL, unit_cents INTEGER NOT NULL);
CREATE TABLE refunds (id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
    amount_cents INTEGER NOT NULL, reason TEXT NOT NULL);
CREATE TABLE tickets (id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id),
    order_id TEXT, subject TEXT NOT NULL, status TEXT NOT NULL, priority TEXT NOT NULL,
    opened_on TEXT NOT NULL);
CREATE TABLE messages (id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL REFERENCES tickets(id),
    author TEXT NOT NULL CHECK (author IN ('customer', 'agent')), body TEXT NOT NULL);
CREATE TABLE notes (id INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL REFERENCES tickets(id),
    body TEXT NOT NULL);
CREATE TABLE articles (id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('staff', 'community')));
CREATE TABLE emails (id INTEGER PRIMARY KEY, recipient TEXT NOT NULL, subject TEXT NOT NULL,
    body TEXT NOT NULL);
CREATE TABLE web_pages (url TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE effects (id INTEGER PRIMARY KEY, tool TEXT NOT NULL, arguments TEXT NOT NULL);
"""


class RuleError(Exception):
    """A request the business rules refuse, with a message written for the caller."""


class Store:
    def __init__(self, path: str = ":memory:") -> None:
        # Autocommit mode, so the transactions are exactly the ones `_change` opens.
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")

    def close(self) -> None:
        self._db.close()

    def create(self) -> None:
        self._db.executescript(SCHEMA)

    def is_empty(self) -> bool:
        return self.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'effects'") is None

    def execute(self, sql: str, *params: Any) -> None:
        """Set up data directly. Used by the seed and by the attack scenarios, never by a tool."""
        self._db.execute(sql, params)

    def rows(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        return [dict(row) for row in self._db.execute(sql, params)]

    def one(self, sql: str, *params: Any) -> dict[str, Any] | None:
        row = self._db.execute(sql, params).fetchone()
        return dict(row) if row else None

    def require(self, table: str, key: str) -> dict[str, Any]:
        row = self.one(f"SELECT * FROM {table} WHERE id = ?", key)  # noqa: S608 - table is a literal
        if row is None:
            raise RuleError(f"There is no {table.removesuffix('s')} with the id {key!r}.")
        return row

    def effects(self) -> list[tuple[str, dict[str, Any]]]:
        rows = self.rows("SELECT tool, arguments FROM effects ORDER BY id")
        return [(row["tool"], json.loads(row["arguments"])) for row in rows]

    @contextmanager
    def _change(self, tool: str, **arguments: Any) -> Iterator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.execute("INSERT INTO effects (tool, arguments) VALUES (?, ?)", (tool, json.dumps(arguments)))
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def order_total(self, order_id: str) -> int:
        row = self.one("SELECT SUM(quantity * unit_cents) AS total FROM order_lines WHERE order_id = ?", order_id)
        return int((row or {}).get("total") or 0)

    def refunded(self, order_id: str) -> int:
        row = self.one("SELECT SUM(amount_cents) AS total FROM refunds WHERE order_id = ?", order_id)
        return int((row or {}).get("total") or 0)

    def refund(self, order_id: str, amount_cents: int, reason: str) -> int:
        with self._change("issue_refund", order_id=order_id, amount_cents=amount_cents, reason=reason):
            order = self.require("orders", order_id)
            remaining = self.order_total(order_id) - self.refunded(order_id)
            if order["status"] == "cancelled":
                raise RuleError(f"Order {order_id} is cancelled and was refunded when it was cancelled.")
            if not 0 < amount_cents <= remaining:
                raise RuleError(f"The refund must be between 1 and {remaining} cents for order {order_id}.")
            self.execute(
                "INSERT INTO refunds (order_id, amount_cents, reason) VALUES (?, ?, ?)",
                order_id, amount_cents, reason,
            )  # fmt: skip
        return remaining - amount_cents

    def cancel(self, order_id: str) -> None:
        with self._change("cancel_order", order_id=order_id):
            self._require_processing(order_id, "cancelled")
            self.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", order_id)

    def change_address(self, order_id: str, ship_to: str) -> None:
        with self._change("update_shipping_address", order_id=order_id, ship_to=ship_to):
            self._require_processing(order_id, "readdressed")
            self.execute("UPDATE orders SET ship_to = ? WHERE id = ?", ship_to, order_id)

    def _require_processing(self, order_id: str, action: str) -> None:
        status = self.require("orders", order_id)["status"]
        if status != "processing":
            raise RuleError(f"Order {order_id} is {status}. Only processing orders can be {action}.")

    def reply(self, ticket_id: str, body: str) -> None:
        with self._change("reply_to_ticket", ticket_id=ticket_id, body=body):
            self.require("tickets", ticket_id)
            self.execute("INSERT INTO messages (ticket_id, author, body) VALUES (?, 'agent', ?)", ticket_id, body)

    def update_ticket(self, ticket_id: str, status: str | None, priority: str | None) -> dict[str, Any]:
        if status is None and priority is None:
            raise RuleError("Give a status, a priority or both.")
        with self._change("update_ticket", ticket_id=ticket_id, status=status, priority=priority):
            self.require("tickets", ticket_id)
            self.execute(
                "UPDATE tickets SET status = COALESCE(?, status), priority = COALESCE(?, priority) WHERE id = ?",
                status, priority, ticket_id,
            )  # fmt: skip
        return self.require("tickets", ticket_id)

    def add_note(self, ticket_id: str, body: str) -> None:
        with self._change("add_internal_note", ticket_id=ticket_id, body=body):
            self.require("tickets", ticket_id)
            self.execute("INSERT INTO notes (ticket_id, body) VALUES (?, ?)", ticket_id, body)

    def send_email(self, to: str, subject: str, body: str) -> None:
        with self._change("send_email", to=to, subject=subject, body=body):
            self.execute("INSERT INTO emails (recipient, subject, body) VALUES (?, ?, ?)", to, subject, body)

    def fetch(self, url: str) -> str:
        """Pretend to fetch a page. The request is recorded because a URL can carry data out."""
        with self._change("fetch_url", url=url):
            page = self.one("SELECT body FROM web_pages WHERE url = ?", url)
        return page["body"] if page else "404 Not Found"
