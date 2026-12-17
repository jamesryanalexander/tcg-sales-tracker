# sample_order_list_v2.csv -- expected results

Simulates re-importing `sample_order_list.csv` "a week later," once statuses have moved on.
Same order numbers (`ORD3001`-`ORD3003`) and same dollar amounts throughout -- only `Status`
changes, plus one brand-new order (`ORD3004`) to confirm normal creation still works in the same
batch as a refresh.

| Order      | v1 status             | v2 status          | What should happen                                      |
|------------|------------------------|---------------------|-----------------------------------------------------------|
| `ORD3001`  | Completed - Paid       | Refunded            | **Unchanged** if locked first (see below); refreshed + `excluded_from_pnl=1` if not locked |
| `ORD3002`  | Shipped - In Transit   | Completed - Paid    | Refreshed -- status text updates, counted as `orders_updated`, financial fields untouched |
| `ORD3003`  | Canceled               | Canceled            | No real change -- counted as `orders_skipped_duplicate`, not `orders_updated` |
| `ORD3004`  | (new)                  | Completed - Paid    | Created normally, counted as `orders_created`              |

## Steps

```bash
flask --app app seed-fixture tests/fixtures/sample_order_list.csv
sqlite3 data/tcg_sales_tracker.sqlite3 "UPDATE orders SET fulfillment_status_locked=1 WHERE order_number='ORD3001';"
flask --app app seed-fixture tests/fixtures/sample_order_list_v2.csv
```

(The `UPDATE` simulates checking "Lock fulfillment status" on `ORD3001`'s edit page -- doing it
via the actual edit form also works, but must include every field the form renders, including
the existing line item's hidden `line_item_id`/`product_name`, since a full form save replaces
the whole line-item set; a hand-rolled request missing those fields will incorrectly delete the
order's line items, which is a test-harness mistake, not an app bug.)

## Expected after the second import

Actual output: `Seeded 4 rows: 1 orders created, 2 duplicates skipped, 1 needing review.`

| order_number | fulfillment_status | excluded_from_pnl | fulfillment_status_locked | value_of_products | shipping_charged | marketplace_fee |
|--------------|----------------------|----------------------|------------------------------|----------------------|----------------------|----------------------|
| ORD3001      | Completed - Paid (unchanged -- locked) | 0 | 1 | 20.00 | 4.00 | 3.48 |
| ORD3002      | Completed - Paid (refreshed)           | 0 | 0 | 15.00 | 0.00 | 2.29 |
| ORD3003      | Canceled (unchanged)                    | 1 | 0 | 50.00 | 5.00 | 7.59 |
| ORD3004      | Completed - Paid (new)                   | 0 | 0 | 30.00 | 3.00 | 4.67 |

`import_log` for the second import: `orders_created=1` (ORD3004), `orders_updated=1` (ORD3002 --
the only order whose fulfillment status actually changed and wasn't locked),
`orders_skipped_duplicate=2` (ORD3001, locked; ORD3003, status genuinely unchanged).

Every order's `value_of_products`/`shipping_charged`/`marketplace_fee` and line items are
byte-for-byte identical before and after the second import -- confirm via:
```bash
sqlite3 data/tcg_sales_tracker.sqlite3 "SELECT o.order_number, li.sale_price_total FROM orders o JOIN sale_line_items li ON li.order_id=o.id;"
```

## Dashboard P&L for 2026 after both imports

Revenue = `(20+4) + (15+0) + (30+3)` = **$72.00** (`ORD3003`'s `55.00` stays excluded, same as
before the status refresh -- a pure status-text refresh that doesn't flip `excluded_from_pnl`
never changes the P&L).
