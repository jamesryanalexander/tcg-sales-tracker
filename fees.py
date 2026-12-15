from __future__ import annotations

import sqlite3
from typing import Optional

# TCGPlayer's seller-tier fee schedule, Marketplace Levels 1-4 (confirmed via
# TCGPlayer's own seller blog + help center, effective 2026-02-10: commission
# rate/cap rose from 10.25%/$50 to 10.75%/$75). All four levels share
# identical rates -- Level 4 only lifts listing/inventory caps, it does not
# lower fees. Kept as a tier dropdown rather than a hardcoded constant so it
# still works if the user moves tiers or TCGPlayer changes its schedule --
# just update the constants below.
SELLER_TIERS = [
    "Marketplace Level 1",
    "Marketplace Level 2",
    "Marketplace Level 3",
    "Marketplace Level 4",
]
DEFAULT_SELLER_TIER = "Marketplace Level 4"

COMMISSION_RATE = 0.1075         # on item price AND on shipping charged to buyer
COMMISSION_CAP_PER_ITEM = 75.00  # deliberately not applied -- see estimate_marketplace_fee()
TRANSACTION_RATE = 0.025         # payment processing, on (item price + shipping)
TRANSACTION_FLAT = 0.30


def get_seller_tier(db: sqlite3.Connection) -> str:
    row = db.execute("SELECT value FROM settings WHERE key = 'seller_tier'").fetchone()
    tier = row["value"] if row else DEFAULT_SELLER_TIER
    return tier if tier in SELLER_TIERS else DEFAULT_SELLER_TIER


def set_seller_tier(db: sqlite3.Connection, tier: str) -> bool:
    if tier not in SELLER_TIERS:
        return False
    db.execute(
        "INSERT INTO settings (key, value) VALUES ('seller_tier', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (tier,),
    )
    db.commit()
    return True


def estimate_marketplace_fee(
    value_of_products: Optional[float], shipping_charged: Optional[float], tier: str
) -> Optional[float]:
    """Combined commission + payment-processing estimate (one number, not
    split fields, per the user's preference -- simpler to review per sale,
    and the combined total is what matters for tax purposes).

    The $75/item commission cap is deliberately NOT applied here: at
    order-import time there's no per-card price breakdown to apply it
    against (a single order can hold several cards), and the cap only ever
    matters for a ~$700+ single anyway. So this slightly overestimates fees
    only in that rare case -- correct it inline once you know the real
    number from your TCGPlayer payout statement.

    Returns None only if tier is unrecognized (lets the caller fall back to
    the old needs_review behavior instead of guessing)."""
    if tier not in SELLER_TIERS:
        return None
    value = value_of_products or 0.0
    shipping = shipping_charged or 0.0
    commission = (value + shipping) * COMMISSION_RATE
    transaction = (value + shipping) * TRANSACTION_RATE + TRANSACTION_FLAT
    return round(commission + transaction, 2)
