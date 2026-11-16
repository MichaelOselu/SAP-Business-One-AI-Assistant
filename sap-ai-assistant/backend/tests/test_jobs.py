"""Scheduled report e-mails and alerts."""
import asyncio
import io
import zipfile
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import jobs as jobs_api
from app.core.config import settings
from app.core.store import Store
from app.reports.commentary import highlights
from app.services import mailer, report_service, scheduler
from tests.helpers import FakeSAP
from tests.report_data import build

USER = {"username": "ann", "role": "analyst"}
OTHER = {"username": "bob", "role": "analyst"}
ADMIN = {"username": "root", "role": "admin"}


def run(c):
    return asyncio.run(c)


@pytest.fixture
def env(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "_transport", sent.append)
    monkeypatch.setattr(settings, "SMTP_HOST", "mail.test")
    monkeypatch.setattr(settings, "SMTP_FROM", "MIKE <mike@acme.com>")
    monkeypatch.setattr(settings, "SMTP_ALLOWED_DOMAINS", "")
    monkeypatch.setattr(settings, "REPORT_RESULT_CACHE_SECONDS", 0)
    report_service._results.clear()
    state = SimpleNamespace(store=Store(":memory:"), sap_client=FakeSAP(build()))
    req = SimpleNamespace(app=SimpleNamespace(state=state), query_params={}, headers={})
    return state, req, sent


def job_body(**kw):
    body = dict(kind="schedule", name="Weekly sales", report_id="sales.by_customer", params={"period": "custom", "start": "2026-01-01", "end": "2026-06-30"},
                recipients=["cfo@acme.com"], spec={"frequency": "weekly", "weekday": 0, "hour": 7, "format": "xlsx"})
    body.update(kw)
    return jobs_api.JobIn(**body)


def test_next_run_calculations():
    mon = datetime(2026, 11, 16, 9, 30)                       # a Monday
    assert scheduler.next_run("schedule", {"frequency": "daily", "hour": 7}, mon) == datetime(2026, 11, 17, 7)
    assert scheduler.next_run("schedule", {"frequency": "daily", "hour": 18}, mon) == datetime(2026, 11, 16, 18)
    assert scheduler.next_run("schedule", {"frequency": "weekly", "weekday": 0, "hour": 7}, mon) == datetime(2026, 11, 23, 7)
    assert scheduler.next_run("schedule", {"frequency": "weekly", "weekday": 4, "hour": 7}, mon) == datetime(2026, 11, 20, 7)
    assert scheduler.next_run("schedule", {"frequency": "monthly", "day": 1, "hour": 6}, mon) == datetime(2026, 12, 1, 6)
    assert scheduler.next_run("schedule", {"frequency": "monthly", "day": 28, "hour": 6}, mon) == datetime(2026, 11, 28, 6)
    assert scheduler.next_run("schedule", {"frequency": "monthly", "day": 1, "hour": 6}, datetime(2026, 12, 31, 23)) == datetime(2027, 1, 1, 6)
    assert scheduler.next_run("alert", {"every_minutes": 60}, mon) == mon + timedelta(hours=1)


def test_spec_validation_clamps_and_rejects():
    assert scheduler.clean_spec("alert", {"kpi": "Overdue", "op": ">", "threshold": "100", "every_minutes": 1, "cooldown_hours": 9999}) == {
        "kpi": "Overdue", "op": ">", "threshold": 100.0, "every_minutes": 15, "cooldown_hours": 168}
    assert scheduler.clean_spec("schedule", {"day": 31, "hour": 99})["day"] == 28
    for kind, bad in (("schedule", {"frequency": "hourly"}), ("schedule", {"format": "pdf"}), ("alert", {"kpi": "x", "op": "!=", "threshold": 1}),
                      ("alert", {"kpi": "", "op": ">", "threshold": 1}), ("alert", {"kpi": "x", "op": ">", "threshold": "abc"})):
        with pytest.raises(scheduler.JobError):
            scheduler.clean_spec(kind, bad)


def test_recipient_rules(monkeypatch):
    assert mailer.validate_recipients(["Ann <ANN@Acme.com>", "ann@acme.com"]) == ["ann@acme.com"]
    for bad in (["not-an-email"], [], ["a@b"], ["x@y.com\nBcc: evil@z.com"]):
        with pytest.raises(mailer.MailError):
            mailer.validate_recipients(bad)
    monkeypatch.setattr(settings, "SMTP_ALLOWED_DOMAINS", "acme.com")
    assert mailer.validate_recipients(["a@acme.com"]) == ["a@acme.com"]
    with pytest.raises(mailer.MailError):
        mailer.validate_recipients(["a@gmail.com"])
    with pytest.raises(mailer.MailError):
        mailer.validate_recipients([f"u{i}@acme.com" for i in range(21)])


def test_create_list_scope_and_delete(env):
    state, req, sent = env
    job = run(jobs_api.create_job(job_body(), req, user=USER))
    assert job["owner"] == "ann" and job["next_run"] and job["enabled"]
    assert len(run(jobs_api.list_jobs(req, user=USER))["jobs"]) == 1
    assert run(jobs_api.list_jobs(req, user=OTHER))["jobs"] == []                       # other users cannot see it
    assert len(run(jobs_api.list_jobs(req, user=ADMIN))["jobs"]) == 1                    # administrators can
    for call in (lambda: jobs_api.run_now(job["id"], req, user=OTHER), lambda: jobs_api.delete_job(job["id"], req, user=OTHER),
                 lambda: jobs_api.patch_job(job["id"], jobs_api.JobPatch(enabled=False), req, user=OTHER)):
        with pytest.raises(HTTPException) as e:
            run(call())
        assert e.value.status_code == 404
    off = run(jobs_api.patch_job(job["id"], jobs_api.JobPatch(enabled=False), req, user=USER))
    assert off["enabled"] is False
    run(jobs_api.delete_job(job["id"], req, user=USER))
    assert run(jobs_api.list_jobs(req, user=USER))["jobs"] == []
    assert any(a["event"] == "job_create" for a in run(state.store.get_audit()))


def test_creation_is_validated(env, monkeypatch):
    state, req, _ = env
    cases = [(dict(report_id="no.such"), "Unknown report"), (dict(recipients=[]), "recipient"), (dict(recipients=["bad"]), "valid"),
             (dict(spec={"frequency": "yearly"}), "Frequency"), (dict(params={"period": "custom", "start": "2026-05-01", "end": "2026-04-01"}), "")]
    for kw, word in cases:
        with pytest.raises(HTTPException) as e:
            run(jobs_api.create_job(job_body(**kw), req, user=USER))
        assert e.value.status_code == 400 and word.lower() in e.value.detail.lower()
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    with pytest.raises(HTTPException) as e:
        run(jobs_api.create_job(job_body(), req, user=USER))
    assert "not set up" in e.value.detail
    monkeypatch.setattr(settings, "JOBS_MAX_PER_USER", 1)
    monkeypatch.setattr(settings, "SMTP_HOST", "mail.test")
    run(jobs_api.create_job(job_body(), req, user=USER))
    with pytest.raises(HTTPException) as e:
        run(jobs_api.create_job(job_body(), req, user=USER))
    assert "at most" in e.value.detail


def test_schedule_sends_the_report_with_an_excel_attachment(env):
    state, req, sent = env
    job = run(jobs_api.create_job(job_body(name="<b>Weekly</b> sales"), req, user=USER))
    out = run(jobs_api.run_now(job["id"], req, user=USER))
    assert out["ok"] and len(sent) == 1
    msg = sent[0]
    assert msg["To"] == "cfo@acme.com" and "Sales by customer" in msg["Subject"]
    xl = [p for p in msg.iter_attachments()]
    assert len(xl) == 1 and xl[0].get_filename().endswith(".xlsx")
    assert zipfile.ZipFile(io.BytesIO(xl[0].get_content())).testzip() is None
    body = msg.get_body(("html",)).get_content()
    assert "&lt;b&gt;Weekly&lt;/b&gt;" in body and "<b>Weekly</b>" not in body                  # names are escaped in the e-mail
    assert out["job"]["last_status"] == "ok"


def test_csv_attachment_and_no_attachment(env):
    state, req, sent = env
    for fmt, n in (("csv", 1), ("none", 0)):
        sent.clear()
        job = run(jobs_api.create_job(job_body(spec={"frequency": "daily", "hour": 7, "format": fmt}), req, user=USER))
        run(jobs_api.run_now(job["id"], req, user=USER))
        assert len(list(sent[0].iter_attachments())) == n


def alert_body(**kw):
    spec = {"kpi": "Overdue", "op": ">", "threshold": 1000, "every_minutes": 60, "cooldown_hours": 24}
    spec.update(kw.pop("spec", {}))
    return job_body(kind="alert", name="Overdue receivables", report_id="finance.receivables_ageing", params={}, spec=spec, **kw)


def test_alert_fires_once_then_respects_the_cooldown(env):
    state, req, sent = env
    job = run(jobs_api.create_job(alert_body(), req, user=USER))
    first = run(scheduler.execute_job(state, run(state.store.get_job(job["id"]))))
    assert first["ok"] and "ALERT" in first["message"] and len(sent) == 1
    second = run(scheduler.execute_job(state, run(state.store.get_job(job["id"]))))
    assert "already sent" in second["message"] and len(sent) == 1
    manual = run(jobs_api.run_now(job["id"], req, user=USER))
    assert "ALERT" in manual["message"] and len(sent) == 2                                    # "run now" ignores the cooldown
    events = run(jobs_api.list_jobs(req, user=USER))
    assert events["unseen_alerts"] == 2 and "Overdue" in events["alert_events"][0]["message"]
    run(jobs_api.alerts_seen(req, user=USER))
    assert run(jobs_api.list_jobs(req, user=USER))["unseen_alerts"] == 0


def test_alert_stays_quiet_when_the_condition_is_not_met(env):
    state, req, sent = env
    job = run(jobs_api.create_job(alert_body(spec={"threshold": 10**12}), req, user=USER))
    out = run(jobs_api.run_now(job["id"], req, user=USER))
    assert out["ok"] and out["message"].startswith("OK") and not sent


def test_alert_without_recipients_is_in_app_only(env):
    state, req, sent = env
    job = run(jobs_api.create_job(alert_body(recipients=[]), req, user=USER))
    out = run(jobs_api.run_now(job["id"], req, user=USER))
    assert "recorded in the app" in out["message"] and not sent


def test_alert_on_an_unknown_figure_is_refused(env):
    state, req, _ = env
    with pytest.raises(HTTPException) as e:
        run(jobs_api.create_job(alert_body(spec={"kpi": "Nonsense"}), req, user=USER))
    assert e.value.status_code == 400 and "Overdue" in e.value.detail


def test_due_jobs_run_once_and_failures_switch_a_job_off(env):
    state, req, sent = env
    job = run(jobs_api.create_job(job_body(), req, user=USER))
    run(state.store.update_job(job["id"], next_run=scheduler.iso(scheduler.now_local() - timedelta(minutes=1))))
    assert run(scheduler.tick(state)) == 1 and len(sent) == 1
    assert run(scheduler.tick(state)) == 0                                                      # next_run moved forward
    after = run(state.store.get_job(job["id"]))
    assert after["next_run"] > scheduler.iso(scheduler.now_local())

    def boom(msg):
        raise mailer.MailError("mail server down")
    mailer._transport = boom
    try:
        for _ in range(scheduler.MAX_FAILURES):
            run(scheduler.execute_job(state, run(state.store.get_job(job["id"]))))
    finally:
        mailer._transport = sent.append
    dead = run(state.store.get_job(job["id"]))
    assert dead["enabled"] is False and "Switched off" in dead["last_message"]
    back = run(jobs_api.patch_job(job["id"], jobs_api.JobPatch(enabled=True), req, user=USER))
    assert back["enabled"] and run(state.store.get_job(job["id"]))["fail_count"] == 0


def test_two_workers_cannot_claim_the_same_run(env):
    state, req, _ = env
    job = run(jobs_api.create_job(job_body(), req, user=USER))
    old = run(state.store.get_job(job["id"]))["next_run"]
    assert run(state.store.claim_job(job["id"], old, "2099-01-01T00:00:00")) is True
    assert run(state.store.claim_job(job["id"], old, "2099-02-01T00:00:00")) is False


def test_test_email_is_admin_only_and_works(env):
    state, req, sent = env
    assert run(jobs_api.test_email(jobs_api.TestMail(to="it@acme.com"), user=ADMIN))["sent"] and sent[0]["Subject"] == "MIKE test e-mail"
    with pytest.raises(HTTPException):
        run(jobs_api.test_email(jobs_api.TestMail(to="nope"), user=ADMIN))


def test_commentary_is_computed_from_the_figures():
    res = {"kpis": [{"label": "Net sales", "value": 1200.0, "format": "money", "change_pct": 20.0, "hint": "vs previous period"},
                    {"label": "Overdue", "value": 50.0, "format": "money", "change_pct": None}],
           "tables": [{"title": "Top customers", "columns": [{"key": "name", "type": "text"}, {"key": "share", "type": "pct"}],
                       "rows": [{"name": "A", "share": 60.0}, {"name": "B", "share": 25.0}, {"name": "C", "share": 15.0}]}], "warnings": []}
    h = highlights(res)
    assert any("up 20.0%" in x for x in h) and any("A leads with 60.0%" in x for x in h) and any("Overdue" in x for x in h)
    assert highlights({"kpis": [], "tables": [], "warnings": []}) == ["There is no activity to report for these settings."]


def test_every_report_result_carries_highlights(env):
    from app.reports import engine
    r = run(engine.run(FakeSAP(build()), "sales.by_customer", {"period": "last_year"}))
    assert isinstance(r["highlights"], list) and r["highlights"]
