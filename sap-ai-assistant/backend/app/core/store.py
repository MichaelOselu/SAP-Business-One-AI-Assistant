"""Application database (SQLite): users, conversations, proposals, audit log.

SQLite keeps the prototype dependency-free. Everything goes through the
Store class, so swapping to PostgreSQL later means re-implementing this one
file. Calls are wrapped in asyncio.to_thread so they never block the loop.
"""
import asyncio
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SENSITIVE = ("password", "secret", "token", "api_key", "apikey", "authorization")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    title TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    meta_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    username TEXT,
    event TEXT NOT NULL,
    subject TEXT,
    ok INTEGER NOT NULL DEFAULT 1,
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    conversation_id TEXT,
    rationale TEXT,
    payload_json TEXT NOT NULL,
    validation_json TEXT,
    decided_by TEXT,
    decided_at TEXT,
    decision_note TEXT,
    sap_result_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status, created_at);
CREATE INDEX IF NOT EXISTS idx_proposals_conv ON proposals(conversation_id);

CREATE TABLE IF NOT EXISTS report_jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,                 -- 'schedule' (email a report) or 'alert' (email when a figure crosses a threshold)
    name TEXT NOT NULL,
    owner TEXT NOT NULL,
    created_at TEXT NOT NULL,
    report_id TEXT NOT NULL,
    params_json TEXT NOT NULL,
    recipients TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run TEXT,
    last_run TEXT,
    last_status TEXT,
    last_message TEXT,
    last_fired TEXT,
    fail_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_jobs_due ON report_jobs(enabled, next_run);

CREATE TABLE IF NOT EXISTS alert_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    name TEXT NOT NULL,
    message TEXT NOT NULL,
    value REAL,
    seen INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS budgets (
    kind TEXT NOT NULL,                 -- 'sales' or 'project'
    dimension TEXT NOT NULL,            -- 'company', 'salesperson' or 'project'
    key TEXT NOT NULL,                  -- 'all', a salesperson code or a project code
    year INTEGER NOT NULL,              -- 0 for a project's whole-life budget
    month INTEGER NOT NULL,             -- 1-12, or 0 for a whole-life budget
    amount REAL NOT NULL,
    updated_by TEXT,
    updated_at TEXT,
    PRIMARY KEY (kind, dimension, key, year, month)
);
CREATE TABLE IF NOT EXISTS insights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    ikey TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT,
    report_id TEXT,
    params_json TEXT,
    seen INTEGER NOT NULL DEFAULT 0,
    impact REAL,
    action TEXT,
    dismissed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_insights_key ON insights(ikey, ts);
CREATE TABLE IF NOT EXISTS dashboards (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    shared INTEGER NOT NULL DEFAULT 0,
    widgets_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feed_tokens (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    owner TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used TEXT,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def redact(obj):
    """Copy of obj with sensitive-looking keys masked (for audit logs)."""
    if isinstance(obj, dict):
        return {
            k: ("***" if any(s in str(k).lower() for s in _SENSITIVE) else redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def _loads(text):
    return json.loads(text) if text else None


class Store:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    # Columns added after v0.9 (existing databases are upgraded in place; nothing is lost).
    PROPOSAL_COLUMNS = (("sap_doc_entry", "INTEGER"), ("sap_doc_num", "INTEGER"), ("sap_object", "TEXT"),
                        ("sap_ref", "TEXT"), ("executed_at", "TEXT"), ("sap_key", "TEXT"))

    def _migrate(self):
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(proposals)").fetchall()}
        for name, typ in self.PROPOSAL_COLUMNS:
            if name not in have:
                self._conn.execute(f"ALTER TABLE proposals ADD COLUMN {name} {typ}")
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(insights)").fetchall()}
        for name, typ in (("impact", "REAL"), ("action", "TEXT"), ("dismissed", "INTEGER NOT NULL DEFAULT 0"),
                          ("company", "TEXT"), ("resolved", "INTEGER NOT NULL DEFAULT 0"), ("last_seen", "TEXT")):
            if name not in have:
                self._conn.execute(f"ALTER TABLE insights ADD COLUMN {name} {typ}")
        if "company" not in have:          # findings from before they were tied to a database: stale, the next scan re-raises what is true
            self._conn.execute("UPDATE insights SET resolved=1")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_proposals_docnum ON proposals(sap_doc_num)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_proposals_docentry ON proposals(sap_doc_entry)")

    # -- plumbing ------------------------------------------------------
    def _exec(self, sql, params=()):
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.lastrowid

    def _all(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def _one(self, sql, params=()):
        rows = self._all(sql, params)
        return rows[0] if rows else None

    @staticmethod
    async def _run(fn, *args):
        return await asyncio.to_thread(fn, *args)

    def close(self):
        with self._lock:
            self._conn.close()

    # -- users ---------------------------------------------------------
    async def user_count(self) -> int:
        row = await self._run(self._one, "SELECT COUNT(*) AS n FROM users")
        return row["n"]

    async def create_user(self, username, password_hash, role):
        await self._run(
            self._exec,
            "INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
            (username, password_hash, role, now()),
        )

    async def get_user(self, username):
        return await self._run(self._one, "SELECT * FROM users WHERE username=?", (username,))

    async def list_users(self):
        return await self._run(
            self._all, "SELECT username, role, active, created_at FROM users ORDER BY username"
        )

    async def set_user_active(self, username, active: bool):
        await self._run(self._exec, "UPDATE users SET active=? WHERE username=?", (int(active), username))

    # -- conversations -------------------------------------------------
    async def create_conversation(self, username, title=None) -> str:
        cid = uuid.uuid4().hex
        await self._run(
            self._exec,
            "INSERT INTO conversations(id,username,title,created_at) VALUES(?,?,?,?)",
            (cid, username, title, now()),
        )
        return cid

    async def get_conversation(self, cid):
        return await self._run(self._one, "SELECT * FROM conversations WHERE id=?", (cid,))

    async def list_conversations(self, username, limit=50):
        return await self._run(
            self._all,
            "SELECT * FROM conversations WHERE username=? ORDER BY created_at DESC LIMIT ?",
            (username, limit),
        )

    async def delete_conversation(self, cid):
        def _do():
            with self._lock:
                self._conn.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
                self._conn.execute("DELETE FROM conversations WHERE id=?", (cid,))
                self._conn.commit()
        await self._run(_do)

    async def rename_conversation(self, cid, title):
        await self._run(self._exec, "UPDATE conversations SET title=? WHERE id=?", (title[:80], cid))

    async def add_message(self, cid, role, content, meta=None):
        await self._run(
            self._exec,
            "INSERT INTO messages(conversation_id,role,content,meta_json,created_at) VALUES(?,?,?,?,?)",
            (cid, role, content, json.dumps(meta, default=str) if meta else None, now()),
        )

    async def get_messages(self, cid, limit=None):
        rows = await self._run(
            self._all,
            "SELECT role, content, meta_json, created_at FROM messages WHERE conversation_id=? ORDER BY id",
            (cid,),
        )
        for r in rows:
            r["meta"] = _loads(r.pop("meta_json"))
        return rows[-limit:] if limit else rows

    # -- audit ---------------------------------------------------------
    async def audit(self, username, event, subject=None, detail=None, ok=True):
        await self._run(
            self._exec,
            "INSERT INTO audit_log(ts,username,event,subject,ok,detail_json) VALUES(?,?,?,?,?,?)",
            (now(), username, event, subject, int(ok),
             json.dumps(redact(detail), default=str) if detail is not None else None),
        )

    async def get_audit(self, *, username=None, event=None, limit=200):
        sql, params = "SELECT * FROM audit_log WHERE 1=1", []
        if username:
            sql += " AND username=?"; params.append(username)
        if event:
            sql += " AND event=?"; params.append(event)
        sql += " ORDER BY id DESC LIMIT ?"; params.append(limit)

        rows = await self._run(self._all, sql, tuple(params))
        for r in rows:
            r["detail"] = _loads(r.pop("detail_json"))
            r["ok"] = bool(r["ok"])
        return rows

    # -- proposals -----------------------------------------------------
    async def create_proposal(self, kind, created_by, payload, validation, rationale, conversation_id=None):
        pid = uuid.uuid4().hex[:12]
        await self._run(
            self._exec,
            """INSERT INTO proposals(id,kind,status,created_by,created_at,conversation_id,
                                     rationale,payload_json,validation_json)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (pid, kind, "pending", created_by, now(), conversation_id, rationale,
             json.dumps(payload, default=str), json.dumps(validation, default=str)),
        )
        return pid

    @staticmethod
    def _proposal(row):
        if not row:
            return None
        row["payload"] = _loads(row.pop("payload_json"))
        row["validation"] = _loads(row.pop("validation_json"))
        row["sap_result"] = _loads(row.pop("sap_result_json"))
        return row

    async def get_proposal(self, pid):
        return self._proposal(await self._run(self._one, "SELECT * FROM proposals WHERE id=?", (pid,)))

    async def list_proposals(self, status=None, created_by=None, limit=200, offset=0, search=None,
                             conversation_id=None, ids=None):
        sql, params = "SELECT * FROM proposals WHERE 1=1", []
        if status:
            sql += " AND status=?"; params.append(status)
        if created_by:
            sql += " AND created_by=?"; params.append(created_by)
        if conversation_id:
            sql += " AND conversation_id=?"; params.append(conversation_id)
        if ids:
            sql += " AND id IN (%s)" % ",".join("?" * len(ids)); params.extend(ids)
        if search:
            q = str(search).strip()
            like = f"%{q}%"
            sql += (" AND (id LIKE ? OR CAST(sap_doc_num AS TEXT)=? OR CAST(sap_doc_entry AS TEXT)=? OR sap_ref LIKE ?"
                    " OR sap_key=? OR kind LIKE ? OR payload_json LIKE ? OR rationale LIKE ?)")
            params.extend([q + "%", q, q, like, q, like, like, like])
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"; params.extend([int(limit), int(offset)])
        return [self._proposal(r) for r in await self._run(self._all, sql, tuple(params))]

    async def count_proposals(self, status=None, created_by=None):
        sql, params = "SELECT COUNT(*) AS n FROM proposals WHERE 1=1", []
        if status:
            sql += " AND status=?"; params.append(status)
        if created_by:
            sql += " AND created_by=?"; params.append(created_by)
        return (await self._run(self._one, sql, tuple(params)))["n"]

    async def claim_proposal(self, pid, new_status, decided_by, note=None) -> bool:
        """Atomically move pending -> new_status. False if it was not pending
        (prevents double approval / double posting)."""
        def _do():
            with self._lock:
                cur = self._conn.execute(
                    """UPDATE proposals SET status=?, decided_by=?, decided_at=?, decision_note=?
                       WHERE id=? AND status='pending'""",
                    (new_status, decided_by, now(), note, pid),
                )
                self._conn.commit()
                return cur.rowcount == 1
        return await self._run(_do)

    async def finish_proposal(self, pid, status, sap_result):
        r = sap_result or {}
        await self._run(
            self._exec,
            """UPDATE proposals SET status=?, sap_result_json=?, sap_doc_entry=?, sap_doc_num=?, sap_object=?,
                      sap_ref=?, sap_key=?, executed_at=? WHERE id=?""",
            (status, json.dumps(sap_result, default=str), r.get("doc_entry"), r.get("doc_num"), r.get("object"),
             r.get("reference"), None if r.get("key") is None else str(r.get("key")),
             now() if status == "executed" else None, pid),
        )

    async def set_proposal_status(self, pid, from_status, to_status) -> bool:
        def _do():
            with self._lock:
                cur = self._conn.execute("UPDATE proposals SET status=? WHERE id=? AND status=?",
                                         (to_status, pid, from_status))
                self._conn.commit()
                return cur.rowcount == 1
        return await self._run(_do)

    async def stuck_proposals(self, older_than_iso):
        return [self._proposal(r) for r in await self._run(
            self._all, "SELECT * FROM proposals WHERE status='approved' AND decided_at < ?", (older_than_iso,))]


    # -- scheduled reports and alerts -----------------------------------
    @staticmethod
    def _job(row):
        if row is None:
            return None
        row["params"] = _loads(row.pop("params_json")) or {}
        row["spec"] = _loads(row.pop("spec_json")) or {}
        row["recipients"] = [r for r in row["recipients"].split(",") if r]
        row["enabled"] = bool(row["enabled"])
        return row

    async def create_job(self, kind, name, owner, report_id, params, recipients, spec, next_run) -> str:
        jid = uuid.uuid4().hex[:12]
        await self._run(self._exec,
                        "INSERT INTO report_jobs(id,kind,name,owner,created_at,report_id,params_json,recipients,spec_json,next_run) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (jid, kind, name, owner, now(), report_id, json.dumps(params), ",".join(recipients), json.dumps(spec), next_run))
        return jid

    async def get_job(self, jid):
        return self._job(await self._run(self._one, "SELECT * FROM report_jobs WHERE id=?", (jid,)))

    async def list_jobs(self, owner=None, kind=None):
        sql, params = "SELECT * FROM report_jobs WHERE 1=1", []
        if owner:
            sql += " AND owner=?"; params.append(owner)
        if kind:
            sql += " AND kind=?"; params.append(kind)
        sql += " ORDER BY created_at DESC"
        return [self._job(r) for r in await self._run(self._all, sql, tuple(params))]

    async def count_jobs(self, owner) -> int:
        return (await self._run(self._one, "SELECT COUNT(*) AS n FROM report_jobs WHERE owner=?", (owner,)))["n"]

    async def update_job(self, jid, **fields):
        allowed = {"enabled", "next_run", "last_run", "last_status", "last_message", "last_fired", "fail_count", "name", "recipients"}
        cols = {k: (int(v) if k == "enabled" else v) for k, v in fields.items() if k in allowed}
        if cols:
            await self._run(self._exec, f"UPDATE report_jobs SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), jid))

    async def delete_job(self, jid):
        await self._run(self._exec, "DELETE FROM report_jobs WHERE id=?", (jid,))
        await self._run(self._exec, "DELETE FROM alert_events WHERE job_id=?", (jid,))

    async def due_jobs(self, now_iso):
        rows = await self._run(self._all, "SELECT * FROM report_jobs WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=? ORDER BY next_run", (now_iso,))
        return [self._job(r) for r in rows]

    async def claim_job(self, jid, old_next, new_next) -> bool:
        """Move next_run forward atomically so two workers never run the same job twice."""
        def _do():
            with self._lock:
                cur = self._conn.execute("UPDATE report_jobs SET next_run=? WHERE id=? AND next_run=?", (new_next, jid, old_next))
                self._conn.commit()
                return cur.rowcount == 1
        return await self._run(_do)

    async def add_alert_event(self, job_id, name, message, value):
        await self._run(self._exec, "INSERT INTO alert_events(job_id,ts,name,message,value) VALUES(?,?,?,?,?)", (job_id, now(), name, message, value))

    async def list_alert_events(self, job_ids=None, limit=50):
        rows = await self._run(self._all, "SELECT * FROM alert_events ORDER BY id DESC LIMIT ?", (500,))
        if job_ids is not None:
            rows = [r for r in rows if r["job_id"] in job_ids]
        for r in rows:
            r["seen"] = bool(r["seen"])
        return rows[:limit]

    async def mark_alerts_seen(self, job_ids=None):
        if job_ids is None:
            await self._run(self._exec, "UPDATE alert_events SET seen=1")
        else:
            for jid in job_ids:
                await self._run(self._exec, "UPDATE alert_events SET seen=1 WHERE job_id=?", (jid,))

    # -- budgets and targets --------------------------------------------
    async def list_budgets(self, kind=None, year=None):
        sql, params = "SELECT kind,dimension,key,year,month,amount,updated_by,updated_at FROM budgets WHERE 1=1", []
        if kind:
            sql += " AND kind=?"; params.append(kind)
        if year is not None:
            sql += " AND year=?"; params.append(int(year))
        return await self._run(self._all, sql + " ORDER BY kind,dimension,key,year,month", tuple(params))

    async def upsert_budgets(self, rows, user):
        def _do():
            with self._lock:
                for r in rows:
                    self._conn.execute(
                        "INSERT INTO budgets(kind,dimension,key,year,month,amount,updated_by,updated_at) VALUES(?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(kind,dimension,key,year,month) DO UPDATE SET amount=excluded.amount, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                        (r["kind"], r["dimension"], str(r["key"]), int(r["year"]), int(r["month"]), float(r["amount"]), user, now()))
                self._conn.commit()
        await self._run(_do)

    async def delete_budgets(self, kind, dimension, key, year):
        await self._run(self._exec, "DELETE FROM budgets WHERE kind=? AND dimension=? AND key=? AND year=?", (kind, dimension, str(key), int(year)))

    # -- insights ---------------------------------------------------------
    async def add_insight(self, ikey, kind, severity, title, detail, report_id=None, params=None, quiet_days=7,
                          impact=None, action=None, company=None) -> bool:
        """Record a finding for a SAP company. The same finding (same key) is refreshed in place with the
        current numbers instead of duplicated. True only when it is new (or came back after being resolved)."""
        def _do():
            with self._lock:
                row = self._conn.execute("SELECT id, resolved FROM insights WHERE ikey=? AND COALESCE(company,'')=? ORDER BY id DESC LIMIT 1",
                                         (ikey, company or "")).fetchone()
                imp = None if impact is None else float(impact)
                if row:
                    self._conn.execute(
                        "UPDATE insights SET kind=?, severity=?, title=?, detail=?, report_id=?, params_json=?, impact=?, action=?, last_seen=?, "
                        "resolved=0, seen=CASE WHEN resolved=1 THEN 0 ELSE seen END, ts=CASE WHEN resolved=1 THEN ? ELSE ts END WHERE id=?",
                        (kind, severity, title, detail, report_id, json.dumps(params or {}), imp, action, now(), now(), row["id"]))
                    self._conn.commit()
                    return bool(row["resolved"])
                self._conn.execute(
                    "INSERT INTO insights(ts,ikey,kind,severity,title,detail,report_id,params_json,impact,action,company,last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (now(), ikey, kind, severity, title, detail, report_id, json.dumps(params or {}), imp, action, company or "", now()))
                self._conn.commit()
                return True
        return await self._run(_do)

    async def resolve_insights(self, company, keep_keys, skip_reports=()) -> int:
        """Findings of this company that the latest scan did not raise again are no longer true: close them.
        Reports that could not be read are skipped, so a SAP outage never wipes the list."""
        def _do():
            with self._lock:
                rows = self._conn.execute("SELECT id, ikey, report_id FROM insights WHERE resolved=0 AND COALESCE(company,'')=?",
                                          (company or "",)).fetchall()
                ids = [r["id"] for r in rows if r["ikey"] not in keep_keys and r["report_id"] not in skip_reports]
                for i in ids:
                    self._conn.execute("UPDATE insights SET resolved=1 WHERE id=?", (i,))
                self._conn.commit()
                return len(ids)
        return await self._run(_do)

    async def list_insights(self, limit=50, days=30, unseen_only=False, kind=None, severity=None, include_dismissed=False, company=None):
        """Current findings only, most urgent first (critical, warning, info), then the biggest amount, then newest."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        sql, params = "SELECT * FROM insights WHERE resolved=0 AND COALESCE(last_seen, ts)>=?", [cutoff]
        if company is not None:
            sql += " AND COALESCE(company,'')=?"; params.append(company)
        if unseen_only:
            sql += " AND seen=0"
        if not include_dismissed:
            sql += " AND dismissed=0"
        if kind:
            sql += " AND kind=?"; params.append(kind)
        if severity:
            sql += " AND severity=?"; params.append(severity)
        sql += (" ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, "
                "COALESCE(impact,0) DESC, id DESC LIMIT ?")
        params.append(int(limit))
        rows = await self._run(self._all, sql, tuple(params))
        for r in rows:
            r["params"] = _loads(r.pop("params_json")) or {}
            r["seen"] = bool(r["seen"])
            r["dismissed"] = bool(r["dismissed"])
        return rows

    async def mark_insights_seen(self):
        await self._run(self._exec, "UPDATE insights SET seen=1")

    async def dismiss_insight(self, iid: int, dismissed: bool = True) -> bool:
        def _do():
            with self._lock:
                cur = self._conn.execute("UPDATE insights SET dismissed=?, seen=1 WHERE id=?", (1 if dismissed else 0, int(iid)))
                self._conn.commit()
                return cur.rowcount == 1
        return await self._run(_do)

    # -- dashboards ---------------------------------------------------------
    @staticmethod
    def _dash(row):
        if row is None:
            return None
        row["widgets"] = _loads(row.pop("widgets_json")) or []
        row["shared"] = bool(row["shared"])
        return row

    async def create_dashboard(self, owner, name, widgets, shared=False) -> str:
        did = uuid.uuid4().hex[:12]
        await self._run(self._exec, "INSERT INTO dashboards(id,owner,name,shared,widgets_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                        (did, owner, name, int(shared), json.dumps(widgets), now(), now()))
        return did

    async def get_dashboard(self, did):
        return self._dash(await self._run(self._one, "SELECT * FROM dashboards WHERE id=?", (did,)))

    async def list_dashboards(self, owner):
        rows = await self._run(self._all, "SELECT * FROM dashboards WHERE owner=? OR shared=1 ORDER BY name", (owner,))
        return [self._dash(r) for r in rows]

    async def update_dashboard(self, did, **fields):
        cols = {}
        if "name" in fields:
            cols["name"] = fields["name"]
        if "shared" in fields:
            cols["shared"] = int(fields["shared"])
        if "widgets" in fields:
            cols["widgets_json"] = json.dumps(fields["widgets"])
        if cols:
            cols["updated_at"] = now()
            await self._run(self._exec, f"UPDATE dashboards SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), did))

    async def delete_dashboard(self, did):
        await self._run(self._exec, "DELETE FROM dashboards WHERE id=?", (did,))

    # -- data feed tokens (for Power BI / Excel) -----------------------------
    async def create_feed_token(self, name, token_hash, owner) -> str:
        tid = uuid.uuid4().hex[:10]
        await self._run(self._exec, "INSERT INTO feed_tokens(id,name,token_hash,owner,created_at) VALUES(?,?,?,?,?)", (tid, name, token_hash, owner, now()))
        return tid

    async def list_feed_tokens(self):
        rows = await self._run(self._all, "SELECT id,name,owner,created_at,last_used,enabled FROM feed_tokens ORDER BY created_at DESC")
        for r in rows:
            r["enabled"] = bool(r["enabled"])
        return rows

    async def find_feed_token(self, token_hash):
        row = await self._run(self._one, "SELECT id,name,owner,enabled FROM feed_tokens WHERE token_hash=?", (token_hash,))
        if row and row["enabled"]:
            await self._run(self._exec, "UPDATE feed_tokens SET last_used=? WHERE id=?", (now(), row["id"]))
            return row
        return None

    async def revoke_feed_token(self, tid):
        await self._run(self._exec, "DELETE FROM feed_tokens WHERE id=?", (tid,))

    # -- small key/value settings --------------------------------------------
    async def kv_get(self, key, default=None):
        row = await self._run(self._one, "SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else default

    async def kv_set(self, key, value):
        await self._run(self._exec, "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
