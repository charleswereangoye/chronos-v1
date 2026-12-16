"""Voice notes transcribed locally, and text read from photos (steps G2, G3)."""

import socket
import wave

import pytest

from core import llm, models, ocr, voice
from core.llm.providers import Completion
from core.profile import load_profile

REAL_DATA = models.data_dir()  # before the per-test data folder is set
HAS_VOICE = models.is_downloaded("voice_notes")


@pytest.fixture
def chat(tmp_path, monkeypatch):
    from agents.general_chat.chat_agent import ChatAgent

    agent = ChatAgent.__new__(ChatAgent)
    agent.memory_size, agent.memories, agent.memory_file = 15, {}, str(tmp_path / "m.json")
    agent.chat_settings = load_profile().chat
    calls = []

    def generate(prompt, **kw):
        calls.append((str(prompt), kw))
        return Completion(text="reply", provider="gemini", model="m")

    monkeypatch.setattr(llm, "generate", generate)
    return agent, calls


def note(tmp_path):
    path = tmp_path / "v.ogg"
    path.write_bytes(b"OggS-audio")
    return str(path)


# --- voice notes ----------------------------------------------------------------------------

async def test_voice_note_is_transcribed_locally_and_chatted_as_text(chat, tmp_path, monkeypatch):
    agent, calls = chat
    monkeypatch.setattr(voice, "available", lambda: True)
    monkeypatch.setattr(voice, "transcribe", lambda path: "What is a fair value gap?")
    reply = await agent.chat(1, None, note(tmp_path))
    assert reply == "🎙️ You said: What is a fair value gap?\n\nreply"
    prompt, kw = calls[-1]
    assert prompt == "What is a fair value gap?" and not kw.get("media")  # the audio never left the machine


async def test_spoken_actions_work_too(chat, tmp_path, monkeypatch):
    from agents.general_chat import tools
    from agents.general_chat.tools import Route

    agent, calls = chat
    monkeypatch.setattr(voice, "available", lambda: True)
    monkeypatch.setattr(voice, "transcribe", lambda path: "show my journal")
    monkeypatch.setattr(tools, "route", lambda text: Route(tool="journal"))
    reply = await agent.chat(1, None, note(tmp_path))
    assert reply.startswith("🎙️ You said: show my journal") and "journal is empty" in reply and calls == []


async def test_silence_and_failures(chat, tmp_path, monkeypatch):
    agent, calls = chat
    monkeypatch.setattr(voice, "available", lambda: True)
    monkeypatch.setattr(voice, "transcribe", lambda path: "")
    assert "couldn't hear any words" in await agent.chat(1, None, note(tmp_path))

    def broken(path):
        raise RuntimeError("bad audio")

    monkeypatch.setattr(voice, "transcribe", broken)
    assert await agent.chat(1, None, note(tmp_path)) == "reply"
    assert calls[-1][1]["media"][0].mime == "audio/ogg"  # fell back to the LLM


def test_voice_notes_llm_setting(monkeypatch):
    monkeypatch.setattr(voice, "_model", lambda: object())
    assert voice.available()
    monkeypatch.setenv("VOICE_NOTES", "llm")
    assert not voice.available()


# --- OCR ----------------------------------------------------------------------------------------

async def test_photo_text_is_added_and_used_when_no_provider_reads_images(chat, tmp_path, monkeypatch):
    agent, calls = chat
    photo = tmp_path / "p.jpg"
    photo.write_bytes(b"\xff\xd8")
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "read_text", lambda path: "Interview Friday 10:00")

    await agent.chat(1, "What does this say?", str(photo))
    prompt, kw = calls[-1]
    assert "Text found in the image (OCR):\nInterview Friday 10:00" in prompt and kw["media"]

    def text_only(prompt, **kw):
        if kw.get("media"):
            raise llm.NoProvider("No available provider takes image input")
        calls.append((str(prompt), kw))
        return Completion(text="from text", provider="groq", model="m")

    monkeypatch.setattr(llm, "generate", text_only)
    assert await agent.chat(1, "What does this say?", str(photo)) == "from text"
    assert not calls[-1][1].get("media")


# --- the real models (run where they're installed; skipped in CI) -----------------------------

@pytest.fixture
def offline(monkeypatch):
    def refuse(*a, **k):
        raise OSError("network blocked in this test")

    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.mark.skipif(not HAS_VOICE, reason="voice model not downloaded")
def test_real_voice_model_runs_offline(monkeypatch, tmp_path, offline):
    pytest.importorskip("faster_whisper")
    monkeypatch.setenv("CHRONOS_DATA_DIR", str(REAL_DATA))
    voice._model.cache_clear()
    silence = tmp_path / "silence.wav"
    with wave.open(str(silence), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    assert voice.available()
    assert len(voice.transcribe(str(silence))) < 40  # silence: nothing (or a stray word), no crash, no network
    voice._model.cache_clear()


def test_real_ocr_reads_rendered_text_offline(tmp_path, offline):
    pytest.importorskip("rapidocr")
    from PIL import Image, ImageDraw, ImageFont

    ocr._engine.cache_clear()
    img = Image.new("RGB", (900, 200), "white")
    ImageDraw.Draw(img).text((30, 60), "Interview Friday 10:00", fill="black", font=ImageFont.load_default(size=60))
    path = tmp_path / "shot.png"
    img.save(path)
    text = ocr.read_text(str(path))
    assert "Interview" in text and "Friday" in text
    ocr._engine.cache_clear()
