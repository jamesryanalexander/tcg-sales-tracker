# sample_order_list.csv -- expected results

4 rows, modeled on TCGPlayer's `OrderList` export (a third export shape, distinct from the
`ShippingExport` and pull-sheet formats already covered) -- headers `Order #,Buyer Name,Order
Date,Status,Shipping Type,Product Amt,Shipping Amt,Total Amt,Buyer Paid,Carrier Information`.
This format uses a weekday-prefixed date (`"Monday, 05 January 2026"`) and different column
names for price/shipping (`Product Amt`/`Shipping Amt` instead of `Value Of Products`/`Shipping
Fee Paid`), plus a `Status` column the other two formats don't have.

1. `ORD3001` -- complete row, `Completed - Paid`.
2. `ORD3002` -- complete row, `Shipped - In Transit`, free shipping ($0.00).
3. `ORD3003` -- `Canceled`, with real dollar amounts ($50.00 product + $5.00 shipping). Should
   still be imported (visible, for audit) but excluded from every P&L total.
4. Exact duplicate of row 1 (`ORD3001` again) -- should be skipped as a duplicate.

Load via `flask --app app seed-fixture tests/fixtures/sample_order_list.csv` (the existing
`seed-fixture` command already accepts a path argument -- no new CLI command needed, since this
is still the same `import_orders_csv()` entry point, just a different real-world CSV shape).

## After `flask --app app seed-fixture tests/fixtures/sample_order_list.csv`

Actual output: `Seeded 4 rows: 3 orders created, 1 duplicates skipped, 2 needing review.`

| order_number | order_date | value_of_products | shipping_charged | marketplace_fee | status       | fulfillment_status    | excluded_from_pnl |
|--------------|------------|--------------------|--------------------|-------------------|--------------|------------------------|---------------------|
| ORD3001      | 2026-01-05 | 20.00              | 4.00               | 3.48 (estimated)  | needs_review | Completed - Paid      | 0                    |
| ORD3002      | 2026-01-06 | 15.00              | 0.00               | 2.29 (estimated)  | needs_review | Shipped - In Transit  | 0                    |
| ORD3003      | 2026-01-07 | 50.00              | 5.00               | 7.59 (estimated)  | manual       | Canceled               | 1                    |

Dates parse correctly (no "today" fallback), prices/shipping populate from `Product
Amt`/`Shipping Amt`, and `ORD3003` gets `status='manual'` (not `needs_review`) despite missing
postage -- there's nothing to reconcile on a cancelled order. `rows_needing_review = 2` is
ORD3001 + ORD3002 only (both missing postage, which this export never includes); ORD3003 doesn't
count since it's excluded from the review workflow entirely.

## Dashboard P&L for year 2026 (actual computed values, via `/export/summary.csv?year=2026`)

| Line              | Amount  | Notes                                                        |
|-------------------|---------|---------------------------------------------------------------|
| Revenue           | $39.00  | (20+15) + (4+0) -- **excludes** ORD3003's $55                 |
| COGS              | $0.00   | no COGS entered yet                                            |
| Marketplace Fees  | $5.77   | 3.48 + 2.29 -- **excludes** ORD3003's $7.59                    |
| Postage           | $0.00   | none of these orders have it (expected for this export type)  |
| Insurance         | $0.00   | none in this fixture                                           |
| Other Expenses    | $0.00   |                                                                  |
| **Net Profit**    | **$33.23** |                                                               |

## Verify exclusion + idempotency

- `/sales?status=excluded` must show `ORD3003` only.
- Re-running the same import a second time: `0 orders created, 4 duplicates skipped, 0 needing
  review` -- no duplicate rows, order count stays at 3.
