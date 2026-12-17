from __future__ import annotations

import datetime as dt
import sqlite3
from contextlib import closing
from typing import Optional

from flask import g

from config import DATA_DIR, DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS import_log (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    import_type               TEXT NOT NULL,              -- 'orders_csv' today; 'api_sync' later
    filename                  TEXT,
    rows_seen                 INTEGER NOT NULL DEFAULT 0,
    orders_created            INTEGER NOT NULL DEFAULT 0,
    orders_updated            INTEGER NOT NULL DEFAULT 0,
    orders_skipped_duplicate  INTEGER NOT NULL DEFAULT 0,
    rows_needing_review       INTEGER NOT NULL DEFAULT 0,
    message                   TEXT,
    created_at                TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expense_categories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    is_archived INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expenses (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_date  TEXT NOT NULL,                  -- ISO date, YYYY-MM-DD
    amount        REAL NOT NULL,
    category_id   INTEGER NOT NULL REFERENCES expense_categories(id),
    description   TEXT NOT NULL,
    vendor        TEXT,
    receipt_note  TEXT,
    receipt_file  TEXT,                            -- relative path under data/uploads/receipts/
    source        TEXT NOT NULL DEFAULT 'manual',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_expenses_date     ON expenses(expense_date);
CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses(category_id);

CREATE TABLE IF NOT EXISTS orders (
    id                         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_number               TEXT,                        -- NULL allowed for manual entries
    order_date                 TEXT NOT NULL,                -- YYYY-MM-DD
    channel                     TEXT NOT NULL DEFAULT 'tcgplayer',
    buyer_location               TEXT,
    tracking_number               TEXT,
    product_weight_oz             REAL,
    item_count                     INTEGER,                   -- from the CSV's "Item Count" column
    value_of_products                REAL,                    -- buyer-paid product total excl. shipping
    shipping_charged                  REAL,                   -- buyer-paid shipping (revenue)
    marketplace_fee                    REAL,                  -- nullable; often absent from per-order CSV
    marketplace_fee_estimated           INTEGER NOT NULL DEFAULT 0,  -- 1 = auto-computed, not from CSV/user
    postage_cost                         REAL,                -- nullable; what the seller actually paid
    insurance_cost                        REAL,               -- nullable; optional, only some shipments
    other_fees                             REAL,
    fulfillment_status TEXT,              -- raw status text from the CSV, e.g. "Canceled"
    excluded_from_pnl  INTEGER NOT NULL DEFAULT 0,  -- 1 = don't count in P&L (cancelled/refunded)
    fulfillment_status_locked INTEGER NOT NULL DEFAULT 0,  -- 1 = don't let re-imports touch fulfillment_status/excluded_from_pnl
    status             TEXT NOT NULL DEFAULT 'manual'
                           CHECK (status IN ('manual', 'needs_review', 'reviewed')),
    source             TEXT NOT NULL DEFAULT 'manual'
                           CHECK (source IN ('manual', 'csv_import')),
    notes              TEXT,
    import_log_id      INTEGER REFERENCES import_log(id) ON DELETE SET NULL,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_order_number
    ON orders(order_number) WHERE order_number IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orders_date   ON orders(order_date);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS sale_line_items (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id          INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_name      TEXT NOT NULL,
    set_name          TEXT,
    card_number       TEXT,
    condition         TEXT,
    language          TEXT,
    quantity          INTEGER NOT NULL DEFAULT 1,
    sale_price_total  REAL NOT NULL DEFAULT 0,      -- this line's share of buyer-paid product price
    cogs_total        REAL,                          -- user-entered; NULL until filled in review
    needs_review      INTEGER NOT NULL DEFAULT 0,    -- 1 = auto placeholder from import, not yet split
    source_sku_id     TEXT,                          -- TCGPlayer SkuId; set only for pull-sheet imports
    notes             TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_line_items_order ON sale_line_items(order_id);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""

# Seeded via INSERT OR IGNORE keyed on name, so re-running is always safe and
# a user's own custom categories (added via /settings) are never touched.
# "Postage", "Marketplace Fees", and "Insurance" are special: reports.py folds
# expenses tagged with these exact names into the matching per-order total
# rather than counting them separately (see reports.pnl_for_year()).
DEFAULT_EXPENSE_CATEGORIES = [
    "Shipping Supplies",
    "Postage",
    "Insurance",
    "Marketplace Fees",
    "Software/Subscriptions",
    "Office/Home Office",
    "Equipment",
    "Professional Services",
    "Returns/Refunds",
    "Other",
]


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 5000")
        db.execute("PRAGMA journal_mode = WAL")
        g.db = db
    return g.db


def close_db(error: Optional[BaseException] = None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def seed_default_categories(db: sqlite3.Connection) -> None:
    now = now_iso()
    for i, name in enumerate(DEFAULT_EXPENSE_CATEGORIES):
        db.execute(
            "INSERT OR IGNORE INTO expense_categories (name, sort_order, created_at) VALUES (?, ?, ?)",
            (name, i, now),
        )
    db.commit()


def seed_default_settings(db: sqlite3.Connection) -> None:
    import fees  # local import: fees.py doesn't need db.py, avoids a cycle

    db.execute(
        "INSERT OR IGNORE INTO settings (key, value) VALUES ('seller_tier', ?)",
        (fees.DEFAULT_SELLER_TIER,),
    )
    db.commit()


def migrate_schema(db: sqlite3.Connection) -> None:
    """Forward-only migrations for columns added after initial release.
    CREATE TABLE IF NOT EXISTS doesn't touch an already-existing table, so
    existing installs need this PRAGMA table_info() + ALTER TABLE dance --
    same pattern as basic-land-tracker/app.py's init_db()."""
    order_cols = {row[1] for row in db.execute("PRAGMA table_info(orders)").fetchall()}
    if "insurance_cost" not in order_cols:
        db.execute("ALTER TABLE orders ADD COLUMN insurance_cost REAL")
    if "item_count" not in order_cols:
        db.execute("ALTER TABLE orders ADD COLUMN item_count INTEGER")
    if "marketplace_fee_estimated" not in order_cols:
        db.execute("ALTER TABLE orders ADD COLUMN marketplace_fee_estimated INTEGER NOT NULL DEFAULT 0")
    if "fulfillment_status" not in order_cols:
        db.execute("ALTER TABLE orders ADD COLUMN fulfillment_status TEXT")
    if "excluded_from_pnl" not in order_cols:
        db.execute("ALTER TABLE orders ADD COLUMN excluded_from_pnl INTEGER NOT NULL DEFAULT 0")
    if "fulfillment_status_locked" not in order_cols:
        db.execute("ALTER TABLE orders ADD COLUMN fulfillment_status_locked INTEGER NOT NULL DEFAULT 0")

    li_cols = {row[1] for row in db.execute("PRAGMA table_info(sale_line_items)").fetchall()}
    if "source_sku_id" not in li_cols:
        db.execute("ALTER TABLE sale_line_items ADD COLUMN source_sku_id TEXT")
    db.commit()

    # Must run after the ALTERs above: on a legacy DB, source_sku_id doesn't
    # exist until the statement right above this one creates it.
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_line_items_order_sku "
        "ON sale_line_items(order_id, source_sku_id) WHERE source_sku_id IS NOT NULL"
    )
    db.commit()


def init_db() -> None:
    """Creates the schema if missing. Safe to call repeatedly -- see
    collection-tracker/db.py's init_db() for why this opens its own
    connection rather than reusing flask.g."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 5000")
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
        db.commit()
        migrate_schema(db)
        seed_default_categories(db)
        seed_default_settings(db)
