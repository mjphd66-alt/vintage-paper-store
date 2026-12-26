-- Use a separate D1 database per store and environment.
CREATE TABLE receipts (
    ref TEXT PRIMARY KEY,
    store TEXT NOT NULL,
    mode TEXT NOT NULL,
    owner TEXT NOT NULL,
    sku TEXT NOT NULL,
    product TEXT NOT NULL,
    title TEXT NOT NULL,
    usd TEXT NOT NULL,
    documents TEXT NOT NULL,
    created INTEGER NOT NULL,
    session TEXT NOT NULL UNIQUE,
    resume_url TEXT,
    order_id TEXT UNIQUE,
    checked INTEGER NOT NULL DEFAULT 0,
    payment TEXT UNIQUE,
    granted INTEGER,
    CHECK (granted IS NULL OR (checked=1 AND payment IS NOT NULL AND order_id IS NOT NULL))
);
--> statement-breakpoint
CREATE INDEX receipts_by_browser ON receipts(store, mode, owner, created DESC);
--> statement-breakpoint
CREATE TABLE reversals (
    store TEXT NOT NULL,
    mode TEXT NOT NULL,
    order_id TEXT NOT NULL,
    PRIMARY KEY (store, mode, order_id)
);
