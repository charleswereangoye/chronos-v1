"""Login sessions live in data/secrets, readable only by the owner (core/secrets.py)."""

import os
import stat

import pytest

from core import secrets


@pytest.fixture
def place(tmp_path, monkeypatch):
    secret_dir = tmp_path / "data" / "secrets"
    old_x = tmp_path / "agents" / "social_agent" / "state" / "state.json"
    old_li = tmp_path / "agents" / "job_seeking" / "state" / "linkedin_state.json"
    monkeypatch.setattr(secrets, "SECRETS_DIR", secret_dir)
    monkeypatch.setattr(secrets, "FILES", {"x_cookies": ("x_cookies.json", old_x), "linkedin_cookies": ("linkedin_cookies.json", old_li)})
    return secret_dir, old_x, old_li


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_old_session_files_move_in_and_become_private(place):
    secret_dir, old_x, old_li = place
    for f in (old_x, old_li):
        f.parent.mkdir(parents=True)
        f.write_text('[{"name": "auth", "value": "v"}]')
        os.chmod(f, 0o644)
    assert sorted(secrets.migrate_legacy()) == ["linkedin_cookies", "x_cookies"]
    assert not old_x.exists() and not old_li.exists()
    assert mode(secret_dir) == 0o700
    for name in ("x_cookies", "linkedin_cookies"):
        assert mode(secrets.path(name)) == 0o600 and "auth" in secrets.path(name).read_text()
    assert secrets.migrate_legacy() == []  # once only


def test_an_existing_new_file_is_never_overwritten(place):
    secret_dir, old_x, _ = place
    old_x.parent.mkdir(parents=True)
    old_x.write_text("old")
    secrets.write("x_cookies", b"new")
    assert secrets.migrate_legacy() == []
    assert secrets.path("x_cookies").read_text() == "new" and old_x.exists()


def test_write_is_private_and_loose_permissions_are_fixed(place):
    target = secrets.write("linkedin_cookies", b"[]")
    assert mode(target) == 0o600
    os.chmod(target, 0o644)
    assert mode(secrets.path("linkedin_cookies")) == 0o600  # tightened when read
    assert secrets.remove("linkedin_cookies") and not target.exists()
    assert secrets.remove("linkedin_cookies") is False


def test_readers_use_the_secrets_folder():
    from agents.job_seeking.linkedin_scraper import LinkedinScraper
    from shared.config import STATE_FILE_PATH

    assert STATE_FILE_PATH.parent == secrets.SECRETS_DIR
    assert os.path.dirname(LinkedinScraper().state_file) == str(secrets.SECRETS_DIR)
