"""CPFI 3.17 Loans: the largest loan of each type that fits, from the math to the page.

The app's own policy now offers the Salary Loan only (the Emergency Loan was taken out of the verdict). The
math and wording tests run on CPFI 3.17 with the Emergency Loan added back, so the loan-type engine stays
covered for more than one type; the page and route tests run on the app's own policy."""
import pytest

from loan_evaluator.ai.factory import EXPLAINER_KEY, EXTENSION_KEY
from loan_evaluator.policy import LoanPolicy
from loan_evaluator.schemas import AIExplanation
from loan_evaluator.services.affordability import (
    AssessmentInput, ExistingLoan, Reason, Verdict, assess, schedule_for, terms_for,
)
from loan_evaluator.services.explanation import build_facts, check_explanation, template_explanation
from tests.conftest import TODAY, D

from .test_gemini import ORACLE
from .test_routes import FakeExplainer, FakeExtractor

CARD = {  # monthly; gross 25,000 minus tax and contributions 2,650: net pay before loans 22,350; SSS loan 1,000
    "pay_frequency": {"value": "monthly", "confidence": 0.97},
    "gross_pay": {"value": "25000", "confidence": 0.98},
    "net_pay": {"value": "21350", "confidence": 0.98},
    "total_deductions": {"value": "3650", "confidence": 0.96},
    "basic_salary": {"value": "24000", "confidence": 0.97},
    "basic_salary_basis": {"value": "monthly", "confidence": 0.95},
    "loans": {"sss": {"value": "1000", "confidence": 0.95}},
    "contributions": {
        "withholding_tax": {"value": "600", "confidence": 0.97},
        "sss": {"value": "1250", "confidence": 0.97},
        "philhealth": {"value": "600", "confidence": 0.97},
        "pagibig": {"value": "200", "confidence": 0.97},
    },
    "other_deductions": [],
}


EMERGENCY = {  # the product the app's policy no longer lists
    "key": "emergency", "name": "Emergency Loan", "term_months": 8, "installments_per_month": 2,
    "interest": {"method": "none", "annual_rate": "0"}, "min_service_months": 6,
    "max_amount": {"rank_and_file": "25000", "supervisor": "35000", "section_manager": "50000",
                   "department_manager": "75000", "executive": "100000"},
    "existing_loan": "within_max", "existing_loan_row": "emergency_loan",
    "conditions": ["At least 6 months of service", "Approval of the HR Manager"],
    "section": "3.17.3 Emergency Loan",
}


@pytest.fixture
def two_types(cpfi) -> LoanPolicy:
    data = cpfi.model_dump(mode="json")
    data["products"] = [*data["products"], EMERGENCY]
    return LoanPolicy.model_validate(data)


def run(policy, **changes):
    inputs = {"pay_base": D("22350"), "existing_deductions": D("1000"), "today": TODAY, **changes}
    return assess(AssessmentInput(**inputs), policy)


def by_key(assessment):
    return {product.key: product for product in assessment.products}


# ---------------------------------------------------------------- the math

def test_salary_loan_schedule_is_semi_monthly_with_add_on_interest(two_types):
    salary, emergency = two_types.products
    schedule = schedule_for(D("15000"), 12, terms_for(salary, two_types))
    assert (schedule.installment, schedule.count, schedule.monthly) == (D("675.00"), 24, D("1350.00"))
    assert (schedule.total_repayment, schedule.total_interest) == (D("16200.00"), D("1200.00"))
    schedule = schedule_for(D("25000"), 8, terms_for(emergency, two_types))
    assert (schedule.installment, schedule.count, schedule.monthly) == (D("1562.50"), 16, D("3125.00"))
    assert schedule.total_interest == 0


def test_maximums_for_the_job_level(two_types):
    assessment = run(two_types)
    assert (assessment.verdict, assessment.reason) == (Verdict.AFFORDABLE, Reason.HAS_ROOM)
    assert assessment.max_installment == D("14645.00")  # 70% of 22,350 minus 1,000
    assert assessment.job_level.key == "rank_and_file" and assessment.job_level_assumed
    salary, emergency = assessment.products
    assert (salary.status, salary.option.amount, salary.limited_by) == ("available", D("15000.00"), "policy_max")
    assert (emergency.status, emergency.option.amount, emergency.limited_by) == ("available", D("25000.00"),
                                                                              "policy_max")
    assert assessment.best_offer is salary.option and assessment.all_fit_together


def test_a_higher_job_level_can_hit_the_deduction_limit_and_not_fit_both_at_once(two_types):
    assessment = run(two_types, job_level="department_manager", existing_deductions=D("11000"))
    salary, emergency = assessment.products  # room: 15,645 - 11,000 = 4,645 a month
    assert not assessment.job_level_assumed and assessment.job_level.label == "Department Manager"
    assert (salary.option.amount, salary.limited_by) == (D("51600.00"), "deduction_limit")  # 4,644 a month
    assert (emergency.option.amount, emergency.limited_by) == (D("37100.00"), "deduction_limit")
    assert salary.option.schedule.monthly <= D("4645") and emergency.option.schedule.monthly <= D("4645")
    assert assessment.all_fit_together is False


def test_a_salary_loan_still_being_paid_blocks_a_new_one(two_types):
    assessment = run(two_types, existing_loans={"salary_loan": ExistingLoan(D("1350"))})
    products = by_key(assessment)
    assert products["salary"].status == "existing_loan" and products["salary"].option is None
    assert products["emergency"].status == "available"
    assert assessment.verdict is Verdict.AFFORDABLE and assessment.best_offer is products["emergency"].option


def test_an_emergency_loan_balance_counts_against_the_maximum(two_types):
    known = by_key(run(two_types, existing_loans={"emergency_loan": ExistingLoan(D("1000"), D("5000"))}))["emergency"]
    assert (known.available_max, known.option.amount, known.limited_by) == (D("20000.00"), D("20000.00"),
                                                                           "existing_balance")
    assert not known.balance_assumed
    assumed = by_key(run(two_types, existing_loans={"emergency_loan": ExistingLoan(D("1000"))}))["emergency"]
    assert (assumed.existing_balance, assumed.balance_assumed) == (D("8000.00"), True)  # 1,000 a month x 8
    used = by_key(run(two_types, existing_loans={"emergency_loan": ExistingLoan(None, D("25000"))}))["emergency"]
    assert used.status == "max_used"


def test_no_loan_type_available(two_types):
    assessment = run(two_types, existing_loans={"salary_loan": ExistingLoan(D("1350")),
                                           "emergency_loan": ExistingLoan(None, D("30000"))})
    assert (assessment.verdict, assessment.reason) == (Verdict.DECLINED, Reason.NOT_AVAILABLE)
    line = template_explanation(assessment, two_types)["verdict_line"]
    assert line == "The employee can't take a new loan right now."


def test_no_room_under_the_70_percent_limit(two_types):
    assessment = run(two_types, existing_deductions=D("16000"))
    assert (assessment.verdict, assessment.reason) == (Verdict.DECLINED, Reason.NO_ROOM)
    assert {p.status for p in assessment.products} == {"no_room"}
    assert "above the 70% limit" in template_explanation(assessment, two_types)["explanation"]


def test_service_rule_applies_only_when_the_date_hired_is_known(two_types):
    assert {p.status for p in run(two_types).products} == {"available"}
    hired = run(two_types, date_hired=TODAY.replace(month=3))  # 9 months of service
    assert by_key(hired)["salary"].status == "not_eligible" and by_key(hired)["emergency"].status == "available"


# ---------------------------------------------------------------- words

def test_verdict_line_names_each_loan_type(two_types):
    words = template_explanation(run(two_types), two_types)
    assert words["verdict_line"] == ("The employee can borrow up to ₱15,000.00 as a Salary Loan, paid over 12 months, "
                                     "or up to ₱25,000.00 as an Emergency Loan, paid over 8 months.")
    assert "₱675.00 every payday for 12 months (24 installments, 8% interest a year, ₱16,200.00 in all)" in words[
        "explanation"]
    assert "Rank and File maximums are used" in words["explanation"]
    assert words["policy_reference"] == "3.17.1 Loans and the deduction limit"
    blocked = template_explanation(run(two_types, existing_loans={"salary_loan": ExistingLoan(D("1350"))}), two_types, "tl")
    assert blocked["verdict_line"] == ("Puwedeng humiram ang empleyado ng hanggang ₱25,000.00 bilang Emergency Loan, "
                                       "babayaran sa loob ng 8 buwan. Kailangan munang matapos bayaran ang "
                                       "kasalukuyang Salary Loan.")


def test_facts_list_each_loan_type_and_the_ai_may_say_one_cant_be_offered(two_types):
    assessment = run(two_types, existing_loans={"salary_loan": ExistingLoan(D("1350"))}, job_level="supervisor")
    facts = build_facts(assessment, two_types)
    assert [t["name"] for t in facts["loan_types"]] == ["Salary Loan", "Emergency Loan"]
    assert facts["loan_types"][1]["largest_loan_that_fits"] == "₱35,000.00"
    assert facts["job_level"] == "Supervisor" and "terms_offered_months" not in facts["policy"]
    ai = AIExplanation(headline="An emergency loan fits", explanation=(
        "The employee can borrow up to ₱35,000.00 as an Emergency Loan over 8 months. A new Salary Loan is not "
        "allowed until the current one is fully paid."), policy_reference="3.17.3 Emergency Loan")
    assert check_explanation(ai, facts, assessment.verdict, "en") == []
    wrong = ai.model_copy(update={"explanation": "The employee can borrow up to ₱40,000.00 as an Emergency Loan."})
    assert check_explanation(wrong, facts, assessment.verdict, "en") == ["number_not_in_facts"]


# ---------------------------------------------------------------- the page and the routes (the app's own policy)

def body(payslip=None, **employee):
    return {"payslip": payslip or CARD, "monthly": {}, "employee": employee, "request": {}}


def test_the_app_offers_the_salary_loan_only(cpfi):
    assert [product.name for product in cpfi.products] == ["Salary Loan"]
    assessment = run(cpfi)
    assert [(p.name, p.option.amount) for p in assessment.products] == [("Salary Loan", D("15000.00"))]
    assert template_explanation(assessment, cpfi)["verdict_line"] == (
        "The employee can borrow up to ₱15,000.00 as a Salary Loan, paid over 12 months.")
    short = run(cpfi, date_hired=TODAY.replace(month=3))  # 9 months of service: no Salary Loan until 1 year
    assert (short.verdict, short.reason) == (Verdict.DECLINED, Reason.NOT_AVAILABLE)


def test_page_shows_the_cpfi_policy_without_the_removed_fields(cpfi_client):
    page = cpfi_client.get("/loan-evaluator/").get_data(as_text=True)
    assert "<strong>70%</strong>" in page and "Salary Loan: 12 months" in page
    assert "Emergency Loan: 8 months" not in page  # no Emergency Loan in the verdict
    assert 'id="f-job_level"' in page and "Department Manager" in page
    for gone in ("f-pay_period_start", "f-pay_period_end", "a-language", "a-amount", "a-term", "le-assess-btn",
                 "a-status", "a-hired", "Check a specific loan", "Employee details for the policy", "Basic salary is",
                 "Ask about the loan policy"):
        assert gone not in page
    assert 'type="hidden"' in page and 'data-field="pay_frequency"' in page  # still read, just not shown
    assert 'data-loan="salary_loan"' in page and 'data-loan="emergency_loan"' in page  # loans still being paid
    assert "Sample policy" not in page


def test_assess_gives_the_salary_loan(cpfi_client):
    data = cpfi_client.post("/loan-evaluator/assess", json=body()).get_json()
    assessment = data["assessment"]
    assert assessment["verdict"] == "AFFORDABLE" and data["monthly"]["pay_base"]["value"] == "22350.00"
    assert [(p["name"], p["option"]["amount"]) for p in assessment["products"]] == [("Salary Loan", "15000.00")]
    assert assessment["job_level"] == {"key": "rank_and_file", "label": "Rank and File", "assumed": True}
    assert data["explanation"]["verdict_line"].startswith("The employee can borrow up to ₱15,000.00 as a Salary Loan")
    assert "Emergency" not in data["explanation"]["verdict_line"]
    assert data["explanation"]["language"] == "en"  # no language sent: the setting
    executive = cpfi_client.post("/loan-evaluator/assess", json=body(job_level="executive")).get_json()
    assert executive["assessment"]["products"][0]["option"]["amount"] == "100000.00"


def test_existing_company_loans_from_the_form(cpfi_client):
    payslip = {**CARD, "loans": {**CARD["loans"], "salary_loan": {"value": "675", "confidence": 0.95},
                                 "emergency_loan": {"value": "500", "balance": "4000", "confidence": 0.95}}}
    data = cpfi_client.post("/loan-evaluator/assess", json=body(payslip)).get_json()
    (salary,) = data["assessment"]["products"]
    assert salary["status"] == "existing_loan"  # a Salary Loan still being paid must be paid off first
    assert data["assessment"]["verdict"] == "DECLINED"
    assert data["monthly"]["existing_deductions"]["value"] == "2175.00"  # SSS 1,000 + 675 + emergency 500 still count


def test_missing_tax_and_contributions_come_from_the_government_tables(cpfi_client):
    payslip = {**CARD, "contributions": {"sss": {"value": "1250", "confidence": 0.97}}}
    data = cpfi_client.post("/loan-evaluator/assess", json=body(payslip)).get_json()
    items = data["government"]["items"]
    assert items["sss"]["used"] is False and items["philhealth"]["used"] is True
    assert (items["philhealth"]["amount"], items["pagibig"]["amount"]) == ("600.00", "200.00")
    assert items["withholding_tax"]["amount"] == "317.55"  # 15% of (25,000 - 2,050 - 20,833)
    assert data["monthly"]["pay_base"]["value"] == "22632.45"  # 25,000 - 2,050 - 317.55
    assert any("government tables" in note for note in data["monthly"]["pay_base"]["notes"])


def test_extract_detects_the_job_level_and_fills_in_the_tables(cpfi_app, cpfi_client, samples):
    cpfi_app.extensions[EXTENSION_KEY] = FakeExtractor(ORACLE["01_vertical_list.xlsx"])
    with (samples / "01_vertical_list.xlsx").open("rb") as file:
        data = cpfi_client.post("/loan-evaluator/extract", data={"file": (file, "card.xlsx")}).get_json()
    assert data["job_level"] == {"key": "supervisor", "label": "Supervisor", "source": "position",
                                 "matched": "supervisor"}
    assert data["monthly_prefill"]["pay_base"]["value"] == "37991.67"  # the card's own tax and contributions
    assert not any(item["used"] for item in data["government"]["items"].values())

    cpfi_app.extensions[EXTENSION_KEY] = FakeExtractor(ORACLE["03_digital_taglish.pdf"])
    with (samples / "03_digital_taglish.pdf").open("rb") as file:
        data = cpfi_client.post("/loan-evaluator/extract", data={"file": (file, "card.pdf")}).get_json()
    assert data["job_level"]["key"] is None  # "Production Operator": HR chooses
    assert all(item["used"] for item in data["government"]["items"].values())  # no tax or contributions shown
    rows = {row["key"]: row for row in data["loans"]}
    assert rows["company"]["has_loan"] and rows["salary_loan"]["has_loan"]  # "Salary Loan" naming no lender
    assert not rows["other"]["has_loan"]


def test_ai_explanation_of_the_salary_loan(cpfi_app, cpfi_client):
    fake = FakeExplainer(explanation={
        "headline": "The salary loan fits", "explanation": (
            "The employee can borrow up to ₱15,000.00 as a Salary Loan over 12 months, within the 70% limit."),
        "counter_offer_sentence": None, "policy_reference": "Salary Loan"})
    cpfi_app.extensions[EXPLAINER_KEY] = fake
    data = cpfi_client.post("/loan-evaluator/assess/explanation", json=body()).get_json()
    assert data["explanation"]["source"] == "ai" and data["explanation"]["policy_reference"] == "3.17.2 Salary Loan"
