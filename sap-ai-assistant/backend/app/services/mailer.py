"""Send e-mail through the company's own SMTP server (standard library only)."""
import asyncio
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

from app.core.config import settings

log = logging.getLogger(__name__)
_ADDR = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_transport = None          # tests replace this with a callable(EmailMessage)


class MailError(Exception):
    pass


def configured() -> bool:
    return bool(settings.SMTP_HOST and settings.SMTP_FROM)


def validate_recipients(recipients) -> list[str]:
    out = []
    for r in recipients or []:
        addr = parseaddr(str(r))[1].strip()
        if not _ADDR.match(addr):
            raise MailError(f"'{r}' is not a valid e-mail address.")
        out.append(addr.lower())
    if not out:
        raise MailError("Add at least one recipient.")
    if len(set(out)) > 20:
        raise MailError("At most 20 recipients per job.")
    allowed = [d.strip().lower().lstrip("@") for d in settings.SMTP_ALLOWED_DOMAINS.split(",") if d.strip()]
    if allowed:
        bad = [a for a in out if a.rsplit("@", 1)[1] not in allowed]
        if bad:
            raise MailError(f"Recipients must be at: {', '.join(allowed)} (not {', '.join(bad)}).")
    return list(dict.fromkeys(out))


def build(to: list[str], subject: str, text: str, html: str, attachments=()) -> EmailMessage:
    msg = EmailMessage()
    name, addr = parseaddr(settings.SMTP_FROM)
    msg["From"] = formataddr((name, addr)) if addr else settings.SMTP_FROM
    msg["To"] = ", ".join(to)
    msg["Subject"] = re.sub(r"[\r\n]+", " ", subject)[:200]
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    for filename, data, mime in attachments:
        main, _, sub = mime.partition("/")
        msg.add_attachment(data, maintype=main, subtype=sub, filename=filename)
    return msg


def _send_sync(msg: EmailMessage):
    ctx = ssl.create_default_context()
    if settings.SMTP_SSL:
        smtp = smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30, context=ctx)
    else:
        smtp = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30)
    try:
        if not settings.SMTP_SSL and settings.SMTP_STARTTLS:
            smtp.starttls(context=ctx)
        if settings.SMTP_USER:
            smtp.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        smtp.send_message(msg)
    finally:
        try:
            smtp.quit()
        except Exception:
            pass


async def send(msg: EmailMessage):
    if _transport is not None:
        return _transport(msg)
    if not configured():
        raise MailError("E-mail is not set up. Set SMTP_HOST and SMTP_FROM in the .env file.")
    try:
        await asyncio.to_thread(_send_sync, msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"The mail server refused or could not be reached: {str(exc)[:200]}") from exc
