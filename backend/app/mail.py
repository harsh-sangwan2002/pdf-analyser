"""Sends plain emails through any SMTP account."""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from urllib.parse import urlsplit

from . import config


def send(to: str, subject: str, text: str) -> None:
    host = urlsplit(config.SITE_URL).hostname or "localhost"  # left out, Python looks it up, which can take half a minute
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = f"PDF Analyser <{config.MAIL_FROM}>", to, subject
    m["Date"], m["Message-ID"] = formatdate(), make_msgid(domain=host)
    m.set_content(text)
    safe = ssl.create_default_context()
    direct = config.SMTP_PORT == 465  # encrypted from the start; other ports switch to it
    opts = {"timeout": 15, "local_hostname": host}
    with (smtplib.SMTP_SSL(config.SMTP_HOST, 465, context=safe, **opts) if direct else smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, **opts)) as s:
        if not direct:
            s.starttls(context=safe)
        if config.SMTP_USER:
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
        s.send_message(m)
