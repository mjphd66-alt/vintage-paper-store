-- Additive migration, one private ledger per store and environment.
-- Provisioning is out of band. No rows are created by this script.
CREATE TABLE IF NOT EXISTS archive_releases (
    store TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('test','prod')),
    sku TEXT NOT NULL CHECK(length(sku) BETWEEN 5 AND 44 AND sku GLOB 'arc-[a-z]*'
                            AND instr(sku,char(0))=0 AND sku NOT GLOB '*[^a-z0-9-]*'),
    revision TEXT NOT NULL CHECK(length(revision) BETWEEN 1 AND 40
                                 AND instr(revision,char(0))=0 AND revision NOT GLOB '*[^a-zA-Z0-9._-]*'),
    product TEXT NOT NULL CHECK(product GLOB 'PROD_?*' AND instr(product,char(0))=0
                                AND substr(product,6) NOT GLOB '*[^a-zA-Z0-9]*'),
    title TEXT NOT NULL CHECK(length(trim(title)) BETWEEN 1 AND 200 AND instr(title,char(0))=0),
    usd TEXT NOT NULL CHECK(usd=printf('%.2f',CAST(usd AS REAL))
                            AND CAST(usd AS REAL)>0 AND length(usd)<=13),
    sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND instr(sha256,char(0))=0
                               AND sha256 NOT GLOB '*[^0-9a-f]*'),
    byte_count INTEGER NOT NULL CHECK(typeof(byte_count)='integer' AND byte_count BETWEEN 22 AND 8388608),
    filename TEXT NOT NULL CHECK(length(filename) BETWEEN 5 AND 96 AND filename GLOB '[a-zA-Z]*.zip'
        AND substr(filename,1,length(filename)-4) NOT GLOB '*[^a-zA-Z0-9_-]*'
        AND instr(filename,char(0))=0),
    state TEXT NOT NULL DEFAULT 'draft' CHECK(state IN ('draft','listed','retained','revoked')),
    PRIMARY KEY(store,mode,sku,revision),
    UNIQUE(store,mode,product)
);
--> statement-breakpoint
CREATE UNIQUE INDEX IF NOT EXISTS one_listed_archive
    ON archive_releases(store,mode,sku) WHERE state='listed';
--> statement-breakpoint
-- Inserted once, in the same transaction as its checkout. Never backfill PDF receipts.
CREATE TABLE IF NOT EXISTS archive_pins (
    ref TEXT PRIMARY KEY NOT NULL,
    revision TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_count INTEGER NOT NULL,
    filename TEXT NOT NULL
);
