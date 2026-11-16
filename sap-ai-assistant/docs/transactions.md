# Posting transactions with MIKE

Everything below follows one path: **ask in chat → MIKE validates against live SAP → a proposal appears in the Proposals tab →
a person with the right role approves → SAP is called → the result is read back and audited.** MIKE itself has no write tool.

## What can be prepared

| Area | Kinds | Service Layer entity |
|---|---|---|
| Sales | quotation, order, delivery, return, A/R invoice, A/R credit memo, A/R down payment | Quotations, Orders, DeliveryNotes, Returns, Invoices, CreditNotes, DownPayments |
| Purchasing | purchase request, purchase quotation, purchase order, goods receipt PO, goods return, A/P invoice, A/P credit memo, A/P down payment | PurchaseRequests, PurchaseQuotations, PurchaseOrders, PurchaseDeliveryNotes, PurchaseReturns, PurchaseInvoices, PurchaseCreditNotes, PurchaseDownPayments |
| Inventory | stock transfer, goods receipt, goods issue | StockTransfers (InventoryTransferRequests as draft), InventoryGenEntries, InventoryGenExits |
| Finance | incoming payment, outgoing payment, journal entry | IncomingPayments, VendorPayments, JournalEntries |
| Master data | business partner, item | BusinessPartners, Items |
| Actions | close, cancel, post an SAP draft as a real document | `Entity(key)/Close`, `/Cancel`, `Drafts(key)/SaveDraftToDocument` |

Example requests: *"Create a sales order for C20000: 5 of A00001 at 20 each"*, *"Copy sales order 110 into a delivery"*,
*"Invoice delivery 205"*, *"Record a payment from C20000 against invoice 1003 into account 1000"*,
*"Journal entry: debit 6000 250, credit 1000 250, memo accrue consulting"*, *"Create a new supplier called Acme Ltd"*,
*"Close purchase order 220, supplier cancelled"*, *"Post draft 7"*.

## Draft or posted?

* `EXECUTION_MODE=post` (default): an approved document is **posted** in SAP. `draft`: it becomes an SAP draft you post in SAP.
  A single request can say "as a draft" to override `post`.
* Payments, journal entries, goods receipts/issues, master data and close/cancel have **no draft**: approval posts immediately.
  The Proposals tab marks these with a red **posts immediately** badge and the confirm dialog says so.
* `ALLOW_DIRECT_POSTING=false` is the kill switch: documents become drafts and everything without a draft is refused.

## Who can do what

| Role | Prepares and approves |
|---|---|
| `sales` | sales documents |
| `buyer` | purchasing documents; may *prepare* (not approve) stock transfers and goods movements |
| `warehouse` | stock transfers, goods receipts and issues |
| `accountant` | payments, journal entries |
| `admin` | everything, including master data |

Set `ALLOW_SELF_APPROVAL=false` so the requester can never approve their own proposal. SAP's own authorisations still apply to the
service-layer user that MIKE logs in with.

## Checks done before a proposal exists (and again at approval)

* partner exists, right type (customer/supplier), active, not frozen; credit-limit warning for sales documents
* items exist, active, not frozen, flagged for sales/purchase/inventory; warehouses exist and are active
* quantities and amounts are positive and under safety limits; stock availability (blocking for direct goods issue/transfer)
* **document flow**: a delivery may be copied from an order, an invoice from a delivery, and so on; the base must be open, belong to the same
  partner, and requested quantities may not exceed what is still open. Lines carry BaseType/BaseEntry/BaseLine so SAP links the documents.
* payments: invoices exist, belong to the partner, have an open balance, and amounts do not exceed it; the bank/cash account is active
* journal entries balance to the cent and use active accounts
* new partners/items do not already exist (duplicate-name warning)
* close/cancel: the document exists and is in a state that allows it
* batch/serial-managed items cannot be posted directly from chat (SAP needs the numbers); they are allowed as drafts with a warning

## Limits worth knowing

* Field names follow the Service Layer reference; patch levels differ slightly. Run a first test in a **test company database**, with
  `EXECUTION_MODE=draft`, then switch.
* Not covered: multi-currency settlement, withholding tax, batch/serial number assignment, landed costs, production orders, approval
  procedures configured inside SAP (SAP may still route a document to its own approval workflow).
