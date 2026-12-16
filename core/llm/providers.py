"""The three kinds of LLM API Chronos talks to.

- gemini: Google's SDK (already a core dependency), several keys tried in turn
- openai: any OpenAI-compatible chat API (Groq, OpenRouter, OpenAI, Ollama,
  LM Studio), over plain HTTPS: no extra dependency
- anthropic: Anthropic's Messages API over plain HTTPS

Each provider returns a Completion or raises ProviderError.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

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
class Request:
    prompt: str
    system: str | None = None
    temperature: float | None = None
    json_mode: bool = False
    schema: dict | None = None  # JSON Schema the answer must follow (implies json_mode)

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
                response = client.models.generate_content(model=model, contents=req.prompt, config=config)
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
        messages = ([{"role": "system", "content": req.system}] if req.system else []) + [
            {"role": "user", "content": req.prompt_with_schema()}
        ]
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
        body: dict = {"model": self.config.model, "max_tokens": 4096, "messages": [{"role": "user", "content": prompt}]}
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


TYPES = {"gemini": GeminiProvider, "openai": OpenAICompatibleProvider, "anthropic": AnthropicProvider}


def build(name: str, config: ProviderConfig) -> Provider:
    return TYPES[config.type](name, config)
