"""Chat and vision go through the LLM gateway: conversation turns, images and voice notes."""

import base64
from pathlib import Path

import pytest

from core import chat_memory
from google.genai import types

from core import llm
from core.llm import config as llm_config
from core.llm import providers
from core.llm.providers import Completion, Media, ProviderError, Request, Turn
from core.profile import load_profile

ROOT = Path(__file__).resolve().parent.parent
JPEG = Media(mime="image/jpeg", data=b"\xff\xd8jpeg")
OGG = Media(mime="audio/ogg", data=b"OggS")
HISTORY = [Turn("user", "hi"), Turn("assistant", "hello")]


def _capture(monkeypatch, response_json):
    seen = {}

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return response_json

    def post(url, json, headers, timeout):
        seen.update(url=url, body=json)
        return Resp()

    monkeypatch.setattr(providers.httpx, "post", post)
    return seen


# --- how each provider sends turns and media -------------------------------------------

def test_gemini_plain_prompt_stays_a_string():
    assert providers.GeminiProvider._contents(Request("q"), types) == "q"


def test_gemini_sends_turns_and_inline_media():
    contents = providers.GeminiProvider._contents(Request("what is this?", history=HISTORY, media=[JPEG]), types)
    assert [c.role for c in contents] == ["user", "model", "user"]
    last = contents[-1].parts
    assert last[0].inline_data.mime_type == "image/jpeg" and last[0].inline_data.data == JPEG.data
    assert last[1].text == "what is this?"


def test_gemini_voice_note_without_text():
    [content] = providers.GeminiProvider._contents(Request("", media=[OGG]), types)
    assert len(content.parts) == 1 and content.parts[0].inline_data.mime_type == "audio/ogg"


def test_openai_sends_turns_and_image(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    seen = _capture(monkeypatch, {"choices": [{"message": {"content": "a cat"}}]})
    cfg = llm_config.ProviderConfig(type="openai", base_url="https://api.openai.com/v1", api_key_env="OPENAI_API_KEY", model="m", inputs=["text", "image"])
    providers.OpenAICompatibleProvider("openai", cfg).complete(Request("what?", system="sys", history=HISTORY, media=[JPEG]))
    msgs = seen["body"]["messages"]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
    image, text = msgs[-1]["content"]
    assert image["image_url"]["url"] == "data:image/jpeg;base64," + base64.b64encode(JPEG.data).decode()
    assert text == {"type": "text", "text": "what?"}


def test_anthropic_sends_turns_and_image(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    seen = _capture(monkeypatch, {"content": [{"type": "text", "text": "ok"}]})
    cfg = llm_config.ProviderConfig(type="anthropic", api_key_env="ANTHROPIC_API_KEY", model="m", inputs=["text", "image"])
    providers.AnthropicProvider("anthropic", cfg).complete(Request("what?", history=HISTORY, media=[JPEG]))
    msgs = seen["body"]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[-1]["content"][0]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": JPEG.b64()}


def test_audio_is_refused_by_http_providers(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    _capture(monkeypatch, {"choices": [{"message": {"content": "x"}}]})
    cfg = llm_config.ProviderConfig(type="openai", base_url="https://x/v1", api_key_env="OPENAI_API_KEY", model="m")
    with pytest.raises(ProviderError, match="images only"):
        providers.OpenAICompatibleProvider("openai", cfg).complete(Request("", media=[OGG]))
    with pytest.raises(ValueError, match="audio"):
        llm_config.ProviderConfig(type="openai", inputs=["text", "audio"])


def test_shipped_config_inputs():
    cfg = llm_config.load()
    assert cfg.providers["gemini"].accepts({"text", "image", "audio"})
    assert not cfg.providers["groq"].accepts({"text", "image"})


# --- the gateway picks a provider that can take the input --------------------------------

class Fake:
    def __init__(self, name):
        self.name, self.reqs = name, []

    def available(self):
        return True

    def complete(self, req, attempts=3):
        self.reqs.append(req)
        return Completion(text=f"from {self.name}", provider=self.name, model="m")


def _config(monkeypatch, gemini_inputs):
    cfg = llm_config.LLMConfig(
        providers={
            "groq": llm_config.ProviderConfig(type="openai", model="m", inputs=["text"]),
            "gemini": llm_config.ProviderConfig(type="gemini", models=["m"], inputs=gemini_inputs),
        },
        routing=llm_config.Routing(default=["groq", "gemini"]),
    )
    load = lambda: cfg  # noqa: E731
    load.cache_clear = lambda: None  # the shared fixtures clear the real loader's cache
    monkeypatch.setattr(llm_config, "load", load)
    fakes = {"groq": Fake("groq"), "gemini": Fake("gemini")}
    monkeypatch.setattr(llm, "build", lambda name, c: fakes[name])
    return fakes


def test_text_uses_the_first_provider_but_an_image_skips_text_only_ones(monkeypatch):
    fakes = _config(monkeypatch, ["text", "image", "audio"])
    assert llm.generate("q", task="chat.chat_agent").provider == "groq"
    out = llm.generate("q", task="chat.chat_agent", media=[JPEG], history=HISTORY)
    assert out.provider == "gemini" and fakes["gemini"].reqs[-1].history == HISTORY


def test_no_provider_for_the_input_says_what_is_missing(monkeypatch):
    _config(monkeypatch, ["text"])
    with pytest.raises(llm.NoProvider, match="audio"):
        llm.generate("", task="chat.chat_agent", media=[OGG])


# --- the chat agent ---------------------------------------------------------------------

@pytest.fixture
def chat(tmp_path, monkeypatch):
    from agents.general_chat.chat_agent import ChatAgent

    agent = ChatAgent.__new__(ChatAgent)  # skip __init__: never touch the real memory file
    agent.memory_size = 15  # memory lives in this test's own temporary database
    agent.chat_settings = load_profile().chat
    calls = []

    def generate(prompt, **kwargs):
        calls.append((str(prompt), kwargs))
        return Completion(text=" reply ", provider="gemini", model="m")

    monkeypatch.setattr(llm, "generate", generate)
    return agent, calls


def test_chat_sends_earlier_turns_and_saves_text_only(chat):
    agent, calls = chat
    assert agent._chat_sync(1, "first") == "reply"
    agent._chat_sync(1, "second")
    prompt, kw = calls[-1]
    assert prompt == "second" and kw["task"] == "chat.chat_agent" and kw["temperature"] == 0.7
    assert kw["history"] == [Turn("user", "first"), Turn("assistant", "reply")]
    assert kw["system"] == agent.chat_settings.persona("Standard")


def test_voice_note_is_sent_inline_with_the_prompt_file(chat, tmp_path):
    agent, calls = chat
    note = tmp_path / "v.ogg"
    note.write_bytes(b"OggS-audio")
    agent._chat_sync(1, None, str(note))
    prompt, kw = calls[-1]
    assert prompt == "Please transcribe this voice note and respond to it."
    assert kw["media"] == [Media("audio/ogg", b"OggS-audio")]
    assert chat_memory.history("1")[0] == {"role": "user", "content": "[Sent an audio/media file]"}


def test_photo_without_text_sends_just_the_image(chat, tmp_path):
    agent, calls = chat
    photo = tmp_path / "p.jpg"
    photo.write_bytes(b"\xff\xd8")
    agent._chat_sync(1, None, str(photo))
    assert calls[-1][0] == "" and calls[-1][1]["media"][0].mime == "image/jpeg"


def test_unsupported_file_and_errors_are_explained(chat, tmp_path, monkeypatch):
    agent, calls = chat
    doc = tmp_path / "x.pdf"
    doc.write_bytes(b"%PDF")
    assert "photos" in agent._chat_sync(1, None, str(doc)) and calls == []
    assert agent._chat_sync(1) == "No valid input provided."

    def down(prompt, **kwargs):
        raise llm.LLMError("all providers failed")

    monkeypatch.setattr(llm, "generate", down)
    assert agent._chat_sync(1, "hi").startswith("❌ AI encountered an error")
    assert chat_memory.history("1") == []  # a failed turn is not remembered


# --- the vision agent -------------------------------------------------------------------

async def test_vision_sends_frames_as_images(monkeypatch):
    from agents.social_agent.vision_agent import VisionAgent

    agent = VisionAgent()

    async def frames(path, num_frames=4):
        return [base64.b64encode(b"frame1").decode(), base64.b64encode(b"frame2").decode()]

    monkeypatch.setattr(agent, "extract_keyframes", frames)
    seen = {}

    def generate(prompt, **kwargs):
        seen.update(prompt=str(prompt), **kwargs)
        return Completion(text="'wolf of wall street chest thump blank'", provider="gemini", model="m")

    monkeypatch.setattr(llm, "generate", generate)
    assert await agent.identify_scene("clip.mp4") == "wolf of wall street chest thump blank"
    assert [m.data for m in seen["media"]] == [b"frame1", b"frame2"] and seen["task"] == "social.vision_agent"
    assert seen["prompt"].startswith("You are an expert in pop culture")


# --- one way to reach an LLM --------------------------------------------------------------

def test_only_the_gateway_imports_an_llm_sdk():
    offenders = []
    for folder in ("agents", "shared", "orchestrator", "core"):
        for path in (ROOT / folder).rglob("*.py"):
            if "core/llm" in path.as_posix():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "from google import genai" in text or "google.genai" in text or "import anthropic" in text or "import openai" in text:
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_doctor_warns_when_no_provider_reads_images_or_audio(monkeypatch):
    from core import doctor

    for key in [k for k in __import__("os").environ if k.startswith("GEMINI_API_KEY")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    lines, _ = doctor.report()
    text = "\n".join(lines)
    assert "no ready provider takes image input" in text and "no ready provider takes audio input" in text
