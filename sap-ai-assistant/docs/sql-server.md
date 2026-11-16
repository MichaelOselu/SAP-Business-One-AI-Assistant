# Faster reports: reading SQL Server directly

By default reports read SAP through the Service Layer, which is safe but slow for large periods. If MIKE can also read the
company database, reports run as SQL queries: typically many times faster, and the 20,000-document cap rarely matters.

**Read only.** MIKE never writes to the database. Posting transactions (invoices, payments...) still goes through the Service Layer, so SAP's own business rules and validations always apply.

## Setup (5 minutes)
1. Install the **Microsoft ODBC Driver 17 or 18 for SQL Server** on the machine running MIKE, then `pip install pyodbc`.
2. In SQL Server, create a login that can only read the company database:
   ```sql
   CREATE LOGIN mike_reports WITH PASSWORD = 'a-long-random-password';
   USE [YOUR_SAP_COMPANY_DB];
   CREATE USER mike_reports FOR LOGIN mike_reports;
   ALTER ROLE db_datareader ADD MEMBER mike_reports;
   ```
3. In `.env` set `SQL_SERVER`, `SQL_DATABASE` (or reuse `SAP_COMPANY_DB`), `SQL_USER`, `SQL_PASSWORD` (or `SQL_TRUSTED_CONNECTION=true`), and `SQL_DRIVER` to the driver you installed (e.g. `ODBC Driver 18 for SQL Server`). Restart MIKE.
4. As an administrator open `/api/reports/_source?check=true`. It reports whether the connection works and lists any expected SAP columns your database does not have. Reports still run if some are missing; those figures are just blank.

## How it behaves
- `REPORT_SOURCE=auto` (default): SQL Server when `SQL_SERVER` is set, otherwise the Service Layer. If SQL Server cannot be reached, reports fall back to the Service Layer for a minute and show a warning. `sql` makes that an error instead; `service_layer` never uses SQL.
- Each report shows where its data came from ("read from SQL Server") and whether it is a saved result. **Refresh** re-reads SAP. Finished reports are reused for `REPORT_RESULT_CACHE_SECONDS`; identical reads running at once share one query.
- Queries use `READ UNCOMMITTED` by default (`SQL_READ_UNCOMMITTED`) so reports never wait for, or block, users posting in SAP. Set it to false if you need only committed data.
- Values are always passed as query parameters, table names come from a fixed list, and only columns that exist in your database are requested.
- Cancelled documents and their cancelling documents are both excluded, so cancelled invoices do not distort sales.

## Honest limits
- The table and column mapping follows the standard SAP Business One schema (OINV/INV1, OITM/OITW, OJDT/JDT1...). It was verified for logic against a stand-in database and must be checked on your own database with the self-test above and by comparing a few report totals with SAP's own reports.
- User-defined fields are not read yet. SAP HANA is not supported (SQL Server only).

## Tables used in v0.9 and how sure the mapping is
Columns are checked against your database when MIKE starts a read, so a missing column only blanks that figure. Confidence in the standard SAP B1 names:

| Confidence | Tables |
|---|---|
| High | OINV/INV1 and the other document tables, OCRD, OITM/OITW, OJDT/JDT1, ORCT/OVPM, OUSR, OPRJ, OPRC, OBPL |
| Medium (verify once) | RCT1/VPM1 cheques, JDT1 open-balance columns (BalDueDeb/BalDueCred), OIBT batches, OBTN, OWOR/WOR1 production, ACRD change log, OWDD/WDD1 approvals, document time (OINV.DocTime) |
| Lower (compare with SAP's own report) | OITL/ITL1 inventory log: document-type codes and quantity sign |

Check any table's columns without reading data: `/api/reports/_columns?table=ACRD` (administrators). If a report shows blanks, send that list and the report name and the mapping can be corrected quickly.

Reports that only SQL Server can supply (they say so if it is not configured): *Changes to business partner master data*, and the batch reports.

Not built yet because the SAP column layout needs confirming on a real database first: fixed-asset register and depreciation, landed-cost analysis, HR/payroll.
