> **Disclosure:** This is a personal app for tracking my own TCGPlayer card sales for tax
> record-keeping. It was built with the help of Claude Code; all AI-generated components have
> been manually reviewed and tested to ensure stability and security. All human created and
> guided code is released under a Creative Commons CC-0 Dedication to the extent necessary.
> **This app does not provide tax advice** -- verify totals with your accountant before filing.

# TCG Sales Tracker

A local-first Flask app that tracks sales of cards sold on TCGPlayer (primarily) for tax
purposes: Cost of Goods Sold (COGS), sale price, shipping charged to buyers, marketplace fees,
postage, and general selling expenses (supplies, subscriptions, etc.), rolling up into a
profit/loss report by year.

Sibling apps: [`collection-tracker`](../collection-tracker) and
[`basic-land-tracker`](../basic-land-tracker). Same stack and visual language, different accent
color to tell them apart.

## v1 scope

- **CSV import only.** No TCGPlayer credentials are stored and nothing logs into TCGPlayer on
  your behalf. You export your order history from the
  [TCGPlayer Seller Portal](https://seller.tcgplayer.com/) (Orders -> select orders -> Export
  Shipping) and upload the CSV on the **Import** page.
- **COGS is entered manually** per sale -- this app is standalone and does not read from
  `collection-tracker`'s database.
- **Sales + expense ledger only.** Tracking *current* TCGPlayer listings/inventory (what's for
  sale right now, as opposed to what's already sold) is an intentional phase 2 -- see "Future
  work" below.

TCGPlayer's exact export columns vary and per-order marketplace fees are never included at all
(they only show up in a separate seller payout/statement report, if at all). The importer is
tolerant of column-name variance: whatever it can't find is left blank. Since marketplace fees
are *never* in the export, missing fees are instead auto-**estimated** from your seller tier
(set in Settings) using TCGPlayer's published fee schedule -- shown with an "est." badge and
editable anywhere. Postage and insurance are never in TCGPlayer's export either (they're your
own cost, not theirs to report) and aren't estimated -- an order missing either is flagged
**needs review**, with inline edit fields right on the Sales list and Dashboard so filling them
in doesn't require opening the full sale page. Each order's Total (price + shipping, what the
buyer actually paid) is also shown there, alongside the fee/postage/insurance breakdown. The
whole table is one form -- edit as many rows as you like, then click **Save all changes** once
(at the top or bottom of the table) to save everything together, instead of saving row by row.

Re-uploading the same export is always safe -- orders are matched and deduplicated by order
number, and **re-importing never touches an order's price, shipping, fee, postage, insurance,
or line items**, no matter how many times you re-upload. The one exception is fulfillment
status: TCGPlayer's own status text for an order changes over time (e.g. "Shipped - In Transit"
→ "Completed - Paid"), so re-importing automatically refreshes just that -- and the
cancelled/refunded flag it drives -- without you having to hand-edit it. If you ever want to
freeze a specific order's status (e.g. you know about a refund TCGPlayer's export hasn't caught
up to yet), check "Lock fulfillment status" on that order's edit page and future re-imports will
leave it alone.

There's also a second importer for TCGPlayer's **pull sheet** export, which has real per-card
product data (name, set, condition) and which order(s) each card went into, but no price. It
attaches real per-card line items to orders you've already imported via the orders CSV above
(matched by order number -- it never creates new orders, since pull sheets have no order date).

**Orders CSV column names vary by which TCGPlayer export you use** -- both the Seller Portal's
"Export Shipping" CSV and its "Order List" CSV work (different column names, different date
formats; the importer's tolerant matching handles both under one roof). If TCGPlayer's "Order
List" export is the one you're using, it also includes order status: any order whose status
contains "cancel" or "refund" is still imported (visible in Sales, tagged with an **Excluded**
badge) but never counted in the dashboard/P&L totals -- toggle this manually on any sale too
(e.g. a refund discovered later) via its edit page.

## Local dev

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
flask --app app run --debug
```

Open http://127.0.0.1:5000. The SQLite DB auto-creates at `data/tcg_sales_tracker.sqlite3`.

### Try it without a real TCGPlayer export

```bash
flask --app app seed-fixture
```

Loads `tests/fixtures/sample_orders_export.csv` through the same importer a real upload uses.
See `tests/fixtures/sample_orders_export.README.md` for the expected counts and a
hand-calculated profit/loss total to sanity-check the dashboard against. Follow it with
`flask --app app seed-pull-sheet-fixture` to also see the pull-sheet importer attach real
per-card line items (see `tests/fixtures/sample_pull_sheet.README.md`).

## CLI commands

- `flask --app app init-db` -- create the SQLite schema and seed default expense categories.
- `flask --app app seed-fixture [path]` -- import a sample (or real) orders CSV.
- `flask --app app seed-pull-sheet-fixture [path]` -- import a sample (or real) pull sheet CSV;
  run `seed-fixture` first, since this only attaches to orders that already exist.
- `flask --app app estimate-missing-fees` -- one-time backfill: estimates `marketplace_fee` for
  any already-imported order where it's still blank, using your current seller tier. New
  imports estimate automatically going forward; this is only needed for orders imported before
  fee estimation existed.
- `flask --app app hash-password '<password>'` -- generate a hash for `AUTH_PASSWORD_HASH`.
  Prints two forms: a raw hash for local dev, and a `$$`-escaped form for `.env` -- use the
  escaped one for Docker (see the comment in `.env.example` for why; Compose otherwise
  silently corrupts the hash and warns `variable is not set` with pieces of it as the name).

## Config

- `.env` (gitignored, copy from `.env.example`) -- used by the Docker deployment.
- `MAX_UPLOAD_MB` caps CSV/receipt upload size (default 20 MB -- orders CSVs are tiny; this
  mostly matters for receipt image uploads).

## Deployment

Runs behind the same shared reverse proxy as the sibling apps (see
[`edge-caddy`](../edge-caddy)) -- this app's own `docker-compose.yml` publishes no host ports,
only `expose`s port 5000 internally on the shared `edge` Docker network.

```bash
cp .env.example .env
# fill in real AUTH_USERNAME/AUTH_PASSWORD_HASH/SECRET_KEY -- strongly recommended here, since
# this app stores real sales and expense records used for tax filing, not just collectible
# values like the sibling apps. Use the "$$"-escaped hash flask hash-password prints for
# AUTH_PASSWORD_HASH, not the raw one (see .env.example) -- otherwise Compose will warn
# "variable is not set" and silently corrupt it, breaking login with no obvious error.
docker network inspect edge >/dev/null 2>&1 || docker network create edge
docker compose up -d --build
```

Then add a site block in `edge-caddy/Caddyfile` pointing at `tcg-sales-tracker-app:5000` and
`docker compose up -d` there to pick it up -- see `edge-caddy/README.md` for the full runbook.

`--workers 1` in the Dockerfile matches the sibling apps' convention. There's no background
scheduler in v1 (nothing runs automatically -- see below), so it isn't load-bearing yet, but is
kept now to avoid a prod config change if/when phase 2 adds one.

## Future work (not built yet)

- **Automatic TCGPlayer sync**: if/when official TCGPlayer Seller API access is available, a
  `tcgplayer.py` client (modeled on `collection-tracker/echomtg.py`) and a `scheduler.py`
  (modeled on `collection-tracker/scheduler.py`) could feed the exact same
  `importer.upsert_order()` function the CSV path uses today -- no schema changes needed.
  `import_log.import_type` already has room for an `'api_sync'` value alongside `'orders_csv'`.
- **Current inventory/listings tracking**: a `listings` table (what's for sale right now,
  analogous to `collection-tracker`'s `inventory_items`), with a nullable FK added to
  `sale_line_items` later via the same `PRAGMA table_info` + `ALTER TABLE` pattern
  `basic-land-tracker` uses for its `origin`/`group_key` columns.
