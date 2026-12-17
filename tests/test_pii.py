"""Masking personal details in outside text before it reaches an LLM (step G1)."""

import pytest

from core.pii import scrub

# Built from parts so no phone-shaped string sits in the source (the personal-data
# guard in test_profile.py scans every tracked file)
PHONE = "+254 " + "712 345 678"


@pytest.mark.parametrize("text, expected, kind", [
    ("Write to jane.doe+work@example.com today", "Write to [email] today", "email"),
    (f"Call me on {PHONE} after 5", "Call me on [phone] after 5", "phone"),
    ("Office: (020) 123-4567-89", "Office: [phone]", "phone"),
    ("Mobile 0712345678.", "Mobile [phone].", "phone"),
    ("Card 4111 1111 1111 1111 was charged", "Card [card] was charged", "card"),
    ("IBAN DE89 3704 0044 0532 0130 00 please", "IBAN [iban] please", "iban"),
    ("Your account no. 123456789 is ready", "Your account no. [account] is ready", "account"),
    ("A/C: 0011-2233-44 updated", "A/C: [account] updated", "account"),
    ("Your verification code is 482913.", "Your verification code is [code].", "code"),
    ("OTP: 1234", "OTP: [code]", "code"),
    ("Temporary password: Hunter2! change it", "Temporary password: [password] change it", "password"),
])
def test_masks(text, expected, kind):
    out = scrub(text)
    assert out.text == expected and out.masked[kind] == 1


@pytest.mark.parametrize("text", [
    "Meeting on 2026-12-17 at 10:00 for 45 minutes",
    "Gold at 2650.50, target 2671.4, stop 2653.1",
    "Your balance of 12,400 is due on 18 December",
    "Order #4521 ships in 3 days",
    "Version 1.32.0 is out; 2026 was a good year",
    "Card ending 1111 was charged 2,500.00",
    "Random number 4111 1111 1111 1112 (fails Luhn, too long for a phone)",
])
def test_leaves_what_a_message_is_about(text):
    out = scrub(text)
    assert out.text == text and not out.masked


def test_invalid_iban_is_left_alone():
    assert scrub("Ref GB00 ABCD 1234 5678 9012 34").masked["iban"] == 0


def test_email_snippets_are_scrubbed_before_the_llm():
    from agents.daily_updates.inbox import parse_message
    from email.message import EmailMessage

    m = EmailMessage()
    m["From"], m["Subject"], m["Date"] = "Bank <alerts@bank.example.com>", "Statement", "Wed, 16 Dec 2026 08:00:00 +0000"
    m.set_content("Hi, your account number 9988776655 and card 4111 1111 1111 1111. Call " + PHONE + ". Due 18 Dec: 12,400.")
    mail = parse_message("1", m.as_bytes(), [])
    assert "9988776655" not in mail.snippet and "4111" not in mail.snippet and "712" not in mail.snippet
    assert "12,400" in mail.snippet and "18 Dec" in mail.snippet
    assert mail.sender_email == "alerts@bank.example.com"  # the sender stays: sorting needs it


def test_codes_in_email_subjects_are_masked():
    """Found in the live test: login codes in subjects reached the briefing and the AI."""
    from email.message import EmailMessage

    from agents.daily_updates.inbox import parse_message

    assert scrub("Your Code - 97919").text == "Your Code - [code]"
    assert scrub("Your sign-in code is 858951").text == "Your sign-in code is [code]"
    for subject in ("Your Code - 97919", "Your sign-in code is 858951"):
        m = EmailMessage()
        m["From"], m["Subject"], m["Date"] = "Service <no-reply@example.com>", subject, "Thu, 17 Dec 2026 04:00:00 +0000"
        m.set_content("Use this code to sign in.")
        mail = parse_message("1", m.as_bytes(), [])
        assert "97919" not in mail.subject and "858951" not in mail.subject and "[code]" in mail.subject
