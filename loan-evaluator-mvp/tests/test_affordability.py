"""The loan math. The first tests use the numbers from the pitch deck; they must never change."""
from dataclasses import replace
from datetime import date

import pytest

from loan_evaluator.services.affordability import (
    AssessmentInput, FigureCheck, Reason, Verdict, assess, max_amount_for, months_between, schedule_for,
)

from .conftest import TODAY, D


def ask(pay_base="25000", existing="5000", amount=None, term=None, **extra) -> AssessmentInput:
    return AssessmentInput(pay_base=D(pay_base), existing_deductions=D(existing), amount=D(amount),
                           term_months=term, today=TODAY, **extra)


def offers(assessment):
    return [(o.kind, str(o.option.amount), o.option.term_months, str(o.option.schedule.installment),
             str(o.option.deduction_percent)) for o in assessment.counter_offers]


# ---------------------------------------------------------------- the pitch deck

def test_pitch_request_that_fits(policy):
    result = assess(ask(amount="54000", term=12), policy)
    assert result.verdict is Verdict.AFFORDABLE and result.reason is Reason.WITHIN_LIMIT
    assert str(result.limit_amount) == "10000.00"
    assert str(result.max_installment) == "5000.00"
    assert str(result.existing_percent) == "20.0"
    option = result.result
    assert str(option.schedule.installment) == "4500.00"
    assert str(option.total_deductions) == "9500.00"
    assert str(option.deduction_percent) == "38.0"
    assert str(option.room_after) == "500.00"
    assert str(option.remaining_pay) == "15500.00"
    assert result.counter_offers == []


def test_pitch_request_declined_with_two_counter_offers(policy):
    result = assess(ask(amount="96000", term=12), policy)
    assert result.verdict is Verdict.DECLINED and result.reason is Reason.OVER_LIMIT
    assert str(result.result.schedule.installment) == "8000.00"
    assert str(result.result.deduction_percent) == "52.0"
    assert offers(result) == [
        ("lower_amount", "60000.00", 12, "5000.00", "40.0"),
        ("change_term", "96000.00", 24, "4000.00", "36.0"),
    ]


def test_pitch_no_room_when_existing_deductions_reach_the_limit(policy):
    result = assess(ask(existing="10000", amount="54000", term=12), policy)
    assert result.verdict is Verdict.DECLINED and result.reason is Reason.NO_ROOM
    assert result.counter_offers == [] and result.largest_loans == []
    assert str(result.max_installment) == "0.00"


def test_existing_deductions_above_the_limit(policy):
    result = assess(ask(existing="12000"), policy)
    assert result.reason is Reason.NO_ROOM
    assert str(result.existing_percent) == "48.0"
    assert str(result.max_installment) == "0.00"


# ---------------------------------------------------------------- the limit, exactly

def test_exactly_at_the_limit_passes(policy):
    result = assess(ask(amount="60000", term=12), policy)
    assert result.verdict is Verdict.AFFORDABLE
    assert str(result.result.deduction_percent) == "40.0"
    assert str(result.result.room_after) == "0.00"


def test_one_centavo_over_the_limit_is_declined_and_never_shows_40_0(policy):
    result = assess(ask(existing="5000.01", amount="60000", term=12), policy)
    assert result.verdict is Verdict.DECLINED and result.reason is Reason.OVER_LIMIT
    assert str(result.result.deduction_percent) == "40.1"
    assert offers(result)[0] == ("lower_amount", "59900.00", 12, "4991.67", "40.0")


def test_limit_uses_the_exact_amount_not_a_rounded_one(policy):
    # 40% of 25,000.01 is 10,000.004: an installment of 5,000.00 fits, 5,000.01 doesn't.
    fits = assess(ask(pay_base="25000.01", amount="60000", term=12), policy)
    assert fits.verdict is Verdict.AFFORDABLE
    over = assess(ask(pay_base="25000.01", amount="60000.12", term=12), policy)
    assert over.verdict is Verdict.DECLINED


# ---------------------------------------------------------------- terms

def test_term_above_the_maximum_offers_an_allowed_term(policy):
    result = assess(ask(amount="96000", term=36), policy)
    assert result.verdict is Verdict.DECLINED and result.reason is Reason.TERM_TOO_LONG
    assert offers(result) == [("change_term", "96000.00", 24, "4000.00", "36.0")]


def test_term_above_the_maximum_and_amount_too_big_for_any_term(policy):
    result = assess(ask(amount="200000", term=36), policy)
    assert result.reason is Reason.TERM_TOO_LONG
    assert offers(result) == [("lower_amount", "120000.00", 24, "5000.00", "40.0")]


def test_term_not_in_the_list(policy):
    result = assess(ask(amount="30000", term=9), policy)
    assert result.reason is Reason.TERM_NOT_OFFERED
    assert offers(result) == [("change_term", "30000.00", 6, "5000.00", "40.0")]


def test_no_longer_term_when_already_at_the_longest(policy):
    result = assess(ask(amount="130000", term=24), policy)
    assert result.reason is Reason.OVER_LIMIT
    assert offers(result) == [("lower_amount", "120000.00", 24, "5000.00", "40.0")]


# ---------------------------------------------------------------- no request: largest loan per term

def test_largest_loan_per_term_when_no_request(policy):
    result = assess(ask(), policy)
    assert result.verdict is Verdict.AFFORDABLE and result.reason is Reason.HAS_ROOM
    assert result.mode == "capacity"
    assert [(o.term_months, str(o.amount)) for o in result.largest_loans] == [
        (3, "15000.00"), (6, "30000.00"), (12, "60000.00"), (18, "90000.00"), (24, "120000.00")]
    assert str(result.best_offer.amount) == "120000.00" and result.best_offer.term_months == 24


def test_term_without_amount_is_still_capacity_mode(policy):
    result = assess(ask(term=12), policy)
    assert result.mode == "capacity" and result.reason is Reason.HAS_ROOM
    assert result.to_json()["request"] == {"amount": None, "term_months": 12}


def test_room_too_small_for_the_smallest_loan_is_no_room(policy):
    result = assess(ask(existing="9996"), policy)  # ₱4 a month: under ₱100 even over 24 months
    assert result.reason is Reason.NO_ROOM
    assert str(result.max_installment) == "4.00"


# ---------------------------------------------------------------- rounding

def test_installment_rounds_up_and_last_installment_adjusts(policy):
    schedule = schedule_for(D("10000"), 3, policy)
    assert str(schedule.installment) == "3333.34"
    assert str(schedule.last_installment) == "3333.32"
    assert str(schedule.total_repayment) == "10000.00"
    assert schedule.installment * 2 + schedule.last_installment == D("10000.00")


def test_largest_amount_rounds_down_to_the_step(policy):
    assert str(max_amount_for(D("1234.56"), 12, policy)) == "14800.00"
    assert max_amount_for(D("0"), 12, policy) == 0
    assert max_amount_for(D("-5"), 12, policy) == 0


def test_same_input_same_verdict(policy):
    first = assess(ask(amount="96000", term=12), policy).to_json()
    for _ in range(5):
        assert assess(ask(amount="96000", term=12), policy).to_json() == first


# ---------------------------------------------------------------- figures HR must check

def test_unsure_figures_give_a_provisional_verdict_right_away(policy):
    check = FigureCheck("pay_base", "Monthly net pay before loans", ("Converted from a semi-monthly payslip",))
    result = assess(ask(amount="54000", term=12, figures_to_check=(check,)), policy)
    assert result.verdict is Verdict.AFFORDABLE and result.reason is Reason.WITHIN_LIMIT
    assert result.provisional and result.checks == [check]
    assert str(result.result.schedule.installment) == "4500.00"
    assert result.to_json()["provisional"] is True
    assert assess(ask(amount="54000", term=12), policy).provisional is False


def test_a_missing_figure_stops_the_verdict_and_keeps_its_reason(policy):
    why = FigureCheck("pay_base", "Monthly net pay before loans", ("Gross pay and net pay are both missing",))
    unsure = FigureCheck("other_deductions", "Monthly other deductions", ("Other loan: confirm the lender",))
    result = assess(ask(pay_base=None, figures_to_check=(why, unsure)), policy)
    assert result.verdict is Verdict.NEEDS_HR_CHECK and result.reason is Reason.CHECK_FIGURES
    assert result.checks == [why, unsure] and not result.provisional
    assert result.result is None and result.largest_loans == []


def test_missing_or_impossible_figures_need_a_check(policy):
    assert assess(ask(pay_base=None), policy).checks[0].reasons == ("Missing; type the monthly amount in",)
    assert assess(ask(pay_base="0"), policy).checks[0].reasons == ("Must be more than zero",)
    assert assess(ask(existing="-1"), policy).checks[0].reasons == ("Can't be negative",)
    assert assess(ask(existing=None), policy).verdict is Verdict.NEEDS_HR_CHECK


def test_basic_salary_check_is_ignored_while_the_cap_rule_is_off(policy):
    check = FigureCheck("basic_salary", "Monthly basic salary", ("Basic salary not found",))
    result = assess(ask(amount="54000", term=12, figures_to_check=(check,)), policy)
    assert result.verdict is Verdict.AFFORDABLE


def test_bad_requests_are_rejected(policy):
    with pytest.raises(ValueError, match="term"):
        assess(ask(amount="54000"), policy)
    with pytest.raises(ValueError, match="above zero"):
        assess(ask(amount="0", term=12), policy)


# ---------------------------------------------------------------- optional rules (off in the sample policy)

def test_employment_status_rule(make_policy):
    strict = make_policy(optional_rules={"eligible_employment_statuses": ["Regular"]})
    declined = assess(ask(amount="54000", term=12, employment_status="Probationary"), strict)
    assert declined.verdict is Verdict.DECLINED and declined.reason is Reason.STATUS_NOT_ELIGIBLE
    assert declined.counter_offers == [] and declined.largest_loans == []
    assert assess(ask(amount="54000", term=12, employment_status=" regular "), strict).verdict is Verdict.AFFORDABLE
    missing = assess(ask(amount="54000", term=12), strict)
    assert missing.verdict is Verdict.NEEDS_HR_CHECK and missing.checks[0].key == "employment_status"


def test_length_of_service_rule(make_policy):
    strict = make_policy(optional_rules={"min_tenure_months": 6})
    short = assess(ask(amount="54000", term=12, date_hired=date(2026, 7, 1)), strict)
    assert short.verdict is Verdict.DECLINED and short.reason is Reason.TENURE_TOO_SHORT
    assert short.rules[0].detail.startswith("5 months")
    assert assess(ask(amount="54000", term=12, date_hired=date(2026, 6, 2)), strict).verdict is Verdict.AFFORDABLE
    assert assess(ask(amount="54000", term=12), strict).verdict is Verdict.NEEDS_HR_CHECK
    future = assess(ask(amount="54000", term=12, date_hired=date(2027, 1, 5)), strict)
    assert future.verdict is Verdict.NEEDS_HR_CHECK


def test_basic_salary_cap_rule(make_policy):
    capped = make_policy(optional_rules={"max_loan_multiple_of_basic": "2"})
    result = assess(ask(amount="54000", term=12, basic_salary=D("20000")), capped)
    assert result.verdict is Verdict.DECLINED and result.reason is Reason.OVER_BASIC_MULTIPLE
    assert str(result.cap_amount) == "40000.00"
    assert offers(result) == [("lower_amount", "40000.00", 12, "3333.34", "33.3")]
    assert [(o.term_months, str(o.amount)) for o in result.largest_loans] == [
        (3, "15000.00"), (6, "30000.00"), (12, "40000.00"), (18, "40000.00"), (24, "40000.00")]
    assert result.best_offer.term_months == 24  # the cap is reached at 12 months, and still fits over 24
    assert assess(ask(amount="54000", term=12), capped).verdict is Verdict.NEEDS_HR_CHECK  # no basic salary


def test_minimum_pay_left_after_loans_rule(make_policy):
    strict = make_policy(optional_rules={"min_remaining_pay": "17000"})
    result = assess(ask(amount="54000", term=12), strict)
    assert result.verdict is Verdict.DECLINED and result.reason is Reason.LOW_REMAINING_PAY
    assert result.binding_rule == "min_remaining_pay"
    assert str(result.max_installment) == "3000.00"
    assert offers(result)[0] == ("lower_amount", "36000.00", 12, "3000.00", "32.0")


# ---------------------------------------------------------------- interest (none in the sample policy)

def test_flat_interest(make_policy):
    flat = make_policy(interest={"method": "flat", "annual_rate": "0.12"})
    schedule = schedule_for(D("12000"), 12, flat)
    assert str(schedule.total_repayment) == "13440.00"
    assert str(schedule.installment) == "1120.00"
    assert str(schedule.total_interest) == "1440.00"
    assert str(max_amount_for(D("1120"), 12, flat)) == "12000.00"


def test_amortized_interest(make_policy):
    amortized = make_policy(interest={"method": "amortized", "annual_rate": "0.12"})
    schedule = schedule_for(D("12000"), 12, amortized)
    assert str(schedule.installment) == "1066.19"
    assert schedule.last_installment <= schedule.installment
    assert schedule.total_repayment == schedule.installment * 11 + schedule.last_installment
    assert schedule.total_repayment - D("12000") == schedule.total_interest
    assert abs(schedule.total_interest - D("794.28")) < D("1")
    assert str(max_amount_for(schedule.installment, 12, amortized)) == "12000.00"


def test_interest_rate_of_zero_is_no_interest(make_policy):
    zero = make_policy(interest={"method": "amortized", "annual_rate": "0"})
    assert str(schedule_for(D("10000"), 3, zero).installment) == "3333.34"


# ---------------------------------------------------------------- dates

@pytest.mark.parametrize("start, end, months", [
    (date(2026, 1, 15), date(2026, 3, 14), 1),
    (date(2026, 1, 15), date(2026, 3, 15), 2),
    (date(2025, 12, 2), date(2026, 12, 2), 12),
    (date(2026, 12, 2), date(2026, 12, 2), 0),
])
def test_months_between(start, end, months):
    assert months_between(start, end) == months


def test_inputs_are_not_changed(policy):
    original = ask(amount="96000", term=12)
    copy = replace(original)
    assess(original, policy)
    assert original == copy
