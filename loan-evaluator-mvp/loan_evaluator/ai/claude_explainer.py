"""Claude implementation of AIExplainer (used when AI_PROVIDER=claude).

Each request is forced through one tool (write_explanation or answer_policy_question) whose input schema
comes from the Pydantic model. A tool input that fails validation goes back to Claude as an error
tool_result for one more try. Only verdict facts and the policy text are sent: never names.
"""
import logging
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from ..errors import AIConfigError, AIServiceError
from ..schemas import AIExplanation, AIPolicyAnswer
from .base import AIExplainer, ExplanationResult, PolicyAnswerResult
from .claude_extractor import call_claude, tool_input_schema
from .prompts import (
    EXPLAIN_TOOL, POLICY_TOOL, explain_message, explain_system_prompt, policy_qa_system_prompt,
    policy_question_message,
)

log = logging.getLogger("loan_evaluator")
Answer = TypeVar("Answer", bound=BaseModel)


class ClaudeExplainer(AIExplainer):
    provider = "claude"

    def __init__(self, *, api_key: str, model: str, timeout_seconds: float = 60.0, max_tokens: int = 1500,
                 client: anthropic.Anthropic | None = None):
        if client is None and not api_key:
            raise AIConfigError("ANTHROPIC_API_KEY is not set. Add it to your .env file and restart the app.")
        self.model = model
        self.max_tokens = max_tokens
        self.client = client or anthropic.Anthropic(api_key=api_key, timeout=timeout_seconds, max_retries=2)
        self.explain_tool = {"name": EXPLAIN_TOOL, "description": "Record the explanation of the loan assessment.",
                             "input_schema": tool_input_schema(AIExplanation)}
        self.policy_tool = {"name": POLICY_TOOL, "description": "Record the answer to the policy question.",
                            "input_schema": tool_input_schema(AIPolicyAnswer)}

    def explain(self, facts: dict[str, Any], policy_text: str, language: str) -> ExplanationResult:
        system = explain_system_prompt(language, f"Record your answer by calling the {EXPLAIN_TOOL} tool once.")
        explanation = self._ask(AIExplanation, self.explain_tool, system, explain_message(facts, policy_text, language))
        return ExplanationResult(explanation=explanation, provider=self.provider, model=self.model)

    def answer_question(self, question: str, policy_text: str, language: str) -> PolicyAnswerResult:
        system = policy_qa_system_prompt(language, f"Record your answer by calling the {POLICY_TOOL} tool once.")
        answer = self._ask(AIPolicyAnswer, self.policy_tool, system,
                           policy_question_message(question, policy_text, language))
        return PolicyAnswerResult(answer=answer, provider=self.provider, model=self.model)

    def _ask(self, answer_model: type[Answer], tool: dict[str, Any], system: str, message: str) -> Answer:
        first_turn = {"role": "user", "content": [{"type": "text", "text": message}]}
        messages: list[dict[str, Any]] = [first_turn]
        for _ in (1, 2):
            response = call_claude(
                self.client,
                model=self.model,
                request={"max_tokens": self.max_tokens, "system": system, "tools": [tool],
                         "tool_choice": {"type": "tool", "name": tool["name"]}, "messages": messages},
                bad_request=lambda: AIServiceError("The AI couldn't write an answer for this request.",
                                                   code="explanation_failed"),
                too_large=lambda: AIServiceError("The loan policy text is too long for the AI service.",
                                                 code="explanation_failed"),
                timeout_message="The AI took too long to answer.",
            )
            tool_use = next((b for b in response.content
                             if getattr(b, "type", "") == "tool_use" and b.name == tool["name"]), None)
            if tool_use is None:
                messages = [first_turn]
                continue
            try:
                return answer_model.model_validate(tool_use.input)
            except ValidationError as exc:
                log.info("%s input failed validation (%d errors); retrying", tool["name"], exc.error_count())
                messages = [
                    first_turn,
                    {"role": "assistant", "content": [
                        {"type": "tool_use", "id": tool_use.id, "name": tool_use.name, "input": tool_use.input}]},
                    {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": tool_use.id, "is_error": True,
                         "content": f"The input failed validation: {exc.errors()[:5]}. Call {tool['name']} again "
                                    "with the corrected input."}]},
                ]
        raise AIServiceError("The AI didn't give a usable answer.", code="explanation_failed")
