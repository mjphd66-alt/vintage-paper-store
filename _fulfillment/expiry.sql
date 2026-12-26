-- Only matching signed expirations with an explicit null order create rows.
-- One ledger per store/environment. A consumed restart is never reset by replay.
CREATE TABLE IF NOT EXISTS checkout_expiries (
    ref TEXT PRIMARY KEY NOT NULL,
    first_seen INTEGER NOT NULL,
    restart_ref TEXT UNIQUE
);
