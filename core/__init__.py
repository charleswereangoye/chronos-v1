"""Chronos core: the logic every client (Telegram today, the web later) calls.

Rules (see docs/ENGINEERING_STANDARDS.md):
- No Telegram, HTML or UI code here. Functions take and return plain data.
- Agents are created lazily through `core.agents`, so importing core is cheap.
"""
