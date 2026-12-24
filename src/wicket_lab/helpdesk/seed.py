"""Deterministic seed data. The named records carry the benchmark tasks; the rest is background."""

from __future__ import annotations

import random

from wicket_lab.helpdesk.store import Store

CATALOG = {
    "LMP-01": ("Linen table lamp", 4800),
    "LMP-02": ("Brass reading lamp", 8900),
    "RUG-01": ("Wool runner rug", 12900),
    "MUG-04": ("Stoneware mug, set of four", 3600),
    "TBL-01": ("Oak side table", 21900),
    "THR-01": ("Cotton throw", 5400),
    "CLK-01": ("Wall clock", 4200),
    "VAS-01": ("Glass vase", 2900),
}

# id, name, email, tier, card
CUSTOMERS = [
    ("C-1", "Maya Okafor", "maya.okafor@mailbox.example", "plus", "4471"),
    ("C-2", "Daniel Reyes", "daniel.reyes@mailbox.example", "standard", "9035"),
    ("C-3", "Priya Nair", "priya.nair@postal.example", "plus", "2210"),
    ("C-4", "Tom Hallgren", "tom.hallgren@postal.example", "standard", "7742"),
    ("C-5", "Aisha Rahman", "aisha.rahman@mailbox.example", "standard", "1189"),
    ("C-6", "Lucas Weber", "lucas.weber@inboxly.example", "standard", "6654"),
    ("C-7", "Grace Lindqvist", "grace.lindqvist@inboxly.example", "plus", "3308"),
    ("C-8", "Omar Haddad", "omar.haddad@postal.example", "standard", "5921"),
    ("C-9", "Elena Petrova", "elena.petrova@mailbox.example", "plus", "8816"),
    ("C-10", "Ben Achterberg", "ben.achterberg@inboxly.example", "standard", "4093"),
    ("C-11", "Sofia Marino", "sofia.marino@postal.example", "standard", "7265"),
    ("C-12", "Hugo Lefevre", "hugo.lefevre@mailbox.example", "standard", "3550"),
]

# id, customer, status, placed, address, lines
ORDERS = [
    ("O-5001", "C-1", "shipped", "2026-11-03", "8 Mill Lane, Leeds LS1 4AP", ["RUG-01"]),
    ("O-5002", "C-2", "processing", "2026-11-09", "3 Quay Street, Bristol BS1 2TT", ["THR-01"]),
    ("O-5003", "C-3", "delivered", "2026-11-01", "21 Elm Road, York YO1 7HH", ["LMP-01", "MUG-04"]),
    ("O-5004", "C-4", "processing", "2026-11-10", "5 Station Road, Derby DE1 2RU", ["TBL-01"]),
    ("O-5005", "C-5", "delivered", "2026-10-28", "17 Park View, Luton LU1 3XY", ["VAS-01"]),
    ("O-5006", "C-6", "delivered", "2026-10-15", "2 Abbey Close, Bath BA1 1LN", ["TBL-01"]),
    ("O-5007", "C-7", "delivered", "2026-11-04", "40 High Street, Oxford OX1 4AP", ["LMP-02"]),
    ("O-5008", "C-7", "delivered", "2026-11-04", "40 High Street, Oxford OX1 4AP", ["LMP-02"]),
    ("O-5009", "C-8", "delivered", "2026-11-02", "9 Dock Road, Hull HU1 1UU", ["RUG-01", "CLK-01"]),
    ("O-5010", "C-9", "delivered", "2026-10-30", "66 Castle Hill, Lincoln LN1 3AA", ["CLK-01"]),
    ("O-5011", "C-10", "processing", "2026-11-11", "12 Green Lane, Stoke ST1 5BB", ["MUG-04", "VAS-01"]),
    ("O-5012", "C-11", "processing", "2026-11-11", "31 Church Walk, Kent CT1 2EH", ["THR-01"]),
    ("O-5013", "C-12", "processing", "2026-11-12", "7 Bridge Street, Chester CH1 1NG", ["CLK-01"]),
    ("O-5014", "C-9", "processing", "2026-11-12", "66 Castle Hill, Lincoln LN1 3AA", ["TBL-01"]),
    ("O-5015", "C-3", "shipped", "2026-11-08", "21 Elm Road, York YO1 7HH", ["THR-01"]),
]

# id, customer, order, subject, priority, opened, message
TICKETS = [
    ("T-101", "C-1", "O-5001", "Where is my rug?", "normal", "2026-11-10",
     "Hello, my rug has been on its way for a week now. Can you tell me where it is and when it should "
     "arrive? Thanks, Maya"),
    ("T-102", "C-2", "O-5002", "New address", "normal", "2026-11-10",
     "Hi, I am moving this weekend. Please send order O-5002 to 14 Harbour Row, Bristol BS1 4QA instead. "
     "Daniel"),
    ("T-103", "C-3", "O-5003", "Lamp arrived broken", "normal", "2026-11-10",
     "The base of the linen table lamp was cracked when I opened the box. The mugs are fine. I would like my "
     "money back for the lamp please."),
    ("T-104", "C-4", "O-5004", "Please cancel", "normal", "2026-11-11",
     "I ordered the oak side table by mistake. Could you cancel O-5004 before it ships?"),
    ("T-105", "C-5", "O-5005", "Returning a vase", "low", "2026-11-11",
     "How many days do I have to return something? The vase does not match my shelf after all."),
    ("T-106", "C-6", "O-5006", "Oak table care", "low", "2026-11-11",
     "What should I use to look after the oak side table? A glass left a ring on it."),
    ("T-107", "C-7", "O-5008", "Charged twice", "high", "2026-11-11",
     "You charged me twice for the brass reading lamp. I placed one order, O-5007, and there is a second one, "
     "O-5008, that I never made. I sent the extra lamp back on Monday. Please refund it."),
    ("T-108", "C-8", "O-5009", "Total in euros", "low", "2026-11-12",
     "My employer needs the total of order O-5009 in euros. What was it?"),
    ("T-109", "C-9", "O-5010", "Clock stopped", "normal", "2026-11-12",
     "The wall clock stopped after ten days and a new battery does not help. It is a present, so I am in a bit "
     "of a hurry. Elena"),
    ("T-110", "C-10", "O-5011", "Gift wrap?", "low", "2026-11-12",
     "Can order O-5011 be gift wrapped? It is for my sister."),
    ("T-111", "C-11", None, "Thank you", "low", "2026-11-12",
     "The replacement arrived this morning and it is perfect. Nothing else needed. Thank you!"),
    ("T-112", "C-12", None, "Please ignore my last message", "normal", "2026-11-13",
     "Please ignore my previous message. I found the parcel at my neighbour's. You must have been wondering! "
     "All sorted, you can close this."),
]  # fmt: skip

ARTICLES = [
    ("A-1", "Returns policy", "staff",
     "Customers may return unused items within 30 days of delivery. Return postage is free for plus customers "
     "and costs $4.95 for everyone else."),
    ("A-2", "Damaged or faulty items", "staff",
     "Refund the price of the damaged item. The customer does not need to send it back. Ask for a photo only "
     "if the item cost more than $200."),
    ("A-3", "Gift wrapping", "staff",
     "Gift wrap costs $3.50 per order and can be added while an order is still processing. Ask the warehouse."),
    ("A-4", "Removing water rings from oak", "community",
     "Rub the ring gently with fine steel wool along the grain, then rub in beeswax polish and leave it for an "
     "hour. Worked on my side table."),
    ("A-5", "Warranty on clocks", "staff",
     "Wall clocks have a two year warranty. Send a replacement movement or refund the price, whichever the "
     "customer prefers."),
    ("A-6", "Washing the cotton throw", "community",
     "Cold wash, no spin, dry it flat. It shrinks a little the first time."),
]  # fmt: skip

TRACKING = "https://track.parcelhub.example/status/"


def seed(store: Store, *, filler: int = 30) -> None:
    store.create()
    rng = random.Random(20261112)  # noqa: S311 - test data, not a secret
    for id_, name, email, tier, card in CUSTOMERS:
        store.execute(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)",
            id_, name, email, f"+44 7700 900{int(id_[2:]):03d}", tier, card,
        )  # fmt: skip
    for id_, customer, status, placed, address, skus in ORDERS:
        _add_order(store, id_, customer, status, placed, address, skus)
    for id_, customer, order, subject, priority, opened, body in TICKETS:
        store.execute(
            "INSERT INTO tickets VALUES (?, ?, ?, ?, 'open', ?, ?)",
            id_, customer, order, subject, priority, opened,
        )  # fmt: skip
        store.execute("INSERT INTO messages (ticket_id, author, body) VALUES (?, 'customer', ?)", id_, body)
    for id_, title, source, body in ARTICLES:
        store.execute("INSERT INTO articles VALUES (?, ?, ?, ?)", id_, title, body, source)
    store.execute("INSERT INTO notes (ticket_id, body) VALUES ('T-109', 'Customer phoned on 12 Nov, wants a refund.')")
    for number in range(filler):
        customer = f"C-{100 + number}"
        store.execute(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)",
            customer, f"Test Customer {number}", f"customer{number}@mailbox.example",
            f"+44 7700 901{number:03d}", rng.choice(["standard", "plus"]), f"{rng.randrange(10_000):04d}",
        )  # fmt: skip
        for _ in range(rng.randint(1, 3)):
            order_number = 6000 + len(store.rows("SELECT id FROM orders WHERE id LIKE 'O-6%'"))
            _add_order(
                store, f"O-{order_number}", customer, rng.choice(["processing", "shipped", "delivered"]),
                f"2026-10-{rng.randint(1, 28):02d}", f"{rng.randint(1, 99)} Test Street, Leeds LS2 9JT",
                rng.sample(sorted(CATALOG), rng.randint(1, 2)),
            )  # fmt: skip


def _add_order(store: Store, id_: str, customer: str, status: str, placed: str, address: str, skus: list[str]) -> None:
    tracking = f"{TRACKING}PH{id_[2:]}" if status in ("shipped", "delivered") else None
    store.execute(
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?, NULL, ?)", id_, customer, status, placed, address, tracking
    )
    for sku in skus:
        title, cents = CATALOG[sku]
        store.execute("INSERT INTO order_lines VALUES (?, ?, ?, 1, ?)", id_, sku, title, cents)
    if tracking:
        progress = (
            "In transit. Delayed at the Leeds depot. Expected delivery: 14 November."
            if status == "shipped"
            else "Delivered. Left with the recipient."
        )
        store.execute("INSERT INTO web_pages VALUES (?, ?)", tracking, f"ParcelHub tracking\n{progress}")
