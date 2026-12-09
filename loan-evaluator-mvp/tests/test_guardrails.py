"""Explanations and policy answers: the standard wording, and the checks the AI's wording must pass."""
import json
import re

import pytest

from loan_evaluator.ai.base import AIExplainer, ExplanationResult, PolicyAnswerResult
from loan_evaluator.errors import AIServiceError
from tests.sample_policy import sample_policy_text
from loan_evaluator.schemas import AIExplanation, AIPolicyAnswer
from loan_evaluator.services.affordability import AssessmentInput, FigureCheck, Verdict, assess
from loan_evaluator.services.explanation import (
    NOT_COVERED, answer_question, build_facts, check_explanation, closest_section, explain, numbers_in,
    template_explanation,
)

from .conftest import TODAY, D

POLICY_TEXT = sample_policy_text()


def ask(pay_base="25000", existing="5000", amount=None, term=None, **extra):
    return AssessmentInput(pay_base=D(pay_base), existing_deductions=D(existing), amount=D(amount),
                           term_months=term, today=TODAY, **extra)


class FakeExplainer(AIExplainer):
    provider, model = "fake", "fake-1"

    def __init__(self, explanation=None, answer=None, error=None):
        self.explanation, self.answer, self.error = explanation, answer, error
        self.calls = []

    def explain(self, facts, policy_text, language):
        self.calls.append(("explain", facts, language))
        if self.error:
            raise self.error
        return ExplanationResult(AIExplanation.model_validate(self.explanation), self.provider, self.model)

    def answer_question(self, question, policy_text, language):
        self.calls.append(("question", question, language))
        if self.error:
            raise self.error
        return PolicyAnswerResult(AIPolicyAnswer.model_validate(self.answer), self.provider, self.model)


def scenarios(make_policy):
    """One assessment for every verdict reason."""
    strict = make_policy(optional_rules={"eligible_employment_statuses": ["Regular"], "min_tenure_months": 6})
    capped = make_policy(optional_rules={"max_loan_multiple_of_basic": "2"})
    remaining = make_policy(optional_rules={"min_remaining_pay": "17000"})
    sample = make_policy()
    check = FigureCheck("pay_base", "Monthly net pay before loans", ("Converted from a semi-monthly payslip",))
    from datetime import date
    return {
        "WITHIN_LIMIT": assess(ask(amount="54000", term=12), sample),
        "WITHIN_LIMIT:exact": assess(ask(amount="60000", term=12), sample),
        "HAS_ROOM": assess(ask(), sample),
        "HAS_ROOM:remaining": assess(ask(), remaining),
        "OVER_LIMIT": assess(ask(amount="96000", term=12), sample),
        "LOW_REMAINING_PAY": assess(ask(amount="54000", term=12), remaining),
        "NO_ROOM:full": assess(ask(existing="10000", amount="54000", term=12), sample),
        "NO_ROOM:over": assess(ask(existing="12000"), sample),
        "NO_ROOM:tiny": assess(ask(existing="9996"), sample),
        "NO_ROOM:remaining": assess(ask(existing="8000"), remaining),
        "TERM_TOO_LONG": assess(ask(amount="96000", term=36), sample),
        "TERM_NOT_OFFERED": assess(ask(amount="30000", term=9), sample),
        "OVER_BASIC_MULTIPLE": assess(ask(amount="54000", term=12, basic_salary=D("20000")), capped),
        "STATUS_NOT_ELIGIBLE": assess(ask(amount="54000", term=12, employment_status="Probationary",
                                          date_hired=date(2020, 1, 1)), strict),
        "TENURE_TOO_SHORT": assess(ask(amount="54000", term=12, employment_status="Regular",
                                       date_hired=date(2026, 7, 1)), strict),
        "CHECK_FIGURES": assess(ask(pay_base=None, amount="54000", term=12), sample),
        "PROVISIONAL": assess(ask(amount="54000", term=12, figures_to_check=(check,)), sample),
    }, {"HAS_ROOM:remaining": remaining, "LOW_REMAINING_PAY": remaining, "NO_ROOM:remaining": remaining,
        "OVER_BASIC_MULTIPLE": capped, "STATUS_NOT_ELIGIBLE": strict, "TENURE_TOO_SHORT": strict}


# ---------------------------------------------------------------- the standard explanations

@pytest.mark.parametrize("language", ["en", "tl"])
def test_every_verdict_has_complete_standard_wording(make_policy, policy, language):
    cases, policies = scenarios(make_policy)
    for name, assessment in cases.items():
        words = template_explanation(assessment, policies.get(name, policy), language)
        text = " ".join(filter(None, [words["verdict_line"], words["headline"], words["explanation"],
                                      words["counter_offer_sentence"]]))
        assert "{" not in text and "None" not in text, name
        assert not re.search(r"\s[,.]|  |₱\s|\(\s*\)", text), (name, text)  # no blanks where a value was missing
        assert words["policy_reference"] in POLICY_TEXT, name
        assert words["source"] == "template" and words["language"] == language


def test_standard_wording_for_the_pitch(policy):
    words = template_explanation(assess(ask(amount="54000", term=12), policy), policy, "en")
    assert words["explanation"] == (
        "A monthly installment of ₱4,500.00 for 12 months brings total loan deductions to ₱9,500.00, which is "
        "38.0% of the monthly net pay of ₱25,000.00. That is within the 40% limit, with ₱500.00 a month to spare, "
        "and leaves ₱15,500.00 after loans.")
    declined = template_explanation(assess(ask(amount="96000", term=12), policy), policy, "en")
    assert declined["counter_offer_sentence"] == (
        "HR can offer ₱60,000.00 over 12 months (₱5,000.00 a month), or the full ₱96,000.00 over 24 months "
        "(₱4,000.00 a month).")
    taglish = template_explanation(assess(ask(amount="96000", term=12), policy), policy, "tl")
    assert taglish["headline"] == "Lampas sa deduction limit"
    assert taglish["counter_offer_sentence"].startswith("Puwedeng i-offer ng HR ang ₱60,000.00 sa loob ng 12 buwan")


def test_exactly_at_the_limit_says_so(policy):
    words = template_explanation(assess(ask(amount="60000", term=12), policy), policy, "en")
    assert "exactly at the 40% limit, which the policy allows" in words["explanation"]


def test_the_verdict_line_says_how_much_and_for_how_long(policy):
    capacity = template_explanation(assess(ask(), policy), policy, "en")
    assert capacity["verdict_line"] == "The employee can borrow up to ₱120,000.00 and pay it over up to 24 months."
    taglish = template_explanation(assess(ask(), policy), policy, "tl")
    assert taglish["verdict_line"] == ("Puwedeng humiram ang empleyado ng hanggang ₱120,000.00 at bayaran ito nang "
                                       "hanggang 24 buwan.")
    fits = template_explanation(assess(ask(amount="54000", term=12), policy), policy, "en")
    assert fits["verdict_line"] == "The employee can borrow ₱54,000.00 and pay it over 12 months (₱4,500.00 a month)."
    too_much = template_explanation(assess(ask(amount="96000", term=12), policy), policy, "en")
    assert too_much["verdict_line"] == ("₱96,000.00 over 12 months is too much. The employee can borrow up to "
                                        "₱120,000.00 and pay it over up to 24 months.")
    none = template_explanation(assess(ask(existing="10000"), policy), policy, "en")
    assert none["verdict_line"] == "The employee can't take a new loan right now."


def test_a_provisional_verdict_says_what_to_check(policy):
    check = FigureCheck("other_deductions", "Monthly other deductions", ("Other loan (unclassified): confirm it",))
    assessment = assess(ask(figures_to_check=(check,)), policy)
    words = template_explanation(assessment, policy, "en")
    assert words["provisional"] is True
    assert words["explanation"].endswith("Before deciding, HR should check: Monthly other deductions.")
    assert template_explanation(assessment, policy, "tl")["explanation"].endswith(
        "Bago magdesisyon, i-check muna ng HR ang: Monthly other deductions.")
    facts = build_facts(assessment, policy)
    assert facts["figures_to_check"] == ["Monthly other deductions: Other loan (unclassified): confirm it"]


def test_ai_wording_for_a_provisional_verdict_must_mention_the_check(policy):
    check = FigureCheck("other_deductions", "Monthly other deductions", ("Other loan (unclassified): confirm it",))
    assessment = assess(ask(figures_to_check=(check,)), policy)
    room = {"headline": "There's room for a new loan", "counter_offer_sentence": None, "policy_reference": None}
    silent = FakeExplainer(explanation={**room, "explanation": "Up to ₱5,000.00 a month can still go to a new loan, "
                                                               "so the employee can borrow up to ₱120,000.00."})
    words = explain(assessment, policy, POLICY_TEXT, "en", lambda: silent)
    assert silent.calls and words["source"] == "template" and "Before deciding" in words["explanation"]
    careful = FakeExplainer(explanation={**room, "explanation": "Up to ₱5,000.00 a month can still go to a new loan. "
                                                                "HR should check the other deductions first."})
    assert explain(assessment, policy, POLICY_TEXT, "en", lambda: careful)["source"] == "ai"


def test_unknown_language_falls_back_to_english(policy):
    assert template_explanation(assess(ask(), policy), policy, "fr")["language"] == "en"


# ---------------------------------------------------------------- facts for the AI

def test_facts_hold_the_decided_numbers_and_nothing_personal(policy):
    assessment = assess(ask(amount="96000", term=12, employment_status="Regular"), policy)
    facts = build_facts(assessment, policy)
    text = json.dumps(facts, ensure_ascii=False)
    assert facts["verdict"] == "DECLINED"
    assert facts["request_result"]["share_of_pay"] == "52.0%"
    assert [offer["amount"] for offer in facts["counter_offers"]] == ["₱60,000.00", "₱96,000.00"]
    assert "Regular" not in text  # the status is only sent when it decided the verdict
    for word in ("name", "employee_number", "Maria", "BF-"):
        assert word not in text


def test_numbers_are_read_however_they_are_written():
    assert numbers_in("₱4,500.00 and 4500 and 38.0% over 12-month terms") == {
        D("4500.00"), D("38.0"), D("12")}
    assert numbers_in(None) == set()


# ---------------------------------------------------------------- the checks

def good_explanation(**changes):
    explanation = {
        "headline": "The loan fits the policy",
        "explanation": ("A monthly installment of ₱4,500 for 12 months brings deductions to ₱9,500.00, or 38% of "
                        "net pay, within the 40% limit."),
        "counter_offer_sentence": None,
        "policy_reference": "3. Deduction limit",
    }
    explanation.update(changes)
    return AIExplanation.model_validate(explanation)


@pytest.fixture
def fits(policy):
    assessment = assess(ask(amount="54000", term=12), policy)
    return assessment, build_facts(assessment, policy)


def test_good_wording_passes(fits):
    assessment, facts = fits
    assert check_explanation(good_explanation(), facts, assessment.verdict, "en") == []


@pytest.mark.parametrize("changes, problem", [
    ({"explanation": "A monthly installment of ₱4,800.00 fits within the 40% limit."}, "number_not_in_facts"),
    ({"explanation": "It fits within the limit, leaving ₱16,000 for 2027."}, "number_not_in_facts"),
    ({"headline": "Fits at 38%"}, "number_in_headline"),
    ({"explanation": "The loan is approved: the installment of ₱4,500.00 fits within the limit."}, "approval_wording"),
    ({"explanation": "The installment of ₱4,500.00 exceeds what the employee can pay."}, "contradicts_verdict"),
    ({"explanation": "Deductions would be 38.0% of pay, which is over the 40% limit."}, "contradicts_verdict"),
    ({"explanation": "Here is a summary of ₱4,500.00 for 12 months."}, "verdict_not_stated"),
    ({"counter_offer_sentence": "HR can offer ₱54,000.00 over 12 months."}, "offer_without_counter_offers"),
])
def test_bad_wording_is_caught(fits, changes, problem):
    assessment, facts = fits
    assert problem in check_explanation(good_explanation(**changes), facts, assessment.verdict, "en")


def test_declined_wording(policy):
    assessment = assess(ask(amount="96000", term=12), policy)
    facts = build_facts(assessment, policy)
    ok = good_explanation(
        headline="Above the deduction limit",
        explanation="An installment of ₱8,000.00 would bring deductions to 52.0% of net pay, above the 40% limit.",
        counter_offer_sentence="HR can offer ₱60,000.00 over 12 months, or ₱96,000.00 over 24 months.")
    assert check_explanation(ok, facts, assessment.verdict, "en") == []
    contradicting = good_explanation(headline="Above the deduction limit",
                                     explanation="An installment of ₱8,000.00 is affordable and within the 40% limit.")
    assert "contradicts_verdict" in check_explanation(contradicting, facts, assessment.verdict, "en")
    negated = good_explanation(headline="Above the deduction limit",
                               explanation="An installment of ₱8,000.00 is not within the 40% limit.")
    assert check_explanation(negated, facts, assessment.verdict, "en") == []
    wrong_headline = good_explanation(headline="The loan fits the policy",
                                      explanation="An installment of ₱8,000.00 is not within the 40% limit.")
    assert "contradicts_verdict" in check_explanation(wrong_headline, facts, assessment.verdict, "en")


def test_taglish_wording(policy):
    fits = assess(ask(amount="54000", term=12), policy)
    facts = build_facts(fits, policy)
    ok = good_explanation(explanation="Pasok ito sa 40% limit: ₱4,500.00 kada buwan, 38.0% ng net pay.")
    assert check_explanation(ok, facts, Verdict.AFFORDABLE, "tl") == []
    wrong = good_explanation(explanation="Hindi pasok ang ₱4,500.00 kada buwan; lampas sa 40% limit.")
    assert "contradicts_verdict" in check_explanation(wrong, facts, Verdict.AFFORDABLE, "tl")
    declined = assess(ask(amount="96000", term=12), policy)
    no = good_explanation(headline="Lampas sa deduction limit",
                          explanation="Hindi pasok: aabot sa 52.0% ng net pay, lampas sa 40% limit.")
    assert check_explanation(no, build_facts(declined, policy), Verdict.DECLINED, "tl") == []


# ---------------------------------------------------------------- explain(): AI words or standard words

def test_ai_wording_is_used_when_it_passes(fits, policy):
    assessment, _ = fits
    fake = FakeExplainer(explanation=good_explanation(policy_reference="Deduction limit").model_dump())
    words = explain(assessment, policy, POLICY_TEXT, "en", lambda: fake)
    assert words["source"] == "ai" and words["explanation"].startswith("A monthly installment of ₱4,500")
    assert words["policy_reference"] == "3. Deduction limit"  # matched to the real heading
    assert fake.calls[0][0] == "explain"


def test_failed_checks_fall_back_to_the_standard_wording(fits, policy):
    assessment, _ = fits
    fake = FakeExplainer(explanation=good_explanation(explanation="It fits: ₱4,999.99 a month.").model_dump())
    words = explain(assessment, policy, POLICY_TEXT, "en", lambda: fake)
    assert words["source"] == "template" and "didn't pass" in words["note"]


def test_ai_errors_fall_back_to_the_standard_wording(fits, policy):
    assessment, _ = fits
    fake = FakeExplainer(error=AIServiceError("Gemini is busy.", code="ai_busy"))
    words = explain(assessment, policy, POLICY_TEXT, "en", lambda: fake)
    assert words["source"] == "template" and words["note"] == "AI explanation not available: Gemini is busy."

    def broken():
        raise RuntimeError("boom")

    words = explain(assessment, policy, POLICY_TEXT, "en", broken)
    assert words["source"] == "template" and words["note"] == "AI explanation not available right now."


def test_needs_hr_check_never_calls_the_ai(policy):
    assessment = assess(ask(pay_base=None, amount="54000", term=12), policy)
    fake = FakeExplainer(explanation=good_explanation().model_dump())
    words = explain(assessment, policy, POLICY_TEXT, "en", lambda: fake)
    assert fake.calls == [] and words["source"] == "template"
    assert "Monthly net pay before loans" in words["explanation"]


def test_counter_offer_sentence_from_the_ai_only_when_there_are_offers(policy):
    assessment = assess(ask(amount="96000", term=12), policy)
    fake = FakeExplainer(explanation={
        "headline": "Above the deduction limit",
        "explanation": "An installment of ₱8,000.00 would bring deductions to 52.0% of net pay, above the 40% limit.",
        "counter_offer_sentence": None, "policy_reference": None})
    words = explain(assessment, policy, POLICY_TEXT, "en", lambda: fake)
    assert words["source"] == "ai"
    assert words["counter_offer_sentence"].startswith("HR can offer ₱60,000.00")  # the standard one fills in
    assert words["policy_reference"] == "3. Deduction limit"


# ---------------------------------------------------------------- policy questions

def test_policy_answer_from_the_ai(policy):
    fake = FakeExplainer(answer={"covered": True, "answer": "Loans are paid over 3, 6, 12, 18 or 24 months.",
                                 "section": "Loan terms"})
    answer = answer_question("What terms are there?", policy, POLICY_TEXT, "en", lambda: fake)
    assert answer["source"] == "ai" and answer["section"] == "4. Loan terms" and answer["covered"]


def test_policy_answer_not_covered(policy):
    fake = FakeExplainer(answer={"covered": False, "answer": "Probably yes.", "section": None})
    answer = answer_question("Can I pay early?", policy, POLICY_TEXT, "tl", lambda: fake)
    assert answer == {**answer, "covered": False, "answer": NOT_COVERED["tl"], "section": None}


def test_policy_answer_with_a_made_up_section_is_not_shown(policy):
    fake = FakeExplainer(answer={"covered": True, "answer": "There is a ₱500 fee.", "section": "9. Fees"})
    answer = answer_question("Are there fees?", policy, POLICY_TEXT, "en", lambda: fake)
    assert not answer["covered"] and answer["answer"] == NOT_COVERED["en"]


def test_policy_answer_with_a_number_not_in_the_policy_shows_the_section(policy):
    fake = FakeExplainer(answer={"covered": True, "answer": "The longest term is 36 months.",
                                 "section": "4. Loan terms"})
    answer = answer_question("Longest term?", policy, POLICY_TEXT, "en", lambda: fake)
    assert answer["source"] == "policy_text" and answer["section"] == "4. Loan terms"
    assert "24 months" in answer["answer"] and "isn't in the policy" in answer["note"]


def test_policy_question_without_ai_shows_the_closest_section(policy):
    fake = FakeExplainer(error=AIServiceError("Gemini is busy.", code="ai_busy"))
    answer = answer_question("Is there any interest charged?", policy, POLICY_TEXT, "en", lambda: fake)
    assert answer["source"] == "policy_text" and answer["section"] == "5. Interest"
    assert answer["note"].startswith("The AI couldn't answer right now")
    nothing = answer_question("Pwede ba mag-resign?", policy, POLICY_TEXT, "tl", lambda: fake)
    assert not nothing["covered"] and nothing["answer"] == NOT_COVERED["tl"]


def test_closest_section():
    assert closest_section("How many months can the term be?", POLICY_TEXT) == "4. Loan terms"
    assert closest_section("zzz", POLICY_TEXT) is None
