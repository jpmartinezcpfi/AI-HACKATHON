"""Chat with the configured AI provider (AWS Bedrock, Gemini or Claude). One call per question; nothing is
stored.

Uses the same .env settings as the salary card reader (AI_PROVIDER; for bedrock AI_GATEWAY_API_KEY,
AI_GATEWAY_MODEL, AI_GATEWAY_REGION or AI_GATEWAY_URL, and AI_GATEWAY_AUTH_HEADER; GEMINI_API_KEY,
GEMINI_MODEL, GEMINI_FALLBACK_MODEL; ANTHROPIC_API_KEY, AI_MODEL), plus CHAT_TIMEOUT_SECONDS.

When the main Gemini model is overloaded (5xx, e.g. 503 "high demand"), the question is asked once more
on the backup model (GEMINI_FALLBACK_MODEL, default gemini-3.5-flash-lite), like the card reader does.
Run scripts/verify_chat.py on the backup model too, since a lighter model is likelier to mix up the two
loans. Rate limits are never waited out, so a chat doesn't hang. Logs record provider, model, timing and
token counts only, never message text.
"""
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Literal, Mapping
from urllib.parse import quote, urlsplit

import anthropic
import httpx2
from flask import Flask
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from .errors import ChatConfigError, ChatServiceError

log = logging.getLogger("policy_chat")

CHAT_EXTENSION_KEY = "policy_chat.client"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"
DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-5"
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_OUTPUT_TOKENS = 4096  # roomy: on Gemini, thinking tokens count against this limit
TEMPERATURE = 0.2  # Gemini only; the installed Anthropic SDK's messages.create takes no temperature
# One call to the main model and at most one to the backup; each gets half of CHAT_TIMEOUT_SECONDS.
# The SDK doesn't retry: repeating a call to an overloaded model only wastes the employee's time.
GEMINI_CALLS = 2

RATE_LIMITED = "Tuni is answering a lot of questions right now. Try again in a minute."
TIMED_OUT = "Tuni took too long to answer. Try again."
UNREACHABLE = "Tuni can't reach the AI service. Check the internet connection and try again."
BUSY = "Tuni is having trouble right now. Try again in a moment."
KEY_REJECTED = "The AI key was rejected. Check the key in .env and restart the app."
NO_ANSWER = "Tuni couldn't come up with an answer. Try asking another way."
CUT_OFF = "Tuni's answer got cut off. Try asking a shorter or more specific question."


@dataclass(frozen=True)
class ChatTurn:
    role: Literal["user", "assistant"]
    text: str


class ChatClient(ABC):
    provider: str = "unknown"
    model: str = "unknown"

    @abstractmethod
    def reply(self, system: str, history: list[ChatTurn], message: str) -> str:
        raise NotImplementedError


def _model_not_found(model: str) -> ChatConfigError:
    return ChatConfigError(f"Model '{model}' wasn't found. Check GEMINI_MODEL or AI_MODEL in .env.")


def _no_answer() -> ChatServiceError:
    return ChatServiceError(NO_ANSWER, code="no_answer", http_status=502)


def _cut_off() -> ChatServiceError:
    """A truncated reply can end mid-figure ("PHP 7"), so it is never shown."""
    return ChatServiceError(CUT_OFF, code="cut_off", http_status=502)


class GeminiChatClient(ChatClient):
    provider = "gemini"

    def __init__(self, *, api_key: str, model: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
                 fallback_model: str | None = None, client: Any = None):
        if client is None and not api_key:
            raise ChatConfigError("GEMINI_API_KEY is not set. Add it to your .env file and restart the app.")
        self.model = model
        fallback_model = (fallback_model or "").strip()
        self.fallback_model = fallback_model if fallback_model and fallback_model != model else None
        self.timeout_seconds = timeout_seconds
        self.client = client or genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(timeout_seconds * 1000 / GEMINI_CALLS),  # per call, in milliseconds
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def reply(self, system: str, history: list[ChatTurn], message: str) -> str:
        contents = [
            types.Content(role="model" if turn.role == "assistant" else "user", parts=[types.Part(text=turn.text)])
            for turn in history
        ]
        contents.append(types.Content(role="user", parts=[types.Part(text=message)]))
        config = types.GenerateContentConfig(
            system_instruction=system, temperature=TEMPERATURE, max_output_tokens=MAX_OUTPUT_TOKENS,
        )
        started = time.monotonic()
        model = self.model
        try:
            try:
                response = self.client.models.generate_content(model=model, contents=contents, config=config)
            except genai_errors.APIError as exc:
                if not ((exc.code or 0) >= 500 and self.fallback_model):
                    raise
                log.warning("Gemini model %s busy (%s %s); asking the backup model %s", model, exc.code,
                            getattr(exc, "status", ""), self.fallback_model)
                model = self.fallback_model
                response = self.client.models.generate_content(model=model, contents=contents, config=config)
        except genai_errors.APIError as exc:
            raise self._translate(exc, model) from exc
        except httpx2.TimeoutException as exc:
            raise ChatServiceError(TIMED_OUT, code="ai_timeout") from exc
        except httpx2.TransportError as exc:
            raise ChatServiceError(UNREACHABLE, code="ai_unreachable") from exc
        usage = getattr(response, "usage_metadata", None)
        log.info("Tuni reply: provider=gemini model=%s elapsed_ms=%d tokens_in=%s tokens_out=%s", model,
                 (time.monotonic() - started) * 1000, getattr(usage, "prompt_token_count", None),
                 getattr(usage, "candidates_token_count", None))
        candidates = getattr(response, "candidates", None) or []
        if candidates and "MAX_TOKENS" in str(getattr(candidates[0], "finish_reason", "")):
            raise _cut_off()
        try:
            text = (response.text or "").strip()
        except ValueError:  # blocked or empty candidates
            text = ""
        if not text:
            raise _no_answer()
        return text

    def _translate(self, exc: genai_errors.APIError, model: str) -> Exception:
        code = exc.code or 0
        message = str(getattr(exc, "message", "") or "")
        log.warning("Gemini API error %s (%s) on %s: %s", code, getattr(exc, "status", ""), model, message[:200])
        if code in (400, 401) and re.search(r"API key", message, re.IGNORECASE):
            return ChatConfigError(KEY_REJECTED)
        if code == 403:
            return ChatConfigError(KEY_REJECTED)
        if code == 404:
            return _model_not_found(model)
        if code == 429:
            return ChatServiceError(RATE_LIMITED, code="rate_limited")
        return ChatServiceError(BUSY, code="ai_busy")


class ClaudeChatClient(ChatClient):
    provider = "claude"

    def __init__(self, *, api_key: str, model: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
                 client: Any = None):
        if client is None and not api_key:
            raise ChatConfigError("ANTHROPIC_API_KEY is not set. Add it to your .env file and restart the app.")
        self.model = model
        self.timeout_seconds = timeout_seconds
        # No retries: the SDK would otherwise wait out rate limits (retry-after) and repeat timeouts.
        self.client = client or anthropic.Anthropic(api_key=api_key, timeout=timeout_seconds, max_retries=0)

    def reply(self, system: str, history: list[ChatTurn], message: str) -> str:
        messages = [{"role": turn.role, "content": turn.text} for turn in history]
        messages.append({"role": "user", "content": message})
        started = time.monotonic()
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=MAX_OUTPUT_TOKENS,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=messages,
            )
        except anthropic.AuthenticationError as exc:
            raise ChatConfigError(KEY_REJECTED) from exc
        except anthropic.NotFoundError as exc:
            raise _model_not_found(self.model) from exc
        except anthropic.RateLimitError as exc:
            raise ChatServiceError(RATE_LIMITED, code="rate_limited") from exc
        except anthropic.APITimeoutError as exc:
            raise ChatServiceError(TIMED_OUT, code="ai_timeout") from exc
        except anthropic.APIConnectionError as exc:
            raise ChatServiceError(UNREACHABLE, code="ai_unreachable") from exc
        except anthropic.APIError as exc:
            log.warning("Anthropic API error %s", getattr(exc, "status_code", ""))
            raise ChatServiceError(BUSY, code="ai_busy") from exc
        usage = getattr(response, "usage", None)
        log.info("Tuni reply: provider=claude model=%s elapsed_ms=%d tokens_in=%s tokens_out=%s", self.model,
                 (time.monotonic() - started) * 1000, getattr(usage, "input_tokens", None),
                 getattr(usage, "output_tokens", None))
        if getattr(response, "stop_reason", None) == "max_tokens":
            raise _cut_off()
        text ="".join(block.text for block in response.content if getattr(block, "type", "") == "text").strip()
        if not text:
            raise _no_answer()
        return text


class GatewayChatClient(ChatClient):
    """AWS Bedrock models with the key from the company's AI Gateway portal: Amazon Bedrock's Converse API for
    an Amazon Bedrock API key (it starts with ABSK), or the OpenAI-style chat API at AI_GATEWAY_URL. One call
    per question, never retried, so a chat doesn't hang."""

    provider = "bedrock"

    def __init__(self, *, base_url: str, api_key: str, model: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
                 auth_header: str = "Authorization", region: str = "us-east-1", client: Any = None):
        base_url = (base_url or "").strip().rstrip("/")
        if not base_url and (api_key or "").startswith(("ABSK", "bedrock-api-key-")):
            base_url = f"https://bedrock-runtime.{(region or 'us-east-1').strip()}.amazonaws.com"
        if client is None and not api_key:
            raise ChatConfigError("AI_GATEWAY_API_KEY is not set. Copy your key from the AI Gateway portal into .env "
                                  "and restart the app.")
        if client is None and not base_url:
            raise ChatConfigError("AI_GATEWAY_URL is not set, and the key isn't an Amazon Bedrock API key. Copy the "
                                  "gateway address from the AI Gateway portal into .env and restart the app.")
        if not model:
            raise ChatConfigError("AI_GATEWAY_MODEL is not set. Use the model name the AI Gateway portal lists, then "
                                  "restart the app.")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.converse = bool(re.search(r"(^|\.)bedrock-runtime(-fips)?\.[a-z0-9-]+\.amazonaws\.com$",
                                       (urlsplit(base_url).hostname or "").lower()))
        header = (auth_header or "Authorization").strip()
        headers = {header: f"Bearer {api_key}" if header.lower() == "authorization" else api_key}
        self.client = client or httpx2.Client(base_url=base_url, headers=headers, timeout=timeout_seconds)
        self.temperature_ok = True  # False once the service turns temperature down for this model

    def reply(self, system: str, history: list[ChatTurn], message: str) -> str:
        turns = [*((turn.role, turn.text) for turn in history), ("user", message)]
        path, body = self._converse_request(system, turns) if self.converse else self._chat_request(system, turns)
        started = time.monotonic()
        response = self._post(path, body)
        if response.status_code == 400 and self.temperature_ok and "temperature" in _gateway_error(response).lower():
            self.temperature_ok = False
            path, body = self._converse_request(system, turns) if self.converse else self._chat_request(system, turns)
            response = self._post(path, body)
        if response.status_code >= 400:
            raise self._translate(response)
        try:
            data = response.json()
            text, cut_off, tokens_in, tokens_out = (self._read_converse(data) if self.converse
                                                    else self._read_chat(data))
        except (ValueError, AttributeError, TypeError, IndexError, KeyError) as exc:
            raise _no_answer() from exc
        log.info("Tuni reply: provider=bedrock model=%s elapsed_ms=%d tokens_in=%s tokens_out=%s", self.model,
                 (time.monotonic() - started) * 1000, tokens_in, tokens_out)
        if cut_off:
            raise _cut_off()
        if not text:
            raise _no_answer()
        return text

    def _chat_request(self, system: str, turns: list[tuple[str, str]]) -> tuple[str, dict[str, Any]]:
        messages = [{"role": "system", "content": system}, *({"role": role, "content": text} for role, text in turns)]
        body: dict[str, Any] = {"model": self.model, "messages": messages, "max_tokens": MAX_OUTPUT_TOKENS}
        if self.temperature_ok:
            body["temperature"] = TEMPERATURE
        return "/chat/completions", body

    def _converse_request(self, system: str, turns: list[tuple[str, str]]) -> tuple[str, dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for role, text in turns:  # Converse wants the two sides to alternate: join turns in a row
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"].append({"text": text})
            else:
                messages.append({"role": role, "content": [{"text": text}]})
        inference: dict[str, Any] = {"maxTokens": MAX_OUTPUT_TOKENS}
        if self.temperature_ok:
            inference["temperature"] = TEMPERATURE
        body = {"system": [{"text": system}], "messages": messages, "inferenceConfig": inference}
        return f"/model/{quote(self.model, safe='')}/converse", body

    @staticmethod
    def _read_chat(data: dict[str, Any]) -> tuple[str, bool, Any, Any]:
        choice = (data.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content")
        if isinstance(content, list):  # content as parts
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        usage = data.get("usage") or {}
        text = content.strip() if isinstance(content, str) else ""
        return text, choice.get("finish_reason") == "length", usage.get("prompt_tokens"), usage.get("completion_tokens")

    @staticmethod
    def _read_converse(data: dict[str, Any]) -> tuple[str, bool, Any, Any]:
        blocks = ((data.get("output") or {}).get("message") or {}).get("content") or []
        text = "".join(block.get("text", "") for block in blocks if isinstance(block, dict)).strip()
        usage = data.get("usage") or {}
        return text, data.get("stopReason") == "max_tokens", usage.get("inputTokens"), usage.get("outputTokens")

    def _post(self, path: str, body: dict[str, Any]) -> httpx2.Response:
        try:
            return self.client.post(path, json=body)
        except httpx2.TimeoutException as exc:
            raise ChatServiceError(TIMED_OUT, code="ai_timeout") from exc
        except httpx2.TransportError as exc:
            raise ChatServiceError(UNREACHABLE, code="ai_unreachable") from exc

    def _translate(self, response: httpx2.Response) -> Exception:
        status, message = response.status_code, _gateway_error(response)
        log.warning("AI service error %s on %s: %s", status, self.model, message[:200])
        if status in (401, 403):
            return ChatConfigError(KEY_REJECTED)
        if status == 404 or (status == 400 and re.search(r"model identifier|inference profile|model id",
                                                         message.lower())):
            return ChatConfigError(f"Model '{self.model}' wasn't found. Check AI_GATEWAY_MODEL in .env (and "
                                   "AI_GATEWAY_REGION or AI_GATEWAY_URL).")
        if status == 429:
            return ChatServiceError(RATE_LIMITED, code="rate_limited")
        return ChatServiceError(BUSY, code="ai_busy")


def _gateway_error(response: httpx2.Response) -> str:
    """The service's own error sentence, never the conversation."""
    try:
        data = response.json()
    except ValueError:
        return " ".join(response.text.split())[:300]
    if not isinstance(data, dict):
        return ""
    error = data.get("error")
    if isinstance(error, dict):
        error = error.get("message") or error.get("code")
    message = error or data.get("message") or data.get("Message") or data.get("detail") or ""
    return " ".join(str(message).split())[:300]


def build_chat_client(settings: Mapping[str, Any]) -> ChatClient:
    provider = str(settings.get("AI_PROVIDER") or "bedrock").strip().lower()
    timeout = float(settings.get("CHAT_TIMEOUT_SECONDS") or DEFAULT_TIMEOUT_SECONDS)
    if provider == "bedrock":
        return GatewayChatClient(
            base_url=str(settings.get("AI_GATEWAY_URL") or os.getenv("AI_GATEWAY_URL", "")).strip(),
            api_key=str(settings.get("AI_GATEWAY_API_KEY") or os.getenv("AI_GATEWAY_API_KEY", "")).strip(),
            model=str(settings.get("AI_GATEWAY_MODEL") or os.getenv("AI_GATEWAY_MODEL", "")).strip(),
            timeout_seconds=timeout,
            auth_header=str(settings.get("AI_GATEWAY_AUTH_HEADER") or "Authorization").strip(),
            region=str(settings.get("AI_GATEWAY_REGION") or os.getenv("AI_GATEWAY_REGION", "") or "us-east-1").strip(),
        )
    if provider == "gemini":
        return GeminiChatClient(
            api_key=settings.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY", ""),
            model=settings.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
            timeout_seconds=timeout,
            fallback_model=(settings.get("GEMINI_FALLBACK_MODEL") or os.getenv("GEMINI_FALLBACK_MODEL")
                            or DEFAULT_GEMINI_FALLBACK_MODEL),
        )
    if provider == "claude":
        return ClaudeChatClient(
            api_key=settings.get("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_API_KEY", ""),
            model=settings.get("AI_MODEL") or DEFAULT_CLAUDE_MODEL,
            timeout_seconds=timeout,
        )
    raise ChatConfigError(f"Unknown AI_PROVIDER '{provider}' in .env. Use bedrock, gemini or claude.")


def chat_client_for_app(app: Flask) -> ChatClient:
    """One client (and connection pool) per app. Tests can pre-set app.extensions[CHAT_EXTENSION_KEY]."""
    client = app.extensions.get(CHAT_EXTENSION_KEY)
    if client is None:
        client = build_chat_client(app.config)
        app.extensions[CHAT_EXTENSION_KEY] = client
    return client
