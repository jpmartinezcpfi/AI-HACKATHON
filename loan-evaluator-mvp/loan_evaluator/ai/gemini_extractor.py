"""Gemini implementation of AIExtractor. Works on Google's free tier (key from Google AI Studio).

One generate_content call per file. The reply is forced to JSON that follows a JSON Schema generated
from PayslipExtraction, then validated with Pydantic. If validation fails, the call is repeated once with
the errors added to the request.

Free-tier problems (schema refused, per-minute limit, busy model, daily limit) are recovered from by
GeminiCaller in gemini_common.py, shared with the loan explainer. When the fallback model read the file,
HR sees a note saying so.

On the free tier, Google may use what is sent to improve its products, so use fake payslips there.
"""
import json
import logging
import time
from typing import Callable

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import ValidationError

from ..errors import AIConfigError, AIServiceError, ExtractionFailedError, FileReadError
from ..schemas import PayslipExtraction
from ..services.normalizer import NormalizedDocument
from .base import AIExtractor, ExtractionResult
from .claude_extractor import tool_input_schema
from .gemini_common import (
    CallState, GeminiCaller, api_message, make_client, read_reply, resolve_fallback, schema_part, translate_common,
    usage_tokens, validation_feedback,
)
from .prompts import JSON_ANSWER, JSON_SYSTEM_PROMPT, pdf_message, spreadsheet_message

log = logging.getLogger("loan_evaluator")

_FAILURE_MESSAGES = {
    "cut off": "This salary card has more lines than the AI could read in one pass. Try a file with just one payslip.",
    "invalid": "The AI's answer didn't pass validation twice. Try again, or upload a clearer copy of the file.",
    "blocked": "Gemini's safety filter stopped its answer for this file. Try again, or try another file.",
    "no answer": "The AI didn't return any data for this file. Try again.",
}


class GeminiExtractor(AIExtractor):
    provider = "gemini"

    def __init__(self, *, api_key: str, model: str, timeout_seconds: float = 120.0,
                 fallback_model: str | None = None, client: genai.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        if client is None and not api_key:
            raise AIConfigError("GEMINI_API_KEY is not set. Add it to your .env file and restart the app.")
        self.model = model
        self.fallback_model = resolve_fallback(model, fallback_model)
        self.client = client or make_client(api_key, timeout_seconds)
        self.caller = GeminiCaller(client=self.client, model=model, fallback_model=self.fallback_model, sleep=sleep)
        self.schema = tool_input_schema()
        log.warning("Using Gemini (%s, fallback %s). On the free tier, Google may use uploaded files to improve "
                    "its products, so upload fake or sample payslips only.", model, self.fallback_model or "none")

    def extract(self, document: NormalizedDocument) -> ExtractionResult:
        state = CallState(model=self.model)
        feedback: str | None = None
        tokens_in = tokens_out = 0
        problem = "no answer"

        for attempt in (1, 2):
            response = self.caller.generate(
                state,
                system_instruction=JSON_SYSTEM_PROMPT,
                schema=self.schema,
                parts=lambda schema_text: _parts(document, feedback, schema_text),
                translate=lambda exc, model: self._translate(exc, document, model),
                timeout_message="The AI took too long to answer. Try again; scanned PDFs can take longer.",
            )
            used_in, used_out = usage_tokens(response)
            tokens_in += used_in
            tokens_out += used_out

            raw, problem = read_reply(response)
            if problem in ("cut off", "blocked"):
                break  # asking again the same way won't change these
            if raw is None:
                continue
            try:
                extraction = PayslipExtraction.model_validate(json.loads(raw))
            except json.JSONDecodeError as exc:
                problem = "invalid"
                feedback = (f"Your previous reply was not valid JSON ({exc.msg} at character {exc.pos}). "
                            "Reply again with only the complete JSON object.")
                continue
            except ValidationError as exc:
                problem = "invalid"
                log.info("Gemini reply failed validation (%d errors); retrying", exc.error_count())
                feedback = validation_feedback(exc)
                continue
            if state.fell_back:
                extraction.notes.append(f"Read with {state.model} because {self.model} was busy or out of "
                                        "free requests. Check the values a little more carefully.")
            return ExtractionResult(extraction=extraction, provider=self.provider, model=state.model,
                                    attempts=attempt, input_tokens=tokens_in, output_tokens=tokens_out)

        raise ExtractionFailedError(_FAILURE_MESSAGES[problem])

    def _translate(self, exc: genai_errors.APIError, document: NormalizedDocument, model: str) -> Exception:
        """Turn a Gemini API error into a message HR can act on."""
        common = translate_common(exc, model=model, primary_model=self.model)
        if common is not None:
            return common
        if exc.code == 413:
            return FileReadError("This file is too large for the AI service. Upload one employee's salary card.",
                                 code="too_large_for_ai")
        if exc.code == 400:
            message = api_message(exc)
            reason = f" Gemini said: {message}" if message else ""
            hint = (" If it's a PDF, open it and use Print > Save as PDF to make a clean copy, then upload that."
                    if document.kind == "pdf" else "")
            return FileReadError(f"The AI service couldn't process this file.{reason}{hint}",
                                 code="ai_rejected_file")
        return AIServiceError(f"The AI service returned an error ({exc.code}). Try again.")


def _parts(document: NormalizedDocument, feedback: str | None, schema_text: str | None) -> list[types.Part]:
    if document.kind == "pdf":
        parts = [types.Part.from_bytes(data=document.pdf_bytes or b"", mime_type="application/pdf"),
                 types.Part.from_text(text=pdf_message(JSON_ANSWER))]
    else:
        parts = [types.Part.from_text(text=spreadsheet_message(document, JSON_ANSWER))]
    if schema_text:
        parts.append(schema_part(schema_text))
    if feedback:
        parts.append(types.Part.from_text(text=feedback))
    return parts