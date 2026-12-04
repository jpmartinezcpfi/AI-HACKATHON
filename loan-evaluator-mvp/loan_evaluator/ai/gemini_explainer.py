"""Gemini implementation of AIExplainer: puts a verdict into words and answers policy questions.

Same client rules as the salary-card reader (gemini_common.GeminiCaller): JSON forced by a schema made
from the Pydantic model, a validation retry, and the free-tier recovery (schema fallback, per-minute wait,
fallback model). Only verdict facts and the policy text are sent: never names or the salary card itself.
"""
import json
import logging
import time
from typing import Any, Callable, TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ValidationError

from ..errors import AIConfigError, AIServiceError
from ..schemas import AIExplanation, AIPolicyAnswer
from .base import AIExplainer, ExplanationResult, PolicyAnswerResult
from .claude_extractor import tool_input_schema
from .gemini_common import (
    CallState, GeminiCaller, make_client, read_reply, resolve_fallback, schema_part, translate_common,
    validation_feedback,
)
from .prompts import explain_message, explain_system_prompt, policy_qa_system_prompt, policy_question_message

log = logging.getLogger("loan_evaluator")
Answer = TypeVar("Answer", bound=BaseModel)

_FAILURE_MESSAGES = {
    "cut off": "The AI's answer was cut off.",
    "invalid": "The AI's answer didn't have the expected shape.",
    "blocked": "Gemini's safety filter stopped its answer.",
    "no answer": "The AI didn't answer.",
}


class GeminiExplainer(AIExplainer):
    provider = "gemini"

    def __init__(self, *, api_key: str, model: str, timeout_seconds: float = 60.0,
                 fallback_model: str | None = None, client: genai.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        if client is None and not api_key:
            raise AIConfigError("GEMINI_API_KEY is not set. Add it to your .env file and restart the app.")
        self.model = model
        self.fallback_model = resolve_fallback(model, fallback_model)
        self.client = client or make_client(api_key, timeout_seconds)
        self.caller = GeminiCaller(client=self.client, model=model, fallback_model=self.fallback_model, sleep=sleep)
        self.explanation_schema = tool_input_schema(AIExplanation)
        self.answer_schema = tool_input_schema(AIPolicyAnswer)

    def explain(self, facts: dict[str, Any], policy_text: str, language: str) -> ExplanationResult:
        explanation, model = self._ask(AIExplanation, self.explanation_schema, explain_system_prompt(language),
                                       explain_message(facts, policy_text, language))
        note = f"Written by {model} because {self.model} was busy." if model != self.model else None
        return ExplanationResult(explanation=explanation, provider=self.provider, model=model, note=note)

    def answer_question(self, question: str, policy_text: str, language: str) -> PolicyAnswerResult:
        answer, model = self._ask(AIPolicyAnswer, self.answer_schema, policy_qa_system_prompt(language),
                                  policy_question_message(question, policy_text, language))
        return PolicyAnswerResult(answer=answer, provider=self.provider, model=model)

    def _ask(self, answer_model: type[Answer], schema: dict[str, Any], system: str, message: str) -> tuple[Answer, str]:
        state = CallState(model=self.model)
        feedback: str | None = None
        problem = "no answer"
        for _ in (1, 2):
            response = self.caller.generate(
                state,
                system_instruction=system,
                schema=schema,
                parts=lambda schema_text: _parts(message, feedback, schema_text),
                translate=self._translate,
                timeout_message="The AI took too long to answer.",
            )
            raw, problem = read_reply(response)
            if problem in ("cut off", "blocked"):
                break
            if raw is None:
                continue
            try:
                return answer_model.model_validate(json.loads(raw)), state.model
            except json.JSONDecodeError as exc:
                problem = "invalid"
                feedback = (f"Your previous reply was not valid JSON ({exc.msg} at character {exc.pos}). "
                            "Reply again with only the complete JSON object.")
            except ValidationError as exc:
                problem = "invalid"
                log.info("Gemini explanation failed validation (%d errors); retrying", exc.error_count())
                feedback = validation_feedback(exc)
        raise AIServiceError(_FAILURE_MESSAGES[problem], code="explanation_failed")

    def _translate(self, exc: genai_errors.APIError, model: str) -> Exception:
        common = translate_common(exc, model=model, primary_model=self.model)
        if common is not None:
            return common
        return AIServiceError("The AI couldn't write an answer for this request.", code="explanation_failed")


def _parts(message: str, feedback: str | None, schema_text: str | None) -> list[types.Part]:
    parts = [types.Part.from_text(text=message)]
    if schema_text:
        parts.append(schema_part(schema_text))
    if feedback:
        parts.append(types.Part.from_text(text=feedback))
    return parts
