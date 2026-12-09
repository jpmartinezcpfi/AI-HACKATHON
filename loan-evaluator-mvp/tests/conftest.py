"""Shared test fixtures. No test calls a real AI service: the AI tests mock Gemini's HTTP API, and the
app tests swap in fake readers and explainers."""
import importlib
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
from google import genai
from google.genai import types

from loan_evaluator.policy import LoanPolicy, load_policy
from tests.sample_policy import SAMPLE_RULES, SAMPLE_TEXT, sample_policy

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 2)
PRIMARY = "gemini-3.8-flash"
FALLBACK = "gemini-3.5-flash-lite"


def D(value: Any) -> Decimal | None:  # noqa: N802  (short on purpose: tests are full of amounts)
    return None if value is None else Decimal(str(value))


@pytest.fixture(autouse=True)
def no_real_ai_keys(monkeypatch):
    """A key in the developer's .env must never let a test reach a real AI service."""
    for name in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_FALLBACK_MODEL", "LOAN_POLICY_RULES",
                 "LOAN_POLICY_TEXT", "AI_GATEWAY_URL", "AI_GATEWAY_API_KEY", "AI_GATEWAY_MODEL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def policy() -> LoanPolicy:
    """The SAMPLE policy (40% limit, 3 to 24 months), for the general loan math."""
    return sample_policy()


@pytest.fixture
def cpfi() -> LoanPolicy:
    """The app's own policy: CPFI 3.17 Loans (Salary Loan and Emergency Loan, 70% limit)."""
    return load_policy()


def _make_app(rules: str, text: str):
    from hr_app import create_app
    from hr_app.config import Config

    class TestConfig(Config):
        TESTING = True
        AI_PROVIDER = "gemini"
        GEMINI_API_KEY = ""
        ANTHROPIC_API_KEY = ""
        LOAN_POLICY_RULES = rules
        LOAN_POLICY_TEXT = text
        EXPLANATION_LANGUAGE = "en"
        LOW_CONFIDENCE_THRESHOLD = 0.85
        LOAN_EVALUATOR_DEBUG_PREVIEW = False

    return create_app(TestConfig)


@pytest.fixture
def app():
    """The demo host app on the SAMPLE policy. Tests put fake readers and explainers in app.extensions."""
    return _make_app(SAMPLE_RULES, SAMPLE_TEXT)


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def cpfi_app():
    """The demo host app on its own policy (CPFI 3.17 Loans), as HR runs it."""
    return _make_app("", "")


@pytest.fixture
def cpfi_client(cpfi_app):
    return cpfi_app.test_client()


@pytest.fixture
def make_policy():
    """The sample policy with some values changed, validated like the real file."""

    def build(**changes: Any) -> LoanPolicy:
        data = sample_policy().model_dump(mode="json")
        for key, value in changes.items():
            if key in ("optional_rules", "interest"):
                data[key] = {**data[key], **value}
            else:
                data[key] = value
        return LoanPolicy.model_validate(data)

    return build


@pytest.fixture(scope="session")
def samples(tmp_path_factory) -> Path:
    """The six fake salary cards and their expected values, made fresh by scripts/generate_sample_payslips.py."""
    sys.path.insert(0, str(ROOT / "scripts"))
    generator = importlib.import_module("generate_sample_payslips")
    out = tmp_path_factory.mktemp("sample_payslips")
    (out / "expected").mkdir()
    for make in (generator.card_01_vertical, generator.card_02_columnar, generator.card_03_digital,
                 generator.card_04_scanned, generator.card_05_csv, generator.card_06_coe):
        spec = make(out)
        (out / "expected" / f"{spec['file']}.json").write_text(json.dumps(spec), encoding="utf-8")
    return out


# ---------------------------------------------------------------- a mocked Gemini API, through the real SDK

def gemini_ok(obj: Any = None, *, finish: str = "STOP", text: str | None = None,
              block: str | None = None) -> httpx2.Response:
    if block:
        return httpx2.Response(200, json={"promptFeedback": {"blockReason": block}})
    body = text if text is not None else json.dumps(obj)
    return httpx2.Response(200, json={
        "candidates": [{"content": {"role": "model", "parts": [{"text": body}]}, "finishReason": finish, "index": 0}],
        "usageMetadata": {"promptTokenCount": 1200, "candidatesTokenCount": 600, "thoughtsTokenCount": 300,
                          "totalTokenCount": 2100},
        "modelVersion": PRIMARY,
    })


def gemini_error(code: int, status: str, message: str, details: list | None = None) -> httpx2.Response:
    return httpx2.Response(code, json={"error": {"code": code, "message": message, "status": status,
                                                 "details": details or []}})


def gemini_quota(per: str, delay: str = "17s") -> httpx2.Response:
    return gemini_error(429, "RESOURCE_EXHAUSTED", "You exceeded your current quota.", [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{
            "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
            "quotaId": f"GenerateRequestsPer{per}PerProjectPerModel-FreeTier"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}])


class GeminiMock:
    """Answers each Gemini request with the next queued response and records what was sent."""

    def __init__(self, *responses: httpx2.Response):
        self.queue = list(responses)
        self.requests: list[httpx2.Request] = []
        self.sleeps: list[float] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.queue.pop(0)

    def client(self) -> genai.Client:
        http = httpx2.Client(transport=httpx2.MockTransport(self.handler))
        return genai.Client(api_key="test-key", http_options=types.HttpOptions(
            httpx_client=http, retry_options=types.HttpRetryOptions(
                attempts=3, http_status_codes=[408, 500, 502, 503, 504], initial_delay=0.01, max_delay=0.02,
                jitter=0)))

    def body(self, index: int = 0) -> dict:
        return json.loads(self.requests[index].content)

    def models(self) -> list[str]:
        return [r.url.path.split("/models/")[1].split(":")[0] for r in self.requests]

    def modes(self) -> list[str]:
        return ["schema" if "responseJsonSchema" in self.body(i).get("generationConfig", {}) else "plain"
                for i in range(len(self.requests))]


@pytest.fixture
def employee_app():
    """The Employee Portal app (Tuni) with test settings. Tests put a fake chat client in app.extensions."""
    from employee_app import create_app
    from employee_app.config import Config as EmployeeConfig

    class TestConfig(EmployeeConfig):
        TESTING = True
        AI_PROVIDER = "gemini"
        GEMINI_API_KEY = ""
        ANTHROPIC_API_KEY = ""

    return create_app(TestConfig)


@pytest.fixture
def employee_client(employee_app):
    return employee_app.test_client()
