# Deployment and live SAP connection

## 1. Connect to your live Service Layer

The assistant reads **only** from SAP: there is no sample data anywhere in the code. If SAP is down, MIKE says so.

1. Make sure the Service Layer is running on the SAP server (SQL Server edition: `https://<server>:50000/b1s/v1` or `/v2`).
2. In `backend/.env` set `SAP_BASE_URL`, `SAP_COMPANY_DB` (exact database name), `SAP_USERNAME`, `SAP_PASSWORD`.
   Use a dedicated SAP user for the assistant. Its SAP authorisations are the ceiling for everything the assistant can see.
3. Run the connection check from `backend/`:

```
python -m app.diagnostics            # SAP only
python -m app.diagnostics --llm      # also tests the AI model
```

It checks network, login, company, real counts of open sales and purchase orders, and every catalog entity, and prints the likely
fix for each failure (certificate, port, company database, wrong user, wrong URL path).

4. Start the server and open `/ui/`. The sidebar shows **SAP connected · <company>** once a real call succeeds.
   The **Dashboard** reads KPIs directly from SAP (no AI involved), which is the quickest proof that live data flows.

Notes
* Each login uses one Service Layer session/licence. The app keeps a single session and re-logs in on expiry.
* Self-signed certificate: `SAP_VERIFY_SSL=false` is acceptable inside a trusted network; install the CA certificate for stricter setups.
* Sales amounts are local currency. Some entities may be missing on your patch level; `/api/sap/entities/check` lists them.

## 2. Production checklist

Set in `.env` on the server:

```
APP_ENV=production        # the app REFUSES to start with weak secrets
DOCS_ENABLED=false
JWT_SECRET=<48+ random characters>
ADMIN_PASSWORD=<strong password>
CORS_ORIGINS=https://mike.yourcompany.com
PROTECT_SAP_ROUTES=true   # require login for the raw /api/sap/* routes
EXECUTION_MODE=draft      # documents become SAP drafts while you test; use post to post for real
ALLOW_DIRECT_POSTING=true # false = never post for real (payments, journals, goods movements... are refused)
ALLOW_SELF_APPROVAL=false # the person who asked cannot approve their own proposal
```

* **HTTPS is required.** Browsers only allow the microphone on `https://` or `localhost`. Put the app behind a reverse proxy
  (IIS with URL Rewrite/ARR, nginx, or Caddy) that terminates TLS and forwards to `127.0.0.1:8000`.
* **Run one worker.** The login lock-out, chat rate limit and SQLite store are per process.
* **Back up** `data/assistant.db` (users, chats, proposals, audit log). It is a normal SQLite file.
* **Monitoring:** `GET /health` (process alive) and `GET /ready` (database + SAP reachable, returns 503 otherwise). Every response carries `X-Request-ID`, also written to the log.
* **Security headers** (CSP, no framing, no sniffing, HSTS over HTTPS) and a per-user chat rate limit (`CHAT_RATE_LIMIT_PER_MIN`) are on by default.

## 3. Ways to run it

### Docker
```
docker compose up -d --build         # from the project root; uses backend/.env
```
Data lives in the `mike-data` volume.

### Windows service (no Docker)
1. Install Python 3.11+, then in `backend`: `python -m venv .venv`, `.\.venv\Scripts\pip install -r requirements.txt`.
2. Install NSSM (nssm.cc) and register the service:
```
nssm install MIKE "C:\mike\backend\.venv\Scripts\python.exe" "-m uvicorn app.main:app --host 127.0.0.1 --port 8000"
nssm set MIKE AppDirectory C:\mike\backend
nssm set MIKE Start SERVICE_AUTO_START
nssm start MIKE
```
3. Point your reverse proxy at `127.0.0.1:8000`.

### Linux (systemd)
```
[Service]
WorkingDirectory=/opt/mike/backend
ExecStart=/opt/mike/backend/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=always
User=mike
```

## 4. Voice
Speech uses the browser's built-in Web Speech API: no extra service or cost.
* Listening works in Chrome, Edge and Safari (Chrome/Edge send the audio to the browser vendor's speech service, so it needs internet).
  Firefox can speak but not listen; typing always works.
* Speaking works everywhere; the available voices depend on the device.
* If your data is too sensitive for browser speech recognition, set users to "Written only" and disable the mic by policy.

## 5. Choosing the AI model
Default: **Gemini** (`LLM_PROVIDER=gemini`, `GEMINI_API_KEY`, `GEMINI_MODEL`). If `GROQ_API_KEY` is also set, MIKE switches to Groq automatically when
Gemini fails (quota, outage, timeout) and tries Gemini again after a minute; the answer is the same, only the model differs.
Anthropic (`LLM_PROVIDER=anthropic`) and any OpenAI-compatible server (`LLM_PROVIDER=openai` + `LLM_BASE_URL`) also work.
Any model with **tool calling** works; larger models follow the multi-step data rules more reliably. Whichever you choose, run
`python -m app.evaluation.run qa` and report the result. Free tiers have rate limits; for real use enable billing or host your own model.
Keys live only in `.env` and are sent in request headers, never in URLs or logs.
