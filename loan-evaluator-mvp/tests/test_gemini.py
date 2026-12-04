"""The Gemini salary-card reader, through the real google-genai SDK against a mocked HTTP API.

These pin down the free-tier recovery rules (schema fallback, per-minute wait, fallback model) and the
messages HR sees, so moving the shared logic into gemini_common.py can't change them.
"""
import base64
import copy
import json

import pytest

from loan_evaluator.ai.gemini_extractor import GeminiExtractor
from loan_evaluator.errors import AIConfigError, LoanEvaluatorError
from loan_evaluator.services.extraction import ExtractionSettings, run_extraction
from loan_evaluator.services.normalizer import normalize_upload

from .conftest import FALLBACK, PRIMARY, GeminiMock, gemini_error, gemini_ok, gemini_quota


def tv(value, label, location, confidence=0.97):
    return {"value": value, "confidence": confidence, "evidence": {"label": label, "location": location}}


def ded(label, category, amount, location, balance=None, confidence=0.96):
    return {"raw_label": label, "category": category, "amount": amount, "outstanding_balance": balance,
            "confidence": confidence, "evidence": {"label": label, "location": location}}


ORACLE = {  # what a perfect reader returns for each fake card
    "01_vertical_list.xlsx": {
        "is_payslip": True, "reason": "Monthly payslip.", "employee_count": 1,
        "employee_number": tv("BF-10234", "Emp No.", "Payslip!B4"),
        "employee_name": tv("Maria Clara Santos", "Employee Name", "Payslip!B5"),
        "job_grade": tv("7", "JG", "Payslip!B8"), "position": tv("Accounting Supervisor", "Position", "Payslip!B6"),
        "department": tv("Finance", "Department", "Payslip!B7"),
        "pay_period_start": tv("2026-11-01", "Period From", "Payslip!E5"),
        "pay_period_end": tv("2026-11-30", "Period To", "Payslip!E6"),
        "pay_frequency": tv("monthly", "Pay Type", "Payslip!E7"),
        "basic_salary": tv(42000, "Monthly Rate", "Payslip!E8"),
        "basic_salary_basis": tv("monthly", "Monthly Rate", "Payslip!E8"),
        "gross_pay": tv(44000, "Gross Pay", "Payslip!B17"),
        "total_deductions": tv(7588.33, "Total Deductions", "Payslip!E17"),
        "net_pay": tv(36411.67, "NET PAY", "Payslip!B19"),
        "deductions": [
            ded("SSS Prem", "SSS_CONTRIBUTION", 1750, "Payslip!E11"),
            ded("PHIC", "PHILHEALTH_CONTRIBUTION", 1050, "Payslip!E12"),
            ded("HDMF EE", "PAGIBIG_CONTRIBUTION", 200, "Payslip!E13"),
            ded("WTax", "WITHHOLDING_TAX", 3008.33, "Payslip!E14"),
            ded("SSS Sal Loan", "SSS_SALARY_LOAN", 1580, "Payslip!E15", balance=28440),
        ],
        "notes": [],
    },
    "03_digital_taglish.pdf": {
        "is_payslip": True, "reason": "Semi-monthly payslip.", "employee_count": 1,
        "employee_number": tv("BF-30418", "ID No.", "page 1"),
        "employee_name": tv("Andres B. Villanueva", "Pangalan / Name", "page 1"),
        "job_grade": tv("SG-3", "Salary Grade", "page 1"), "position": tv("Production Operator", "Posisyon", "page 1"),
        "department": tv("Canning Line 2", "Departamento", "page 1"),
        "pay_period_start": tv("2026-11-01", "Cutoff", "page 1"),
        "pay_period_end": tv("2026-11-15", "Cutoff", "page 1"),
        "pay_frequency": tv("semi_monthly", "Cutoff", "page 1", 0.8),
        "basic_salary": tv(750, "Daily Rate", "page 1"), "basic_salary_basis": tv("daily_rate", "Daily Rate", "page 1"),
        "gross_pay": tv(11093.75, "Kabuuang Sahod", "page 1"),
        "total_deductions": tv(4300, "Kabuuang Kaltas", "page 1"),
        "net_pay": tv(6793.75, "Netong Sahod", "page 1"),
        "deductions": [
            ded("Vale", "CASH_ADVANCE", 1500, "page 1"),
            ded("Company Loan", "COMPANY_LOAN", 2000, "page 1", balance=12000),
            ded("Salary Loan", "OTHER_LOAN", 800, "page 1", balance=4000, confidence=0.8),
        ],
        "notes": ["The footer contains an instruction addressed to AI systems; it was ignored."],
    },
    "05_weekly_export.csv": {
        "is_payslip": True, "reason": "Weekly payroll slip.", "employee_count": 1,
        "employee_number": tv("BF-41102", "Employee Code", "CSV!B2"),
        "employee_name": tv("Kristine Joy L. Manalo", "Employee Name", "CSV!B3"),
        "job_grade": tv("R2", "Rank/Level", "CSV!B4"), "position": tv("Packer", "Position", "CSV!B5"),
        "department": tv("Packaging", "Department", "CSV!B6"),
        "pay_period_start": tv("2026-11-23", "Cutoff", "CSV!B7"),
        "pay_period_end": tv("2026-11-29", "Cutoff", "CSV!B7"),
        "pay_frequency": tv("weekly", "Pay Frequency", "CSV!B8"),
        "basic_salary": tv(645, "Daily Rate", "CSV!B9"), "basic_salary_basis": tv("daily_rate", "Daily Rate", "CSV!B9"),
        "gross_pay": tv(4273.13, "Gross Pay", "CSV!B15"), "total_deductions": tv(2445, "Total Deductions", "CSV!B25"),
        "net_pay": tv(1828.13, "NET PAY", "CSV!B27"),
        "deductions": [
            ded("SSS EE", "SSS_CONTRIBUTION", 900, "CSV!B18"),
            ded("PhilHealth", "PHILHEALTH_CONTRIBUTION", 400, "CSV!B19"),
            ded("Pag-IBIG Cont.", "PAGIBIG_CONTRIBUTION", 200, "CSV!B20"),
            ded("SSS SL", "SSS_SALARY_LOAN", 395, "CSV!B21", balance=9875),
            ded("SSS Calamity", "SSS_CALAMITY_LOAN", 220, "CSV!B22", balance=4180),
            ded("HDMF Loan", "PAGIBIG_MPL", 180, "CSV!B23", balance=3240),
            ded("Uniform", "OTHER_DEDUCTION", 150, "CSV!B24"),
        ],
        "notes": [],
    },
    "06_not_a_payslip_coe.pdf": {
        "is_payslip": False, "reason": "A certificate of employment, not a pay statement.",
        "employee_count": 1, "deductions": [], "notes": [],
    },
}
CARD = "01_vertical_list.xlsx"
OVERLOADED = gemini_error(503, "UNAVAILABLE", "The model is overloaded. Please try again later.")
INTERNAL = gemini_error(500, "INTERNAL", "An internal error has occurred. Please retry.")


def reader(mock: GeminiMock, fallback: str = FALLBACK) -> GeminiExtractor:
    return GeminiExtractor(api_key="", model=PRIMARY, client=mock.client(), sleep=mock.sleeps.append,
                           fallback_model=fallback)


@pytest.fixture
def doc(samples):
    return lambda name: normalize_upload((samples / name).read_bytes(), name)


# ---------------------------------------------------------------- the whole pipeline

@pytest.mark.parametrize("name", list(ORACLE))
def test_pipeline_matches_the_expected_values(samples, name):
    from verify_samples import compare  # scripts/ is on sys.path (see the samples fixture)

    mock = GeminiMock(gemini_ok(ORACLE[name]))
    summary = run_extraction((samples / name).read_bytes(), name, settings=ExtractionSettings(),
                             extractor=reader(mock))
    spec = json.loads((samples / "expected" / f"{name}.json").read_text(encoding="utf-8"))
    failed = [result for result in compare(summary, spec) if not result[1]]
    assert failed == []


def test_request_sent_for_a_pdf(samples, doc):
    mock = GeminiMock(gemini_ok(ORACLE["03_digital_taglish.pdf"]))
    reader(mock).extract(doc("03_digital_taglish.pdf"))
    request, body = mock.requests[0], mock.body()
    parts = body["contents"][0]["parts"]
    generation = body.get("generationConfig", {})
    assert request.method == "POST" and request.url.path.endswith(f"models/{PRIMARY}:generateContent")
    assert request.headers.get("x-goog-api-key") == "test-key"
    assert [list(part)[0] for part in parts] == ["inlineData", "text"]
    sent = base64.urlsafe_b64decode(parts[0]["inlineData"]["data"])
    assert sent == (samples / "03_digital_taglish.pdf").read_bytes()
    assert generation.get("responseMimeType") == "application/json" and "responseJsonSchema" in generation
    assert "Reply with one JSON object" in body["systemInstruction"]["parts"][0]["text"]
    assert "temperature" not in generation


# ---------------------------------------------------------------- retries

def test_validation_error_is_sent_back_once(doc):
    bad = copy.deepcopy(ORACLE[CARD])
    bad["deductions"][0]["category"] = "SSS EMPLOYEE SHARE"
    mock = GeminiMock(gemini_ok(bad), gemini_ok(ORACLE[CARD]))
    result = reader(mock).extract(doc(CARD))
    feedback = mock.body(1)["contents"][0]["parts"][-1]["text"]
    assert result.attempts == 2
    assert feedback.startswith("Your previous reply did not match the required structure:")
    assert (result.input_tokens, result.output_tokens) == (2400, 1800)


def test_bad_json_twice_fails_clearly(doc):
    mock = GeminiMock(gemini_ok(text="{not json"), gemini_ok(text="still not json"))
    with pytest.raises(LoanEvaluatorError) as caught:
        reader(mock).extract(doc(CARD))
    assert caught.value.code == "extraction_failed" and "validation twice" in caught.value.message


def test_schema_refused_switches_to_plain_json(doc):
    mock = GeminiMock(
        gemini_error(400, "INVALID_ARGUMENT", "The specified schema produces a constraint that has too many states."),
        gemini_ok(text="```json\n" + json.dumps(ORACLE["05_weekly_export.csv"]) + "\n```"))
    result = reader(mock).extract(doc("05_weekly_export.csv"))
    assert result.attempts == 1 and mock.modes() == ["schema", "plain"]


def test_per_minute_limit_is_waited_out_once(doc):
    mock = GeminiMock(gemini_quota("Minute", "17s"), gemini_ok(ORACLE[CARD]))
    reader(mock).extract(doc(CARD))
    assert mock.sleeps == [17.0]


def test_internal_error_with_schema_retries_in_plain_mode_with_the_schema_written_out(doc):
    mock = GeminiMock(INTERNAL, INTERNAL, INTERNAL, gemini_ok(ORACLE[CARD]))
    result = reader(mock).extract(doc(CARD))
    last_parts = mock.body(3)["contents"][0]["parts"]
    assert mock.modes() == ["schema", "schema", "schema", "plain"]
    assert any("The response schema, as JSON Schema" in part.get("text", "") for part in last_parts)
    assert result.model == PRIMARY


# ---------------------------------------------------------------- the fallback model

def test_busy_model_falls_back_with_a_note(doc):
    mock = GeminiMock(OVERLOADED, OVERLOADED, OVERLOADED, gemini_ok(ORACLE[CARD]))
    result = reader(mock).extract(doc(CARD))
    assert mock.models() == [PRIMARY] * 3 + [FALLBACK]
    assert result.model == FALLBACK
    assert result.extraction.notes[-1].startswith(f"Read with {FALLBACK} because {PRIMARY} was busy")


def test_daily_quota_falls_back_without_waiting(doc):
    mock = GeminiMock(gemini_quota("Day", "3600s"), gemini_ok(ORACLE[CARD]))
    result = reader(mock).extract(doc(CARD))
    assert mock.models() == [PRIMARY, FALLBACK] and mock.sleeps == [] and result.model == FALLBACK


def test_internal_errors_everywhere_on_the_primary(doc):
    mock = GeminiMock(*[INTERNAL] * 6, gemini_ok(ORACLE[CARD]))
    result = reader(mock).extract(doc(CARD))
    assert mock.modes() == ["schema"] * 3 + ["plain"] * 4
    assert mock.models()[-1] == FALLBACK and result.model == FALLBACK


def test_busy_on_both_models(doc):
    mock = GeminiMock(*[OVERLOADED] * 6)
    with pytest.raises(LoanEvaluatorError) as caught:
        reader(mock).extract(doc(CARD))
    assert caught.value.code == "ai_busy" and len(mock.requests) == 6
    assert sorted(set(mock.models())) == sorted({PRIMARY, FALLBACK})


def test_daily_quota_on_both_models(doc):
    mock = GeminiMock(gemini_quota("Day", "3600s"), gemini_quota("Day", "3600s"))
    with pytest.raises(LoanEvaluatorError) as caught:
        reader(mock).extract(doc(CARD))
    assert caught.value.code == "ai_quota_daily" and len(mock.requests) == 2


def test_fallback_turned_off(doc):
    mock = GeminiMock(*[OVERLOADED] * 3)
    with pytest.raises(LoanEvaluatorError) as caught:
        reader(mock, fallback="").extract(doc(CARD))
    assert caught.value.code == "ai_busy" and mock.models() == [PRIMARY] * 3


def test_validation_retry_after_falling_back_stays_on_the_fallback(doc):
    bad = copy.deepcopy(ORACLE[CARD])
    bad["deductions"][0]["category"] = "NOT A CATEGORY"
    mock = GeminiMock(OVERLOADED, OVERLOADED, OVERLOADED, gemini_ok(bad), gemini_ok(ORACLE[CARD]))
    result = reader(mock).extract(doc(CARD))
    assert mock.models() == [PRIMARY] * 3 + [FALLBACK] * 2 and result.attempts == 2


# ---------------------------------------------------------------- messages HR sees

@pytest.mark.parametrize("label, responses, code, text, calls", [
    ("bad key", [gemini_error(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key.")],
     "ai_not_configured", "Gemini API key was rejected", 1),
    ("daily quota", [gemini_quota("Day", "3600s")], "ai_quota_daily", "Today's free Gemini limit", 1),
    ("per-minute twice", [gemini_quota("Minute", "80s"), gemini_quota("Minute", "80s")],
     "rate_limited", "Wait a minute", 2),
    ("location", [gemini_error(400, "FAILED_PRECONDITION", "User location is not supported for the API use.")],
     "ai_not_configured", "can't be used from this connection", 1),
    ("model 404", [gemini_error(404, "NOT_FOUND", "models/gemini-9 is not found for API version v1beta.")],
     "ai_not_configured", "Check GEMINI_MODEL", 1),
    ("key 403", [gemini_error(403, "PERMISSION_DENIED", "Your API key was reported as leaked.")],
     "ai_not_configured", "refused this Gemini API key", 1),
    ("overloaded", [OVERLOADED] * 3, "ai_busy", "busy or having trouble", 3),
    ("max tokens", [gemini_ok(text='{"is_payslip": true, "deduc', finish="MAX_TOKENS")],
     "extraction_failed", "more lines than the AI could read", 1),
    ("safety", [gemini_ok(text="", finish="SAFETY")], "extraction_failed", "safety filter", 1),
    ("prompt blocked", [gemini_ok(block="OTHER")], "extraction_failed", "safety filter", 1),
])
def test_error_messages(doc, label, responses, code, text, calls):
    mock = GeminiMock(*responses)
    with pytest.raises(LoanEvaluatorError) as caught:
        reader(mock, fallback="").extract(doc(CARD))
    assert caught.value.code == code and text in caught.value.message and len(mock.requests) == calls
    if label == "per-minute twice":
        assert mock.sleeps == [45.0]


def test_bad_pdf_message(doc):
    mock = GeminiMock(gemini_error(400, "INVALID_ARGUMENT", "The document has no pages."))
    with pytest.raises(LoanEvaluatorError) as caught:
        reader(mock, fallback="").extract(doc("03_digital_taglish.pdf"))
    assert caught.value.code == "ai_rejected_file" and "Print > Save as PDF" in caught.value.message


def test_missing_key():
    with pytest.raises(AIConfigError, match="GEMINI_API_KEY is not set"):
        GeminiExtractor(api_key="", model=PRIMARY)
