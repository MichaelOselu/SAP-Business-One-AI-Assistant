# MIKE · SAP Business One AI Assistant (v1.5.0)

MIKE is an AI-powered assistant for decision support and process automation in SAP Business One.
FastAPI backend over the Service Layer + tool-calling LLM agents + forecasting/anomaly analytics
+ human-approved execution + audit log + evaluation harness + a small web UI.

## Reports

A built-in library of 87 ready-made reports (sales, purchasing, inventory, finance, CRM, operations, executive, plus a self-service pivot) with charts, Excel/CSV export and print, available in the Reports screen, the API and in chat. It replaces the need for a separate BI tool for standard reporting. See [docs/reports.md](docs/reports.md).

**New in 1.2:** **What MIKE noticed** is now a findings report with **52 daily checks** across sales, finance, banking, purchasing, stock, controls, production and customers. Each finding shows the money involved and what to do, with a headline summary, filters, dismiss, CSV and print. Also fixed: a false "No proposal was created" reply to ordinary questions such as "what can you do?". See [docs/v1.2.md](docs/v1.2.md).

**New in 1.1:** a **voice conversation** with MIKE. Press the wave button, just talk, pause, and MIKE answers in a natural human voice (Gemini neural voices, 16 to choose from); speak while he is talking to interrupt, like a phone call. Listening uses Groq Whisper for accuracy with SAP vocabulary. See [docs/voice.md](docs/voice.md).

**New in 1.0:** posting you can trace and trust. Every posted document now stores its **SAP document number and DocEntry** (shown on the proposal, searchable, exportable to CSV); proposals made in chat **always** appear in the panel; a timeout can never cause a double posting; failed proposals can be **retried**; and MIKE no longer claims a proposal exists when it does not. See [docs/v1.0.md](docs/v1.0.md).

**New in 0.9:** 24 more reports (bank reconciliation, post-dated cheques, payment-run proposal, collections worklist, margin by salesperson/branch/project/cost centre, sales below cost, sales vs budget, commission, unbilled deliveries, OTIF, fraud and control checks, project profitability, production variance and shortages, batch expiry/ageing/traceability), a **morning briefing** e-mail, **role dashboards** you can pin to, **budgets and targets**, a daily **"What MIKE noticed"** feed and a read-only **Power BI / Excel data feed**. See [docs/v0.9.md](docs/v0.9.md).

**New in 0.8:** reports can read SQL Server directly (much faster, [docs/sql-server.md](docs/sql-server.md)); click any customer/item/supplier row to see the documents behind it; schedule reports by e-mail and set threshold alerts ([docs/scheduling.md](docs/scheduling.md)); every report opens with written highlights.

## Run (PowerShell)

```powershell
cd backend
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

Edit `.env`: SAP connection, `GEMINI_API_KEY` (and optionally `GROQ_API_KEY` as fallback), a long random `JWT_SECRET`, and `ADMIN_PASSWORD`.
(If `ADMIN_PASSWORD` is empty a password is generated and printed once in the server log.)

```powershell
python -m uvicorn app.main:app --reload     # use "python -m" if 'uvicorn' is not recognised
```

* Web UI: http://127.0.0.1:8000/ui/  (log in as `admin`)
* API docs: http://127.0.0.1:8000/docs
* Tests (no SAP, no LLM needed): `pytest`

### First checks, in this order
0. `python -m app.diagnostics --llm` verifies SAP login, real data and the AI model from the command line.
1. `GET /api/ai/status` – SAP reachable? LLM configured? tool count.
2. `GET /api/sap/entities/check` – confirms entity names exist on *your* Service Layer version.
3. Ask in the UI: *"How many open sales orders do we have?"* then *"Which items need reordering?"*.
4. *"Create a sales order for C20000: 5 of A00001"* → open the **Proposals** tab → review → approve → the document is posted in SAP (or saved as a draft, see `EXECUTION_MODE`).

## What MIKE can do
* **Answer anything about your SAP data** in plain language: lookups, counts, totals and groupings on any of 70 entities
  (`aggregate_records`), 360-degree customer and item views, ageing, stock alerts, sales summaries. Data comes live from the Service Layer only.
* **Answer general SAP and business questions** (how to post a payment, what a GRPO is) and **off-topic questions** politely, clearly labelled as
  general answers, without touching company data.
* **Show charts** on request (bar, horizontal bar, line, area, pie, doughnut), with values validated against retrieved SAP data. Download as PNG.
* **Talk and listen**: speak your question (microphone or hands-free mode, optional "Mike" wake word) and choose
  *Written*, *Spoken* or *Both* answers. Language, voice and speed are configurable.
* **Predict and recommend**: demand forecasts, reorder plans, anomaly detection (prices, duplicate invoices, journal lines).
* **Post transactions, safely**: prepare 17 kinds of document (quotations, orders, deliveries, A/R and A/P invoices, returns, credit memos,
  down payments, purchase requests/quotations/orders, goods receipt PO, goods returns), stock transfers, goods receipts and issues,
  incoming and outgoing payments, journal entries, new customers/suppliers/items, and close / cancel / post-draft actions.
  Everything is a *proposal* a person with the right role approves first. See `docs/transactions.md`.
* **Dashboard** with live KPIs and charts, **proposals** inbox, **audit log**, **user management**, conversation history with search/rename/delete.

## Layers

| Folder | Role |
|---|---|
| `app/integrations` | Service Layer client (paging, retry, session), safe OData builder, entity catalog |
| `app/services` | Business logic: queries, aging, demand, inventory alerts, anomalies, execution |
| `app/analytics` | Pure-Python forecasting, replenishment planning, anomaly statistics |
| `app/tools` | The only things the LLM can call (20 tools, JSON-schema validated, permissioned, audited) |
| `app/agents` | Router, 5 agent profiles (general, query, prediction, recommendation, execution), orchestrator loop, numeric grounding verifier |
| `app/llm` | Anthropic and OpenAI-compatible providers (default Gemini with automatic Groq fallback; also Anthropic and any OpenAI-compatible server) |
| `app/core` | Settings, JWT/roles, SQLite store (users, chats, audit, proposals) |
| `app/api` | Your original `/api/sap/*` plus `/api/auth`, `/api/ai`, `/api/explorer`, `/api/lists`, `/api/analytics` |
| `app/evaluation` | Benchmark runner, forecast and anomaly experiments |
| `frontend` | Web UI served at `/ui` (plain HTML/CSS/JS, no build step): chat, voice, charts, sidebar |

Details: `docs/architecture.md` (design and safety model), `docs/evaluation.md` (thesis experiments), `docs/deployment.md` (live SAP, production, HTTPS, Docker, Windows service).

## Safety in one paragraph
The model never writes SQL/OData and has no write tool. It can only *propose* a transaction; a person with the right
role for that area approves it; approval re-validates against SAP, posts (or saves a draft, per `EXECUTION_MODE`), then reads
the result back from SAP to verify it. Every tool call and decision is in the audit log, and every number
in an answer is checked against tool results.

## Roles
`viewer` read · `analyst` +analytics · `sales` sales documents · `buyer` purchasing documents (+ propose transfers) · `warehouse` inventory ·
`accountant` payments and journals · `admin` everything (+ master data, users, audit).
Set `PROTECT_SAP_ROUTES=true` to require login on the raw `/api/sap/*` routes too.

## Evaluation
```powershell
python -m app.evaluation.run qa
python -m app.evaluation.run forecast
python -m app.evaluation.run anomaly
```

## Honest limitations
Tested with unit tests, a fake SAP and a scripted LLM; not yet run against a live Service Layer. Some entity/field names
(notably stock-transfer request lines and the `Drafts` body) vary by patch level, so verify with the first checks above.
SAP-side per-user authorisation is not applied (one technical user); roles are enforced by this app.
