# sample_pull_sheet.csv -- expected results

6 rows (5 product rows + 1 trailing summary row), modeled on a TCGPlayer pull sheet export.
Designed to be run **after** `flask --app app seed-fixture` (loads `sample_orders_export.csv`,
which creates orders ORD1001-ORD1004) -- this importer only attaches to orders that already
exist, it never creates them.

## After `flask --app app seed-pull-sheet-fixture`

- `rows_seen = 6`, `rows_skipped_summary = 1` (the trailing "Orders Contained in Pull Sheet:" row),
  `rows_malformed = 0`
- `line_items_created = 5`:
  - `ORD1001`: "Lightning Bolt" qty 1, `sale_price_total = 25.00` (100% of its `value_of_products`
    -- only card for this order)
  - `ORD1002`: "Counterspell" qty 1, `sale_price_total = 10.00` (100% -- only card for this order)
  - `ORD1003`: "Counterspell" qty 2, `sale_price_total = 5.00` (100% -- only card for this order;
    a separate `sale_line_items` row from ORD1002's even though it's the same SKU, since
    `order_id` differs)
  - `ORD1004`: "Island" qty 3, `sale_price_total = 24.00` (3/5 of its $40.00 `value_of_products`,
    apportioned against "Mountain" by quantity)
  - `ORD1004`: "Mountain" qty 2, `sale_price_total = 16.00` (2/5 of $40.00; 24.00 + 16.00 = 40.00,
    reconciles exactly via largest-remainder rounding)
- `line_items_updated = 0` (first run)
- `orders_touched = 4`
- `unmatched_order_numbers = ["ORD9999"]` -- present in the pull sheet, not in the orders CSV;
  reported, not guessed at.

## Verify placeholders were replaced, not duplicated

Each of ORD1001-ORD1004 should have **only** the real line item(s) above afterward -- the
`"(review needed — split into per-card line items)"` placeholder row from
`create_placeholder_line_item()` must be gone for all four, not left alongside the new rows.

## Idempotency check

Re-running the same import a second time should produce `line_items_created = 0`,
`line_items_updated = 5` (every row upserted by `order_id` + `source_sku_id`), and the
`sale_price_total` values must be unchanged.
