"""More job sources: alert emails (LinkedIn, Indeed, Glassdoor), Himalayas, We Work Remotely, Jooble."""

import imaplib
import types
from email.message import EmailMessage

import requests

from agents.job_seeking import sources

LINKEDIN_ALERT = """
<html><body><table>
 <tr><td>
   <a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc&refId=x">Junior Python Developer</a>
   <p>Acme Kenya</p><p>Nairobi, Kenya (Hybrid)</p>
 </td></tr>
 <tr><td>
   <a href="https://www.linkedin.com/comm/jobs/view/4099999999/?trk=eml">Backend Engineer (FastAPI)</a>
   <p>Globex</p><p>Remote</p>
 </td></tr>
 <tr><td><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?other=1">View job</a></td></tr>
 <tr><td><a href="https://www.linkedin.com/comm/jobs/search?keywords=python">See all jobs</a></td></tr>
 <tr><td><a href="https://www.linkedin.com/psettings/unsubscribe">Unsubscribe</a></td></tr>
</table></body></html>
"""

INDEED_ALERT = """
<html><body><div>
  <a href="https://ke.indeed.com/rc/clk?jk=9f8e7d6c5b4a3210&from=ja">Software Engineer Intern</a>
  <div>Initech Ltd</div><div>Mombasa</div>
</div></body></html>
"""


def test_linkedin_alert_email():
    jobs = sources.parse_alert_html(LINKEDIN_ALERT, "LinkedIn alert")
    assert [(j["title"], j["company"], j["url"]) for j in jobs] == [
        ("Junior Python Developer", "Acme Kenya", "https://www.linkedin.com/jobs/view/4012345678"),
        ("Backend Engineer (FastAPI)", "Globex", "https://www.linkedin.com/jobs/view/4099999999"),
    ]  # tracking stripped, "View job" and non-job links ignored, no duplicates
    assert jobs[0]["description"] == "Nairobi, Kenya (Hybrid)" and jobs[0]["source"] == "LinkedIn alert"


def test_indeed_alert_email():
    [job] = sources.parse_alert_html(INDEED_ALERT, "Indeed alert")
    assert (job["title"], job["company"], job["url"]) == ("Software Engineer Intern", "Initech Ltd", "https://www.indeed.com/viewjob?jk=9f8e7d6c5b4a3210")


def test_alert_emails_need_email_set_up():
    assert sources.fetch_alert_emails() == []  # tests have no IMAP settings: no connection attempted


def test_alert_emails_are_read_only(monkeypatch):
    from agents.daily_updates import inbox

    m = EmailMessage()
    m["From"], m["Subject"], m["Date"] = "LinkedIn <jobalerts-noreply@linkedin.com>", "New jobs for you", "Wed, 16 Dec 2026 08:00:00 +0000"
    m.set_content(LINKEDIN_ALERT, subtype="html")
    raw = m.as_bytes()
    calls = []

    class FakeIMAP:
        def __init__(self, host, port, timeout=None):
            pass

        def login(self, u, p):
            pass

        def select(self, box, readonly=False):
            calls.append(("select", readonly))
            return "OK", [b"1"]

        def uid(self, cmd, *args):
            calls.append((cmd, *args))
            if cmd == "SEARCH":
                return "OK", [b"7" if "jobalerts-noreply@linkedin.com" in args[-1] else b""]
            return "OK", [(b"1 (UID 7 BODY[]<0> {1})", raw), b")"]

        def logout(self):
            pass

    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setenv("IMAP_USER", "me@example.com")
    monkeypatch.setenv("IMAP_PASSWORD", "app")
    jobs = sources.fetch_alert_emails()
    assert {j["title"] for j in jobs} == {"Junior Python Developer", "Backend Engineer (FastAPI)"}
    assert ("select", True) in calls
    assert all("PEEK" in c[2] for c in calls if c[0] == "FETCH")
    assert inbox  # imported for the fake's settings


class Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.payload


def test_himalayas(monkeypatch):
    payload = {"jobs": [{"title": "Junior Backend Developer", "companyName": "Himco", "applicationLink": "https://himalayas.app/j/1",
                         "excerpt": "<p>Python and <b>APIs</b></p>", "categories": ["Backend"]}]}
    monkeypatch.setattr(requests, "get", lambda url, params, headers, timeout: Resp(payload))
    [job] = sources.fetch_himalayas()
    assert (job["source"], job["title"], job["company"], job["description"]) == ("Himalayas", "Junior Backend Developer", "Himco", "Python and APIs")
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp({}, 503))
    assert sources.fetch_himalayas() == []


def test_we_work_remotely(monkeypatch):
    import feedparser

    feed = types.SimpleNamespace(bozo=False, entries=[types.SimpleNamespace(title="Acme: Junior Python Engineer", link="https://wwr/1", summary="Remote, Python")])
    monkeypatch.setattr(feedparser, "parse", lambda url, agent=None: feed)
    [job] = sources.fetch_weworkremotely()
    assert (job["company"], job["title"]) == ("Acme", "Junior Python Engineer")


def test_jooble_needs_its_key_and_keeps_it_out_of_logs(monkeypatch, caplog):
    assert sources.fetch_jooble("python", "Kenya") == []  # no key: no request
    monkeypatch.setenv("JOOBLE_API_KEY", "secret-jooble-key")
    seen = {}

    def post(url, json, timeout):
        seen.update(url=url, body=json)
        return Resp({"jobs": [{"title": "Python Developer", "company": "Safaricom", "link": "https://jooble/1", "location": "Nairobi", "snippet": "Django"}]})

    monkeypatch.setattr(requests, "post", post)
    [job] = sources.fetch_jooble("Software Engineer Python", "Kenya")
    assert seen["body"] == {"keywords": "Software Engineer Python", "location": "Kenya"} and job["company"] == "Safaricom"

    def down(url, json, timeout):
        raise requests.ConnectionError(f"failed {url}")

    monkeypatch.setattr(requests, "post", down)
    assert sources.fetch_jooble("x") == [] and "secret-jooble-key" not in caplog.text


def test_jooble_queries_from_the_profile():
    assert sources.jooble_queries({"title": "Software Engineer", "skills": ["Python", "React", "SQL"], "location": "Nairobi, Kenya"}) == [
        ("Software Engineer Python React", "remote"), ("Software Engineer Python React", "Kenya")]


def test_extra_sources_report_each_source(monkeypatch):
    monkeypatch.setattr(sources, "fetch_alert_emails", lambda days=3: [])
    monkeypatch.setattr(sources, "fetch_himalayas", lambda limit=20: [sources._job("Himalayas", "A", "B", "u")])
    monkeypatch.setattr(sources, "fetch_weworkremotely", lambda: [])
    names = [name for name, _ in sources.extra_sources({"title": "Dev"})]
    assert names == ["Job alert emails", "Himalayas", "We Work Remotely"]  # Jooble only with its key


async def test_radar_lists_every_source(monkeypatch):
    from agents.job_seeking import job_scraper, relevance
    from agents.job_seeking.job_scraper import JobScraper

    monkeypatch.setattr(relevance, "embedder", lambda: None)
    monkeypatch.setattr(sources, "extra_sources", lambda c: [("Job alert emails", [sources._job("LinkedIn alert", "Junior Python Developer", "Acme", "u1", "python")]),
                                                              ("Himalayas", [])])

    class Synth:
        async def get_base_profile(self, force_refresh=False):
            return {"seniority_level": "junior", "skills": ["Python"]}

    scraper = JobScraper.__new__(JobScraper)
    scraper.synthesizer = Synth()
    for name in ("fetch_remotive_jobs", "fetch_arbeitnow_jobs", "fetch_remoteok_jobs", "fetch_jobicy_jobs"):
        setattr(scraper, name, lambda seniority_level="junior", filter_jobs=True: [])
    monkeypatch.setattr(job_scraper, "generate_content_with_failover", lambda prompt_text: type("C", (), {"text": "matches"})())
    reply = await scraper.find_matches()
    assert "Sources: Remotive 0, Arbeitnow 0, RemoteOK 0, Jobicy 0, Job alert emails 1, Himalayas 0." in reply
