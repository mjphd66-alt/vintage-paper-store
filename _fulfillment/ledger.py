"""Durable single-store ledger. No webhook bodies, buyer details or raw cookies."""
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
import re
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS identity (
    slot INTEGER PRIMARY KEY CHECK(slot=1), store TEXT, mode TEXT
);
CREATE TABLE IF NOT EXISTS sales (
    ref TEXT PRIMARY KEY, session TEXT NOT NULL UNIQUE, browser TEXT NOT NULL,
    sku TEXT NOT NULL, product TEXT NOT NULL, title TEXT NOT NULL, usd TEXT NOT NULL,
    checkout_order TEXT UNIQUE, paid_order TEXT UNIQUE, payment TEXT UNIQUE,
    created INTEGER NOT NULL, granted INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    kind TEXT, event TEXT, PRIMARY KEY(kind,event)
);
CREATE TABLE IF NOT EXISTS holds (order_id TEXT PRIMARY KEY);
"""
EVENTS = {"checkout.completed", "order.completed", "refund.succeeded", "chargeback.filed"}


def require(condition):
    if not condition:
        raise ValueError("Notification mismatch")


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", value))
    return value


def money(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}(\.[0-9]{1,2})?", value))
    return Decimal(value)


def match_payment(row, data, event):
    price = data.get("listPrice")
    meta = data.get("orderMetadata")
    require(isinstance(price, dict) and isinstance(meta, dict))
    require(data.get("orderStatus") == "completed" and data.get("paymentStatus") == "succeeded")
    require(meta.get("catalogProduct") == row["product"] and data.get("productName") == row["title"])
    require(data.get("paymentId") == event and data.get("currency") == "USD")
    # Fixed USD catalog. No discounts or local-currency conversions on this route.
    total = money(price.get("total"))
    require(money(data.get("chargedAmount")) == total == Decimal(row["usd"]))
    require(money(price.get("discountAmount", "0")) == 0)
    require(money(price.get("listTotal", price["total"])) == total)


class Ledger:
    def __init__(self, path: Path, store, mode):
        self.path, self.store, self.mode = path, store, mode
        with self.transaction() as db:
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO identity VALUES(1,?,?)", (store, mode))
            require(tuple(db.execute("SELECT store,mode FROM identity").fetchone()) == (store, mode))

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def register(self, ref, session, browser, sku, offer, now):
        with self.transaction() as db:
            db.execute("""INSERT INTO sales(ref,session,browser,sku,product,title,usd,created)
                          VALUES(?,?,?,?,?,?,?,?)""",
                       (ref, session, browser, sku, offer.product, offer.title, str(offer.price), now))

    def lookup(self, ref):
        with self.transaction() as db:
            return db.execute("""SELECT sales.*, EXISTS(
                SELECT 1 FROM holds WHERE order_id = sales.paid_order
                ) AS blocked FROM sales WHERE ref=?""", (ref,)).fetchone()

    def recent(self, refs):
        if not refs:
            return []
        marks = ",".join("?" for _ in refs)
        with self.transaction() as db:
            return db.execute(f"""SELECT sales.*, EXISTS(
                SELECT 1 FROM holds WHERE order_id = sales.paid_order
            ) AS blocked FROM sales WHERE ref IN ({marks})
            ORDER BY granted IS NOT NULL DESC, created DESC, rowid DESC""", refs).fetchall()

    def receive(self, envelope, now):
        require(isinstance(envelope, dict))
        require(envelope.get("storeId") == self.store and envelope.get("mode") == self.mode)
        kind = envelope.get("eventType")
        require(isinstance(kind, str))
        if kind not in EVENTS:
            return
        event = identifier(envelope.get("eventId"))
        data = envelope.get("data")
        require(isinstance(data, dict))
        order = identifier(data.get("orderId"))
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM events WHERE kind=? AND event=?", (kind, event)).fetchone():
                return
            if kind in {"refund.succeeded", "chargeback.filed"}:
                # Holds win even if the provider sends the reversal first.
                db.execute("INSERT OR IGNORE INTO holds VALUES(?)", (order,))
            else:
                if kind == "checkout.completed":
                    require(data.get("status") == "completed" and event == data.get("sessionId"))
                    row = db.execute("SELECT * FROM sales WHERE session=?", (event,)).fetchone()
                else:
                    reference = data.get("orderMerchantExternalId")
                    if not isinstance(reference, str):
                        return
                    row = db.execute("SELECT * FROM sales WHERE ref=?", (reference,)).fetchone()
                if row is None:
                    return  # Other sales from this store do not belong to this service.
                require(row["checkout_order"] in (None, order) and row["paid_order"] in (None, order))
                ref = row["ref"]
                if kind == "order.completed":
                    match_payment(row, data, event)
                    require(row["payment"] in (None, event))
                    db.execute("UPDATE sales SET paid_order=?, payment=? WHERE ref=?", (order, event, ref))
                else:
                    db.execute("UPDATE sales SET checkout_order=? WHERE ref=?", (order, ref))
                # Neither a return URL nor either notification alone can authorize a grant.
                db.execute("""UPDATE sales SET granted=? WHERE ref=? AND granted IS NULL
                              AND checkout_order=paid_order AND payment IS NOT NULL
                              AND NOT EXISTS (SELECT 1 FROM holds WHERE order_id=paid_order)""",
                           (now, ref))
            db.execute("INSERT INTO events VALUES(?,?)", (kind, event))
