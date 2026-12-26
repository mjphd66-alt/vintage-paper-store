-- Additive migration. No payloads, customer fields, links or browser tokens.
CREATE TABLE IF NOT EXISTS payment_reviews (
    store TEXT NOT NULL,
    mode TEXT NOT NULL,
    ref TEXT NOT NULL,
    order_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    event TEXT NOT NULL,
    reason TEXT NOT NULL,
    first_seen INTEGER NOT NULL,
    PRIMARY KEY (store, mode, ref, order_id, kind, event, reason)
);
--> statement-breakpoint
CREATE INDEX IF NOT EXISTS review_by_order ON payment_reviews(store, mode, order_id);
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS settlement_evidence (
    ref TEXT NOT NULL,
    order_id TEXT NOT NULL,
    payment TEXT NOT NULL,
    tax_cents INTEGER NOT NULL,
    charged_cents INTEGER NOT NULL,
    PRIMARY KEY (ref, order_id, payment)
);
--> statement-breakpoint
-- A prepared HTTP 200 is not proof of a completed transfer.
CREATE TABLE IF NOT EXISTS file_responses (
    ref TEXT NOT NULL,
    pack TEXT NOT NULL,
    first_at INTEGER NOT NULL,
    PRIMARY KEY (ref, pack)
);
