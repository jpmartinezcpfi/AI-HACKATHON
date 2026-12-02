"""Chat with the configured AI provider (Gemini or Claude). One call per question; nothing is stored.

Uses the same .env settings as the salary card reader (AI_PROVIDER, GEMINI_API_KEY, GEMINI_MODEL,
ANTHROPIC_API_KEY, AI_MODEL, GEMINI_FALLBACK_MODEL), plus CHAT_TIMEOUT_SECONDS.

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


def build_chat_client(settings: Mapping[str, Any]) -> ChatClient:
    provider = str(settings.get("AI_PROVIDER") or "gemini").strip().lower()
    timeout = float(settings.get("CHAT_TIMEOUT_SECONDS") or DEFAULT_TIMEOUT_SECONDS)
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
    raise ChatConfigError(f"Unknown AI_PROVIDER '{provider}' in .env. Use gemini or claude.")


def chat_client_for_app(app: Flask) -> ChatClient:
    """One client (and connection pool) per app. Tests can pre-set app.extensions[CHAT_EXTENSION_KEY]."""
    client = app.extensions.get(CHAT_EXTENSION_KEY)
    if client is None:
        client = build_chat_client(app.config)
        app.extensions[CHAT_EXTENSION_KEY] = client
    return client
