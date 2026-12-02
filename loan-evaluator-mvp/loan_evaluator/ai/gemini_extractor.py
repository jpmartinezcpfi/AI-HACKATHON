"""Gemini implementation of AIExtractor. Works on Google's free tier (key from Google AI Studio).

One generate_content call per file. The reply is forced to JSON that follows a JSON Schema generated
from PayslipExtraction, then validated with Pydantic. If validation fails, the call is repeated once with
the errors added to the request.

Free-tier problems are recovered from where possible:
- the API refuses the schema, or fails with 500 INTERNAL while using it: the call is repeated in plain
  JSON mode, with the schema written into the request instead;
- the model stays busy (5xx after the SDK's own retries) or its daily limit is used up: the call is
  repeated once on a fallback model (GEMINI_FALLBACK_MODEL, default gemini-3.5-flash-lite), which has
  its own capacity and quota, and HR sees a note saying so;
- a per-minute limit is waited out once.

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

from ..errors import AIConfigError, AIServiceError, ExtractionFailedError, FileReadError
from ..schemas import PayslipExtraction
from ..services.normalizer import NormalizedDocument
from .base import AIExtractor, ExtractionResult
from .claude_extractor import tool_input_schema
from .prompts import JSON_ANSWER, JSON_SYSTEM_PROMPT, pdf_message, spreadsheet_message

log = logging.getLogger("loan_evaluator")

DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"
MAX_RATE_LIMIT_WAIT = 45.0  # seconds; a per-minute limit clears within a minute
DEFAULT_RATE_LIMIT_WAIT = 20.0
_SERVER_RETRY_CODES = [408, 500, 502, 503, 504]  # retried by the SDK; 429 is handled here
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_BLOCKED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}
_SCHEMA_PROBLEM = re.compile(r"schema|too many states|constraint", re.IGNORECASE)

_FAILURE_MESSAGES = {
    "cut off": "This salary card has more lines than the AI could read in one pass. Try a file with just one payslip.",
    "invalid": "The AI's answer didn't pass validation twice. Try again, or upload a clearer copy of the file.",
    "blocked": "Gemini's safety filter stopped its answer for this file. Try again, or try another file.",
    "no answer": "The AI didn't return any data for this file. Try again.",
}


@dataclass
class _CallState:
    """How the current file is being read; kept across the validation retry."""

    model: str
    use_schema: bool = True
    waited: bool = False
    fell_back: bool = False


class GeminiExtractor(AIExtractor):
    provider = "gemini"

    def __init__(self, *, api_key: str, model: str, timeout_seconds: float = 120.0,
                 fallback_model: str | None = None, client: genai.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        if client is None and not api_key:
            raise AIConfigError("GEMINI_API_KEY is not set. Add it to your .env file and restart the app.")
        self.model = model
        if fallback_model is None:
            fallback_model = os.getenv("GEMINI_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL)
        fallback_model = fallback_model.strip()
        self.fallback_model = fallback_model if fallback_model and fallback_model != model else None
        self._sleep = sleep
        self.client = client or genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(timeout_seconds * 1000),  # milliseconds
                retry_options=types.HttpRetryOptions(attempts=3, http_status_codes=_SERVER_RETRY_CODES),
            ),
        )
        self.schema = tool_input_schema()
        self.schema_text = json.dumps(self.schema, separators=(",", ":"))
        log.warning("Using Gemini (%s, fallback %s). On the free tier, Google may use uploaded files to improve "
                    "its products, so upload fake or sample payslips only.", model, self.fallback_model or "none")

    def extract(self, document: NormalizedDocument) -> ExtractionResult:
        state = _CallState(model=self.model)
        feedback: str | None = None
        tokens_in = tokens_out = 0
        problem = "no answer"

        for attempt in (1, 2):
            response = self._generate(document, feedback, state)
            usage = getattr(response, "usage_metadata", None)
            tokens_in += getattr(usage, "prompt_token_count", 0) or 0
            tokens_out += (getattr(usage, "candidates_token_count", 0) or 0) + (
                getattr(usage, "thoughts_token_count", 0) or 0)

            raw, problem = _read_reply(response)
            if problem in ("cut off", "blocked"):
                break  # asking again the same way won't change these
            if raw is None:
                continue
            try:
                extraction = PayslipExtraction.model_validate(json.loads(_FENCE.sub("", raw)))
            except json.JSONDecodeError as exc:
                problem = "invalid"
                feedback = (f"Your previous reply was not valid JSON ({exc.msg} at character {exc.pos}). "
                            "Reply again with only the complete JSON object.")
                continue
            except ValidationError as exc:
                problem = "invalid"
                log.info("Gemini reply failed validation (%d errors); retrying", exc.error_count())
                feedback = _validation_feedback(exc)
                continue
            if state.fell_back:
                extraction.notes.append(f"Read with {state.model} because {self.model} was busy or out of "
                                        "free requests. Check the values a little more carefully.")
            return ExtractionResult(extraction=extraction, provider=self.provider, model=state.model,
                                    attempts=attempt, input_tokens=tokens_in, output_tokens=tokens_out)

        raise ExtractionFailedError(_FAILURE_MESSAGES[problem])

    # ---------------------------------------------------------------- API call

    def _generate(self, document: NormalizedDocument, feedback: str | None, state: _CallState) -> Any:
        while True:
            schema_text = None if state.use_schema else self.schema_text
            contents = [types.Content(role="user", parts=_parts(document, feedback, schema_text))]
            config = types.GenerateContentConfig(
                system_instruction=JSON_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_json_schema=self.schema if state.use_schema else None,
            )
            try:
                return self.client.models.generate_content(model=state.model, contents=contents, config=config)
            except genai_errors.APIError as exc:
                code = exc.code or 0
                schema_refused = code == 400 and _SCHEMA_PROBLEM.search(_api_message(exc))
                if state.use_schema and (schema_refused or code == 500):
                    log.warning("Gemini failed with the response schema (%s); retrying in plain JSON mode",
                                _describe(exc))
                    state.use_schema = False
                    continue
                if code == 429 and not state.waited and not _is_daily_quota(exc):
                    wait = min(_retry_delay(exc), MAX_RATE_LIMIT_WAIT)
                    log.info("Gemini per-minute limit reached; waiting %.0f s before retrying", wait)
                    self._sleep(wait)
                    state.waited = True
                    continue
                busy = code >= 500 or (code == 429 and _is_daily_quota(exc))
                if busy and self.fallback_model and not state.fell_back:
                    log.warning("Gemini model %s unavailable (%s); trying %s", state.model, _describe(exc),
                                self.fallback_model)
                    state.model, state.fell_back, state.waited = self.fallback_model, True, False
                    continue
                raise self._translate(exc, document, state.model) from exc
            except httpx2.TimeoutException as exc:
                raise AIServiceError("The AI took too long to answer. Try again; scanned PDFs can take longer.",
                                     code="ai_timeout") from exc
            except httpx2.TransportError as exc:
                raise AIServiceError("Couldn't reach the AI service. Check the internet connection and try again.",
                                     code="ai_unreachable") from exc

    def _translate(self, exc: genai_errors.APIError, document: NormalizedDocument, model: str) -> Exception:
        """Turn a Gemini API error into a message HR can act on."""
        log.warning("Gemini API error: %s", _describe(exc))
        message = _api_message(exc)
        code = exc.code or 0
        if code in (400, 401) and re.search(r"API key", message, re.IGNORECASE):
            return AIConfigError("The Gemini API key was rejected. Check that GEMINI_API_KEY in .env holds the "
                                 "whole key and nothing else, then restart the app.")
        if code in (400, 403) and re.search(r"location|country|region|free tier is not available",
                                            message, re.IGNORECASE):
            return AIConfigError(f"Gemini can't be used from this connection: {message}")
        if code == 403:
            return AIConfigError("Google refused this Gemini API key (it may be restricted, disabled or reported "
                                 "as leaked). Create a new key in Google AI Studio, put it in .env, and restart "
                                 "the app.")
        if code == 404:
            setting = "GEMINI_FALLBACK_MODEL" if model != self.model else "GEMINI_MODEL"
            return AIConfigError(f"Gemini model '{model}' wasn't found. Check {setting} in .env.")
        if code == 429:
            if _is_daily_quota(exc):
                return AIServiceError("Today's free Gemini limit for this model is used up. Try again tomorrow, "
                                      "or set GEMINI_MODEL in .env to another free model and restart the app.",
                                      code="ai_quota_daily")
            return AIServiceError("The free Gemini limit is reached for now. Wait a minute, then try again.",
                                  code="rate_limited")
        if code == 413:
            return FileReadError("This file is too large for the AI service. Upload one employee's salary card.",
                                 code="too_large_for_ai")
        if code >= 500:
            return AIServiceError("Gemini is busy or having trouble right now (its free tier gets crowded). "
                                  "Try again in a minute.", code="ai_busy")
        if code == 400:
            reason = f" Gemini said: {message}" if message else ""
            hint = (" If it's a PDF, open it and use Print > Save as PDF to make a clean copy, then upload that."
                    if document.kind == "pdf" else "")
            return FileReadError(f"The AI service couldn't process this file.{reason}{hint}",
                                 code="ai_rejected_file")
        return AIServiceError(f"The AI service returned an error ({code}). Try again.")


# ---------------------------------------------------------------- helpers

def _parts(document: NormalizedDocument, feedback: str | None, schema_text: str | None) -> list[types.Part]:
    if document.kind == "pdf":
        parts = [types.Part.from_bytes(data=document.pdf_bytes or b"", mime_type="application/pdf"),
                 types.Part.from_text(text=pdf_message(JSON_ANSWER))]
    else:
        parts = [types.Part.from_text(text=spreadsheet_message(document, JSON_ANSWER))]
    if schema_text:  # plain JSON mode: the API isn't enforcing the schema, so spell it out
        parts.append(types.Part.from_text(
            text="The response schema, as JSON Schema (every property is required; use null where a value "
                 f"is not printed):\n{schema_text}"))
    if feedback:
        parts.append(types.Part.from_text(text=feedback))
    return parts


def _read_reply(response: Any) -> tuple[str | None, str]:
    """(JSON text, "") on success, else (None, problem)."""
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
    return text, ""


def _validation_feedback(exc: ValidationError) -> str:
    lines = []
    for error in exc.errors()[:20]:
        where = ".".join(str(part) for part in error.get("loc", ())) or "(root)"
        got = json.dumps(error.get("input"), default=str)[:80]
        lines.append(f"- {where}: {error.get('msg')} (got {got})")
    return ("Your previous reply did not match the required structure:\n" + "\n".join(lines)
            + "\nReply again with the complete, corrected JSON object.")


def _error_body(exc: genai_errors.APIError) -> dict[str, Any]:
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        inner = details.get("error")
        return inner if isinstance(inner, dict) else details
    return {}


def _api_message(exc: genai_errors.APIError) -> str:
    message = getattr(exc, "message", None) or _error_body(exc).get("message") or ""
    return " ".join(str(message).split())[:300]


def _detail_items(exc: genai_errors.APIError) -> list[dict[str, Any]]:
    items = _error_body(exc).get("details")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _is_daily_quota(exc: genai_errors.APIError) -> bool:
    text = json.dumps(_detail_items(exc)) + " " + _api_message(exc)
    return bool(re.search(r"PerDay|per day|daily", text, re.IGNORECASE))


def _retry_delay(exc: genai_errors.APIError) -> float:
    for item in _detail_items(exc):
        match = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(item.get("retryDelay", "")).strip())
        if match:
            return float(match.group(1))
    return DEFAULT_RATE_LIMIT_WAIT


def _describe(exc: genai_errors.APIError) -> str:
    """Status and API message only; never the request, which holds the payslip."""
    return f"{exc.code} {getattr(exc, 'status', '') or ''} {_api_message(exc)}".strip()