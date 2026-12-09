"""AWS Bedrock implementation of AIExplainer (used when AI_PROVIDER=bedrock): Amazon Bedrock itself with a
Bedrock API key, or an OpenAI-style AI Gateway in front of it (gateway_client.py).

Same prompts and tools as the Claude provider: each request is forced through one function
(write_explanation) whose parameters come from the Pydantic model, with one retry when the input fails
validation. The words are then checked by the guardrails (services/explanation.py) exactly as before, and
the verdict and every number still come from the loan rules. Only verdict facts and the policy text are
sent: never names or the salary card.
"""
import logging
from typing import Any, TypeVar

import httpx2
from pydantic import BaseModel, ValidationError

from ..errors import AIServiceError
from ..schemas import AIExplanation, AIPolicyAnswer
from .base import AIExplainer, ExplanationResult, PolicyAnswerResult
from .claude_extractor import tool_input_schema
from .gateway_client import DEFAULT_REGION, GatewayCaller
from .prompts import (
    EXPLAIN_TOOL, POLICY_TOOL, explain_message, explain_system_prompt, policy_qa_system_prompt,
    policy_question_message,
)

log = logging.getLogger("loan_evaluator")
Answer = TypeVar("Answer", bound=BaseModel)


class GatewayExplainer(AIExplainer):
    provider = "bedrock"

    def __init__(self, *, base_url: str, api_key: str, model: str, timeout_seconds: float = 60.0,
                 max_tokens: int = 1500, auth_header: str = "Authorization", region: str = DEFAULT_REGION,
                 client: httpx2.Client | None = None):
        self.model = model
        self.max_tokens = max_tokens
        self.caller = GatewayCaller(base_url=base_url, api_key=api_key, model=model, timeout_seconds=timeout_seconds,
                                    auth_header=auth_header, region=region, client=client)
        self.explain_schema = tool_input_schema(AIExplanation)
        self.answer_schema = tool_input_schema(AIPolicyAnswer)

    def explain(self, facts: dict[str, Any], policy_text: str, language: str) -> ExplanationResult:
        system = explain_system_prompt(language, f"Record your answer by calling the {EXPLAIN_TOOL} tool once.")
        explanation = self._ask(AIExplanation, EXPLAIN_TOOL, "Record the explanation of the loan assessment.",
                                self.explain_schema, system, explain_message(facts, policy_text, language))
        return ExplanationResult(explanation=explanation, provider=self.provider, model=self.model)

    def answer_question(self, question: str, policy_text: str, language: str) -> PolicyAnswerResult:
        """Kept so the provider matches the AIExplainer interface; the page no longer asks policy questions."""
        system = policy_qa_system_prompt(language, f"Record your answer by calling the {POLICY_TOOL} tool once.")
        answer = self._ask(AIPolicyAnswer, POLICY_TOOL, "Record the answer to the policy question.",
                           self.answer_schema, system, policy_question_message(question, policy_text, language))
        return PolicyAnswerResult(answer=answer, provider=self.provider, model=self.model)

    def _ask(self, answer_model: type[Answer], tool_name: str, description: str, schema: dict[str, Any],
             system: str, message: str) -> Answer:
        first_turn = {"role": "user", "content": message}
        messages: list[dict[str, Any]] = [first_turn]
        for _ in (1, 2):
            reply = self.caller.ask_json(system=system, messages=messages, tool_name=tool_name,
                                         tool_description=description, schema=schema, max_tokens=self.max_tokens)
            if reply.data is None or reply.cut_off:
                messages = [first_turn]
                continue
            try:
                return answer_model.model_validate(reply.data)
            except ValidationError as exc:
                log.info("%s input failed validation (%d errors); retrying", tool_name, exc.error_count())
                messages = [first_turn, {"role": "assistant", "content": reply.raw},
                            {"role": "user", "content": f"The input failed validation: {exc.errors()[:5]}. Call "
                                                        f"{tool_name} again with the corrected input."}]
        raise AIServiceError("The AI didn't give a usable answer.", code="explanation_failed")
