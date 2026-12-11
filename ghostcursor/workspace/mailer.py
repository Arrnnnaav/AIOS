"""Send a letter by email, as the person, once they have seen exactly what goes
(D194). Two steps: ``prepare`` builds the whole message and returns what it
holds; ``Outbox`` gives that message a one-time ticket and sends nothing else.

The person types who it goes to; no model ever does. Sending is its own
connection: the mail view (connectors.py) was set up as read-only, so its
password is never used here. The password is kept in Credential Manager. The
organisation's policy and the offline switch apply ("mail").
"""

from __future__ import annotations

import email.utils
import json
import re
import secrets
import smtplib
import ssl
import threading
import time
from dataclasses import dataclass
from email.message import EmailMessage

from ghostcursor import policy
from ghostcursor.providers import keys

KEY = "mail-send"
MAX_BODY, MAX_SUBJECT = 20_000, 150
MAX_FILES, MAX_FILE_BYTES = 10, 8 * 1024 * 1024
#: How long what is about to be sent must be on show, and stays good.
LOOK_S, KEEP_S = 1.0, 600.0
_ADDRESS = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+\Z"
)
_HOST = re.compile(r"[A-Za-z0-9.-]{1,253}\Z")
#: What a letter must not go out with: a blank to fill in, or a hidden value.
_UNFINISHED = re.compile(
    r"\[(?:Your name|[A-Z]+_\d+|token|number|query|email|control tag removed)\]"
)


#: What this PC calls itself to the mail server: not its own name.
_AS = "[127.0.0.1]"
#: Characters that show text in another order, or not at all.
_UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")


class NotSent(ValueError):
    """Nothing went out."""


class Unsure(ValueError):
    """It broke off while sending: it may or may not have gone."""


def account() -> dict | None:
    saved = keys.get_key(KEY, allow_env=False)
    if not saved:
        return None
    try:
        value = json.loads(saved)
    except ValueError:
        return None
    ok = isinstance(value, dict) and all(
        isinstance(value.get(k), str) and value[k] for k in ("host", "user", "password")
    )
    return value if ok else None


def _allowed() -> None:
    if not policy.allows("mail"):
        raise NotSent(policy.why_offline("sending mail"))


def _open(acc: dict, smtp_ssl, smtp):
    """A signed-in connection, always encrypted; NotSent otherwise."""

    _allowed()
    context = ssl.create_default_context()
    client = None
    try:
        try:
            client = smtp_ssl(acc["host"], 465, _AS, timeout=20, context=context)
        except (OSError, smtplib.SMTPException) as exc:
            if isinstance(exc, ssl.SSLError):
                raise
            client = smtp(acc["host"], 587, _AS, timeout=20)
            client.starttls(context=context)  # raises if the server will not
        client.login(acc["user"], acc["password"])
        return client
    except (OSError, smtplib.SMTPException, UnicodeError) as exc:
        _quit(client)
        if isinstance(exc, (smtplib.SMTPAuthenticationError, UnicodeError)):
            raise NotSent(
                "the mail server refused the sign-in; use an app password"
            ) from None
        raise NotSent("the mail server could not be reached securely") from None


def _quit(client) -> None:
    try:
        if client is not None:
            client.quit()
    except Exception:  # noqa: BLE001 - it is over either way
        pass


def connect(
    host, user, password, *, smtp_ssl=smtplib.SMTP_SSL, smtp=smtplib.SMTP
) -> None:
    acc = {
        "host": str(host).strip(),
        "user": str(user).strip(),
        "password": str(password),
    }
    if (
        not _HOST.match(acc["host"])
        or not _ADDRESS.match(acc["user"])
        or not acc["password"]
    ):
        raise ValueError(
            "enter the sending (SMTP) server, your email address and an app password"
        )
    _quit(_open(acc, smtp_ssl, smtp))
    keys.set_key(KEY, json.dumps(acc))


def disconnect() -> None:
    keys.delete_key(KEY)


@dataclass(frozen=True)
class Letter:
    sender: str  # "" when it will open in the person's own mail app
    to: str
    subject: str
    body: str
    files: tuple[tuple[str, bytes], ...] = ()

    def view(self) -> dict:
        """Everything that will leave, for the person to read first."""

        return {
            "from": self.sender,
            "to": self.to,
            "subject": self.subject,
            "body": self.body,
            "files": [{"name": n, "bytes": len(d)} for n, d in self.files],
        }

    def message(self) -> EmailMessage:
        out = EmailMessage()
        if self.sender:
            out["From"] = self.sender
            out["Date"] = email.utils.formatdate(localtime=True)
            out["Message-ID"] = email.utils.make_msgid(
                domain=self.sender.rsplit("@", 1)[1]
            )
        out["To"], out["Subject"] = self.to, self.subject
        out.set_content(self.body)
        for name, data in self.files:
            out.add_attachment(
                data, maintype="application", subtype="octet-stream", filename=name
            )
        return out


def prepare(to, subject, body, files=(), *, sender: str = "") -> Letter:
    to, subject = str(to).strip(), " ".join(str(subject).split())[:MAX_SUBJECT]
    body = _UNSEEN.sub("", str(body).replace("\r\n", "\n").replace("\r", "\n")).strip()
    subject = _UNSEEN.sub("", subject)
    if not _ADDRESS.match(to) or len(to) > 254:
        raise ValueError("write one email address to send it to")
    if not subject or any(ord(c) < 32 for c in subject):
        raise ValueError("write a subject")
    if not body:
        raise ValueError("the letter is empty")
    if len(body) > MAX_BODY:
        raise ValueError(f"keep the letter under {MAX_BODY:,} characters")
    if left := _UNFINISHED.search(body + " " + subject):
        raise ValueError(f"fill in {left.group()} before it goes")
    kept, total = [], 0
    for name, data in files:
        name = (
            re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", _UNSEEN.sub("_", str(name))).strip(" .")[:100]
            or "paper"
        )
        total += len(data)
        kept.append((name, bytes(data)))
    if len(kept) > MAX_FILES or total > MAX_FILE_BYTES:
        raise ValueError(f"attach at most {MAX_FILES} files, 8 MB in all")
    return Letter(sender, to, subject, body + "\n", tuple(kept))


def send(
    letter: Letter,
    *,
    stopped=lambda: False,
    smtp_ssl=smtplib.SMTP_SSL,
    smtp=smtplib.SMTP,
) -> None:
    acc = account()
    if acc is None or acc["user"] != letter.sender:
        raise NotSent("connect the mail account to send from first")
    client = _open(acc, smtp_ssl, smtp)
    try:
        if stopped():  # the last moment it can still be stopped
            raise NotSent("Stopped. Nothing was sent.")
        _allowed()
        try:
            refused = client.send_message(
                letter.message(), from_addr=letter.sender, to_addrs=[letter.to]
            )
        except (
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused,
            smtplib.SMTPDataError,
            smtplib.SMTPHeloError,
            smtplib.SMTPNotSupportedError,
        ) as exc:  # the server said no
            raise NotSent(
                f"the mail server refused it ({type(exc).__name__}); nothing was sent"
            ) from None
        except (OSError, smtplib.SMTPException):
            raise Unsure(
                "the connection broke while sending, so it may or may not have gone. "
                "Look in your Sent folder before you try again"
            ) from None
        if refused:
            raise NotSent("the mail server refused that address; nothing was sent")
    finally:
        _quit(client)


class Outbox:
    """One letter at a time, waiting for the person's yes. The ticket is for
    exactly the letter shown, works once, and not before it could be read."""

    def __init__(self, *, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._held: tuple[str, float, Letter, str] | None = None

    def show(self, letter: Letter, case_id: str = "") -> str:
        ticket = secrets.token_urlsafe(16)
        with self._lock:
            self._held = (ticket, self._clock(), letter, case_id)
        return ticket

    def take(self, ticket) -> tuple[Letter, str]:
        with self._lock:
            held = self._held
            if held is None or not secrets.compare_digest(held[0], str(ticket)):
                raise ValueError("look at the letter again before it goes")
            waited = self._clock() - held[1]
            if waited < LOOK_S:
                raise ValueError("read it first")
            self._held = None  # used, or too old: either way once only
            if waited > KEEP_S:
                raise ValueError("look at the letter again before it goes")
            return held[2], held[3]


def draft_file(letter: Letter) -> bytes:
    """The letter as a .eml draft for the person's own mail app."""

    message = letter.message()
    message["X-Unsent"] = "1"  # opens ready to send, not as received mail
    return bytes(message)
