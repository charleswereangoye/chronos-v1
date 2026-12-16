"""Prompts as versioned files (core.prompts) and their test sets (core.evals)."""

import json

import pytest

from core import evals, llm, prompts
from core.db import connect
from core.llm.providers import Completion


@pytest.fixture
def tmp_prompt(tmp_path, monkeypatch):
    """A throwaway agent folder with one prompt file, wired into the loader and the lock."""
    folder = tmp_path / "demo"
    (folder / "prompts").mkdir(parents=True)
    monkeypatch.setattr(prompts, "_agent_dirs", lambda: {"demo": folder})
    monkeypatch.setattr(prompts, "LOCK_FILE", tmp_path / "prompts.lock.json")
    prompts.get.cache_clear()

    def write(body: str, name: str = "greet"):
        (folder / "prompts" / f"{name}.toml").write_text(body, encoding="utf-8")
        prompts.get.cache_clear()
        return folder

    yield write
    prompts.get.cache_clear()


GREET = '''version = 1
system = "Be brief."
template = """
Hello {{ name }}, JSON looks like {"a": 1}.
"""
'''


# --- the real prompt files ----------------------------------------------------------

def test_every_prompt_file_loads():
    found = prompts.all_prompts()
    assert len(found) >= 19
    assert all(p.version >= 1 and p.template.strip() for p in found)


def test_every_prompt_is_locked_at_its_version():
    """Fails when a prompt's text changed without a version bump. Fix: bump it, run python -m core.prompts lock."""
    assert prompts.lock_problems() == []


def test_prompt_files_hold_no_personal_data():
    for p in prompts.all_prompts():
        text = p.template + (p.system or "")
        assert "@gmail" not in text and "+254" not in text, p.id


# --- rendering ----------------------------------------------------------------------

def test_render_fills_placeholders_and_keeps_json_braces(tmp_prompt):
    tmp_prompt(GREET)
    out = prompts.render("demo.greet", name="Ada")
    assert out == 'Hello Ada, JSON looks like {"a": 1}.'
    assert isinstance(out, str) and out.prompt_id == "demo.greet" and out.version == 1 and out.system == "Be brief."


def test_render_refuses_missing_and_unused_values(tmp_prompt):
    tmp_prompt(GREET)
    with pytest.raises(prompts.PromptError, match="missing"):
        prompts.render("demo.greet")
    with pytest.raises(prompts.PromptError, match="not in the template"):
        prompts.render("demo.greet", name="Ada", nmae="typo")


@pytest.mark.parametrize("body, error", [
    ('template = "x"', "version"),
    ('version = 0\ntemplate = "x"', "version"),
    ("version = 1", "template"),
    ('version = 1\ntemplate = "x"\ntemplat = "y"', "unknown keys"),
    ('version = 1\nsystem = "{{ x }}"\ntemplate = "y"', "system"),
])
def test_invalid_prompt_files_are_rejected(tmp_prompt, body, error):
    tmp_prompt(body)
    with pytest.raises(prompts.PromptError, match=error):
        prompts.get("demo.greet")


def test_unknown_prompt_names():
    with pytest.raises(prompts.PromptError):
        prompts.get("nobody.nothing")
    with pytest.raises(prompts.PromptError):
        prompts.get("social")


# --- the version lock ---------------------------------------------------------------

def test_lock_catches_text_change_without_version_bump(tmp_prompt):
    tmp_prompt(GREET)
    assert prompts.write_lock() == []
    assert prompts.lock_problems() == []

    tmp_prompt(GREET.replace("Hello", "Hi"))
    assert "bump it" in prompts.lock_problems()[0]
    assert prompts.write_lock() != []  # refuses to lock the unbumped change

    tmp_prompt(GREET.replace("Hello", "Hi").replace("version = 1", "version = 2"))
    assert "not locked" in prompts.lock_problems()[0]
    assert prompts.write_lock() == [] and prompts.lock_problems() == []
    assert json.loads(prompts.LOCK_FILE.read_text())["demo.greet"]["version"] == 2


def test_lock_catches_new_and_removed_prompts(tmp_prompt):
    folder = tmp_prompt(GREET)
    assert "not in the lock file" in prompts.lock_problems()[0]
    prompts.write_lock()
    (folder / "prompts" / "greet.toml").unlink()
    prompts.get.cache_clear()
    assert "no longer exists" in prompts.lock_problems()[0]


def test_cli_check_fails_on_problems(tmp_prompt, capsys):
    tmp_prompt(GREET)
    assert prompts.main(["check"]) == 1
    assert prompts.main(["lock"]) == 0
    assert prompts.main(["check"]) == 0


# --- the gateway logs which prompt made each call -------------------------------------

class Fake:
    def __init__(self):
        self.reqs = []

    def available(self):
        return True

    def complete(self, req, attempts=3):
        self.reqs.append(req)
        return Completion(text="ok", provider="gemini", model="m")


def test_gateway_logs_prompt_version_and_uses_its_system(tmp_prompt, monkeypatch):
    tmp_prompt(GREET)
    fake = Fake()
    monkeypatch.setattr(llm, "build", lambda name, cfg: fake)

    llm.generate(prompts.render("demo.greet", name="Ada"), task="demo.test")
    llm.generate(prompts.render("demo.greet", name="Bo"), task="demo.test", system="Override.")
    llm.generate("plain text", task="demo.test")

    assert [r.system for r in fake.reqs] == ["Be brief.", "Override.", None]
    assert all(type(r.prompt) is str for r in fake.reqs)
    with connect() as conn:
        rows = [tuple(r) for r in conn.execute("SELECT prompt_id, prompt_version FROM llm_calls ORDER BY id")]
    assert rows == [("demo.greet", 1), ("demo.greet", 1), (None, None)]


# --- test sets ------------------------------------------------------------------------

def test_every_test_set_passes_offline():
    results = [r for s in evals.all_sets() for r in evals.run_offline(s)]
    assert len(results) >= 20
    failed = {f"{r.prompt_id}/{r.case_id}": r.failures for r in results if not r.passed}
    assert failed == {}


# Prompts that need inputs a saved text case can't hold, so they have no test set yet
NO_TEST_SET = {
    "jobs.profile_build": "needs live LinkedIn and GitHub data",
    "chat.voice_note": "needs an audio clip",
    "social.identify_scene": "needs video frames",
}


def test_every_other_prompt_has_a_test_set():
    covered = {s.prompt_id for s in evals.all_sets()}
    missing = {p.id for p in prompts.all_prompts()} - covered - NO_TEST_SET.keys()
    assert missing == set(), "add a test set in agents/<agent>/evals/ (or a reason to NO_TEST_SET)"


@pytest.mark.parametrize("check, answer, ok", [
    ({"type": "json_fields", "expect": {"a": {"b": 1}}}, {"a": {"b": 1, "c": 2}}, True),
    ({"type": "json_fields", "expect": {"a": 1}}, {"a": 2}, False),
    ({"type": "contains", "values": ["Hello"]}, "hello there", True),
    ({"type": "not_contains", "values": ["tapestry"]}, "A rich Tapestry", False),
    ({"type": "max_chars", "value": 3, "field": "t"}, {"t": "abcd"}, False),
    ({"type": "min_chars", "value": 3}, "abcd", True),
    ({"type": "matches", "pattern": r"#\w+"}, "x #tag", True),
    ({"type": "not_matches", "pattern": "https?://"}, "see http://x", False),
    ({"type": "equals", "value": "YES"}, " yes ", True),
    ({"type": "contains", "values": ["x"], "field": "missing"}, {"t": "x"}, False),
])
def test_check_types(check, answer, ok):
    assert (evals.run_check(check, answer, {}) is None) == ok


def test_a_weak_check_is_reported(tmp_prompt, tmp_path):
    tmp_prompt(GREET)
    path = tmp_path / "greet.toml"
    path.write_text('''prompt = "demo.greet"
[[cases]]
id = "weak"
vars = { name = "Ada" }
checks = [{ type = "max_chars", value = 1000 }]
sample_answer = "fine"
bad_answer = "also fine"
''', encoding="utf-8")
    [result] = evals.run_offline(evals.load(path))
    assert not result.passed and "too weak" in result.failures[0]


def test_a_case_with_wrong_vars_fails(tmp_prompt, tmp_path):
    tmp_prompt(GREET)
    path = tmp_path / "greet.toml"
    path.write_text('''prompt = "demo.greet"
[[cases]]
id = "typo"
vars = { nmae = "Ada" }
checks = [{ type = "min_chars", value = 1 }]
sample_answer = "fine"
''', encoding="utf-8")
    [result] = evals.run_offline(evals.load(path))
    assert not result.passed and result.failures[0].startswith("render:")


def test_live_run_uses_the_gateway_and_checks_the_real_answer(tmp_prompt, tmp_path, monkeypatch):
    tmp_prompt(GREET)
    path = tmp_path / "greet.toml"
    path.write_text('''prompt = "demo.greet"
[[cases]]
id = "short"
vars = { name = "Ada" }
checks = [{ type = "max_chars", value = 5 }]
sample_answer = "ok"
''', encoding="utf-8")
    fake = Fake()
    monkeypatch.setattr(llm, "build", lambda name, cfg: fake)
    [result] = evals.run_live(evals.load(path))
    assert result.passed and result.answer == "ok" and result.model == "gemini/m"
    with connect() as conn:
        assert conn.execute("SELECT task FROM llm_calls").fetchone()[0] == "eval.demo.greet"


def test_tailoring_never_adds_skills_the_candidate_lacks():
    """Found by the live test set: the model added Kubernetes and Go because the job asked for them."""
    from agents.job_seeking.profile_synthesizer import keep_known_skills

    base = {"skills": ["Python", "Docker", "PostgreSQL"]}
    out = keep_known_skills({"name": "A", "skills": ["Python 3", "PostgreSQL", "Kubernetes", "Go"]}, base)
    assert out["skills"] == ["Python 3", "PostgreSQL"] and out["name"] == "A"
