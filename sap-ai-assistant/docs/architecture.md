# Architecture

```
 Browser UI (frontend/index.html)  ── login · chat · evidence · proposals · audit
        │  HTTPS + JWT
 ┌──────▼───────────────────────────────────────────────────────────────────┐
 │ FastAPI                                                                  │
 │  /api/auth   /api/ai/chat   /api/ai/proposals   /api/ai/audit            │
 │                                                                          │
 │  Orchestrator ── Router (deterministic) ──► Agent profile                │
 │      │             query · prediction · recommendation · execution       │
 │      │                                    (prompt + least-privilege tools)│
 │      ▼                                                                   │
 │  LLM provider  ◄──►  Tool registry  (schema check · role check · audit)  │
 │  Anthropic/OpenAI-compatible          │                                  │
 │                                       ▼                                  │
 │   Read tools ──► services (query · aging · demand · anomaly · sales)     │
 │   Proposal tools ─► execution_service ─► proposals table (no SAP write)  │
 │                                                                          │
 │  Grounding verifier: every figure in the answer must trace to tool data  │
 └───────────────┬──────────────────────────────────────────────────────────┘
                 │ SAP Business One Service Layer (OData)  – HANA or SQL Server
```

## Request flow (one chat turn)

1. **Route** the message to an agent (regex scoring, no LLM call → fast, free, testable).
2. **Restrict** the tools to the agent's set ∩ the user's role permissions.
3. **Loop** (max `AGENT_MAX_STEPS`): model → tool calls → results (shrunk to `TOOL_RESULT_MAX_CHARS`) → model.
4. **Verify**: `grounding.check_answer` compares every number in the answer with the tool results
   (exact, display-rounded, derivable by +, −, ×, ÷, %, list sum, or list length). If something is
   unsupported the model gets **one** repair round-trip.
5. **Persist + audit**: messages, evidence, tokens, latency, grounding verdict.

## Safety design (what to defend in the thesis)

| Risk | Control | Where |
|---|---|---|
| LLM writes arbitrary OData/SQL | No raw filters: structured `Field op value`, identifier whitelist, value escaping, entity allow-list | `integrations/odata.py`, `catalog.py` |
| LLM changes SAP | The LLM has **no write tool**. `propose_*` only stores a proposal | `tools/definitions.py` |
| Unreviewed postings | Human approval per area (`approve:sales` ...); validated again at approval; drafts when `EXECUTION_MODE=draft`; `ALLOW_DIRECT_POSTING=false` forbids real posting | `execution_service.py`, `validators.py` |
| Double posting | Atomic `pending → approved` claim in SQL; re-validation against SAP at approval | `store.claim_proposal` |
| Self-approval | `ALLOW_SELF_APPROVAL=false` enforces segregation of duties | `execution_service.approve` |
| Excess privilege | Role → permission map; agent → tool subset; both enforced in `registry.execute` | `core/security.py`, `agents/profiles.py` |
| Hallucinated figures | Numeric grounding check + repair + visible badge | `agents/grounding.py` |
| Prompt injection via SAP text | Rule 6 in the system prompt; and, structurally, injected text cannot reach a write path because no write tool exists | `agents/profiles.py` |
| Runaway cost/loops | Step limit, result truncation, `maxItems`/`maximum` in every tool schema | `registry.py` |
| Accountability | Append-only audit log of logins, every tool call, proposals, approvals, SAP results; secrets redacted | `core/store.py` |
| Credentials | `.env` only; tokens HS256 with fixed algorithm (no `alg: none`); PBKDF2 passwords; login lock-out | `core/security.py`, `api/auth.py` |

## MIKE, voice and charts (v0.4)

* **Persona and scope.** One system prompt defines MIKE and separates *company data* (only from tools) from *general knowledge*
  (own knowledge, labelled). A 5th agent, `general`, has **no tools** and handles greetings, identity and small talk; off-topic questions go
  to the query agent, which answers briefly without tools. The grounding verdict is `general` when no SAP data was used, so the UI
  never claims such an answer was "verified"; if a data-style question gets numbers but no tool call, it is still flagged and repaired.
* **Open-ended data questions.** `aggregate_records` (sum/avg/min/max/count, optional group-by and day/month/quarter/year buckets, optionally over document
  lines) and `describe_entity` (real field names) let the model answer questions no dedicated tool exists for. The maths is done by the server.
* **Charts.** `create_chart` takes already-retrieved figures; the orchestrator rejects any value that is not in, or derivable from, the tool
  results of the same turn (the model must retry with real figures). The browser draws charts as dependency-free SVG.
* **Voice.** Entirely in the browser (Web Speech API). Spoken text is a cleaned, shortened version of the written answer (tables are not read out in
  *Both* mode). The server never receives audio.
* **Dashboard.** `/api/ai/dashboard` computes KPIs and charts straight from SAP services with no LLM; each widget fails independently.

## Agents

"Specialised agents" here are a system-prompt addendum plus a restricted tool set, chosen by the router
and run through one shared loop. They are not separate processes. A request such as
*"find products that may run out and prepare a PO"* is routed to **execution**, whose tool set includes the
forecasting and reorder tools it needs. This is deliberate: it keeps the system testable and the privilege
boundaries explicit. A fully autonomous multi-agent hand-off (agent calls agent) is a possible extension.

## Intelligence

* **Demand forecasting** (`analytics/forecasting.py`): weekly demand per item; naive, moving averages, SES,
  Croston, SBA; demand classified ADI/CV² (smooth / erratic / intermittent / lumpy); method chosen by
  rolling-origin backtest RMSE; reports MAE, RMSE, MAPE (non-zero periods), WAPE, bias.
  Items with too little history use a mean fallback flagged `reliable: false`.
* **Replenishment** (`analytics/inventory_planning.py`): safety stock `z·σ_d·√L`, reorder point,
  order-up-to level, inventory position = on hand + on order − committed; statuses
  `stockout | critical | reorder | ok | excess | no_demand` with a plain-language explanation.
* **Anomalies** (`analytics/anomaly.py`): robust z-score (median/MAD) price outliers per item and currency;
  duplicate supplier invoices (same reference, or same total within a window); extreme journal lines per account.
* The LLM never computes these numbers. It calls the tools and explains the results.

## Known limits

* One technical SAP user is used for all calls, so SAP's own per-user authorisations are **not** applied;
  the application enforces its own roles. Per-user SAP sessions are a future step.
* Forecasts use invoiced quantity only; lead time is global (`DEFAULT_LEAD_TIME_DAYS`), not per supplier.
* The grounding check shows figures are *traceable*, not that the reasoning is right.
* SQLite and the in-memory login limiter assume one server process.
* Written against the Service Layer API; verified with unit tests and a scripted LLM, **not** yet against a live SAP.
