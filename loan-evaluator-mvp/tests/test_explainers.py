"""The AI explainers (Gemini and Claude) and Claude's error messages, against mocked HTTP APIs."""
import json

import anthropic
import httpx2
import pytest

from loan_evaluator.ai.claude_explainer import ClaudeExplainer
from loan_evaluator.ai.claude_extractor import ClaudeExtractor
from loan_evaluator.ai.gemini_explainer import GeminiExplainer
from loan_evaluator.errors import AIConfigError, LoanEvaluatorError
from tests.sample_policy import sample_policy_text
from loan_evaluator.services.affordability import AssessmentInput, assess
from loan_evaluator.services.explanation import build_facts
from loan_evaluator.services.normalizer import normalize_upload

from .conftest import FALLBACK, PRIMARY, TODAY, D, GeminiMock, gemini_error, gemini_ok, gemini_quota

POLICY_TEXT = sample_policy_text()
WORDS = {"headline": "The loan fits the policy",
         "explanation": "A monthly installment of ₱4,500.00 keeps deductions at 38.0% of net pay, within the 40% limit.",
         "counter_offer_sentence": None, "policy_reference": "3. Deduction limit"}
ANSWER = {"covered": True, "answer": "The longest term is 24 months.", "section": "4. Loan terms"}
OVERLOADED = gemini_error(503, "UNAVAILABLE", "The model is overloaded.")


@pytest.fixture
def facts(policy):
    assessment = assess(AssessmentInput(pay_base=D("25000"), existing_deductions=D("5000"), amount=D("54000"),
                                        term_months=12, today=TODAY), policy)
    return build_facts(assessment, policy)


def gemini(mock: GeminiMock, fallback: str = FALLBACK) -> GeminiExplainer:
    return GeminiExplainer(api_key="", model=PRIMARY, client=mock.client(), sleep=mock.sleeps.append,
                           fallback_model=fallback)


# ---------------------------------------------------------------- Gemini

def test_gemini_explains_from_the_facts_and_the_policy(facts):
    mock = GeminiMock(gemini_ok(WORDS))
    result = gemini(mock).explain(facts, POLICY_TEXT, "en")
    assert result.explanation.headline == "The loan fits the policy" and result.model == PRIMARY and result.note is None
    sent = mock.body()
    text = sent["contents"][0]["parts"][0]["text"]
    assert "<facts>" in text and '"verdict": "AFFORDABLE"' in text and "## 3. Deduction limit" in text
    assert "Never change, soften or question the verdict" in sent["systemInstruction"]["parts"][0]["text"]
    schema = sent["generationConfig"]["responseJsonSchema"]
    assert set(schema["required"]) == {"headline", "explanation", "counter_offer_sentence", "policy_reference"}


def test_gemini_taglish_request(facts):
    mock = GeminiMock(gemini_ok(WORDS))
    gemini(mock).explain(facts, POLICY_TEXT, "tl")
    assert "Taglish" in mock.body()["systemInstruction"]["parts"][0]["text"]
    assert mock.body()["contents"][0]["parts"][0]["text"].endswith("Explain this result for HR in Taglish.")


def test_gemini_answers_policy_questions():
    mock = GeminiMock(gemini_ok(ANSWER))
    result = gemini(mock).answer_question("What is the longest term?", POLICY_TEXT, "en")
    assert result.answer.covered and result.answer.section == "4. Loan terms"
    text = mock.body()["contents"][0]["parts"][0]["text"]
    assert "<question>\nWhat is the longest term?\n</question>" in text


def test_gemini_validation_retry(facts):
    mock = GeminiMock(gemini_ok({"headline": "x"}), gemini_ok(WORDS))
    result = gemini(mock).explain(facts, POLICY_TEXT, "en")
    assert result.explanation.explanation.startswith("A monthly installment")
    assert mock.body(1)["contents"][0]["parts"][-1]["text"].startswith("Your previous reply did not match")


def test_gemini_too_long_answer_is_rejected_then_retried(facts):
    mock = GeminiMock(gemini_ok({**WORDS, "explanation": "x" * 701}), gemini_ok(WORDS))
    assert gemini(mock).explain(facts, POLICY_TEXT, "en").explanation.headline == "The loan fits the policy"


def test_gemini_busy_falls_back_with_a_note(facts):
    mock = GeminiMock(OVERLOADED, OVERLOADED, OVERLOADED, gemini_ok(WORDS))
    result = gemini(mock).explain(facts, POLICY_TEXT, "en")
    assert mock.models() == [PRIMARY] * 3 + [FALLBACK]
    assert result.model == FALLBACK and result.note == f"Written by {FALLBACK} because {PRIMARY} was busy."


@pytest.mark.parametrize("responses, code", [
    ([gemini_error(400, "INVALID_ARGUMENT", "Request contains an invalid argument.")], "explanation_failed"),
    ([gemini_quota("Day", "3600s"), gemini_quota("Day", "3600s")], "ai_quota_daily"),
    ([gemini_ok(text="", finish="SAFETY")], "explanation_failed"),
    ([gemini_ok(text="not json"), gemini_ok(text="still not json")], "explanation_failed"),
    ([gemini_error(400, "INVALID_ARGUMENT", "API key not valid.")], "ai_not_configured"),
])
def test_gemini_errors(facts, responses, code):
    with pytest.raises(LoanEvaluatorError) as caught:
        gemini(GeminiMock(*responses)).explain(facts, POLICY_TEXT, "en")
    assert caught.value.code == code


def test_gemini_needs_a_key():
    with pytest.raises(AIConfigError, match="GEMINI_API_KEY is not set"):
        GeminiExplainer(api_key="", model=PRIMARY)


# ---------------------------------------------------------------- Claude

class ClaudeMock:
    def __init__(self, *responses):
        self.queue, self.requests = list(responses), []

    def handler(self, request):
        self.requests.append(request)
        return self.queue.pop(0)

    def client(self):
        return anthropic.Anthropic(api_key="test", max_retries=0,
                                   http_client=httpx2.Client(transport=httpx2.MockTransport(self.handler)))


def tool_reply(name, tool_input):
    return httpx2.Response(200, json={
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
        "content": [{"type": "tool_use", "id": "toolu_1", "name": name, "input": tool_input}],
        "stop_reason": "tool_use", "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 10}})


def claude_error(status, kind, message):
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": message}})


def test_claude_explains_through_a_forced_tool(facts):
    mock = ClaudeMock(tool_reply("write_explanation", WORDS))
    result = ClaudeExplainer(api_key="test", model="claude-sonnet-5-5", client=mock.client()).explain(
        facts, POLICY_TEXT, "en")
    sent = json.loads(mock.requests[0].content)
    assert result.explanation.headline == "The loan fits the policy" and result.provider == "claude"
    assert sent["tool_choice"] == {"type": "tool", "name": "write_explanation"}
    assert "calling the write_explanation tool once" in sent["system"]


def test_claude_policy_answer_with_a_validation_retry():
    mock = ClaudeMock(tool_reply("answer_policy_question", {"covered": "maybe"}),
                      tool_reply("answer_policy_question", ANSWER))
    result = ClaudeExplainer(api_key="test", model="claude-sonnet-5-5", client=mock.client()).answer_question(
        "Longest term?", POLICY_TEXT, "en")
    assert result.answer.section == "4. Loan terms" and len(mock.requests) == 2
    second = json.loads(mock.requests[1].content)["messages"][-1]["content"][0]
    assert second["type"] == "tool_result" and second["is_error"] is True


def test_claude_explainer_bad_request(facts):
    mock = ClaudeMock(claude_error(400, "invalid_request_error", "messages: something is off"))
    with pytest.raises(LoanEvaluatorError) as caught:
        ClaudeExplainer(api_key="test", model="claude-sonnet-5-5", client=mock.client()).explain(
            facts, POLICY_TEXT, "en")
    assert caught.value.code == "explanation_failed"


@pytest.mark.parametrize("status, kind, message, code", [
    (401, "authentication_error", "invalid x-api-key", "ai_not_configured"),
    (400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API.", "ai_billing"),
    (400, "invalid_request_error", "You have reached your specified workspace API usage limits.", "ai_billing"),
    (402, "billing_error", "There is an issue with your payment method.", "ai_billing"),
    (400, "invalid_request_error", "messages.0.content.0.document.source.base64: The PDF specified was not valid.",
     "ai_rejected_file"),
    (529, "overloaded_error", "Overloaded", "ai_busy"),
])
def test_claude_reader_error_messages(samples, status, kind, message, code):
    document = normalize_upload((samples / "01_vertical_list.xlsx").read_bytes(), "card.xlsx")
    mock = ClaudeMock(claude_error(status, kind, message))
    with pytest.raises(LoanEvaluatorError) as caught:
        ClaudeExtractor(api_key="test", model="claude-sonnet-5-5", client=mock.client()).extract(document)
    assert caught.value.code == code


def test_claude_needs_a_key():
    with pytest.raises(AIConfigError, match="ANTHROPIC_API_KEY is not set"):
        ClaudeExplainer(api_key="", model="claude-sonnet-5-5")
