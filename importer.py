from __future__ import annotations

import csv
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import db as db_module
import fees

# -----------------------------------------------------------------------------
# Header/row normalization -- ported from basic-land-tracker/app.py's
# normalize_header()/first_present()/normalized_csv_rows(), since TCGPlayer's
# exact export column names aren't guaranteed to stay fixed and we want the
# same tolerant matching that app already proved out for CSV imports.
# -----------------------------------------------------------------------------

def normalize_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")


def first_present(row: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in row and row[key] is not None and str(row[key]).strip() != "":
            return str(row[key]).strip()
    return ""


def normalized_csv_rows(path: Path) -> Iterator[Dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            return
        normalized = {field: normalize_header(field) for field in reader.fieldnames}
        for raw_row in reader:
            yield {normalized[key]: (value or "").strip() for key, value in raw_row.items() if key is not None}


def _money_or_none(value: str) -> Optional[float]:
    if not value:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", value)
    if cleaned in ("", "-", "."):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _int_or_none(value: str) -> Optional[int]:
    if not value:
        return None
    match = re.search(r"-?\d+", value)
    return int(match.group(0)) if match else None


_DATE_FORMATS = (
    "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%b %d, %Y", "%B %d, %Y",
    "%A, %d %B %Y", "%a, %d %B %Y",  # "Friday, 04 December 2026" (OrderList export)
)


def _date_or_none(value: str) -> Optional[str]:
    if not value:
        return None
    value = value.strip()
    import datetime as dt

    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    # Already ISO-ish (e.g. has a time component)? Take the date portion.
    match = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    return match.group(1) if match else None


# Canonical field -> candidate normalized headers. TCGPlayer has at least
# three export shapes we've seen in the wild ("Export Shipping", "Order
# List", pull sheets handled separately below), each with its own column
# names for the same data, so this list is deliberately generous; any field
# that doesn't match stays None rather than failing the import, and the
# order is flagged needs_review instead (see upsert_order()).
#
# "order" (normalize_header("Order #") -> "order", the trailing "_" from "#"
# gets stripped) and "shipping_fee_paid" fixed order-number/shipping-charged
# for the "Export Shipping" CSV. "product_amt"/"shipping_amt" do the same
# for the "Order List" CSV, which uses entirely different column names for
# the same two values.
ORDER_COLUMN_CANDIDATES: Dict[str, Tuple[str, ...]] = {
    "order_number":       ("order_number", "order", "order__", "order_id", "order_no"),
    "order_date":         ("order_date", "date", "order_placed_date", "date_of_purchase"),
    "tracking_number":    ("tracking_number", "tracking__", "tracking"),
    "product_weight_oz":  ("product_weight_oz", "product_weight", "weight_oz", "weight"),
    "item_count":         ("item_count",),
    "value_of_products":  (
        "value_of_products", "value_of_product", "product_value", "subtotal",
        "total_price_of_products", "total_product_value", "product_amt",
    ),
    "shipping_charged":   (
        "shipping_charged", "shipping_fee_charged", "shipping_fee_paid",
        "buyer_shipping", "shipping", "shipping_price_charged", "shipping_amt",
    ),
    "marketplace_fee":    ("marketplace_fee", "fees", "tcgplayer_fee", "commission", "selling_fees"),
    "postage_cost":       ("postage_cost", "postage", "shipping_cost", "shipping_label_cost"),
    "insurance_cost":     (
        "insurance_cost", "insurance", "insurance_fee", "insurance_paid", "shipping_insurance",
    ),
    "buyer_location":     ("ship_to_address_state", "buyer_location", "ship_to_state", "state"),
    "raw_status":         ("status", "order_status"),
}

# Substring match, not exact -- covers "Canceled"/"Cancelled"/"Refunded"/
# "Return - Refunded"/etc. without needing to enumerate every status string
# TCGPlayer might ever emit. An order matching this is still imported (for
# audit visibility) but excluded from P&L -- see upsert_order().
_EXCLUDED_FULFILLMENT_KEYWORDS = ("cancel", "refund")


def _is_excluded_fulfillment_status(value: Optional[str]) -> bool:
    value = (value or "").lower()
    return any(kw in value for kw in _EXCLUDED_FULFILLMENT_KEYWORDS)


def map_order_row(row: Dict[str, str]) -> Dict[str, Any]:
    """CSV row (already passed through normalized_csv_rows) -> canonical
    order dict. Any field whose column isn't present in this export stays
    None; upsert_order() decides what that means for review status."""

    def field(name: str) -> str:
        return first_present(row, *ORDER_COLUMN_CANDIDATES[name])

    raw_status = field("raw_status")
    return {
        "order_number": field("order_number") or None,
        "order_date": _date_or_none(field("order_date")) or db_module.now_iso()[:10],
        "tracking_number": field("tracking_number") or None,
        "product_weight_oz": _money_or_none(field("product_weight_oz")),
        "item_count": _int_or_none(field("item_count")) or 1,
        "value_of_products": _money_or_none(field("value_of_products")),
        "shipping_charged": _money_or_none(field("shipping_charged")),
        "marketplace_fee": _money_or_none(field("marketplace_fee")),
        "postage_cost": _money_or_none(field("postage_cost")),
        "insurance_cost": _money_or_none(field("insurance_cost")),
        "buyer_location": field("buyer_location") or None,
        "fulfillment_status": raw_status or None,
        "excluded_from_pnl": 1 if _is_excluded_fulfillment_status(raw_status) else 0,
    }


def upsert_order(
    db: sqlite3.Connection, order: Dict[str, Any], import_log_id: Optional[int]
) -> Tuple[int, str, str]:
    """Canonical ingestion core -- this app's equivalent of
    collection-tracker/sync.py's upsert_items(). Fed by the CSV importer
    today; a future tcgplayer.py API sync should call this exact function
    with its own mapped order dict so no ingestion logic needs to change.

    Dedup is by order_number via a partial UNIQUE index (NULLs, i.e. manual
    entries with no order number, never collide). A duplicate order_number
    never touches value_of_products/shipping_charged/postage_cost/
    insurance_cost/marketplace_fee -- those stay exactly as already stored,
    so a manually-corrected number is never clobbered by a stale re-import.
    The one exception is fulfillment_status/excluded_from_pnl: TCGPlayer
    order statuses change between exports ("Shipped" -> "Completed - Paid"),
    so if the order isn't locked (see fulfillment_status_locked) and the
    status actually changed, this refreshes just those two fields (plus the
    recomputed workflow `status`) -- see app.py's sale_form.html checkbox
    for how a user opts a specific order out of this.

    Returns (order_id, action, status) where action is "created" / "updated"
    (an existing order's fulfillment status was refreshed) / "skipped" (an
    exact duplicate, or a locked order whose status didn't need touching)."""
    now = db_module.now_iso()
    order = dict(order)  # don't mutate caller's dict

    if order.get("order_number"):
        existing = db.execute(
            "SELECT * FROM orders WHERE order_number = ?", (order["order_number"],)
        ).fetchone()
        if existing is not None:
            if existing["fulfillment_status_locked"]:
                return existing["id"], "skipped", existing["status"]
            new_fulfillment = order.get("fulfillment_status")
            new_excluded = order.get("excluded_from_pnl", 0)
            if (
                new_fulfillment == existing["fulfillment_status"]
                and new_excluded == existing["excluded_from_pnl"]
            ):
                return existing["id"], "skipped", existing["status"]
            if new_excluded:
                # Nothing to reconcile on a cancelled/refunded order.
                new_status = "manual"
            else:
                needs_review = any(
                    existing[f] is None
                    for f in ("marketplace_fee", "postage_cost", "shipping_charged")
                )
                new_status = "needs_review" if needs_review else "manual"
            db.execute(
                "UPDATE orders SET fulfillment_status=?, excluded_from_pnl=?, status=?, "
                "updated_at=? WHERE id=?",
                (new_fulfillment, new_excluded, new_status, now, existing["id"]),
            )
            return existing["id"], "updated", new_status

    # TCGPlayer's exports never include a per-order fee column, so without
    # this every single order would land in needs_review just for that.
    # An auto-estimated fee does NOT count toward needs_review below -- the
    # whole point is to stop making the user calculate this by hand. It's
    # always visibly marked "est." and editable (see app.py's quick-update
    # route), so it stays correctable once a real number is known.
    marketplace_fee_estimated = 0
    if order.get("marketplace_fee") is None:
        tier = fees.get_seller_tier(db)
        estimate = fees.estimate_marketplace_fee(
            order.get("value_of_products"), order.get("shipping_charged"), tier
        )
        if estimate is not None:
            order["marketplace_fee"] = estimate
            marketplace_fee_estimated = 1

    # insurance_cost is intentionally excluded here -- it's optional and
    # often legitimately absent (many shipments don't need it).
    if order.get("excluded_from_pnl"):
        # Nothing to reconcile on a cancelled/refunded order -- don't clutter
        # the needs_review queue with one just because it has no postage/fee.
        status = "manual"
    else:
        needs_review = any(
            order.get(f) is None for f in ("marketplace_fee", "postage_cost", "shipping_charged")
        )
        status = "needs_review" if needs_review else "manual"

    cur = db.execute(
        "INSERT INTO orders ("
        "order_number, order_date, buyer_location, tracking_number, product_weight_oz, "
        "item_count, value_of_products, shipping_charged, marketplace_fee, "
        "marketplace_fee_estimated, postage_cost, insurance_cost, fulfillment_status, "
        "excluded_from_pnl, status, source, import_log_id, created_at, updated_at"
        ") VALUES ("
        ":order_number, :order_date, :buyer_location, :tracking_number, :product_weight_oz, "
        ":item_count, :value_of_products, :shipping_charged, :marketplace_fee, "
        ":marketplace_fee_estimated, :postage_cost, :insurance_cost, :fulfillment_status, "
        ":excluded_from_pnl, :status, 'csv_import', :import_log_id, :created_at, :updated_at"
        ")",
        {
            **order,
            "marketplace_fee_estimated": marketplace_fee_estimated,
            "status": status,
            "import_log_id": import_log_id,
            "created_at": now,
            "updated_at": now,
        },
    )
    return cur.lastrowid, "created", status


def create_placeholder_line_item(db: sqlite3.Connection, order_id: int, order: Dict[str, Any]) -> None:
    """TCGPlayer's order-level export has no per-card breakdown, so each
    imported order gets one placeholder line item the user splits into real
    per-card rows (with COGS filled in) via the normal sale edit form."""
    now = db_module.now_iso()
    db.execute(
        "INSERT INTO sale_line_items "
        "(order_id, product_name, quantity, sale_price_total, cogs_total, needs_review, created_at, updated_at) "
        "VALUES (?, ?, 1, ?, NULL, 1, ?, ?)",
        (
            order_id,
            "(review needed — split into per-card line items)",
            order.get("value_of_products") or 0,
            now,
            now,
        ),
    )


def start_import_log(db: sqlite3.Connection, import_type: str, filename: Optional[str]) -> int:
    cur = db.execute(
        "INSERT INTO import_log (import_type, filename, created_at) VALUES (?, ?, ?)",
        (import_type, filename, db_module.now_iso()),
    )
    db.commit()
    return cur.lastrowid


def finish_import_log(db: sqlite3.Connection, import_log_id: int, counts: Dict[str, int], message: str = "") -> None:
    db.execute(
        "UPDATE import_log SET rows_seen=?, orders_created=?, orders_updated=?, "
        "orders_skipped_duplicate=?, rows_needing_review=?, message=? WHERE id=?",
        (
            counts.get("rows_seen", 0),
            counts.get("orders_created", 0),
            counts.get("orders_updated", 0),
            counts.get("orders_skipped_duplicate", 0),
            counts.get("rows_needing_review", 0),
            message,
            import_log_id,
        ),
    )
    db.commit()


def import_orders_csv(db: sqlite3.Connection, path: Path, filename: str) -> Dict[str, Any]:
    """Main entry point for /import. Returns a counts dict used for both the
    flash message and the import_log row."""
    import_log_id = start_import_log(db, "orders_csv", filename)

    rows_seen = 0
    orders_created = 0
    orders_updated = 0
    orders_skipped_duplicate = 0
    rows_needing_review = 0

    for raw_row in normalized_csv_rows(path):
        rows_seen += 1
        order = map_order_row(raw_row)
        order_id, action, status = upsert_order(db, order, import_log_id)
        if action == "skipped":
            orders_skipped_duplicate += 1
            continue
        if action == "updated":
            orders_updated += 1
            continue  # existing order, no placeholder line item to create
        orders_created += 1
        create_placeholder_line_item(db, order_id, order)
        if status == "needs_review":
            rows_needing_review += 1

    db.commit()
    counts = {
        "rows_seen": rows_seen,
        "orders_created": orders_created,
        "orders_updated": orders_updated,
        "orders_skipped_duplicate": orders_skipped_duplicate,
        "rows_needing_review": rows_needing_review,
    }
    finish_import_log(db, import_log_id, counts, "Orders CSV import completed")
    return counts


# -----------------------------------------------------------------------------
# Pull sheet importer -- creates real per-card line items for orders that
# already exist (matched by order_number). The pull sheet has no order date
# and no per-card price, so unlike import_orders_csv() this NEVER creates new
# orders -- an order number it can't match is reported, not guessed at.
# -----------------------------------------------------------------------------

PULL_SHEET_COLUMN_CANDIDATES: Dict[str, Tuple[str, ...]] = {
    "product_name":       ("product_name",),
    "condition":          ("condition",),
    "card_number":        ("number", "card_number"),
    "set_name":           ("set", "set_name"),
    "sku_id":             ("skuid", "sku_id", "sku"),
    "order_quantity_raw": ("order_quantity", "order_quantities"),
}

PLACEHOLDER_LINE_ITEM_NAME = "(review needed — split into per-card line items)"


def is_pull_sheet_summary_row(row: Dict[str, str]) -> bool:
    """The pull sheet's trailing 'Orders Contained in Pull Sheet:' row has no
    SkuId/Order Quantity -- DictReader shifts its two cells positionally into
    whatever the first two normalized columns are. Detect it by the absence
    of both fields rather than string-matching the label, so wording drift
    in TCGPlayer's export doesn't silently break this."""
    return not row.get("order_quantity", "").strip() and not row.get("skuid", "").strip()


def parse_order_quantity_pairs(raw: str) -> Tuple[List[Tuple[str, int]], List[str]]:
    """'ORD1:3 | ORD2:5' -> ([('ORD1', 3), ('ORD2', 5)], []). Uses rpartition
    on ':' since order numbers can contain hyphens but never a literal ':'.
    Malformed pieces are collected, not raised -- one bad piece shouldn't
    abort the whole import."""
    pairs: List[Tuple[str, int]] = []
    bad: List[str] = []
    for piece in (raw or "").split("|"):
        piece = piece.strip()
        if not piece:
            continue
        order_number, sep, qty_str = piece.rpartition(":")
        order_number, qty_str = order_number.strip(), qty_str.strip()
        if not sep or not order_number or not qty_str.isdigit():
            bad.append(piece)
            continue
        pairs.append((order_number, int(qty_str)))
    return pairs, bad


def map_pull_sheet_row(row: Dict[str, str]) -> Dict[str, Any]:
    def field(name: str) -> str:
        return first_present(row, *PULL_SHEET_COLUMN_CANDIDATES[name])

    return {
        "product_name": field("product_name") or None,
        "set_name": field("set_name") or None,
        "card_number": field("card_number") or None,
        "condition": field("condition") or None,  # kept verbatim, e.g. "Near Mint Foil"
        "sku_id": field("sku_id") or None,
        "order_quantity_raw": field("order_quantity_raw"),
    }


def apportion_value(value_of_products: Optional[float], weights: List[int]) -> List[float]:
    """Splits value_of_products across len(weights) line items proportional
    to quantity, using largest-remainder rounding so the per-line amounts
    always sum exactly to the order total to the cent. This is an estimate
    -- the pull sheet has no per-card price -- so callers mark these rows
    needs_review=1 for the user to correct with a real sale price later."""
    total_weight = sum(weights)
    if not value_of_products or total_weight <= 0:
        return [0.0 for _ in weights]
    cents = round(value_of_products * 100)
    raw = [cents * w / total_weight for w in weights]
    floors = [int(x) for x in raw]
    remainder = cents - sum(floors)
    order_by_frac = sorted(range(len(weights)), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in order_by_frac[:remainder]:
        floors[i] += 1
    return [c / 100 for c in floors]


def replace_placeholder_if_present(db: sqlite3.Connection, order_id: int) -> None:
    """Deletes this order's single create_placeholder_line_item() row, but
    only if it's still untouched (exact placeholder text, needs_review=1,
    source_sku_id IS NULL). If the user already manually edited/split it,
    it's no longer this placeholder and is left alone."""
    db.execute(
        "DELETE FROM sale_line_items WHERE order_id = ? AND source_sku_id IS NULL "
        "AND needs_review = 1 AND product_name = ?",
        (order_id, PLACEHOLDER_LINE_ITEM_NAME),
    )


def upsert_pull_sheet_line_item(
    db: sqlite3.Connection, order_id: int, item: Dict[str, Any], quantity: int, sale_price_total: float
) -> bool:
    """Upserts by (order_id, source_sku_id) via the partial unique index in
    db.py -- re-importing the same pull sheet updates existing rows instead
    of duplicating them. Returns True if inserted, False if updated."""
    now = db_module.now_iso()
    existing = db.execute(
        "SELECT id FROM sale_line_items WHERE order_id = ? AND source_sku_id = ?",
        (order_id, item["sku_id"]),
    ).fetchone()
    if existing:
        db.execute(
            "UPDATE sale_line_items SET product_name=?, set_name=?, card_number=?, condition=?, "
            "quantity=?, sale_price_total=?, needs_review=1, updated_at=? WHERE id=?",
            (
                item["product_name"], item["set_name"], item["card_number"], item["condition"],
                quantity, sale_price_total, now, existing["id"],
            ),
        )
        return False
    db.execute(
        "INSERT INTO sale_line_items (order_id, product_name, set_name, card_number, condition, "
        "quantity, sale_price_total, cogs_total, needs_review, source_sku_id, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 1, ?, ?, ?)",
        (
            order_id, item["product_name"], item["set_name"], item["card_number"], item["condition"],
            quantity, sale_price_total, item["sku_id"], now, now,
        ),
    )
    return True


def import_pull_sheet_csv(db: sqlite3.Connection, path: Path, filename: str) -> Dict[str, Any]:
    """Main entry point for /import's pull-sheet form. Groups every
    (product, order_number, qty) triple by order_number first, so one
    order's cards apportion against each other (see apportion_value()), not
    row-by-row across the whole file."""
    import_log_id = start_import_log(db, "pull_sheet", filename)

    rows_seen = 0
    rows_skipped_summary = 0
    rows_malformed = 0
    by_order: Dict[str, List[Dict[str, Any]]] = {}

    for raw_row in normalized_csv_rows(path):
        rows_seen += 1
        if is_pull_sheet_summary_row(raw_row):
            rows_skipped_summary += 1
            continue
        item = map_pull_sheet_row(raw_row)
        pairs, bad = parse_order_quantity_pairs(item["order_quantity_raw"])
        rows_malformed += len(bad)
        for order_number, qty in pairs:
            by_order.setdefault(order_number, []).append({**item, "quantity": qty})

    line_items_created = 0
    line_items_updated = 0
    orders_touched = 0
    unmatched_order_numbers: List[str] = []

    for order_number, items in by_order.items():
        order = db.execute(
            "SELECT * FROM orders WHERE order_number = ?", (order_number,)
        ).fetchone()
        if order is None:
            unmatched_order_numbers.append(order_number)
            continue
        orders_touched += 1
        replace_placeholder_if_present(db, order["id"])
        shares = apportion_value(order["value_of_products"], [it["quantity"] for it in items])
        for item, share in zip(items, shares):
            created = upsert_pull_sheet_line_item(db, order["id"], item, item["quantity"], share)
            if created:
                line_items_created += 1
            else:
                line_items_updated += 1

    db.commit()
    unmatched_order_numbers.sort()
    counts = {
        "rows_seen": rows_seen,
        "rows_skipped_summary": rows_skipped_summary,
        "rows_malformed": rows_malformed,
        "line_items_created": line_items_created,
        "line_items_updated": line_items_updated,
        "orders_touched": orders_touched,
        "unmatched_order_numbers": unmatched_order_numbers,
    }
    message = (
        f"Pull sheet import: {line_items_created} line item(s) created, "
        f"{line_items_updated} updated across {orders_touched} order(s)."
    )
    if unmatched_order_numbers:
        message += (
            f" {len(unmatched_order_numbers)} order number(s) not found: "
            + ", ".join(unmatched_order_numbers)
        )
    finish_import_log(
        db,
        import_log_id,
        {
            "rows_seen": rows_seen,
            "orders_created": 0,
            "orders_updated": orders_touched,
            "orders_skipped_duplicate": 0,
            "rows_needing_review": line_items_created + line_items_updated,
        },
        message,
    )
    return counts
