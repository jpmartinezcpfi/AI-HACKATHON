"""Calling Gemini on the free tier: shared by the salary-card reader and the loan explainer.

Recovery rules, in the order they apply to one request:
- the API refuses the response schema, or fails with 500 INTERNAL while using it: the request is repeated
  in plain JSON mode, with the schema written into the request instead;
- a per-minute limit (429) is waited out once (up to 45 seconds);
- the model stays busy (5xx after the SDK's own 3 attempts) or its daily limit is used up: the request is
  repeated once on the fallback model (GEMINI_FALLBACK_MODEL, default gemini-3.5-flash-lite), which has its
  own capacity and quota.
Anything else becomes an error with a message HR can act on.

On the free tier, Google may use what is sent to improve its products, so use fake payslips there.
"""
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx2
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import ValidationError

from ..errors import AIConfigError, AIServiceError

log = logging.getLogger("loan_evaluator")

DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"
MAX_RATE_LIMIT_WAIT = 45.0  # seconds; a per-minute limit clears within a minute
DEFAULT_RATE_LIMIT_WAIT = 20.0
SERVER_RETRY_CODES = [408, 500, 502, 503, 504]  # retried by the SDK; 429 is handled here
FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_BLOCKED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}
_SCHEMA_PROBLEM = re.compile(r"schema|too many states|constraint", re.IGNORECASE)


@dataclass
class CallState:
    """How the current job is being sent; kept across a validation retry."""

    model: str
    use_schema: bool = True
    waited: bool = False
    fell_back: bool = False


def make_client(api_key: str, timeout_seconds: float) -> genai.Client:
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=int(timeout_seconds * 1000),  # milliseconds
            retry_options=types.HttpRetryOptions(attempts=3, http_status_codes=SERVER_RETRY_CODES),
        ),
    )


def resolve_fallback(model: str, fallback_model: str | None) -> str | None:
    """None means: read GEMINI_FALLBACK_MODEL (default gemini-3.5-flash-lite). Empty turns it off."""
    if fallback_model is None:
        fallback_model = os.getenv("GEMINI_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL)
    fallback_model = fallback_model.strip()
    return fallback_model if fallback_model and fallback_model != model else None


class GeminiCaller:
    """One Gemini client plus the recovery rules above."""

    def __init__(self, *, client: genai.Client, model: str, fallback_model: str | None,
                 sleep: Callable[[float], None] = time.sleep):
        self.client = client
        self.model = model
        self.fallback_model = fallback_model
        self._sleep = sleep

    def generate(self, state: CallState, *, system_instruction: str, schema: dict[str, Any],
                 parts: Callable[[str | None], list[types.Part]],
                 translate: Callable[[genai_errors.APIError, str], Exception],
                 timeout_message: str = "The AI took too long to answer. Try again.",
                 max_output_tokens: int | None = None) -> Any:
        """parts(schema_text) builds the request; schema_text is set only in plain JSON mode.
        translate(error, model) turns an API error that can't be recovered from into an HR message."""
        schema_text = json.dumps(schema, separators=(",", ":"))
        while True:
            contents = [types.Content(role="user", parts=parts(None if state.use_schema else schema_text))]
            config = types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json",
                response_json_schema=schema if state.use_schema else None,
                max_output_tokens=max_output_tokens,
            )
            try:
                return self.client.models.generate_content(model=state.model, contents=contents, config=config)
            except genai_errors.APIError as exc:
                code = exc.code or 0
                schema_refused = code == 400 and _SCHEMA_PROBLEM.search(api_message(exc))
                if state.use_schema and (schema_refused or code == 500):
                    log.warning("Gemini failed with the response schema (%s); retrying in plain JSON mode",
                                describe(exc))
                    state.use_schema = False
                    continue
                if code == 429 and not state.waited and not is_daily_quota(exc):
                    wait = min(retry_delay(exc), MAX_RATE_LIMIT_WAIT)
                    log.info("Gemini per-minute limit reached; waiting %.0f s before retrying", wait)
                    self._sleep(wait)
                    state.waited = True
                    continue
                busy = code >= 500 or (code == 429 and is_daily_quota(exc))
                if busy and self.fallback_model and not state.fell_back:
                    log.warning("Gemini model %s unavailable (%s); trying %s", state.model, describe(exc),
                                self.fallback_model)
                    state.model, state.fell_back, state.waited = self.fallback_model, True, False
                    continue
                log.warning("Gemini API error: %s", describe(exc))
                raise translate(exc, state.model) from exc
            except httpx2.TimeoutException as exc:
                raise AIServiceError(timeout_message, code="ai_timeout") from exc
            except httpx2.TransportError as exc:
                raise AIServiceError("Couldn't reach the AI service. Check the internet connection and try again.",
                                     code="ai_unreachable") from exc


def translate_common(exc: genai_errors.APIError, *, model: str, primary_model: str) -> Exception | None:
    """Messages for problems with the key, quota, model or service. None for a 400/413 about the request
    itself, which each caller words for its own job."""
    message = api_message(exc)
    code = exc.code or 0
    if code in (400, 401) and re.search(r"API key", message, re.IGNORECASE):
        return AIConfigError("The Gemini API key was rejected. Check that GEMINI_API_KEY in .env holds the "
                             "whole key and nothing else, then restart the app.")
    if code in (400, 403) and re.search(r"location|country|region|free tier is not available", message, re.IGNORECASE):
        return AIConfigError(f"Gemini can't be used from this connection: {message}")
    if code == 403:
        return AIConfigError("Google refused this Gemini API key (it may be restricted, disabled or reported "
                             "as leaked). Create a new key in Google AI Studio, put it in .env, and restart "
                             "the app.")
    if code == 404:
        setting = "GEMINI_FALLBACK_MODEL" if model != primary_model else "GEMINI_MODEL"
        return AIConfigError(f"Gemini model '{model}' wasn't found. Check {setting} in .env.")
    if code == 429:
        if is_daily_quota(exc):
            return AIServiceError("Today's free Gemini limit for this model is used up. Try again tomorrow, "
                                  "or set GEMINI_MODEL in .env to another free model and restart the app.",
                                  code="ai_quota_daily")
        return AIServiceError("The free Gemini limit is reached for now. Wait a minute, then try again.",
                              code="rate_limited")
    if code >= 500:
        return AIServiceError("Gemini is busy or having trouble right now (its free tier gets crowded). "
                              "Try again in a minute.", code="ai_busy")
    if code in (400, 413):
        return None
    return AIServiceError(f"The AI service returned an error ({code}). Try again.")


# ---------------------------------------------------------------- reading replies

def read_reply(response: Any) -> tuple[str | None, str]:
    """(JSON text, "") on success, else (None, problem): "blocked", "cut off" or "no answer"."""
    prompt_feedback = getattr(response, "prompt_feedback", None)
    if prompt_feedback is not None and getattr(prompt_feedback, "block_reason", None):
        return None, "blocked"
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return None, "no answer"
    finish = candidates[0].finish_reason
    reason = getattr(finish, "name", str(finish or ""))
    if reason == "MAX_TOKENS":
        return None, "cut off"
    if reason in _BLOCKED:
        return None, "blocked"
    text = response.text
    if not text or not text.strip():
        return None, "no answer"
    return FENCE.sub("", text), ""


def usage_tokens(response: Any) -> tuple[int, int]:
    """(input tokens, output tokens including thinking)."""
    usage = getattr(response, "usage_metadata", None)
    tokens_in = getattr(usage, "prompt_token_count", 0) or 0
    tokens_out = (getattr(usage, "candidates_token_count", 0) or 0) + (getattr(usage, "thoughts_token_count", 0) or 0)
    return tokens_in, tokens_out


def validation_feedback(exc: ValidationError) -> str:
    lines = []
    for error in exc.errors()[:20]:
        where = ".".join(str(part) for part in error.get("loc", ())) or "(root)"
        got = json.dumps(error.get("input"), default=str)[:80]
        lines.append(f"- {where}: {error.get('msg')} (got {got})")
    return ("Your previous reply did not match the required structure:\n" + "\n".join(lines)
            + "\nReply again with the complete, corrected JSON object.")


def schema_part(schema_text: str) -> types.Part:
    """Plain JSON mode: the API isn't enforcing the schema, so spell it out."""
    return types.Part.from_text(
        text="The response schema, as JSON Schema (every property is required; use null where a value "
             f"is not printed):\n{schema_text}")


# ---------------------------------------------------------------- API errors

def _error_body(exc: genai_errors.APIError) -> dict[str, Any]:
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        inner = details.get("error")
        return inner if isinstance(inner, dict) else details
    return {}


def api_message(exc: genai_errors.APIError) -> str:
    message = getattr(exc, "message", None) or _error_body(exc).get("message") or ""
    return " ".join(str(message).split())[:300]


def _detail_items(exc: genai_errors.APIError) -> list[dict[str, Any]]:
    items = _error_body(exc).get("details")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def is_daily_quota(exc: genai_errors.APIError) -> bool:
    text = json.dumps(_detail_items(exc)) + " " + api_message(exc)
    return bool(re.search(r"PerDay|per day|daily", text, re.IGNORECASE))


def retry_delay(exc: genai_errors.APIError) -> float:
    for item in _detail_items(exc):
        match = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(item.get("retryDelay", "")).strip())
        if match:
            return float(match.group(1))
    return DEFAULT_RATE_LIMIT_WAIT


def describe(exc: genai_errors.APIError) -> str:
    """Status and API message only; never the request, which holds the payslip."""
    return f"{exc.code} {getattr(exc, 'status', '') or ''} {api_message(exc)}".strip()
