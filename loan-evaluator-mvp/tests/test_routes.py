"""The HTTP layer, through Flask's test client, with fake AI readers and explainers."""
import logging

import pytest

from loan_evaluator.ai.base import AIExplainer, AIExtractor, ExplanationResult, ExtractionResult, PolicyAnswerResult
from loan_evaluator.ai.factory import EXPLAINER_KEY, EXTENSION_KEY
from loan_evaluator.errors import AIServiceError
from loan_evaluator.schemas import AIExplanation, AIPolicyAnswer, PayslipExtraction

from .test_gemini import ORACLE

PITCH_CARD = {  # gross 29,500; tax and contributions 4,500; SSS loan 5,000 -> pay base 25,000, existing 5,000
    "pay_frequency": {"value": "monthly", "confidence": 0.97},
    "gross_pay": {"value": "29500", "confidence": 0.98},
    "net_pay": {"value": "20000", "confidence": 0.98},
    "total_deductions": {"value": "9500", "confidence": 0.96},
    "basic_salary": {"value": "28000", "confidence": 0.97},
    "basic_salary_basis": {"value": "monthly", "confidence": 0.95},
    "loans": {"sss": {"value": "5000", "confidence": 0.95}},
    "contributions": {
        "withholding_tax": {"value": "2500", "confidence": 0.97},
        "sss": {"value": "1500", "confidence": 0.97},
        "philhealth": {"value": "300", "confidence": 0.97},
        "pagibig": {"value": "200", "confidence": 0.97},
    },
    "other_deductions": [],
}


def body(amount=None, term=None, payslip=None, monthly=None, language="en", **extra):
    return {"payslip": payslip or PITCH_CARD, "monthly": monthly or {}, "employee": extra.get("employee", {}),
            "request": {"amount": amount, "term_months": term}, "language": language}


class FakeExtractor(AIExtractor):
    provider, model = "fake", "fake-reader"

    def __init__(self, oracle):
        self.oracle = oracle

    def extract(self, document):
        return ExtractionResult(PayslipExtraction.model_validate(self.oracle), self.provider, self.model)


class FakeExplainer(AIExplainer):
    provider, model = "fake", "fake-writer"

    def __init__(self, explanation=None, answer=None, error=None):
        self.explanation, self.answer, self.error, self.calls = explanation, answer, error, 0

    def explain(self, facts, policy_text, language):
        self.calls += 1
        if self.error:
            raise self.error
        return ExplanationResult(AIExplanation.model_validate(self.explanation), self.provider, self.model)

    def answer_question(self, question, policy_text, language):
        self.calls += 1
        if self.error:
            raise self.error
        return PolicyAnswerResult(AIPolicyAnswer.model_validate(self.answer), self.provider, self.model)


GOOD_WORDS = {"headline": "The loan fits the policy",
              "explanation": "A monthly installment of ₱4,500.00 keeps deductions at 38.0% of net pay, within the "
                             "40% limit.",
              "counter_offer_sentence": None, "policy_reference": "3. Deduction limit"}


@pytest.fixture
def writer(app):
    fake = FakeExplainer(explanation=GOOD_WORDS)
    app.extensions[EXPLAINER_KEY] = fake
    return fake


# ---------------------------------------------------------------- the page

def test_page_shows_the_policy_and_the_assessment(client):
    page = client.get("/loan-evaluator/").get_data(as_text=True)
    assert "Loan assessment" in page and "Sample policy" in page
    assert "<strong>40%</strong>" in page and "3, 6, 12, 18 or 24 months" in page
    assert "assessment.js" in page and 'data-pill="field:gross_pay"' in page and 'data-pill="loan:sss"' in page
    assert 'data-pill="contribution:withholding_tax"' in page
    assert "AI reads the salary card and explains. The loan rules decide. HR makes the final decision." in page


# ---------------------------------------------------------------- extraction now prefills the monthly figures

def test_extract_returns_the_monthly_figures(app, client, samples):
    app.extensions[EXTENSION_KEY] = FakeExtractor(ORACLE["01_vertical_list.xlsx"])
    with (samples / "01_vertical_list.xlsx").open("rb") as file:
        data = client.post("/loan-evaluator/extract", data={"file": (file, "card.xlsx")}).get_json()
    prefill = data["monthly_prefill"]
    assert prefill["pay_base"]["value"] == "37991.67"  # 44,000 - 1,750 - 1,050 - 200 - 3,008.33
    assert prefill["existing_deductions"]["value"] == "1580.00"
    assert prefill["basic_salary"]["value"] == "42000.00"
    assert prefill["pay_base"]["needs_check"] is False


def test_extract_of_a_non_payslip_has_no_monthly_figures(app, client, samples):
    app.extensions[EXTENSION_KEY] = FakeExtractor(ORACLE["06_not_a_payslip_coe.pdf"])
    with (samples / "06_not_a_payslip_coe.pdf").open("rb") as file:
        data = client.post("/loan-evaluator/extract", data={"file": (file, "coe.pdf")}).get_json()
    assert data["status"] == "not_payslip" and "monthly_prefill" not in data


# ---------------------------------------------------------------- /assess

def test_assess_the_pitch_request(client):
    data = client.post("/loan-evaluator/assess", json=body("54000", 12)).get_json()
    assessment = data["assessment"]
    assert assessment["verdict"] == "AFFORDABLE" and assessment["reason"] == "WITHIN_LIMIT"
    assert data["monthly"]["pay_base"]["value"] == "25000.00"
    assert data["monthly"]["existing_deductions"]["value"] == "5000.00"
    assert assessment["result"]["installment"] == "4500.00"
    assert assessment["result"]["deduction_percent"] == "38.0"
    assert assessment["result"]["room_after"] == "500.00"
    assert assessment["result"]["remaining_pay"] == "15500.00"
    assert data["explanation"]["source"] == "template"
    assert data["policy"]["is_sample"] is True


def test_assess_declined_with_counter_offers(client):
    data = client.post("/loan-evaluator/assess", json=body("96000", 12)).get_json()
    offers = [(o["kind"], o["amount"], o["term_months"]) for o in data["assessment"]["counter_offers"]]
    assert data["assessment"]["verdict"] == "DECLINED"
    assert offers == [("lower_amount", "60000.00", 12), ("change_term", "96000.00", 24)]


def test_no_request_shows_the_largest_loan(client):
    data = client.post("/loan-evaluator/assess", json=body()).get_json()
    assert data["assessment"]["reason"] == "HAS_ROOM"
    assert data["assessment"]["best_offer"]["amount"] == "120000.00"


def test_figures_hr_must_check_come_first_and_can_be_confirmed(client):
    semi = {**PITCH_CARD, "pay_frequency": {"value": "semi_monthly", "confidence": 0.97}}
    first = client.post("/loan-evaluator/assess", json=body("54000", 12, payslip=semi)).get_json()
    assert first["assessment"]["verdict"] == "NEEDS_HR_CHECK"
    assert {check["key"] for check in first["assessment"]["checks"]} == {"pay_base", "existing_deductions"}
    confirmed = {"pay_base": {"confirmed": True}, "existing_deductions": {"value": "5000", "confirmed": True}}
    second = client.post("/loan-evaluator/assess", json=body("54000", 12, payslip=semi, monthly=confirmed)).get_json()
    assert second["assessment"]["verdict"] == "AFFORDABLE"  # 50,000 pay base, 5,000 typed in by HR
    assert second["monthly"]["existing_deductions"]["overridden"] is True


def test_hr_typed_figures_count_as_checked(client):
    typed = {**PITCH_CARD, "gross_pay": {"value": "29500", "confidence": None, "confirmed": True}}
    data = client.post("/loan-evaluator/assess", json=body("54000", 12, payslip=typed)).get_json()
    assert data["assessment"]["verdict"] == "AFFORDABLE"


def test_monthly_figures_route(client):
    data = client.post("/loan-evaluator/monthly-figures", json=body()).get_json()
    assert data["ok"] and data["monthly"]["pay_base"]["value"] == "25000.00"


@pytest.mark.parametrize("payload, code, text", [
    (body("54000", None), "invalid_request", "Choose a term"),
    (body("0", 12), "invalid_request", "above zero"),
    (body("54000", "twelve"), "invalid_form", "the term"),
    (body("lots", 12), "invalid_form", "the loan amount"),
    ({**body(), "employee": {"date_hired": "yesterday"}}, "invalid_form", "the date hired"),
])
def test_bad_requests(client, payload, code, text):
    response = client.post("/loan-evaluator/assess", json=payload)
    assert response.status_code == 400
    assert response.get_json()["code"] == code and text in response.get_json()["error"]


def test_body_that_isnt_json(client):
    response = client.post("/loan-evaluator/assess", data="amount=5", content_type="text/plain")
    assert response.status_code == 400 and response.get_json()["code"] == "bad_request"


def test_unexpected_errors_come_back_as_plain_json(client, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr("loan_evaluator.routes.run_assessment", boom)
    response = client.post("/loan-evaluator/assess", json=body("54000", 12))
    assert response.status_code == 500
    assert response.get_json() == {"ok": False, "code": "internal_error", "error": "Something went wrong. Try again."}


def test_logs_hold_no_amounts(client, caplog):
    with caplog.at_level(logging.INFO, logger="loan_evaluator"):
        client.post("/loan-evaluator/assess", json=body("54000", 12))
    text = " ".join(record.getMessage() for record in caplog.records)
    assert "verdict=AFFORDABLE" in text
    for amount in ("54000", "54,000", "25000", "4500"):
        assert amount not in text


# ---------------------------------------------------------------- /assess/explanation

def test_explanation_from_the_ai(client, writer):
    data = client.post("/loan-evaluator/assess/explanation", json=body("54000", 12)).get_json()
    assert data["verdict"] == "AFFORDABLE" and data["explanation"]["source"] == "ai"
    assert writer.calls == 1


def test_explanation_that_fails_the_checks(app, client):
    app.extensions[EXPLAINER_KEY] = FakeExplainer(explanation={**GOOD_WORDS, "explanation": "It fits, ₱4,000 a month."})
    data = client.post("/loan-evaluator/assess/explanation", json=body("54000", 12)).get_json()
    assert data["explanation"]["source"] == "template" and "didn't pass" in data["explanation"]["note"]


def test_explanation_when_the_ai_is_busy(app, client):
    app.extensions[EXPLAINER_KEY] = FakeExplainer(error=AIServiceError("Gemini is busy.", code="ai_busy"))
    data = client.post("/loan-evaluator/assess/explanation", json=body("54000", 12)).get_json()
    assert data["explanation"]["source"] == "template" and "Gemini is busy." in data["explanation"]["note"]


def test_explanation_without_an_api_key(client):
    data = client.post("/loan-evaluator/assess/explanation", json=body("54000", 12)).get_json()
    assert data["explanation"]["source"] == "template"
    assert "GEMINI_API_KEY is not set" in data["explanation"]["note"]


def test_no_ai_call_while_figures_need_a_check(client, writer):
    semi = {**PITCH_CARD, "pay_frequency": {"value": "semi_monthly", "confidence": 0.97}}
    data = client.post("/loan-evaluator/assess/explanation", json=body("54000", 12, payslip=semi)).get_json()
    assert data["verdict"] == "NEEDS_HR_CHECK" and writer.calls == 0


def test_taglish_explanation(client):
    data = client.post("/loan-evaluator/assess", json=body("54000", 12, language="tl")).get_json()
    assert data["explanation"]["language"] == "tl" and data["explanation"]["headline"] == "Pasok ang loan sa policy"


# ---------------------------------------------------------------- /policy-question

def test_policy_question(app, client):
    app.extensions[EXPLAINER_KEY] = FakeExplainer(answer={
        "covered": True, "answer": "The longest term is 24 months.", "section": "4. Loan terms"})
    data = client.post("/loan-evaluator/policy-question", json={"question": "What is the longest term?"}).get_json()
    assert data["ok"] and data["covered"] and data["section"] == "4. Loan terms" and data["source"] == "ai"


@pytest.mark.parametrize("question", ["", "hi", "x" * 301])
def test_policy_question_length(client, question):
    response = client.post("/loan-evaluator/policy-question", json={"question": question})
    assert response.status_code == 400 and response.get_json()["code"] == "invalid_question"


def test_policy_question_without_an_api_key_shows_the_closest_section(client):
    data = client.post("/loan-evaluator/policy-question", json={"question": "Is interest charged?"}).get_json()
    assert data["source"] == "policy_text" and data["section"] == "5. Interest"
