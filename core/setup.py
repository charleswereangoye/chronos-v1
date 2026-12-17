"""First-run setup: a page in your browser that asks for everything Chronos needs.

    python -m core.setup

It also opens by itself when the bot starts without a Telegram token. The page walks
through the Telegram bot, an AI provider, which agents to use, and each agent's keys,
with "how to get this" steps and a Test button for each key. Saving writes `.env`
(readable only by you) and the `[agents] disabled` list in config/profile.toml, keeping
every other line and comment.

Safe by design: the server listens on 127.0.0.1 only, every request needs the one-time
token in the page's address, saved secrets are never sent back to the page (only
"set"), and nothing is logged. No extra packages: Python's own web server.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
import threading
import webbrowser
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
PAGE = Path(__file__).resolve().parent / "setup_page.html"
BRAND = {name: ROOT / "assets" / "brand" / name for name in ("chronos-icon.png", "favicon-32.png")}  # the only files served


@dataclass
class Key:
    name: str
    label: str
    secret: bool = True
    required: bool = False  # Chronos can't start without it
    how: list[str] = field(default_factory=list)  # steps, in order
    link: str = ""
    test: str = ""  # name of a test in TESTS
    placeholder: str = ""
    # Other names Chronos also reads this setting from. `also_first`: those names win over
    # this one, so a value typed here would be ignored while any of them is set.
    also: tuple[str, ...] = ()
    also_first: bool = False

    def saved_names(self, env: dict[str, str]) -> list[str]:
        """The names this setting is saved under, in the order Chronos reads them."""
        order = [*self.also, self.name] if self.also_first else [self.name, *self.also]
        return [n for n in order if env.get(n, "").strip()]


@dataclass
class Section:
    id: str
    title: str
    agent: str | None  # the agent these keys belong to (None: Chronos itself)
    about: str
    keys: list[Key]


SECTIONS: list[Section] = [
    Section("telegram", "Telegram bot", None, "Chronos is controlled from a Telegram bot that answers only you.", [
        Key("TELEGRAM_BOT_TOKEN", "Bot token", required=True, test="telegram", link="https://t.me/BotFather",
            how=["Open @BotFather in Telegram and send /newbot.", "Choose a name and a username ending in 'bot'.",
                 "Copy the token it gives you (it looks like 123456:ABC…)."]),
        Key("OWNER_TELEGRAM_ID", "Your Telegram user ID", secret=False, required=True, link="https://t.me/userinfobot",
            placeholder="e.g. 123456789",
            how=["Open @userinfobot in Telegram and send any message.", "Copy the number it shows as your Id.",
                 "The bot ignores everyone except this ID."]),
    ]),
    Section("ai", "AI provider", None, "One key is enough. Gemini is the default and has a free tier.", [
        Key("GEMINI_API_KEY", "Google Gemini API key", test="gemini",
            also=tuple(f"GEMINI_API_KEY_{i}" for i in range(1, 6)), also_first=True, link="https://aistudio.google.com/apikey",
            how=["Open Google AI Studio and sign in.", "Click 'Create API key'.", "Copy the key."]),
        Key("GROQ_API_KEY", "Groq API key (fallback)", link="https://console.groq.com/keys",
            how=["Sign in to the Groq console.", "Create an API key and copy it."]),
    ]),
    Section("markets", "Markets agent", "markets", "Spot prices for gold, forex and crypto. Without a key, Yahoo Finance is used (gold there is futures).", [
        Key("TWELVEDATA_API_KEY", "Twelve Data API key", test="twelvedata", link="https://twelvedata.com/pricing",
            how=["Sign up for the free Basic plan.", "Open your dashboard → API keys.", "Copy the key."]),
        Key("MARKETS_ACCOUNT_BALANCE", "Account size for position sizing", secret=False, placeholder="e.g. 10000",
            also=("FOREX_ACCOUNT_BALANCE",),
            how=["The balance used to size positions at 1% risk, in your account currency."]),
    ]),
    Section("briefing", "Daily Briefing agent", "daily_updates", "Reads your inbox and calendar, read-only: it never sends email or changes your calendar.", [
        Key("IMAP_USER", "Email address", secret=False, placeholder="you@example.com",
            how=["The address of the inbox to read."]),
        Key("IMAP_PASSWORD", "App password", test="imap", link="https://myaccount.google.com/apppasswords",
            how=["Google Account → Security → turn on 2-Step Verification.", "Open App passwords, create one named 'Chronos'.",
                 "Copy the 16 characters (spaces are fine). Never use your normal password."]),
        Key("CALENDAR_ICS_URL", "Secret calendar link (iCal)", test="calendar", link="https://calendar.google.com/calendar/r/settings",
            how=["Google Calendar on the web → Settings.", "Click your calendar on the left → Integrate calendar.",
                 "Copy 'Secret address in iCal format'. Treat it like a password."]),
        Key("BRIEFING_TIMEZONE", "Your time zone", secret=False, test="timezone", placeholder="e.g. Africa/Nairobi",
            how=["A time zone name like Africa/Nairobi or Europe/London: it decides what 'today' means."]),
        Key("REMINDER_MINUTES", "Reminder before events (minutes)", secret=False, placeholder="e.g. 15 (empty: off)",
            how=["Optional: a Telegram reminder this many minutes before each event."]),
    ]),
    Section("jobs", "Job Seeking agent", "jobs", "Job matches from many boards, plus your LinkedIn, Indeed and Glassdoor alert emails (set up email above).", [
        Key("JOOBLE_API_KEY", "Jooble API key", link="https://jooble.org/api/about",
            how=["Request a free key on the Jooble API page; it arrives by email.", "Paste it here."]),
        Key("GITHUB_PAT", "GitHub token", link="https://github.com/settings/tokens?type=beta",
            how=["GitHub → Settings → Developer settings → Fine-grained tokens.", "Read-only access to your public repositories is enough."]),
    ]),
    Section("social", "Social agent", "social", "Publishes to Facebook and Instagram after you approve each post.", [
        Key("META_PAGE_ACCESS_TOKEN", "Meta page access token", link="https://developers.facebook.com/tools/explorer/",
            how=["Meta for Developers → Graph API Explorer.", "Choose your app and Page, add pages_manage_posts and instagram_content_publish.",
                 "Generate a long-lived Page access token and copy it."]),
        Key("FB_PAGE_ID", "Facebook Page ID", secret=False, how=["Your Page → About → Page transparency shows the Page ID."]),
        Key("IG_USER_ID", "Instagram business account ID", secret=False,
            how=["In the Graph API Explorer, query /me/accounts?fields=instagram_business_account."]),
        Key("DRY_RUN", "Test mode (true: nothing is published)", secret=False, placeholder="true or false",
            how=["Set true while you try things out."]),
    ]),
]


def all_keys() -> dict[str, Key]:
    return {k.name: k for s in SECTIONS for k in s.keys}


# --- .env ---------------------------------------------------------------------------------------

LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def read_env(path: Path | None = None) -> dict[str, str]:
    path = path or ENV_PATH  # looked up at call time, so tests can point it at a temporary file
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = LINE.match(line)
        if m and not line.lstrip().startswith("#"):
            out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def _quote(value: str) -> str:
    return f'"{value}"' if re.search(r"[\s#'\"]", value) else value


def write_env(updates: dict[str, str], path: Path | None = None) -> None:
    """Set or replace keys, keeping every other line and comment. Empty value: the line is
    kept but emptied. The file ends up readable only by its owner."""
    path = path or ENV_PATH
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if not lines and (ROOT / ".env.example").exists():
        lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        lines = [f"{m.group(1)}=" if (m := LINE.match(line)) and not line.lstrip().startswith("#") else line for line in lines]
    done = set()
    for i, line in enumerate(lines):
        m = LINE.match(line)
        if m and not line.lstrip().startswith("#") and m.group(1) in updates:
            lines[i] = f"{m.group(1)}={_quote(updates[m.group(1)])}"
            done.add(m.group(1))
    extra = [f"{k}={_quote(v)}" for k, v in updates.items() if k not in done]
    if extra:
        lines += ["", "# Added by Chronos Settings"] + extra
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# --- the profile's agent switches ---------------------------------------------------------------

def set_disabled_agents(disabled: list[str]) -> Path:
    """Write `[agents] disabled = [...]` in the profile, creating it from the example if needed."""
    from core.profile import EXAMPLE_PATH, load_profile, profile_path

    path = profile_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(EXAMPLE_PATH, path)
        os.chmod(path, 0o600)
    text = path.read_text(encoding="utf-8")
    value = "disabled = [" + ", ".join(json.dumps(n) for n in sorted(set(disabled))) + "]"
    section = re.search(r"(?ms)^\[agents\]\s*$(.*?)(?=^\[|\Z)", text)
    if section and re.search(r"(?m)^disabled\s*=.*$", section.group(1)):
        body = re.sub(r"(?m)^disabled\s*=.*$", value, section.group(1), count=1)
        text = text[: section.start(1)] + body + text[section.end(1):]
    elif section:
        text = text[: section.end(1)].rstrip("\n") + "\n" + value + "\n" + text[section.end(1):]
    else:
        text = text.rstrip("\n") + "\n\n[agents]\n" + value + "\n"
    path.write_text(text, encoding="utf-8")
    load_profile.cache_clear()
    return path



# --- the profile (config/profile.toml): who Chronos works for ----------------------------------

# The jobs agent keeps its merged profile (this file + live GitHub + live LinkedIn) for a few
# hours. Deleting it after an edit makes the next CV merge everything again straight away.
JOBS_PROFILE_CACHE = ROOT / "agents" / "job_seeking" / "state" / "base_profile_cache.json"
EDITABLE_PROFILE = ("owner", "links", "career", "chat")  # the page edits these; the rest is kept
PROFILE_REQUIRED = {"experience": ("role", "company"), "projects": ("name",), "education": ("degree", "institution")}
PROFILE_HEADER = (
    "# Chronos profile: who Chronos works for. Edited with Chronos Settings\n"
    "# (uv run python -m core.settings); you can also edit it by hand. The previous\n"
    "# version is kept next to it as profile.toml.bak.\n"
)


def profile_state() -> dict:
    """The profile for the page. Not secret (it's the user's own details, shown only locally)."""
    from core.profile import load_profile

    profile = load_profile()
    return {**profile.model_dump(include=set(EDITABLE_PROFILE)), "is_example": profile.is_example}


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key, ensure_ascii=False)


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)  # JSON string escapes are valid TOML
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"can't write {type(value).__name__} to TOML")


def _is_table_list(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(i, dict) for i in value)


def _toml_table(name: str, table: dict, out: list[str]) -> None:
    """Write one table: plain values first, then sub-tables and arrays of tables."""
    plain = {k: v for k, v in table.items() if not isinstance(v, dict) and not _is_table_list(v)}
    nested = {k: v for k, v in table.items() if k not in plain}
    if plain or not nested:
        out.append(f"\n[{name}]")
        out += [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in plain.items()]
    for k, v in nested.items():
        child = f"{name}.{_toml_key(k)}"
        if isinstance(v, dict):
            _toml_table(child, v, out)
        else:
            for item in v:
                out.append(f"\n[[{child}]]")
                out += [f"{_toml_key(ik)} = {_toml_value(iv)}" for ik, iv in item.items()]


def to_toml(data: dict) -> str:
    out: list[str] = [PROFILE_HEADER.rstrip("\n")]
    order = [k for k in ("owner", "links", "career", "chat", "sources", "agents") if k in data]
    for key in order + [k for k in data if k not in order]:
        _toml_table(_toml_key(key), data[key], out)
    return "\n".join(out) + "\n"


def save_profile(edited: dict) -> dict:
    """Validate the page's sections, keep every other section as it is, back up, write.

    Raises ValueError with a readable message if the data doesn't fit the profile."""
    import tomllib

    from pydantic import ValidationError

    from core.profile import EXAMPLE_PATH, Profile, load_profile, profile_path

    path = profile_path()
    source = path if path.exists() else EXAMPLE_PATH
    data = tomllib.loads(source.read_text(encoding="utf-8"))
    for section in EDITABLE_PROFILE:
        if section in edited:
            data[section] = edited[section]
    try:
        clean = Profile(**data).model_dump(include=set(EDITABLE_PROFILE))
    except ValidationError as e:
        first = e.errors()[0]
        where = " > ".join(str(p) for p in first["loc"])
        raise ValueError(f"{where}: {first['msg']}") from None
    if not clean["owner"]["name"].strip():
        raise ValueError("owner > name: your name is needed for CVs and cover letters")
    for section, fields in PROFILE_REQUIRED.items():  # present isn't enough: a CV can't print "Engineer at "
        for i, item in enumerate(clean["career"][section]):
            for field_name in fields:
                if not str(item.get(field_name, "")).strip():
                    raise ValueError(f"career > {section} > {i} > {field_name}: Field required")
    data.update(clean)  # normalised (types checked, defaults filled); other sections untouched

    text = to_toml(data)
    Profile(**tomllib.loads(text))  # what we write must read back as a valid profile
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        shutil.copyfile(path, backup)
        os.chmod(backup, 0o600)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    load_profile.cache_clear()
    return {"ok": True, "cv_profile_refreshed": refresh_cv_profile()}


def refresh_cv_profile() -> bool:
    """Make the next CV merge the profile with live GitHub and LinkedIn again, now."""
    try:
        JOBS_PROFILE_CACHE.unlink()
        return True
    except FileNotFoundError:
        return False


# --- login sessions and chat memory (the Data page) -------------------------------------------

SESSIONS = {  # login-cookie files the page can upload; contents never go back to the page
    "x_cookies": {"label": "X (Twitter) login", "site": "x.com", "agent": "social"},
    "linkedin_cookies": {"label": "LinkedIn login", "site": "linkedin.com", "agent": "jobs"},
}


def data_state() -> dict:
    """What the Data page shows: whether each session file exists (and when it was saved), and
    how many chat messages are remembered. Never any cookie or message contents."""
    from datetime import UTC, datetime

    from core import chat_memory, secrets

    sessions = {}
    for name, info in SESSIONS.items():
        path = secrets.path(name)
        saved = path.exists()
        sessions[name] = {**info, "saved": saved,
                          "updated": datetime.fromtimestamp(path.stat().st_mtime, UTC).strftime("%d %b %Y") if saved else ""}
    return {"sessions": sessions, "chat_messages": chat_memory.count()}


def save_session(name: str, content: str) -> dict:
    """Check an uploaded cookie export is a usable list of cookies, then save it privately."""
    from core import secrets

    if name not in SESSIONS:
        raise ValueError("unknown login")
    try:
        data = json.loads(content)
    except ValueError:
        raise ValueError("That file isn't JSON. Export the cookies as JSON and try again.") from None
    cookies = data.get("cookies") if isinstance(data, dict) else data
    if not isinstance(cookies, list) or not cookies:
        raise ValueError("No cookies found. The file should be a list of cookies (or {\"cookies\": [...]}).")
    if not all(isinstance(c, dict) and isinstance(c.get("name"), str) and isinstance(c.get("value"), str) for c in cookies):
        raise ValueError("Each cookie needs a name and a value. Export them as JSON from your browser.")
    site = SESSIONS[name]["site"]
    if not any(site in str(c.get("domain", site)) for c in cookies):
        raise ValueError(f"These cookies aren't for {site}. Export them while you're on {site}.")
    secrets.write(name, content.encode("utf-8"))
    return {"ok": True, "cookies": len(cookies)}

# --- tests for keys ---------------------------------------------------------------------------------

def _test_telegram(value: str, env: dict[str, str]) -> str:
    import httpx

    r = httpx.get(f"https://api.telegram.org/bot{value}/getMe", timeout=15).json()
    if not r.get("ok"):
        raise ValueError("Telegram refused this token.")
    return f"Connected to @{r['result']['username']}"


def _test_gemini(value: str, env: dict[str, str]) -> str:
    import httpx

    r = httpx.get("https://generativelanguage.googleapis.com/v1beta/models", params={"key": value, "pageSize": 1}, timeout=15)
    if r.status_code != 200:
        raise ValueError(f"Google answered HTTP {r.status_code}: check the key.")
    return "The key works"


def _test_twelvedata(value: str, env: dict[str, str]) -> str:
    import httpx

    r = httpx.get("https://api.twelvedata.com/price", params={"symbol": "XAU/USD", "apikey": value}, timeout=15).json()
    if "price" not in r:
        raise ValueError(str(r.get("message", "Twelve Data refused the key"))[:160])
    return f"Spot gold now: {float(r['price']):.2f}"


def _test_imap(value: str, env: dict[str, str]) -> str:
    from agents.daily_updates import inbox

    user = env.get("IMAP_USER", "").strip()
    if not user:
        raise ValueError("Fill in the email address first.")
    host = (env.get("IMAP_HOST") or "imap.gmail.com").strip()
    password = value.replace(" ", "") if host.endswith("gmail.com") else value
    settings = inbox.InboxSettings(host, int(env.get("IMAP_PORT") or 993), user, password)
    inbox.fetch_recent(hours=1, limit=1, settings=settings)
    return f"Signed in to {user} (read-only)"


def _test_calendar(value: str, env: dict[str, str]) -> str:
    from agents.daily_updates import calendar_feed

    data = calendar_feed.fetch_ics(value)
    return f"Calendar read ({len(data) // 1024} KB)"


def _test_timezone(value: str, env: dict[str, str]) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return f"It's {datetime.now(ZoneInfo(value)).strftime('%H:%M')} there now"


TESTS: dict[str, Callable[[str, dict[str, str]], str]] = {
    "telegram": _test_telegram, "gemini": _test_gemini, "twelvedata": _test_twelvedata,
    "imap": _test_imap, "calendar": _test_calendar, "timezone": _test_timezone,
}


def run_test(name: str, value: str, env: dict[str, str]) -> tuple[bool, str]:
    key = all_keys().get(name)
    if key is None or not key.test:
        return False, "No test for this setting."
    saved = key.saved_names(env)
    value = value or (env[saved[0]] if saved else "")  # no value typed: test the one Chronos uses
    if not value.strip():
        return False, "Enter a value first."
    try:
        return True, TESTS[key.test](value.strip(), env)
    except Exception as e:  # report, never echo the value
        msg = str(e).replace(value, "•••") if value else str(e)
        return False, msg[:200] or type(e).__name__


# --- what the page sees -------------------------------------------------------------------------------

def state() -> dict:
    """Agents and settings for the page. Secret values are never included, only whether they're set."""
    from core import registry
    from core.profile import load_profile

    env = read_env()
    disabled = set(load_profile().agents.disabled)
    agents = [{"name": m.name, "label": m.label, "description": m.description, "enabled": m.name not in disabled,
               "status": m.status} for m in registry.all_agents()]
    sections = []
    for s in SECTIONS:
        keys = []
        for k in s.keys:
            item = asdict(k)
            names = k.saved_names(env)
            current = env[names[0]] if names else ""
            item["set"] = bool(names)
            item["saved_as"] = names  # names only, never values
            item["locked"] = bool(k.also_first and names and k.name not in names)  # typing here would be ignored
            item["value"] = "" if k.secret else current
            keys.append(item)
        sections.append({"id": s.id, "title": s.title, "agent": s.agent, "about": s.about, "keys": keys})
    return {"agents": agents, "sections": sections, "env_exists": ENV_PATH.exists()}


def save(payload: dict) -> dict:
    known = all_keys()
    updates = {k: str(v).strip() for k, v in (payload.get("env") or {}).items() if k in known and v is not None and str(v).strip() != ""}
    clear = [k for k in payload.get("clear") or [] if k in known]
    updates.update({k: "" for k in clear})
    if updates:
        write_env(updates)
    if "disabled" in payload:
        from core import registry

        names = {m.name for m in registry.all_agents()}
        set_disabled_agents([n for n in payload["disabled"] if n in names])
    env = read_env()
    missing = [k.name for k in known.values() if k.required and not k.saved_names(env)]
    return {"ok": True, "saved": sorted(updates), "missing_required": missing}


# --- the server -------------------------------------------------------------------------------------------

def make_handler(token: str, done: threading.Event):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # never log requests (they carry keys)
            pass

        def _authorized(self) -> bool:
            return urlparse(self.path).path.startswith(f"/{token}/") or urlparse(self.path).path == f"/{token}"

        def _send(self, code: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._authorized():
                return self._send(403, b'{"error": "forbidden"}')
            route = urlparse(self.path).path[len(token) + 1:]
            if route in ("", "/"):
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if route == "/api/state":
                return self._send(200, json.dumps(state()).encode())
            if route == "/api/profile":
                return self._send(200, json.dumps(profile_state()).encode())
            if route == "/api/data":
                return self._send(200, json.dumps(data_state()).encode())
            if route.startswith("/brand/") and route[len("/brand/"):] in BRAND:
                return self._send(200, BRAND[route[len("/brand/"):]].read_bytes(), "image/png")
            return self._send(404, b'{"error": "not found"}')

        def do_POST(self):
            if not self._authorized():
                return self._send(403, b'{"error": "forbidden"}')
            route = urlparse(self.path).path[len(token) + 1:]
            length = min(int(self.headers.get("Content-Length") or 0), 256_000)
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._send(400, b'{"error": "bad json"}')
            if route == "/api/save":
                return self._send(200, json.dumps(save(payload)).encode())
            if route == "/api/test":
                ok, message = run_test(str(payload.get("name", "")), str(payload.get("value", "")), {**read_env(), **(payload.get("env") or {})})
                return self._send(200, json.dumps({"ok": ok, "message": message}).encode())
            if route == "/api/profile":
                try:
                    return self._send(200, json.dumps(save_profile(payload)).encode())
                except ValueError as e:
                    return self._send(400, json.dumps({"ok": False, "error": str(e)}).encode())
            if route == "/api/session":
                try:
                    return self._send(200, json.dumps(save_session(str(payload.get("name")), str(payload.get("content", "")))).encode())
                except ValueError as e:
                    return self._send(400, json.dumps({"ok": False, "error": str(e)}).encode())
            if route == "/api/session-remove":
                from core import secrets

                name = str(payload.get("name"))
                return self._send(200, json.dumps({"ok": name in SESSIONS and secrets.remove(name)}).encode())
            if route == "/api/chat-clear":
                from core import chat_memory

                return self._send(200, json.dumps({"ok": True, "removed": chat_memory.clear()}).encode())
            if route == "/api/refresh-cv":
                return self._send(200, json.dumps({"ok": True, "refreshed": refresh_cv_profile()}).encode())
            if route == "/api/finish":
                result = save(payload) if payload else save({})
                if not result["missing_required"]:  # keep the page working until the bot can start
                    done.set()
                return self._send(200, json.dumps(result).encode())
            return self._send(404, b'{"error": "not found"}')

    return Handler


def serve(open_browser: bool = True, port: int = 0) -> tuple[ThreadingHTTPServer, str, threading.Event]:
    token = secrets.token_urlsafe(24)
    done = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(token, done))
    url = f"http://127.0.0.1:{server.server_address[1]}/{token}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    return server, url, done


def run(wait: bool = True, open_browser: bool = True) -> None:
    from core import secrets

    secrets.migrate_legacy()
    server, url, done = serve(open_browser=open_browser)
    opening = "Chronos Settings is open in your browser. If it didn't open, go to:" if open_browser else "Open Chronos Settings:"
    print(opening + "\n\n    " + url + "\n")
    print("This link works only on this computer. Close it from the page's last step (or press Ctrl+C here) when you're done.")
    if wait:
        try:
            done.wait()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
        print("Setup saved. Start Chronos with: uv run python orchestrator/telegram_orchestrator.py")


if __name__ == "__main__":
    run(open_browser="--no-browser" not in sys.argv)
