"""Read recent email over IMAP, read-only.

Settings (.env):
    IMAP_HOST      default imap.gmail.com
    IMAP_PORT      default 993 (TLS)
    IMAP_USER      the mailbox address
    IMAP_PASSWORD  an app password (Gmail: Google Account -> Security -> App passwords,
                   which needs 2-Step Verification). Never your normal password.

Read-only by construction: the inbox is opened with EXAMINE (no changes allowed),
and messages are fetched with BODY.PEEK, which doesn't mark them as read. Only the
first few KB of each message are downloaded, so attachments never are. Email text
is untrusted: snippets go through the prompt-injection screen, and personal details
(phone, card and account numbers, codes) are masked (core/pii.py), before any LLM sees them.
"""

from __future__ import annotations

import email
import imaplib
import logging
import os
import re
import socket
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
from html import unescape

from core.pii import scrub
from core.safety import screen

logger = logging.getLogger("Inbox")

MAX_MESSAGES = 20
BYTES_PER_MESSAGE = 12_000
SNIPPET_CHARS = 500
TIMEOUT = 20


class InboxError(Exception):
    """The inbox couldn't be read (not configured, refused login, network)."""


@dataclass
class Email:
    uid: str
    sender: str  # display name, or the address
    sender_email: str
    subject: str
    received: datetime | None
    snippet: str  # first words of the text, screened for prompt injection
    unread: bool
    starred: bool
    flags: list[str] = field(default_factory=list)


@dataclass
class InboxSettings:
    host: str
    port: int
    user: str
    password: str

    @classmethod
    def from_env(cls) -> InboxSettings | None:
        user, password = os.getenv("IMAP_USER", "").strip(), os.getenv("IMAP_PASSWORD", "").strip()
        if not user or not password:
            return None
        host = os.getenv("IMAP_HOST", "imap.gmail.com").strip()
        # Google displays 16-char app passwords in 4-char groups with spaces; IMAP LOGIN rejects those spaces.
        if host.endswith("gmail.com") and re.fullmatch(r"[A-Za-z0-9]{4}(?: [A-Za-z0-9]{4}){3}", password):
            password = password.replace(" ", "")
        return cls(host, int(os.getenv("IMAP_PORT", "993")), user, password)


def _header(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value))).strip()
    except Exception:  # a malformed header: show it raw rather than fail
        return value.strip()


def _html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    return unescape(re.sub(r"(?s)<[^>]+>", " ", html))


def _text_of(msg: Message) -> str:
    """The message's plain text (or its HTML as text). The message may be cut short."""
    plain, html = None, None
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_maintype() == "multipart" or part.get("Content-Disposition", "").startswith("attachment"):
            continue
        try:
            payload = part.get_payload(decode=True)
            raw = payload if isinstance(payload, bytes) else b""
            text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
        except Exception:
            continue
        kind = part.get_content_type()
        if kind == "text/plain" and plain is None:
            plain = text
        elif kind == "text/html" and html is None:
            html = text
    text = plain if plain is not None else (_html_to_text(html) if html else "")
    return re.sub(r"\s+", " ", text).strip()


def parse_message(uid: str, raw: bytes, flags: list[str]) -> Email:
    msg = email.message_from_bytes(raw)
    name, address = parseaddr(_header(msg.get("From")))
    try:
        date = msg.get("Date")
        received = parsedate_to_datetime(date) if date else None
        if received is not None and received.tzinfo is None:
            received = received.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        received = None
    snippet = _text_of(msg)[: SNIPPET_CHARS * 2]
    snippet = screen(snippet, source=f"email from {address or 'unknown'}").text
    snippet = scrub(snippet).text[:SNIPPET_CHARS]  # phone, card and account numbers never reach an LLM
    return Email(
        uid=uid,
        sender=name or address,
        sender_email=address.lower(),
        # Subjects carry codes too ("Your Code - 97919"): masked like the text
        subject=scrub(_header(msg.get("Subject"))).text or "(no subject)",
        received=received,
        snippet=snippet,
        unread="\\Seen" not in flags,
        starred="\\Flagged" in flags,
        flags=flags,
    )


def fetch_recent(hours: int = 24, limit: int = MAX_MESSAGES, settings: InboxSettings | None = None) -> list[Email]:
    """The newest messages of the last `hours`, newest first. Raises InboxError."""
    settings = settings or InboxSettings.from_env()
    if settings is None:
        raise InboxError("Email isn't set up: add IMAP_USER and IMAP_PASSWORD (an app password) to .env.")
    since = (datetime.now(UTC) - timedelta(hours=hours)).strftime("%d-%b-%Y")
    try:
        conn = imaplib.IMAP4_SSL(settings.host, settings.port, timeout=TIMEOUT)
    except (OSError, socket.timeout) as e:
        raise InboxError(f"Can't reach {settings.host}: {e}") from e
    try:
        try:
            conn.login(settings.user, settings.password)
        except imaplib.IMAP4.error as e:
            raise InboxError(f"{settings.host} refused the login. Check IMAP_USER and the app password. ({e})") from e
        status, _ = conn.select("INBOX", readonly=True)  # EXAMINE: nothing can be changed
        if status != "OK":
            raise InboxError("Couldn't open the inbox.")
        status, data = conn.uid("SEARCH", None, "SINCE", since)  # pyright: ignore[reportArgumentType]  (None: no charset; imaplib accepts it)
        if status != "OK":
            raise InboxError("The inbox search failed.")
        uids = (data[0] or b"").split()[-limit:]
        out: list[Email] = []
        for uid in reversed(uids):  # newest first
            status, parts = conn.uid("FETCH", uid.decode(), f"(FLAGS BODY.PEEK[]<0.{BYTES_PER_MESSAGE}>)")
            if status != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            meta, raw = parts[0]
            flags = [f.decode() for f in imaplib.ParseFlags(meta)]
            out.append(parse_message(uid.decode(), raw, flags))
        cutoff = datetime.now(UTC) - timedelta(hours=hours)
        return [m for m in out if m.received is None or m.received >= cutoff]
    except imaplib.IMAP4.error as e:
        raise InboxError(f"IMAP error: {e}") from e
    finally:
        try:
            conn.logout()
        except Exception:
            pass


@dataclass
class AlertMail:
    sender_email: str
    subject: str
    received: datetime | None
    html: str  # the HTML part (untrusted: callers screen anything they pass on)


def fetch_from_senders(senders: list[str], days: int = 3, per_sender: int = 3, max_bytes: int = 200_000,
                       settings: InboxSettings | None = None) -> list[AlertMail]:
    """The latest messages from these senders (e.g. job alert emails), read-only, with their HTML.

    Job alerts are long HTML emails, so up to `max_bytes` of each is read: only these
    few messages, never the whole inbox. Raises InboxError.
    """
    settings = settings or InboxSettings.from_env()
    if settings is None:
        raise InboxError("Email isn't set up: add IMAP_USER and IMAP_PASSWORD (an app password) to .env.")
    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%d-%b-%Y")
    try:
        conn = imaplib.IMAP4_SSL(settings.host, settings.port, timeout=TIMEOUT)
    except (OSError, socket.timeout) as e:
        raise InboxError(f"Can't reach {settings.host}: {e}") from e
    out: list[AlertMail] = []
    try:
        try:
            conn.login(settings.user, settings.password)
        except imaplib.IMAP4.error as e:
            raise InboxError(f"{settings.host} refused the login. Check IMAP_USER and the app password. ({e})") from e
        if conn.select("INBOX", readonly=True)[0] != "OK":  # EXAMINE: nothing can be changed
            raise InboxError("Couldn't open the inbox.")
        for sender in senders:
            status, data = conn.uid("SEARCH", None, "SINCE", since, "FROM", f'"{sender}"')  # pyright: ignore[reportArgumentType]  (None: no charset)
            if status != "OK":
                continue
            for uid in reversed((data[0] or b"").split()[-per_sender:]):
                status, parts = conn.uid("FETCH", uid.decode(), f"(BODY.PEEK[]<0.{max_bytes}>)")
                if status != "OK" or not parts or not isinstance(parts[0], tuple):
                    continue
                msg = email.message_from_bytes(parts[0][1])
                html = ""
                for part in msg.walk():
                    if part.get_content_type() == "text/html":
                        try:
                            body = part.get_payload(decode=True)
                            html = (body if isinstance(body, bytes) else b"").decode(part.get_content_charset() or "utf-8", errors="replace")
                        except Exception:
                            html = ""
                        break
                try:
                    date = msg.get("Date")
                    received = parsedate_to_datetime(date) if date else None
                except (TypeError, ValueError):
                    received = None
                out.append(AlertMail(parseaddr(_header(msg.get("From")))[1].lower(), _header(msg.get("Subject")), received, html))
        return out
    except imaplib.IMAP4.error as e:
        raise InboxError(f"IMAP error: {e}") from e
    finally:
        try:
            conn.logout()
        except Exception:
            pass
