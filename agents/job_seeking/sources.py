"""Job sources beyond the four original boards.

- Job alert emails (LinkedIn, Indeed, Glassdoor), read from your own inbox: the
  legitimate way to get LinkedIn jobs. Turn on job alerts in each site; Chronos reads
  the alert emails through the read-only IMAP connection (agents/daily_updates/inbox.py).
- Himalayas (free JSON API, remote jobs).
- We Work Remotely (public RSS feed, programming category).
- Jooble (free API key, JOOBLE_API_KEY; covers Kenya as well as remote).

Every source returns listings in the shape the radar uses (source, title, company,
url, tags, description). All of it is untrusted text: the radar screens it before
any LLM sees it. Each source fails on its own and returns [] (with a log line).
"""

from __future__ import annotations

import logging
import os
import re
from html import unescape
from typing import Any

import requests

logger = logging.getLogger("JobSources")

TIMEOUT = 10
HEADERS = {"User-Agent": "Mozilla/5.0 (Chronos job radar)"}

# Who sends job alerts, and what a job link looks like in each one
ALERT_SENDERS = {
    "jobalerts-noreply@linkedin.com": "LinkedIn alert",
    "jobs-noreply@linkedin.com": "LinkedIn alert",
    "alert@indeed.com": "Indeed alert",
    "noreply@jobalert.indeed.com": "Indeed alert",
    "noreply@glassdoor.com": "Glassdoor alert",
}
JOB_LINK = re.compile(
    r"linkedin\.com/(?:comm/)?jobs/view/\d+|indeed\.[a-z.]+/(?:rc/clk|viewjob|pagead/clk)|[?&]jk=[0-9a-f]+|glassdoor\.[a-z.]+/(?:partner/jobListing|job-listing)",
    re.IGNORECASE,
)
NOT_TITLES = {"view job", "apply", "apply now", "see all jobs", "view all", "unsubscribe", "easy apply", "see more jobs", "save"}


def _job(source: str, title: str, company: str, url: str, description: str = "", tags: list | None = None) -> dict[str, Any]:
    return {
        "source": source,
        "title": re.sub(r"\s+", " ", unescape(title or "")).strip()[:200],
        "company": re.sub(r"\s+", " ", unescape(company or "")).strip()[:120] or "Unknown",
        "url": url,
        "tags": tags or [],
        "description": re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", description or ""))).strip()[:400],
    }


def _canonical(url: str) -> str:
    """The job's own address, without tracking parameters (for de-duplication)."""
    m = re.search(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)", url, re.I)
    if m:
        return f"https://www.linkedin.com/jobs/view/{m.group(1)}"
    m = re.search(r"[?&]jk=([0-9a-f]+)", url, re.I)
    if m:
        return f"https://www.indeed.com/viewjob?jk={m.group(1)}"
    return url.split("?")[0]


# --- job alert emails ---------------------------------------------------------------------------

def parse_alert_html(html: str, source: str) -> list[dict[str, Any]]:
    """Jobs in one alert email: each link to a job page, its text as the title, and the
    first different line next to it as the company."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    jobs: dict[str, dict[str, Any]] = {}
    for a in soup.find_all("a", href=True):
        href = str(a["href"])
        if not JOB_LINK.search(href):
            continue
        title = a.get_text(" ", strip=True)
        if not title or title.lower() in NOT_TITLES or len(title) < 3:
            continue
        url = _canonical(href)
        if url in jobs:
            continue
        # The company is usually the next short line in the same card
        container = a.find_parent(["td", "tr", "table", "div"]) or a.parent
        lines = [t.strip() for t in container.get_text("\n").split("\n") if t.strip()] if container else []
        after = lines[lines.index(title) + 1:] if title in lines else lines
        company = next((t for t in after if t != title and len(t) <= 80 and t.lower() not in NOT_TITLES), "")
        location = next((t for t in after[1:] if t != company and len(t) <= 80), "")
        jobs[url] = _job(source, title, company, url, description=location)
    return list(jobs.values())


def fetch_alert_emails(days: int = 3) -> list[dict[str, Any]]:
    """Jobs from the LinkedIn, Indeed and Glassdoor alert emails in your inbox."""
    from agents.daily_updates import inbox

    if inbox.InboxSettings.from_env() is None:
        return []
    try:
        mails = inbox.fetch_from_senders(list(ALERT_SENDERS), days=days)
    except inbox.InboxError as e:
        logger.warning(f"Couldn't read job alert emails: {e}")
        return []
    out: dict[str, dict[str, Any]] = {}
    for mail in mails:
        for job in parse_alert_html(mail.html, ALERT_SENDERS.get(mail.sender_email, "Job alert")):
            out.setdefault(job["url"], job)
    return list(out.values())


# --- boards --------------------------------------------------------------------------------------

def fetch_himalayas(limit: int = 20) -> list[dict[str, Any]]:
    try:
        resp = requests.get("https://himalayas.app/jobs/api", params={"limit": limit}, headers=HEADERS, timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as e:
        logger.warning(f"Himalayas: {type(e).__name__}")
        return []
    return [
        _job("Himalayas", j.get("title", ""), j.get("companyName", ""), j.get("applicationLink") or j.get("guid", ""),
             j.get("excerpt") or j.get("description", ""), j.get("categories") or [])
        for j in data.get("jobs", []) if j.get("title")
    ]


def fetch_weworkremotely() -> list[dict[str, Any]]:
    import feedparser

    feed = feedparser.parse("https://weworkremotely.com/categories/remote-programming-jobs.rss", agent=HEADERS["User-Agent"])
    if getattr(feed, "bozo", False) and not feed.entries:
        logger.warning("We Work Remotely: feed unavailable")
        return []
    out = []
    for e in feed.entries[:30]:
        company, _, title = str(getattr(e, "title", "")).partition(": ")
        out.append(_job("We Work Remotely", title or company, company if title else "", getattr(e, "link", ""), getattr(e, "summary", "")))
    return out


def fetch_jooble(keywords: str, location: str = "") -> list[dict[str, Any]]:
    key = os.getenv("JOOBLE_API_KEY", "").strip()
    if not key:
        return []
    try:
        resp = requests.post(f"https://jooble.org/api/{key}", json={"keywords": keywords, "location": location}, timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as e:
        logger.warning(f"Jooble: {type(e).__name__}")  # never log the key (it's in the URL)
        return []
    return [_job("Jooble", j.get("title", ""), j.get("company", ""), j.get("link", ""),
                 f"{j.get('location', '')}. {j.get('snippet', '')}", [j.get("type", "")] if j.get("type") else [])
            for j in data.get("jobs", [])[:20] if j.get("title")]


def jooble_queries(candidate: dict[str, Any]) -> list[tuple[str, str]]:
    """What to ask Jooble: the profile's title and top skills, remote and where you live."""
    title = str(candidate.get("title") or "software developer")
    skills = [str(s) for s in (candidate.get("skills") or [])[:2]]
    keywords = " ".join([title, *skills]).strip()
    places = ["remote"]
    if candidate.get("location"):
        places.append(str(candidate["location"]).split(",")[-1].strip())
    return [(keywords, p) for p in places]


def extra_sources(candidate: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    """(source name, listings) for each extra source, so the radar can report each one."""
    out = [("Job alert emails", fetch_alert_emails()), ("Himalayas", fetch_himalayas()), ("We Work Remotely", fetch_weworkremotely())]
    if os.getenv("JOOBLE_API_KEY", "").strip():
        jooble = [j for kw, place in jooble_queries(candidate) for j in fetch_jooble(kw, place)]
        out.append(("Jooble", jooble))
    return out
