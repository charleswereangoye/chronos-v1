"""The three kinds of LLM API Chronos talks to.

- gemini: Google's SDK (already a core dependency), several keys tried in turn
- openai: any OpenAI-compatible chat API (Groq, OpenRouter, OpenAI, Ollama,
  LM Studio), over plain HTTPS: no extra dependency
- anthropic: Anthropic's Messages API over plain HTTPS

Each provider returns a Completion or raises ProviderError.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from core.llm.config import ProviderConfig

TIMEOUT = httpx.Timeout(60.0, connect=10.0)
GEMINI_TIMEOUT_MS = 60_000  # the Gemini SDK has no timeout by default: a stalled call would hang forever


class ProviderError(RuntimeError):
    pass


@dataclass
class Completion:
    text: str
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass
class Media:
    """An image or audio clip sent with the prompt, as raw bytes."""

    mime: str  # e.g. "image/jpeg", "audio/ogg"
    data: bytes

    @property
    def kind(self) -> str:
        return self.mime.split("/", 1)[0]  # "image" or "audio"

    def b64(self) -> str:
        return base64.b64encode(self.data).decode("ascii")


@dataclass
class Turn:
    """One earlier message in a conversation."""

    role: Literal["user", "assistant"]
    text: str


@dataclass
class Request:
    prompt: str
    system: str | None = None
    temperature: float | None = None
    json_mode: bool = False
    schema: dict | None = None  # JSON Schema the answer must follow (implies json_mode)
    history: list[Turn] = field(default_factory=list)  # earlier turns, oldest first
    media: list[Media] = field(default_factory=list)  # images or audio for this turn

    def input_kinds(self) -> set[str]:
        return {"text"} | {m.kind for m in self.media}

    def prompt_with_schema(self) -> str:
        """For providers without native schema support: state the schema in the prompt."""
        if not self.schema:
            return self.prompt
        return f"{self.prompt}\n\nReturn a single JSON object that follows this JSON Schema:\n{json.dumps(self.schema)}"


class Provider:
    name: str
    config: ProviderConfig

    def __init__(self, name: str, config: ProviderConfig):
        self.name, self.config = name, config

    def available(self) -> bool:
        raise NotImplementedError

    def complete(self, req: Request) -> Completion:
        raise NotImplementedError


class GeminiProvider(Provider):
    def keys(self) -> list[tuple[str, str]]:
        """(api key, model) pairs: keys 1-3 use models[0], keys 4-5 models[1]."""
        models = self.config.models or ["gemini-3.1-flash-lite"]
        second = models[1] if len(models) > 1 else models[0]
        pairs = [(os.getenv(f"GEMINI_API_KEY_{i}", ""), models[0]) for i in (1, 2, 3)]
        pairs += [(os.getenv(f"GEMINI_API_KEY_{i}", ""), second) for i in (4, 5)]
        pairs = [(k, m) for k, m in pairs if k]
        if not pairs and os.getenv("GEMINI_API_KEY"):
            pairs = [(os.environ["GEMINI_API_KEY"], models[0])]
        return pairs

    def available(self) -> bool:
        return bool(self.keys())

    @staticmethod
    def _contents(req: Request, types):
        """A plain prompt stays a string; history or media become structured turns."""
        if not req.history and not req.media:
            return req.prompt
        contents = [
            types.Content(role="user" if t.role == "user" else "model", parts=[types.Part.from_text(text=t.text)])
            for t in req.history
        ]
        parts = [types.Part.from_bytes(data=m.data, mime_type=m.mime) for m in req.media]
        if req.prompt:
            parts.append(types.Part.from_text(text=req.prompt))
        contents.append(types.Content(role="user", parts=parts))
        return contents

    def complete(self, req: Request, attempts: int = 3) -> Completion:
        from google import genai
        from google.genai import types

        errors = []
        for key, model in self.keys()[: max(1, attempts)]:
            try:
                config = types.GenerateContentConfig(
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True)
                )
                if req.system:
                    config.system_instruction = req.system
                if req.temperature is not None:
                    config.temperature = req.temperature
                if req.json_mode or req.schema:
                    config.response_mime_type = "application/json"
                if req.schema:
                    config.response_json_schema = req.schema
                # Keep a reference: the SDK closes its connection when the client is garbage collected
                client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS))
                response = client.models.generate_content(model=model, contents=self._contents(req, types), config=config)
                usage = getattr(response, "usage_metadata", None)
                return Completion(
                    text=response.text or "",
                    provider=self.name,
                    model=model,
                    input_tokens=getattr(usage, "prompt_token_count", None),
                    output_tokens=getattr(usage, "candidates_token_count", None),
                )
            except Exception as e:  # try the next key
                errors.append(f"{model}: {type(e).__name__}: {e}")
        raise ProviderError("; ".join(errors) or "no Gemini key")


class OpenAICompatibleProvider(Provider):
    def _key(self) -> str:
        return os.getenv(self.config.api_key_env, "") if self.config.api_key_env else ""

    def available(self) -> bool:
        has_key = bool(self._key()) or not self.config.api_key_env  # local servers need none
        return bool(self.config.model and self.config.base_url and has_key)

    def complete(self, req: Request) -> Completion:
        messages: list[dict[str, Any]] = [{"role": "system", "content": req.system}] if req.system else []
        messages += [{"role": t.role, "content": t.text} for t in req.history]
        if req.media:
            content: list[dict] = [_audio_unsupported(m) or {"type": "image_url", "image_url": {"url": f"data:{m.mime};base64,{m.b64()}"}} for m in req.media]
            if req.prompt:
                content.append({"type": "text", "text": req.prompt_with_schema()})
            messages.append({"role": "user", "content": content})
        else:
            messages.append({"role": "user", "content": req.prompt_with_schema()})
        body: dict = {"model": self.config.model, "messages": messages}
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.json_mode or req.schema:
            body["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self._key():
            headers["Authorization"] = f"Bearer {self._key()}"
        try:
            resp = httpx.post(f"{self.config.base_url.rstrip('/')}/chat/completions", json=body, headers=headers, timeout=TIMEOUT)
        except httpx.HTTPError as e:
            raise ProviderError(f"{type(e).__name__}: {e}") from e
        if resp.status_code != 200:
            raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        usage = data.get("usage") or {}
        return Completion(
            text=data["choices"][0]["message"]["content"] or "",
            provider=self.name,
            model=self.config.model,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
        )


class AnthropicProvider(Provider):
    def _key(self) -> str:
        return os.getenv(self.config.api_key_env or "ANTHROPIC_API_KEY", "")

    def available(self) -> bool:
        return bool(self._key() and self.config.model)

    def complete(self, req: Request) -> Completion:
        prompt = req.prompt_with_schema()
        if req.json_mode or req.schema:
            prompt += "\n\nRespond with a single JSON object and nothing else."
        messages: list[dict[str, Any]] = [{"role": t.role, "content": t.text} for t in req.history]
        if req.media:
            content: list[dict] = [
                _audio_unsupported(m) or {"type": "image", "source": {"type": "base64", "media_type": m.mime, "data": m.b64()}}
                for m in req.media
            ]
            if prompt:
                content.append({"type": "text", "text": prompt})
            messages.append({"role": "user", "content": content})
        else:
            messages.append({"role": "user", "content": prompt})
        body: dict = {"model": self.config.model, "max_tokens": 4096, "messages": messages}
        if req.system:
            body["system"] = req.system
        if req.temperature is not None:
            body["temperature"] = req.temperature
        headers = {"x-api-key": self._key(), "anthropic-version": "2023-06-01", "content-type": "application/json"}
        base = self.config.base_url or "https://api.anthropic.com/v1"
        try:
            resp = httpx.post(f"{base.rstrip('/')}/messages", json=body, headers=headers, timeout=TIMEOUT)
        except httpx.HTTPError as e:
            raise ProviderError(f"{type(e).__name__}: {e}") from e
        if resp.status_code != 200:
            raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        text = "".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")
        usage = data.get("usage") or {}
        return Completion(
            text=text,
            provider=self.name,
            model=self.config.model,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
        )


def _audio_unsupported(m: Media) -> None:
    if m.kind != "image":
        raise ProviderError(f"this provider type takes images only, not {m.mime}")
    return None


TYPES = {"gemini": GeminiProvider, "openai": OpenAICompatibleProvider, "anthropic": AnthropicProvider}


def build(name: str, config: ProviderConfig) -> Provider:
    return TYPES[config.type](name, config)
