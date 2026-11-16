# Reports

MIKE ships with a built-in report library so that nobody needs to connect Power BI (or Excel pivots) to SAP to get the standard business reports. Every report is computed live from SAP by plain Python code (no AI in the numbers), so each figure traces back to SAP documents.

## Using them

- **Reports screen** (sidebar): search, filter by category, star favourites, pick a period, run. Each result has KPI cards, charts, sortable/filterable tables, an **Excel** download (one sheet per table plus a Summary sheet), **CSV** per table, **Print / PDF** (browser print) and **Ask MIKE about this**.
- **Chat**: ask in words ("show the receivables ageing report", "gross margin by customer this year"). MIKE finds the report with `list_reports`, runs it with `run_report`, draws the charts and explains the result.
- **API**: `GET /api/reports` (catalog), `GET /api/reports/{id}?period=this_month&...` (run), `GET /api/reports/{id}/export?format=xlsx|csv&table=0` (download; exports contain every row). Requires the `analytics` permission (every role except `viewer`). Rate limited and audited (`report_run`).

## Periods

today, last_7_days, last_30_days, last_90_days, this_month, last_month, this_quarter, last_quarter, this_year, last_year, last_12_months, or `custom` with `start` and `end` (max 10 years). Current periods run to today. Where it makes sense, KPIs show the change against the previous period.

## How the numbers are defined

- Net sales = document total minus VAT, invoices minus credit memos, converted to local currency with each document's rate. Cancelled documents are excluded.
- Margins use SAP's own line `GrossProfit`; stock figures use `ItemWarehouseInfoCollection` (in stock, committed, ordered, minimum/maximum).
- Receivables/payables ageing uses open invoices and credit memos with due dates.
- Trial balance, balance sheet and P&L use journal entries for the period plus the chart-of-accounts `Balance` as the anchor (closing = current balance minus later movements). Check them against SAP's own financial reports before relying on them for statutory purposes.
- Date, status and cancelled filters are re-applied in the app, so results do not depend on SAP's filter support.

## New in 0.9

See [v0.9.md](v0.9.md) for the 24 new reports, dashboards, budgets, insights and the data feed.

## Speed

Reports read SQL Server directly when configured ([sql-server.md](sql-server.md)); finished reports are reused for 60 seconds (Refresh re-reads SAP). See also [scheduling.md](scheduling.md) for e-mailed reports and alerts.

## Limits and settings (`.env`)

- `REPORT_MAX_DOCUMENTS` (default 20000): documents read per source. If a period has more, the report shows a warning and the figures are partial; narrow the period.
- `REPORT_MAX_ROWS` (2000) rows shown on screen per table (exports are complete); `REPORT_CACHE_SECONDS` (120) reuse of SAP reads between reports; `REPORT_RATE_LIMIT_PER_MIN` (20) per user; `REPORT_CONCURRENCY` (3) reports running at once.
- Reports are read-only. If your SAP patch level rejects a field name, the reader retries without `$select`; entity and field names live in `app/reports/*.py`.

## Self-service

`custom.pivot` sums/averages/counts any field of any entity grouped by any field or by day/month/quarter/year; `custom.document_register` lists any document type with filters, ready for Excel.

## Adding a report

Create an `async def (ctx, out)` in `app/reports/` and decorate it with `@report(id, title, category, description, params=..., period=...)`. Use `ctx.docs()` / `ctx.rows()` for capped, cached reads and `out.kpi/table/chart/note` for output. Add it to the import in `app/reports/__init__.py` if it is a new module. `tests/test_reports.py` automatically runs every registered report against generated data and against an empty system.

## Catalog (87 reports)

### Executive (1)

| Report | What it answers |
|---|---|
| `exec.summary` Executive summary | One page for management: sales, purchasing, receivables, payables, stock value and the top customers and items. |

### Sales (24)

| Report | What it answers |
|---|---|
| `sales.overview` Sales overview | Net sales, invoices, credit memos and customers for the period, compared with the previous period and last year, with trend and top customers/items. |
| `sales.trend` Sales trend | Net sales over time by day, week, month, quarter or year, with the same period last year alongside. |
| `sales.by_customer` Sales by customer | Net sales, invoices, credits and share for every customer. |
| `sales.by_item` Sales by item | Quantity, net sales and average selling price for every item. |
| `sales.by_item_group` Sales by item group | Net sales and quantity per item group. |
| `sales.by_customer_group` Sales by customer group | Net sales per customer group. |
| `sales.by_salesperson` Sales by salesperson | Net sales and invoices per sales employee. |
| `sales.by_region` Sales by country / region | Net sales per customer country. |
| `sales.by_warehouse` Sales by warehouse | Net sales and quantity shipped from each warehouse. |
| `sales.by_currency` Sales by currency | Net sales (local currency) by document currency. |
| `sales.pareto_customers` Customer ABC (Pareto) analysis | Which customers generate 80 % of your sales. |
| `sales.pareto_items` Item ABC (Pareto) analysis | Which items generate 80 % of your sales. |
| `sales.margin_by_item` Gross margin by item | Revenue, cost and gross profit by item, using SAP's own line gross profit. |
| `sales.margin_by_customer` Gross margin by customer | Revenue, cost and gross profit by customer, using SAP's own line gross profit. |
| `sales.discounts` Discount analysis | How much discount was given, to whom and on which items (line discount percentages). |
| `sales.seasonality` Sales by weekday and month | When do customers buy? Net sales by day of the week and by calendar month. |
| `sales.new_vs_returning` New vs returning customers | How much of the period's sales came from customers who bought for the first time, compared with existing ones. |
| `sales.lost_customers` Lapsed customers (no recent purchases) | Customers who bought before but have not been invoiced for the last N days: your win-back list. |
| `sales.item_price_trend` Item selling price trend | Average selling price of one item over time, with the lowest and highest price charged. |
| `sales.order_backlog` Open sales orders (order book) | Everything customers have ordered that is not yet delivered, by customer and due month, with what is overdue. |
| `sales.quotation_conversion` Quotation conversion | How many sales quotations turned into sales orders, by month and by customer. |
| `sales.delivery_performance` On-time delivery performance | Were deliveries made on or before the sales order due date? On-time rate, average days late, by month and customer. |
| `sales.returns_analysis` Returns and credit memos | Customer returns and credit memos by item and customer, as a share of what was sold. |
| `sales.top_movers` Growing and declining items | Which items grew or fell the most compared with the previous period of the same length. |

### Purchasing (17)

| Report | What it answers |
|---|---|
| `purchasing.overview` Purchasing overview | Spend, supplier invoices, credit memos and suppliers for the period, with trend and top suppliers/items. |
| `purchasing.trend` Purchasing trend | Net spend over time with the same period last year alongside. |
| `purchasing.by_supplier` Spend by supplier | Net spend, invoices, credits and share for every supplier. |
| `purchasing.by_item` Spend by item | Quantity, spend and average purchase price per item. |
| `purchasing.by_item_group` Spend by item group | Spend and quantity per item group. |
| `purchasing.by_buyer` Spend by buyer | Spend per purchasing employee (sales employee on the purchase document). |
| `purchasing.by_currency` Spend by currency | Net spend (local currency) by document currency. |
| `purchasing.supplier_pareto` Supplier concentration (Pareto) | How dependent are you on a few suppliers? Cumulative share of spend by supplier. |
| `purchasing.price_variance` Purchase price variance by item | Items bought at different prices: lowest, highest, average and latest price, and how far the latest is from the average. |
| `purchasing.price_trend` Item purchase price trend | Average price paid for one item per month, and the price each supplier charged. |
| `purchasing.open_po_backlog` Open purchase orders | Everything ordered from suppliers and not yet received, by supplier and due month, with what is overdue. |
| `purchasing.supplier_delivery` Supplier delivery performance | Were goods received on or before the purchase order due date? On-time rate and days late by supplier. |
| `purchasing.grni` Goods received not invoiced (GRNI) | Goods receipt POs that have not been fully invoiced by the supplier yet: your accrual and the age of each receipt. |
| `purchasing.open_requests` Open purchase requests | Purchase requests that have not been turned into orders yet, with their age. |
| `purchasing.returns` Goods returns and supplier credits | Goods returned to suppliers and A/P credit memos, by supplier and item. |
| `purchasing.price_anomalies` Purchase price anomalies | Purchase lines priced far above or below the usual price for the same item: a review list. |
| `purchasing.duplicate_invoices` Possible duplicate supplier invoices | Supplier invoices that look like the same bill entered twice (same supplier, similar amount and reference, close dates). |

### Inventory (15)

| Report | What it answers |
|---|---|
| `inventory.stock_on_hand` Stock on hand | Quantity, committed, on order, available and value for every item in every warehouse. |
| `inventory.valuation` Inventory valuation | Stock value by item group and warehouse, with the biggest items. |
| `inventory.below_minimum` Items below minimum stock | Items whose stock is under the minimum level set in SAP, with the shortfall and what is already on order. |
| `inventory.stockouts` Out-of-stock and negative stock | Items with no stock left (or negative stock), and how much customers have committed. |
| `inventory.shortages` Shortages against customer orders | Items where customer orders (committed) exceed what is in stock, with supply that is on order. |
| `inventory.overstock` Overstock | Items holding more than the maximum stock level set in SAP, and the value of the excess. |
| `inventory.slow_moving` Slow-moving and dead stock | Stock that has not been sold for a long time: value tied up, last sale date and how long ago. |
| `inventory.abc` Inventory ABC classification | Classify items A/B/C by stock value or by sales value, to focus counting and purchasing effort. |
| `inventory.turnover` Inventory turnover and days of stock | How fast stock sells: cost of sales vs stock value (turnover) and days of stock, per item. |
| `inventory.stock_cover` Days of stock cover | How many days current stock will last at recent sales speed, flagging items that will run out before a new order can arrive. |
| `inventory.movements` Stock movements summary | What came in and went out: purchase receipts, deliveries, returns, goods receipts and issues, transfers: by type and top items. |
| `inventory.transfers` Warehouse transfers | Stock transfers between warehouses: routes, quantities and the items moved. |
| `inventory.price_lists` Price list report | Item prices in every price list side by side. |
| `inventory.reorder_plan` Reorder plan (forecast-based) | What to order now: demand forecast, safety stock and lead time turned into recommended order quantities. |
| `inventory.demand_forecast` Demand forecast | Expected weekly demand per item from sales history, with forecast method and reliability. |

### Finance (21)

| Report | What it answers |
|---|---|
| `finance.receivables_ageing` Receivables ageing | Who owes you what, bucketed by days overdue (current, 1-30, 31-60, 61-90, 90+), per customer. |
| `finance.payables_ageing` Payables ageing | What you owe suppliers, bucketed by days overdue, per supplier. |
| `finance.overdue_invoices` Overdue customer invoices | Every unpaid customer invoice past its due date, oldest first: your collection list. |
| `finance.overdue_bills` Overdue supplier bills | Every unpaid supplier invoice past its due date: what to pay first. |
| `finance.collections` Customer payments received (collections) | Money received from customers by month, customer and payment method. |
| `finance.payments_made` Supplier payments made | Money paid to suppliers by month, supplier and payment method. |
| `finance.cash_flow` Cash flow (actual receipts and payments) | Money in from customers against money out to suppliers, per month, with running net cash movement. |
| `finance.cash_forecast` Cash forecast (from open invoices) | Expected receipts from open customer invoices and payments due on supplier invoices, week by week, plus what is already overdue. |
| `finance.payment_behaviour` Customer payment behaviour | How long each customer really takes to pay, against their terms: average days to pay and share paid on time. |
| `finance.credit_exposure` Credit limit and exposure | Customer balances against their credit limits, including open orders, with customers over their limit flagged. |
| `finance.customer_statement` Customer statement | Every invoice, credit memo and payment for one customer with a running balance and open items. |
| `finance.supplier_statement` Supplier statement | Every bill, credit memo and payment for one supplier with a running balance and open items. |
| `finance.working_capital` Working capital (DSO, DPO, DIO) | Receivables, payables and inventory, and how many days of sales, purchases and cost of sales they represent. |
| `finance.vat_summary` VAT summary (output vs input) | VAT charged on sales against VAT paid on purchases, per month, and the net amount payable. |
| `finance.trial_balance` Trial balance | Opening balance, period debits and credits and closing balance for every G/L account. |
| `finance.profit_and_loss` Profit and loss (income statement) | Revenue, cost of sales, gross profit, expenses and net profit for the period, compared with the previous period and by month. |
| `finance.balance_sheet` Balance sheet | Assets, liabilities and equity at a chosen date, with the current-year result. |
| `finance.general_ledger` General ledger (account detail) | Every journal line on one G/L account with a running balance. |
| `finance.journal_register` Journal entries register | All journal entries in the period with memo, reference and amount. |
| `finance.expenses` Expenses by account | Operating and cost-of-sales expenses by G/L account, with the monthly pattern of the biggest ones. |
| `finance.unusual_journals` Unusual journal entries | Journal lines whose amount is far outside the normal range for their account: a review list. |

### CRM & service (4)

| Report | What it answers |
|---|---|
| `crm.pipeline` Sales pipeline | Open sales opportunities by stage and salesperson: count, potential and weighted value. |
| `crm.activities` Activities & follow-ups | Calls, meetings and tasks: open versus done, overdue follow-ups, workload per user. |
| `crm.service_calls` Service calls | Service calls opened in the period: status, priority, age of open calls and resolution time. |
| `crm.contracts_expiring` Service contracts expiring | Service contracts that end within the chosen number of days, so renewals are not missed. |

### Operations (1)

| Report | What it answers |
|---|---|
| `operations.production_orders` Production orders | Production orders by status, planned versus completed quantity and overdue orders. |

### Master data (2)

| Report | What it answers |
|---|---|
| `master.data_quality` Master data quality | Missing or doubtful master data: partners without email/phone/terms, items without group or price, possible duplicate names. |
| `master.new_partners` New business partners | Customers and suppliers created in the period. |

### Custom (2)

| Report | What it answers |
|---|---|
| `custom.pivot` Custom pivot | Sum, average, count, min or max of any field on any SAP entity, grouped by any field or by month/quarter/year. The self-service builder. |
| `custom.document_register` Document register | A list of any document type in the period with status, partner and total, for audit or export to Excel. |
