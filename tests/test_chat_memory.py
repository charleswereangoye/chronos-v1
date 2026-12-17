"""The chat assistant's memory lives in the database (core/chat_memory.py)."""

import json

from core import chat_memory


def test_keeps_the_newest_messages_per_user():
    for i in range(7):
        chat_memory.add("1", "user" if i % 2 == 0 else "assistant", f"m{i}", keep=4)
    chat_memory.add("2", "user", "other person", keep=4)
    assert [m["content"] for m in chat_memory.history("1")] == ["m3", "m4", "m5", "m6"]
    assert chat_memory.history("2") == [{"role": "user", "content": "other person"}]


def test_clear_one_user_or_everyone():
    chat_memory.add("1", "user", "a", keep=10)
    chat_memory.add("2", "user", "b", keep=10)
    assert chat_memory.clear("1") == 1 and chat_memory.history("1") == [] and chat_memory.count() == 1
    assert chat_memory.clear() == 1 and chat_memory.count() == 0


def test_the_old_json_file_is_imported_once_then_removed(tmp_path):
    old = tmp_path / "chat_memory.json"
    old.write_text(json.dumps({"1": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
                               "2": [{"role": "system", "content": "skipped"}]}))
    assert chat_memory.import_legacy(old) == 2
    assert not old.exists()
    assert chat_memory.history("1") == [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    assert chat_memory.import_legacy(old) == 0


def test_an_unreadable_old_file_is_left_alone(tmp_path):
    old = tmp_path / "chat_memory.json"
    old.write_text("{not json")
    assert chat_memory.import_legacy(old) == 0 and old.exists() and chat_memory.count() == 0


def test_the_agent_remembers_through_the_database(monkeypatch, tmp_path):
    from agents.general_chat import chat_agent

    monkeypatch.setattr(chat_memory, "LEGACY_FILE", tmp_path / "none.json")  # never the real file
    agent = chat_agent.ChatAgent(memory_size=1)
    agent._add_to_history("9", "user", "q1")
    agent._add_to_history("9", "assistant", "a1")
    agent._add_to_history("9", "user", "q2")
    assert [m["content"] for m in agent._get_history("9")] == ["a1", "q2"]  # 1 exchange = 2 messages
    agent.clear_memory("9")
    assert agent._get_history("9") == []
