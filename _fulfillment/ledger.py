"""Durable single-store ledger. No webhook bodies, buyer details or raw cookies."""
from contextlib import closing, contextmanager
from decimal import Decimal, ROUND_HALF_UP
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
EVENTS = {"checkout.expired", "checkout.completed", "order.completed", "refund.succeeded", "chargeback.filed"}


def require(condition):
    if not condition:
        raise ValueError("Notification mismatch")


def money(value):
    # USD display strings only. Never round a sub-cent amount into a match.
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}(\.[0-9]{1,2}0{0,6})?", value))
    return Decimal(value)


def pricing_issue(row, data):
    if data.get("currency") != "USD":
        return "currency"
    price = data.get("listPrice")
    if not isinstance(price, dict):
        return "price_fields"
    try:
        subtotal = money(price.get("subtotal"))
        tax = money(price.get("taxAmount"))
        total = money(price.get("total"))
        charged = money(data.get("chargedAmount"))
        if subtotal != money(row["usd"]) or subtotal <= 0:
            return "catalog_price"
        # Older notifications can omit both discount fields. Never infer a
        # discount or a credit from a lower total or an absent actual charge.
        if "listTotal" in price or "discountAmount" in price:
            if money(price.get("discountAmount")) != 0 or money(price.get("listTotal")) != total:
                return "discount"
        if subtotal + tax != total:
            return "tax_total"
        if charged != total:
            return "charge"
        if "taxRate" in price or tax:
            rate = price.get("taxRate")
            if type(rate) not in (int, float) or not 0 <= rate <= 100:
                return "tax_rate"
            percent = Decimal(str(rate))
            if percent.as_tuple().exponent < -6:
                return "tax_rate"
            expected = (subtotal * percent / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if tax != expected:
                return "tax_rate"
    except ValueError:
        return "amount_format"
    return None


def event_issue(row, data, event, order, checkout):
    if not order or not event:
        return "identifier"
    if row["checkout_order"] not in (None, order) or row["paid_order"] not in (None, order):
        return "order_match"
    for field, column in (("orderMerchantExternalId", "ref"), ("sessionId", "session"),
                          ("productId", "product"), ("productName", "title")):
        if field in data and data[field] != row[column]:
            return "product_or_session"
    if checkout:
        if data.get("status") != "completed" or data.get("sessionId") != event:
            return "checkout"
        if "orderMetadata" not in data:
            return None
    meta = data.get("orderMetadata")
    if not isinstance(meta, dict) or meta.get("catalogProduct") != row["product"]:
        return "catalog_binding"
    if checkout:
        return None
    if data.get("productName") != row["title"]:
        return "product_name"
    if data.get("orderStatus") != "completed" or data.get("paymentStatus") != "succeeded":
        return "payment_status"
    if row["payment"] not in (None, event) or data.get("paymentId") != event:
        return "payment_match"
    return pricing_issue(row, data)


def optional_id(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", value) else ""


# A review is evidence of a signed notification, never permission to deliver.
# A corrected, fully matched pair can resolve it without erasing the audit trail.
RECEIPTS = """
SELECT sales.*, x.first_seen AS expired_at, x.restart_ref,
    EXISTS(SELECT 1 FROM holds WHERE order_id=coalesce(sales.paid_order,sales.checkout_order)) AS blocked,
    (granted IS NULL AND ((sales.payment IS NOT NULL AND proof.ref IS NULL)
      OR EXISTS(SELECT 1 FROM checkout_expiries parent JOIN sales prior ON prior.ref=parent.ref
        WHERE parent.restart_ref=sales.ref AND (prior.checkout_order IS NOT NULL OR prior.paid_order IS NOT NULL
          OR EXISTS(SELECT 1 FROM payment_reviews v WHERE v.ref=prior.ref)))
      OR EXISTS(SELECT 1 FROM payment_reviews r
        WHERE r.ref=sales.ref OR r.order_id=coalesce(sales.paid_order,sales.checkout_order)))) AS review,
    proof.tax_cents, proof.charged_cents
FROM sales LEFT JOIN checkout_expiries x ON x.ref=sales.ref
LEFT JOIN settlement_evidence proof
    ON proof.ref=sales.ref AND proof.payment=sales.payment AND proof.order_id=sales.paid_order
"""


class Ledger:
    def __init__(self, path: Path, store, mode):
        self.path, self.store, self.mode = path, store, mode
        with self.transaction() as db:
            db.executescript(SCHEMA)
            db.executescript(Path(__file__).with_name("reviews.sql").read_text(encoding="utf-8"))
            db.executescript(Path(__file__).with_name("archives.sql").read_text(encoding="utf-8"))
            db.executescript(Path(__file__).with_name("expiry.sql").read_text(encoding="utf-8"))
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

    def claim_restart(self, prior, ref):
        # Recheck under the write lock before contacting the provider. On an
        # ambiguous provider failure leave the claim intact for reconciliation.
        with self.transaction() as db:
            row = db.execute(RECEIPTS + " WHERE sales.ref=?", (prior["ref"],)).fetchone()
            if row != prior:
                return False
            return db.execute("""UPDATE checkout_expiries SET restart_ref=?
                WHERE ref=? AND restart_ref IS NULL""", (ref, prior["ref"])).rowcount == 1

    def register(self, ref, session, browser, sku, offer, now, archive=None, restart=None):
        with self.transaction() as db:
            if restart:
                prior = db.execute(RECEIPTS + " WHERE sales.ref=?", (restart,)).fetchone()
                if (not prior or prior["restart_ref"] != ref or prior["review"] or prior["granted"]
                        or prior["paid_order"] or prior["checkout_order"] or prior["payment"]):
                    raise sqlite3.IntegrityError("Checkout changed during restart")
            db.execute("""INSERT INTO sales(ref,session,browser,sku,product,title,usd,created)
                          VALUES(?,?,?,?,?,?,?,?)""",
                       (ref, session, browser, sku, offer.product, offer.title, str(offer.price), now))

            if archive is not None:
                # The release may have changed while the provider was responding.
                if self._listed(db, sku) != archive:
                    raise sqlite3.IntegrityError("Release changed during checkout")
                db.execute("INSERT INTO archive_pins(ref,revision,sha256,byte_count,filename) VALUES(?,?,?,?,?)",
                           (ref, archive["revision"], archive["sha256"], archive["byte_count"], archive["filename"]))

    def _listed(self, db, sku):
        return db.execute("""SELECT * FROM archive_releases
            WHERE store=? AND mode=? AND sku=? AND state='listed'""", (self.store, self.mode, sku)).fetchone()

    def listed(self, sku):
        with self.transaction() as db:
            return self._listed(db, sku)

    def pinned(self, row):
        # A changed object, a deleted mapping and a missing pin all fail closed.
        with self.transaction() as db:
            return db.execute("""SELECT a.* FROM archive_releases a JOIN archive_pins p
                USING(revision,sha256,byte_count,filename)
                WHERE p.ref=? AND a.store=? AND a.mode=? AND a.sku=? AND a.product=?
                AND a.title=? AND a.usd=? AND a.state IN ('listed','retained')
                AND NOT EXISTS (SELECT 1 FROM holds WHERE order_id=?)""",
                (row["ref"], self.store, self.mode, row["sku"], row["product"], row["title"], row["usd"],
                 row["paid_order"] or row["checkout_order"])).fetchone()

    def note_response(self, ref, pack, now):
        # Optional evidence must never block a purchase on an older or busy database.
        try:
            with closing(sqlite3.connect(self.path, timeout=0)) as db, db:
                db.execute("INSERT OR IGNORE INTO file_responses VALUES(?,?,?)", (ref, pack, now))
        except sqlite3.Error:
            pass

    def lookup(self, ref):
        with self.transaction() as db:
            return db.execute(RECEIPTS + " WHERE sales.ref=?", (ref,)).fetchone()

    def recent(self, refs):
        if not refs:
            return []
        marks = ",".join("?" for _ in refs)
        with self.transaction() as db:
            return db.execute(RECEIPTS + f""" WHERE sales.ref IN ({marks})
                ORDER BY granted IS NOT NULL DESC, created DESC, sales.rowid DESC""", refs).fetchall()

    def receive(self, envelope, now):
        require(isinstance(envelope, dict))
        require(envelope.get("storeId") == self.store and envelope.get("mode") == self.mode)
        kind = envelope.get("eventType")
        require(isinstance(kind, str))
        if kind not in EVENTS:
            return 200
        data = envelope.get("data")
        require(isinstance(data, dict))
        order = optional_id(data.get("orderId"))
        event = optional_id(envelope.get("eventId"))
        with self.transaction() as db:
            if kind == "checkout.expired":
                # Keep expiry separate from payment. A conflicting repeat must
                # still block restart, even after a valid no-order event.
                session = optional_id(data.get("sessionId"))
                entity = optional_id(envelope.get("id"))
                if not event or not entity == event == session:
                    # Never choose a winner among conflicting session IDs.
                    # Each affected receipt records only its own reference.
                    db.execute("""INSERT OR IGNORE INTO payment_reviews
                        (store,mode,ref,order_id,kind,event,reason,first_seen)
                        SELECT ?,?,ref,'',?,session,'expiry_conflict',? FROM sales
                        WHERE session IN (?,?,?) AND granted IS NULL""",
                        (self.store, self.mode, kind, now, entity, event, session))
                    return 202
                row = db.execute("SELECT ref,granted FROM sales WHERE session=?", (session,)).fetchone()
                require(row is not None)
                if row["granted"] is not None:
                    return 200
                valid = data.get("status") == "expired" and set(data) == {"sessionId", "status", "orderId"}
                if valid and data["orderId"] is None:
                    db.execute("INSERT OR IGNORE INTO checkout_expiries(ref,first_seen) VALUES(?,?)",
                               (row["ref"], now))
                    return 200
                reason = "expiry_order" if valid and order else "expiry_conflict"
                db.execute("""INSERT OR IGNORE INTO payment_reviews
                    (store,mode,ref,order_id,kind,event,reason,first_seen) VALUES(?,?,?,?,?,?,?,?)""",
                    (self.store, self.mode, row["ref"], order if valid else "", kind, event, reason, now))
                return 202
            if event and db.execute("SELECT 1 FROM events WHERE kind=? AND event=?", (kind, event)).fetchone():
                # Old pending payments have no validated tax breakdown. They
                # need a complete signed payment again, never just a late session.
                if kind != "order.completed" or not db.execute("""
                        SELECT 1 FROM sales s WHERE s.payment=? AND s.granted IS NULL
                        AND NOT EXISTS (SELECT 1 FROM settlement_evidence e WHERE e.ref=s.ref
                          AND e.order_id=s.paid_order AND e.payment=s.payment)""", (event,)).fetchone():
                    return 200
            if kind in {"refund.succeeded", "chargeback.filed"}:
                # Partial refunds and disputes pause the entire order. Their
                # amounts describe the reversal, not a purchase to validate.
                require(event and order)
                db.execute("INSERT OR IGNORE INTO holds VALUES(?)", (order,))
            else:
                checkout = kind == "checkout.completed"
                if checkout:
                    row = db.execute("SELECT * FROM sales WHERE session=?",
                                     (optional_id(data.get("sessionId")) or event,)).fetchone()
                else:
                    row = db.execute("SELECT * FROM sales WHERE ref=?",
                                     (optional_id(data.get("orderMerchantExternalId")),)).fetchone()
                if row is None and order:
                    row = db.execute("SELECT * FROM sales WHERE checkout_order=? OR paid_order=?",
                                     (order, order)).fetchone()
                    reason = "unmatched_reference"
                elif row is None:
                    raise ValueError("Missing receipt and order")
                else:
                    reason = event_issue(row, data, event, order, checkout)
                    if not reason and row["sku"].startswith("arc-") and (not checkout or "orderMetadata" in data):
                        pin = db.execute("SELECT revision FROM archive_pins WHERE ref=?", (row["ref"],)).fetchone()
                        if not pin or data["orderMetadata"].get("archiveRevision") != pin["revision"]:
                            reason = "catalog_binding"
                    if not reason and db.execute("""SELECT 1 FROM sales WHERE ref<>? AND
                            (checkout_order=? OR paid_order=? OR payment=?)""",
                            (row["ref"], order, order, None if checkout else event)).fetchone():
                        reason = "order_match"
                ref = row["ref"] if row else ""
                if reason:
                    db.execute("""INSERT OR IGNORE INTO payment_reviews
                        (store,mode,ref,order_id,kind,event,reason,first_seen) VALUES(?,?,?,?,?,?,?,?)""",
                        (self.store, self.mode, ref, order, kind, event, reason, now))
                    return 202
                if checkout:
                    db.execute("UPDATE sales SET checkout_order=? WHERE ref=?", (order, ref))
                else:
                    db.execute("""INSERT OR IGNORE INTO settlement_evidence VALUES(?,?,?,?,?)""",
                               (ref, order, event, int(money(data["listPrice"]["taxAmount"]) * 100),
                                int(money(data["chargedAmount"]) * 100)))
                    db.execute("UPDATE sales SET paid_order=?, payment=? WHERE ref=?", (order, event, ref))
                db.execute("""UPDATE sales SET granted=? WHERE ref=? AND granted IS NULL
                              AND checkout_order=paid_order AND payment IS NOT NULL
                              AND EXISTS (SELECT 1 FROM settlement_evidence e WHERE e.ref=sales.ref
                                AND e.order_id=sales.paid_order AND e.payment=sales.payment)
                              AND NOT EXISTS (SELECT 1 FROM holds WHERE order_id=paid_order)""",
                           (now, ref))
            db.execute("INSERT OR IGNORE INTO events VALUES(?,?)", (kind, event))
            return 200
