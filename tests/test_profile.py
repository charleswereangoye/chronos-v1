"""The owner profile: loading, fallbacks, and keeping personal data out of the code."""

import re
import subprocess
from pathlib import Path

import pytest

from core import profile as profile_mod
from core.profile import GENERIC_PERSONA, load_profile

ROOT = Path(__file__).resolve().parent.parent


def test_tests_use_the_example_profile():
    p = load_profile()
    assert p.owner.name == "Alex Example"
    assert p.is_example is False  # loaded explicitly through CHRONOS_PROFILE


def test_missing_profile_falls_back_to_example(monkeypatch, tmp_path):
    monkeypatch.setenv("CHRONOS_PROFILE", str(tmp_path / "nope.toml"))
    profile_mod.load_profile.cache_clear()
    p = load_profile()
    assert p.is_example and p.owner.name == "Alex Example"


def test_custom_profile_path(monkeypatch, tmp_path):
    f = tmp_path / "me.toml"
    f.write_text('[owner]\nname = "Sam"\n[career]\nskills = ["Go"]\n')
    monkeypatch.setenv("CHRONOS_PROFILE", str(f))
    profile_mod.load_profile.cache_clear()
    p = load_profile()
    assert p.owner.name == "Sam"
    assert p.candidate()["skills"] == ["Go"]
    assert p.sources.github_include_private is False  # private repos stay out by default


def test_candidate_has_the_shape_job_agents_use():
    c = load_profile().candidate()
    for key in ("name", "email", "phone", "location", "portfolio", "github", "linkedin",
                "title", "seniority_level", "summary", "skills", "experience", "projects", "education"):
        assert key in c
    assert c["experience"][0]["company"] == "Example Co."


def test_persona_fallbacks():
    chat = load_profile().chat
    assert "Alex" in chat.persona()
    assert chat.persona("Senior Dev").startswith("You are a senior")
    assert chat.persona("Unknown") == chat.persona("Standard")
    assert profile_mod.Chat().persona() == GENERIC_PERSONA


def test_synthesizer_contact_comes_from_profile():
    from agents.job_seeking.profile_synthesizer import ProfileSynthesizer

    filled = ProfileSynthesizer()._ensure_contact_fields({"name": "", "skills": ["x"]})
    assert filled["name"] == "Alex Example"
    assert filled["email"] == "alex@example.com"


def test_github_skips_private_repos_unless_allowed(monkeypatch):
    from agents.job_seeking import github_fetcher

    class Resp:
        status_code = 200

        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

        def raise_for_status(self):
            pass

    repos = [
        {"name": "public-app", "private": False, "fork": False, "language": "Python", "stargazers_count": 1},
        {"name": "secret-app", "private": True, "fork": False, "language": "Go", "stargazers_count": 9},
    ]
    monkeypatch.setattr(github_fetcher.requests, "get", lambda url, **kw: Resp({} if url.endswith("/user") else repos))
    data = github_fetcher.GithubFetcher(pat="test-token").fetch_user_data()
    assert [p["name"] for p in data["top_projects"]] == ["public-app"]


# --- Guard: no personal contact data in tracked source files -------------------

PHONE = re.compile(r"\+\d{1,3}[\s-]?\d{3}[\s-]?\d{3}[\s-]?\d{3}")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Service senders the job agent looks for (alert emails), not personal addresses
ALLOWED_EMAIL_DOMAINS = ("example.com", "example.org", "users.noreply.github.com", "linkedin.com", "indeed.com", "glassdoor.com")
SCANNED = ("agents/", "core/", "shared/", "orchestrator/", "config/", "tests/")


def _tracked_source_files():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        if line.startswith(SCANNED) and line.endswith((".py", ".html", ".toml", ".md", ".json")):
            yield ROOT / line


@pytest.mark.parametrize("path", list(_tracked_source_files()), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_personal_contact_data_in_source(path):
    text = path.read_text(encoding="utf-8", errors="ignore")
    assert not PHONE.search(text), f"phone number in {path}"
    for email in EMAIL.findall(text):
        assert email.lower().endswith(ALLOWED_EMAIL_DOMAINS), f"personal email {email} in {path}"


def test_real_profile_is_git_ignored():
    result = subprocess.run(["git", "check-ignore", "-q", "config/profile.toml"], cwd=ROOT)
    assert result.returncode == 0, "config/profile.toml must be git-ignored"
