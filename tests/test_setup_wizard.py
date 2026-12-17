"""The first-run setup page (core/setup.py).

Every test works on a temporary .env and profile: the `files` fixture points both there and
checks it did, so nothing here can touch the real ones.
"""

import io
import json
import os
import stat
import urllib.error
import urllib.request
from unittest.mock import AsyncMock, MagicMock

import pytest

from core import setup

REAL_ENV = setup.ROOT / ".env"
REAL_PROFILE = setup.ROOT / "config" / "profile.toml"


@pytest.fixture
def files(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    profile = tmp_path / "profile.toml"
    monkeypatch.setattr(setup, "ENV_PATH", env)
    monkeypatch.setattr(setup, "JOBS_PROFILE_CACHE", tmp_path / "base_profile_cache.json")
    from core import secrets

    monkeypatch.setattr(secrets, "SECRETS_DIR", tmp_path / "secrets")  # never the real login files
    monkeypatch.setenv("CHRONOS_PROFILE", str(profile))
    from core.profile import load_profile, profile_path

    assert profile_path() == profile and setup.ENV_PATH == env
    assert REAL_ENV not in (env, profile) and REAL_PROFILE not in (env, profile)
    load_profile.cache_clear()
    yield env, profile
    load_profile.cache_clear()


def test_write_env_keeps_other_lines_and_is_private(files):
    env, _ = files
    env.write_text("# my comment\nGEMINI_API_KEY=old\nOTHER=keep\n", encoding="utf-8")
    setup.write_env({"GEMINI_API_KEY": "new", "IMAP_PASSWORD": "abcd efgh ijkl mnop"})
    text = env.read_text()
    assert "# my comment" in text and "OTHER=keep" in text and "GEMINI_API_KEY=new" in text
    assert 'IMAP_PASSWORD="abcd efgh ijkl mnop"' in text
    assert stat.S_IMODE(os.stat(env).st_mode) == 0o600
    assert setup.read_env()["IMAP_PASSWORD"] == "abcd efgh ijkl mnop"


def test_new_env_starts_from_the_example_without_its_values(files):
    env, _ = files
    setup.write_env({"TELEGRAM_BOT_TOKEN": "123:abc"})
    values = setup.read_env()
    assert values["TELEGRAM_BOT_TOKEN"] == "123:abc"
    assert "# " in env.read_text()  # the example's comments came along
    assert all(v == "" for k, v in values.items() if k != "TELEGRAM_BOT_TOKEN")


def test_agent_switches_go_into_the_profile(files):
    _, profile = files
    setup.set_disabled_agents(["social", "jobs"])  # creates the profile from the example
    text = profile.read_text()
    assert 'disabled = ["jobs", "social"]' in text and "[owner]" in text
    from core import registry

    assert "social" not in {m.name for m in registry.enabled_agents()}
    setup.set_disabled_agents([])  # and back: the menu follows the file, no restart
    assert "social" in {m.name for m in registry.enabled_agents()}


def test_page_state_never_contains_secret_values(files):
    env, _ = files
    env.write_text("TELEGRAM_BOT_TOKEN=very-secret-token\nOWNER_TELEGRAM_ID=4242\n", encoding="utf-8")
    state = setup.state()
    assert "very-secret-token" not in json.dumps(state)
    keys = {k["name"]: k for s in state["sections"] for k in s["keys"]}
    assert keys["TELEGRAM_BOT_TOKEN"]["set"] and keys["TELEGRAM_BOT_TOKEN"]["value"] == ""
    assert keys["OWNER_TELEGRAM_ID"]["value"] == "4242"  # not a secret, so it's shown


def test_save_ignores_unknown_and_empty_fields(files):
    env, _ = files
    env.write_text("GEMINI_API_KEY=keep-me\n", encoding="utf-8")
    result = setup.save({"env": {"GEMINI_API_KEY": "", "EVIL_KEY": "x", "TELEGRAM_BOT_TOKEN": "t"},
                         "disabled": ["social", "no-such-agent"]})
    values = setup.read_env()
    assert values["GEMINI_API_KEY"] == "keep-me" and "EVIL_KEY" not in values and values["TELEGRAM_BOT_TOKEN"] == "t"
    assert result["missing_required"] == ["OWNER_TELEGRAM_ID"]
    setup.save({"clear": ["TELEGRAM_BOT_TOKEN"]})
    assert setup.read_env()["TELEGRAM_BOT_TOKEN"] == ""


def test_key_tests_never_echo_the_value(monkeypatch):
    def failing(value, env):
        raise ValueError(f"request to https://api.example.com/bot{value}/getMe failed")

    monkeypatch.setitem(setup.TESTS, "telegram", failing)
    ok, message = setup.run_test("TELEGRAM_BOT_TOKEN", "123:secret", {})
    assert not ok and "123:secret" not in message
    assert setup.run_test("FB_PAGE_ID", "1", {})[0] is False
    assert setup.run_test("TELEGRAM_BOT_TOKEN", "", {})[0] is False


def test_timezone_check():
    assert setup.run_test("BRIEFING_TIMEZONE", "Africa/Nairobi", {})[0]
    assert not setup.run_test("BRIEFING_TIMEZONE", "Mars/Olympus", {})[0]


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def test_server_is_local_and_needs_the_token(files):
    server, url, done = setup.serve(open_browser=False)
    try:
        assert server.server_address[0] == "127.0.0.1"
        origin = url.split("/", 3)[:3]
        root = "/".join(origin)
        assert _get(root + "/api/state")[0] == 403
        assert _get(root + "/wrong-token/")[0] == 403
        status, page = _get(url)
        assert status == 200 and b"Chronos setup" in page
        assert json.loads(_get(url + "api/state")[1])["agents"]
        status, logo = _get(url + "brand/chronos-icon.png")
        assert status == 200 and logo.startswith(b"\x89PNG")
        assert _get(url + "brand/../../.env")[0] == 404  # only the listed brand files
        assert _get(url + "brand/banner.jpg")[0] == 404
        assert _post(url + "api/save", {"env": {"OWNER_TELEGRAM_ID": "777"}})["saved"] == ["OWNER_TELEGRAM_ID"]
        assert setup.read_env()["OWNER_TELEGRAM_ID"] == "777"
        _post(url + "api/finish", {})
        assert not done.is_set()  # the bot token is still missing: the page stays up
        _post(url + "api/finish", {"env": {"TELEGRAM_BOT_TOKEN": "1:x"}})
        assert done.is_set()
    finally:
        server.shutdown()


def test_page_has_no_emoji():
    page = setup.PAGE.read_text(encoding="utf-8")
    assert not [c for c in page if ord(c) >= 0x1F000 or 0x2600 <= ord(c) <= 0x27BF]


async def test_commands_of_a_switched_off_agent_say_so(files):
    from orchestrator.telegram_orchestrator import for_agent

    setup.set_disabled_agents(["markets"])
    handler = AsyncMock(return_value="ran")
    update = MagicMock()
    update.message.reply_text = AsyncMock()
    await for_agent("markets", handler)(update, MagicMock())
    handler.assert_not_called()
    assert "switched off" in update.message.reply_text.call_args.args[0]
    assert await for_agent("jobs", handler)(update, MagicMock()) == "ran"


def test_first_run_without_a_terminal_explains(files, monkeypatch, capsys):
    from orchestrator import telegram_orchestrator as bot

    def must_not_run(*args, **kwargs):
        raise AssertionError("the setup page must not start without a terminal")

    monkeypatch.setattr(setup, "run", must_not_run)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # not a terminal
    monkeypatch.setattr(bot, "TELEGRAM_BOT_TOKEN", None)
    bot.main()
    assert "python -m core.setup" in capsys.readouterr().out


def test_switching_an_agent_off_and_on_keeps_its_keys(files):
    env, _ = files
    env.write_text("JOOBLE_API_KEY=jooble-key\nGITHUB_PAT=gh-token\n", encoding="utf-8")
    before = env.read_bytes()
    setup.save({"disabled": ["jobs"]})
    setup.save({"disabled": []})
    assert env.read_bytes() == before  # the switch only touches the profile
    keys = {k["name"]: k for s in setup.state()["sections"] for k in s["keys"]}
    assert keys["JOOBLE_API_KEY"]["set"] and keys["GITHUB_PAT"]["set"]  # shown as Saved again


def test_numbered_gemini_keys_count_as_saved(files):
    env, _ = files
    env.write_text("".join(f"GEMINI_API_KEY_{i}=g{i}\n" for i in range(1, 6)), encoding="utf-8")
    state = setup.state()
    gemini = next(k for s in state["sections"] for k in s["keys"] if k["name"] == "GEMINI_API_KEY")
    assert gemini["set"] and gemini["locked"]  # Chronos reads the numbered keys first
    assert gemini["saved_as"] == [f"GEMINI_API_KEY_{i}" for i in range(1, 6)]
    assert not any(f"g{i}" in json.dumps(state) for i in range(1, 6))  # names only, never values


def test_the_old_balance_name_counts_and_can_be_replaced(files):
    env, _ = files
    env.write_text("FOREX_ACCOUNT_BALANCE=2500\n", encoding="utf-8")
    balance = next(k for s in setup.state()["sections"] for k in s["keys"] if k["name"] == "MARKETS_ACCOUNT_BALANCE")
    assert balance["set"] and not balance["locked"] and balance["value"] == "2500"


def test_test_button_checks_the_saved_key_chronos_uses(monkeypatch):
    seen = []
    monkeypatch.setitem(setup.TESTS, "gemini", lambda value, env: seen.append(value) or "ok")
    env = {"GEMINI_API_KEY": "plain", "GEMINI_API_KEY_1": "numbered"}
    assert setup.run_test("GEMINI_API_KEY", "", env) == (True, "ok")
    assert seen == ["numbered"]  # the one the AI gateway would actually use


def test_page_colours_come_only_from_the_theme_tokens():
    import re

    page = setup.PAGE.read_text(encoding="utf-8")
    style = page[page.index("<style>"):page.index("</style>")]
    tokens = style[style.index(":root {"):style.index("}", style.index(":root {")) + 1]
    rest = style.replace(tokens, "")
    assert "--accent: #D4A64A" in tokens  # brass
    assert not re.findall(r"#[0-9A-Fa-f]{3,8}\b|rgba?\(", rest), "use a token, not a colour"
    assert "data-theme" not in page  # one theme, no switcher


def test_saved_secrets_render_as_filled_not_as_an_empty_box():
    page = setup.PAGE.read_text(encoding="utf-8")
    assert "saved-value" in page and "replaceKey(" in page and "Saved in .env" in page



# --- the profile editor ------------------------------------------------------------------------


def _editable():
    state = setup.profile_state()
    return {k: state[k] for k in setup.EDITABLE_PROFILE}


def test_profile_edits_are_saved_and_other_sections_kept(files):
    import tomllib

    _, profile = files
    setup.set_disabled_agents(["social"])  # creates the profile; a section the editor doesn't own
    data = _editable()
    data["owner"]["name"] = "Jane Doe"
    data["career"]["skills"].append('Quotes "and" back\\slash, ünïcode')
    data["career"]["experience"].insert(0, {"role": "Engineer", "company": "Acme", "duration": "2026", "highlights": ["Shipped it"]})
    data["chat"]["personas"]["Coach"] = "Line one\nline two"
    setup.save_profile(data)

    saved = tomllib.loads(profile.read_text())
    assert saved["owner"]["name"] == "Jane Doe"
    assert saved["career"]["skills"][-1] == 'Quotes "and" back\\slash, ünïcode'
    assert saved["career"]["experience"][0]["company"] == "Acme"
    assert saved["chat"]["personas"]["Coach"] == "Line one\nline two"
    assert saved["agents"]["disabled"] == ["social"]  # untouched
    assert stat.S_IMODE(os.stat(profile).st_mode) == 0o600
    backup = profile.with_name("profile.toml.bak")
    assert backup.exists() and stat.S_IMODE(os.stat(backup).st_mode) == 0o600
    from core.profile import load_profile

    assert load_profile().owner.name == "Jane Doe"  # read back without a restart


@pytest.mark.parametrize("change, message", [
    (lambda d: d["owner"].update(name="  "), "owner > name"),
    (lambda d: d["career"]["experience"].append({"role": "Engineer", "company": ""}), "experience > 1 > company"),
    (lambda d: d["career"]["education"].append({"degree": "BSc", "institution": " "}), "education > 1 > institution"),
    (lambda d: d["career"].update(skills="not a list"), "career > skills"),
])
def test_invalid_profiles_are_refused_and_nothing_is_written(files, change, message):
    _, profile = files
    setup.set_disabled_agents([])
    before = profile.read_bytes()
    data = _editable()
    change(data)
    with pytest.raises(ValueError, match=message):
        setup.save_profile(data)
    assert profile.read_bytes() == before


def test_saving_the_profile_makes_the_next_cv_rebuild(files):
    setup.JOBS_PROFILE_CACHE.write_text("{}")
    result = setup.save_profile(_editable())
    assert result["cv_profile_refreshed"] and not setup.JOBS_PROFILE_CACHE.exists()


async def test_after_a_save_the_next_cv_still_uses_live_github_and_linkedin(files, monkeypatch, tmp_path):
    """The editor only changes the starting profile; GitHub and LinkedIn are still read every time."""
    from agents.job_seeking import profile_synthesizer as ps

    data = _editable()
    data["owner"]["name"] = "Jane Doe"
    data["career"]["skills"] = ["Python"]
    setup.save_profile(data)

    calls = []

    class FakeGithub:
        def fetch_user_data(self):
            calls.append("github")
            return {"repos": [{"name": "new-repo", "language": "Rust"}]}

    class FakeLinkedin:
        async def scrape_profile(self):
            calls.append("linkedin")
            return {"headline": "Senior Engineer at NewCo"}

    class FakeResume:
        def extract_text(self):
            return ""

    sent = {}

    def fake_render(name, **parts):
        sent.update(parts)
        return "prompt"

    monkeypatch.setattr(ps, "GithubFetcher", FakeGithub)
    monkeypatch.setattr(ps, "LinkedinScraper", FakeLinkedin)
    monkeypatch.setattr(ps, "ResumeParser", FakeResume)
    monkeypatch.setattr(ps, "render", fake_render)
    monkeypatch.setattr(ps, "generate_json_with_failover", lambda **kw: json.loads(sent["base_profile"]))
    synth = ps.ProfileSynthesizer()
    synth.cache_file = str(tmp_path / "cache.json")

    profile = await synth.get_base_profile()
    assert calls == ["github", "linkedin"]  # both live sources were read
    assert "new-repo" in sent["github"] and "NewCo" in sent["linkedin"]
    assert json.loads(sent["base_profile"])["name"] == "Jane Doe"  # the edited profile is the starting point
    assert profile["name"] == "Jane Doe"


def test_profile_api(files):
    server, url, _ = setup.serve(open_browser=False)
    try:
        status, body = _get(url + "api/profile")
        assert status == 200 and json.loads(body)["owner"]["name"]
        req = urllib.request.Request(url + "api/profile", data=json.dumps({"owner": {"name": ""}}).encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=5)
        assert err.value.code == 400 and "name" in json.loads(err.value.read())["error"]
    finally:
        server.shutdown()


def test_settings_is_the_same_page():
    import importlib

    assert importlib.import_module("core.settings").run is setup.run


def _browser_installed() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _browser_installed(), reason="Playwright's Chromium isn't installed")
def test_sidebar_ticks_stay_put_while_you_move_around(files):
    """A tick means "this part is set up", so clicking between pages must never add or remove one."""
    import asyncio
    import threading

    from playwright.sync_api import sync_playwright

    env, _ = files
    env.write_text("TELEGRAM_BOT_TOKEN=1:x\nOWNER_TELEGRAM_ID=1\nGEMINI_API_KEY=x\n", encoding="utf-8")
    server, url, _ = setup.serve(open_browser=False)
    result = {}

    def drive():  # sync Playwright can't run inside pytest-asyncio's event loop thread
        try:
            _drive()
        except Exception as e:  # hand it to the test thread
            result["error"] = e

    def _drive():
        asyncio.set_event_loop(asyncio.new_event_loop())
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.goto(url)
            page.wait_for_selector("#steps li")
            ticks = "() => [...document.querySelectorAll('#steps li.done .label')].map(x => x.textContent)"
            seen = []
            for title in ["Telegram bot", "Agents", "Your profile", "Review", "Overview", "Agents"]:
                page.get_by_role("button", name=title, exact=True).click()
                seen.append(page.evaluate(ticks))
            result["seen"] = seen
            browser.close()

    try:
        t = threading.Thread(target=drive)
        t.start()
        t.join(60)
    finally:
        server.shutdown()
    if "error" in result:
        raise result["error"]
    seen = result["seen"]
    assert all(s == seen[0] for s in seen), seen  # identical on every page
    assert "Telegram bot" in seen[0] and "AI provider" in seen[0] and "Agents" in seen[0]
    assert "Your profile" not in seen[0]  # still the example profile: not set up yet



# --- the Data page: login sessions and chat memory -------------------------------------------------

X_EXPORT = json.dumps([{"name": "auth_token", "value": "secret-cookie-value", "domain": ".x.com"}])


def test_uploaded_cookies_are_saved_privately_and_never_shown(files):
    from core import secrets

    assert setup.data_state()["sessions"]["x_cookies"]["saved"] is False
    assert setup.save_session("x_cookies", X_EXPORT) == {"ok": True, "cookies": 1}
    path = secrets.path("x_cookies")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and "auth_token" in path.read_text()
    state = setup.data_state()
    assert state["sessions"]["x_cookies"]["saved"] and state["sessions"]["x_cookies"]["updated"]
    assert "secret-cookie-value" not in json.dumps(state)


@pytest.mark.parametrize("content, message", [
    ("not json", "isn't JSON"),
    ("[]", "No cookies"),
    ('{"cookies": [{"name": "a"}]}', "name and a value"),
    (json.dumps([{"name": "a", "value": "b", "domain": ".example.com"}]), "aren't for x.com"),
])
def test_bad_cookie_files_are_refused(files, content, message):
    from core import secrets

    with pytest.raises(ValueError, match=message):
        setup.save_session("x_cookies", content)
    assert not secrets.path("x_cookies").exists()


def test_data_api_upload_remove_and_clear_chat(files):
    from core import chat_memory, secrets

    chat_memory.add("1", "user", "hello", keep=10)
    server, url, _ = setup.serve(open_browser=False)
    try:
        cookies = json.dumps({"cookies": [{"name": "li_at", "value": "v", "domain": ".linkedin.com"}]})
        assert _post(url + "api/session", {"name": "linkedin_cookies", "content": cookies})["cookies"] == 1
        state = json.loads(_get(url + "api/data")[1])
        assert state["sessions"]["linkedin_cookies"]["saved"] and state["chat_messages"] == 1
        assert _post(url + "api/session-remove", {"name": "linkedin_cookies"})["ok"]
        assert not secrets.path("linkedin_cookies").exists()
        assert _post(url + "api/session-remove", {"name": "../../.env"})["ok"] is False  # only the known files
        assert _post(url + "api/chat-clear", {})["removed"] == 1 and chat_memory.count() == 0
    finally:
        server.shutdown()
