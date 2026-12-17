"""Mask personal details in outside text before it reaches an LLM.

Email bodies are the main case: the briefing only needs to know what a message is
about, not the phone number in its signature or the card number in a receipt.
Rules only (no model, no download). They mask:

    email addresses       -> [email]
    phone numbers         -> [phone]     9-15 digits, international or local
    payment card numbers  -> [card]      13-19 digits that pass the Luhn check
    IBANs                 -> [iban]      that pass the mod-97 check
    account numbers       -> [account]   6+ digits after "account", "acct", "a/c"
    one-time codes        -> [code]      4-8 digits after "code", "OTP", "PIN" (also "Code - 12345")
    passwords             -> [password]  the word after "password:" or "pwd:"

Dates, times, prices and amounts are left alone: they are what a message is about.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?\b")
LABELLED = [
    ("account", re.compile(r"(?i)\b(?:account|acct|a/c)(?:\s*(?:no|number|#))?\.?\s*[:#]?\s*(\d[\d -]{4,}\d)")),
    ("code", re.compile(r"(?i)\b(?:code|otp|pin|passcode)(?:\s+is)?\s*[:#-]?\s*(\d{4,8})\b")),
    ("password", re.compile(r"(?i)\b(?:password|passwd|pwd)\s*(?:is)?\s*[:=]\s*(\S+)")),
]
# Runs of digits with spaces, dashes or brackets; dots and commas are left out so
# prices (2650.50) and amounts (12,400) are never touched
DIGIT_RUN = re.compile(r"(?<![\w.,])\+?\(?\d[\d ()-]{7,}\d(?![\w,]|\.\d)")
DATE_LIKE = re.compile(r"^\d{4}-\d{2}-\d{2}$|^\d{2}-\d{2}-\d{4}$")


@dataclass
class Scrubbed:
    text: str
    masked: Counter = field(default_factory=Counter)  # kind -> how many


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _iban_ok(raw: str) -> bool:
    s = raw.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    moved = s[4:] + s[:4]
    number = "".join(str(int(c, 36)) for c in moved)
    return int(number) % 97 == 1


def scrub(text: str) -> Scrubbed:
    if not text:
        return Scrubbed(text or "")
    masked: Counter = Counter()

    def sub_group(kind: str, pattern: re.Pattern, s: str) -> str:
        def repl(m: re.Match) -> str:
            masked[kind] += 1
            start, end = m.span(1)
            return m.group(0)[: start - m.start()] + f"[{kind}]" + m.group(0)[end - m.start():]
        return pattern.sub(repl, s)

    for kind, pattern in LABELLED:  # labelled numbers first, so "account 12345678" isn't a phone
        text = sub_group(kind, pattern, text)

    def email(m: re.Match) -> str:
        masked["email"] += 1
        return "[email]"

    text = EMAIL.sub(email, text)

    def iban(m: re.Match) -> str:
        if not _iban_ok(m.group(0)):
            return m.group(0)
        masked["iban"] += 1
        return "[iban]"

    text = IBAN.sub(iban, text)

    def digits(m: re.Match) -> str:
        raw = m.group(0)
        only = re.sub(r"\D", "", raw)
        if DATE_LIKE.match(raw.strip()):
            return raw
        if 13 <= len(only) <= 19 and _luhn(only):
            masked["card"] += 1
            return "[card]"
        if 9 <= len(only) <= 15:
            masked["phone"] += 1
            return "[phone]"
        return raw

    text = DIGIT_RUN.sub(digits, text)
    return Scrubbed(text, masked)
