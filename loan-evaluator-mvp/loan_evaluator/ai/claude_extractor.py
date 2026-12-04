"""Claude implementation of AIExtractor.

One request per file, forced through the record_payslip tool. The tool's input is validated with
Pydantic; if validation fails, the error goes back to Claude as an error tool_result and it gets one
more try. A reply cut off at max_tokens is retried once with a bigger budget instead.
"""
import copy
import json
import logging
import re
from typing import Any, Callable

import anthropic
from pydantic import BaseModel, ValidationError

from ..errors import AIConfigError, AIServiceError, ExtractionFailedError, FileReadError, LoanEvaluatorError
from ..schemas import PayslipExtraction
from ..services.normalizer import NormalizedDocument
from .base import AIExtractor, ExtractionResult
from .prompts import SYSTEM_PROMPT, TOOL_DESCRIPTION, TOOL_NAME, build_user_content

log = logging.getLogger("loan_evaluator")
RETRY_MAX_TOKENS_CAP = 16_000


def tool_input_schema(model: type[BaseModel] = PayslipExtraction) -> dict[str, Any]:
    """Pydantic JSON schema -> self-contained tool schema: $refs inlined, titles/defaults dropped,
    and every property required, so Claude always writes each key (null when not found)."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = copy.deepcopy(defs[node["$ref"].rsplit("/", 1)[-1]])
            siblings = {k: v for k, v in node.items() if k != "$ref"}
            return walk({**target, **siblings})
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in ("title", "default"):
                continue
            if key == "properties":
                out[key] = {name: walk(prop) for name, prop in value.items()}
            else:
                out[key] = walk(value)
        if len(out.get("allOf", [])) == 1:  # {"allOf": [X], "description": ...} -> X + description
            out = {**out.pop("allOf")[0], **out}
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
        return out

    return walk(raw)


class ClaudeExtractor(AIExtractor):
    provider = "claude"

    def __init__(self, *, api_key: str, model: str, timeout_seconds: float = 120.0,
                 max_tokens: int = 8000, client: anthropic.Anthropic | None = None):
        if client is None and not api_key:
            raise AIConfigError("ANTHROPIC_API_KEY is not set. Add it to your .env file and restart the app.")
        self.model = model
        self.max_tokens = max_tokens
        # An explicit timeout also opts out of the SDK's 10-minute guard for non-streaming calls.
        self.client = client or anthropic.Anthropic(api_key=api_key, timeout=timeout_seconds, max_retries=2)
        self.tool = {"name": TOOL_NAME, "description": TOOL_DESCRIPTION, "input_schema": tool_input_schema()}

    def extract(self, document: NormalizedDocument) -> ExtractionResult:
        first_turn = {"role": "user", "content": build_user_content(document)}
        messages: list[dict[str, Any]] = [first_turn]
        max_tokens = self.max_tokens
        tokens_in = tokens_out = 0
        problem = "no answer"

        for attempt in (1, 2):
            response = self._create(messages, max_tokens)
            tokens_in += _input_tokens(response.usage)
            tokens_out += getattr(response.usage, "output_tokens", 0) or 0

            if response.stop_reason == "max_tokens":
                problem = "cut off"
                max_tokens = min(max_tokens * 2, RETRY_MAX_TOKENS_CAP)
                messages = [first_turn]
                continue
            tool_use = next(
                (b for b in response.content if getattr(b, "type", "") == "tool_use" and b.name == TOOL_NAME), None
            )
            if tool_use is None:
                problem = "refused" if response.stop_reason == "refusal" else "no answer"
                messages = [first_turn]
                continue
            try:
                extraction = PayslipExtraction.model_validate(tool_use.input)
            except ValidationError as exc:
                problem = "invalid"
                log.info("record_payslip input failed validation (%d errors); retrying", exc.error_count())
                messages = [
                    first_turn,
                    {"role": "assistant", "content": [
                        {"type": "tool_use", "id": tool_use.id, "name": tool_use.name, "input": tool_use.input}
                    ]},
                    {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": tool_use.id, "is_error": True,
                         "content": _validation_feedback(exc)}
                    ]},
                ]
                continue
            return ExtractionResult(extraction=extraction, provider=self.provider, model=self.model,
                                    attempts=attempt, input_tokens=tokens_in, output_tokens=tokens_out)

        raise ExtractionFailedError(_FAILURE_MESSAGES[problem])

    def _create(self, messages: list[dict[str, Any]], max_tokens: int) -> Any:
        return call_claude(
            self.client,
            model=self.model,
            request={
                "max_tokens": max_tokens,
                "system": [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
                "tools": [self.tool],
                "tool_choice": {"type": "tool", "name": TOOL_NAME},
                "messages": messages,
            },
            bad_request=lambda: FileReadError(
                "The AI service couldn't read this file. If it's a PDF, open it and use Print > Save as PDF to "
                "make a clean copy, then upload that.",
                code="ai_rejected_file",
            ),
            too_large=lambda: FileReadError(
                "This file is too large for the AI service. Upload one employee's salary card.",
                code="too_large_for_ai",
            ),
            timeout_message="The AI took too long to answer. Try again; scanned PDFs can take longer.",
        )


def call_claude(client: anthropic.Anthropic, *, model: str, request: dict[str, Any],
                bad_request: Callable[[], LoanEvaluatorError], too_large: Callable[[], LoanEvaluatorError],
                timeout_message: str = "The AI took too long to answer. Try again.") -> Any:
    """One Messages API call, with every API error turned into a message HR can act on.
    Shared by the salary-card reader and the loan explainer; each words its own bad-request message."""
    try:
        return client.messages.create(model=model, **request)
    except anthropic.AuthenticationError as exc:
        raise AIConfigError(
            "The Anthropic API key was rejected. Check that ANTHROPIC_API_KEY in .env holds the whole key and "
            "nothing else, then restart the app."
        ) from exc
    except anthropic.PermissionDeniedError as exc:
        raise AIConfigError(
            f"This API key isn't allowed to use {model}. Check AI_MODEL in .env and your Anthropic workspace."
        ) from exc
    except anthropic.NotFoundError as exc:
        raise AIConfigError(f"Model '{model}' wasn't found. Check AI_MODEL in .env.") from exc
    except anthropic.RateLimitError as exc:
        raise AIServiceError("The AI service is limiting requests right now. Wait a minute, then try again.",
                             code="rate_limited") from exc
    except anthropic.ContentTooLargeError as exc:
        raise too_large() from exc
    except anthropic.BadRequestError as exc:
        log.warning("Anthropic rejected the request: %s", _describe(exc))
        if _BILLING_PROBLEM.search(_api_message(exc)):  # spend limits and low credit come back as 400
            raise _billing_error(exc) from exc
        raise bad_request() from exc
    except anthropic.APITimeoutError as exc:
        raise AIServiceError(timeout_message, code="ai_timeout") from exc
    except anthropic.APIConnectionError as exc:
        raise AIServiceError("Couldn't reach the AI service. Check the internet connection and try again.",
                             code="ai_unreachable") from exc
    except anthropic.InternalServerError as exc:
        raise AIServiceError("The AI service is busy or having trouble. Try again in a moment.",
                             code="ai_busy") from exc
    except anthropic.APIStatusError as exc:
        log.warning("Anthropic API error: %s", _describe(exc))
        if exc.status_code == 402:  # billing_error; checked by status so any 2.x SDK version works
            raise _billing_error(exc) from exc
        raise AIServiceError(f"The AI service returned an error ({exc.status_code}). Try again.") from exc


_FAILURE_MESSAGES = {
    "cut off": "This salary card has more lines than the AI could read in one pass. Try a file with just one payslip.",
    "invalid": "The AI's answer didn't pass validation twice. Try again, or upload a clearer copy of the file.",
    "refused": "The AI declined to read this file.",
    "no answer": "The AI didn't return any data for this file. Try again.",
}


def _input_tokens(usage: Any) -> int:
    return sum(getattr(usage, name, 0) or 0
               for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))


def _validation_feedback(exc: ValidationError) -> str:
    lines = []
    for error in exc.errors()[:20]:
        where = ".".join(str(part) for part in error.get("loc", ())) or "(root)"
        got = json.dumps(error.get("input"), default=str)[:80]
        lines.append(f"- {where}: {error.get('msg')} (got {got})")
    return ("Your record_payslip input failed validation:\n" + "\n".join(lines)
            + "\nCall record_payslip again with the complete, corrected input.")


def _describe(exc: anthropic.APIStatusError) -> str:
    """Status and API message only; never the request body, which holds the payslip."""
    message = str(getattr(exc, "message", "") or exc)
    return f"{exc.status_code} {message[:300]}"


_BILLING_PROBLEM = re.compile(r"credit balance|billing|payment|usage limit|spend limit|purchase credits", re.IGNORECASE)


def _api_message(exc: anthropic.APIStatusError) -> str:
    """The API's own error sentence (from {"error": {"message": ...}}), without the payslip."""
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return " ".join(str(message or getattr(exc, "message", "") or "").split())[:300]


def _billing_error(exc: anthropic.APIStatusError) -> AIConfigError:
    reason = _api_message(exc) if _BILLING_PROBLEM.search(_api_message(exc)) else ""
    return AIConfigError(
        "The Anthropic account behind this API key can't be used right now (no credit left or a spend limit "
        f"reached). Check billing in the Claude Console at platform.claude.com. {reason}".strip(),
        code="ai_billing",
    )
