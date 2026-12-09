"""Monthly figures: what the policy math uses, built from the salary card as HR left it in the form."""
from copy import deepcopy

import pytest

from loan_evaluator.schemas import MonthlyOverride, PayslipExtraction, PayslipForm
from loan_evaluator.services.monthly_figures import apply_overrides, compute_monthly, prefill_from_summary
from loan_evaluator.services.payslip_summary import build_summary

THRESHOLD = 0.85
CARD = {  # gross 30,000; deductions 7,375; net 22,625
    "pay_frequency": {"value": "monthly", "confidence": 0.97},
    "gross_pay": {"value": "30000", "confidence": 0.98},
    "net_pay": {"value": "22625", "confidence": 0.98},
    "total_deductions": {"value": "7375", "confidence": 0.95},
    "basic_salary": {"value": "28000", "confidence": 0.97},
    "basic_salary_basis": {"value": "monthly", "confidence": 0.9},
    "loans": {"sss": {"value": "1000", "confidence": 0.96}, "company": {"value": "2000", "confidence": 0.93}},
    "contributions": {
        "withholding_tax": {"value": "1500", "confidence": 0.97},
        "sss": {"value": "1125", "confidence": 0.97},
        "philhealth": {"value": "750", "confidence": 0.97},
        "pagibig": {"value": "200", "confidence": 0.97},
    },
    "other_deductions": [
        {"label": "Canteen", "category": "OTHER_DEDUCTION", "value": "300", "confidence": 0.9},
        {"label": "Pag-IBIG MP2", "category": "PAGIBIG_MP2", "value": "500", "confidence": 0.95},
    ],
}


def card(**changes) -> PayslipForm:
    data = deepcopy(CARD)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict) and key not in ("loans", "contributions"):
            data[key] = {**data[key], **value}
        else:
            data[key] = value
    return PayslipForm.model_validate(data)


def figures(form: PayslipForm, policy):
    return compute_monthly(form, policy, THRESHOLD)


def value(figure) -> str | None:
    return None if figure.value is None else str(figure.value)


def test_monthly_payslip(policy):
    result = figures(card(), policy)
    assert list(result) == ["pay_base", "existing_deductions", "other_deductions", "basic_salary"]
    assert value(result["pay_base"]) == "26425.00"  # 30,000 - 1,500 - 1,125 - 750 - 200
    assert value(result["existing_deductions"]) == "3000.00"  # SSS loan + company loan
    assert value(result["other_deductions"]) == "300.00"  # canteen; MP2 left out
    assert value(result["basic_salary"]) == "28000.00"
    assert not any(f.needs_check for f in result.values())
    assert result["pay_base"].confidence == 0.97  # the lowest of frequency, gross pay and contributions
    assert result["existing_deductions"].confidence == 0.93
    assert result["other_deductions"].confidence == 0.9
    assert any("MP2" in note for note in result["other_deductions"].notes)
    assert [line["label"] for line in result["existing_deductions"].breakdown] == [
        "SSS loan", "Other company loan / cash advance"]
    assert [line["label"] for line in result["other_deductions"].breakdown] == ["Canteen"]


def test_a_loan_without_a_named_lender_is_an_unclear_other_deduction(policy):
    unclear = card(loans={"sss": {"value": "1000", "confidence": 0.96},
                          "other": {"value": "800", "confidence": 0.95}}, net_pay={"value": "23825"})
    result = figures(unclear, policy)
    other = result["other_deductions"]
    assert value(result["existing_deductions"]) == "1000.00"
    assert value(other) == "1100.00"  # the unnamed loan + canteen
    assert other.needs_check and "doesn't say whose loan this is" in other.check_reasons[0]
    assert not result["existing_deductions"].needs_check
    confirmed = card(loans={"other": {"value": "800", "confidence": 0.95, "confirmed": True}},
                     net_pay={"value": "24825"})
    assert not figures(confirmed, policy)["other_deductions"].needs_check
    table_line = card(other_deductions=[{"label": "Salary Loan", "category": "OTHER_LOAN", "value": "800",
                                         "confidence": 0.8}])
    other = figures(table_line, policy)["other_deductions"]
    assert other.confidence == 0.8 and len(other.check_reasons) == 2  # low confidence and no lender


def test_semi_monthly_payslip_is_doubled_and_flagged(policy):
    result = figures(card(pay_frequency={"value": "semi_monthly"}), policy)
    assert value(result["pay_base"]) == "52850.00"
    assert value(result["existing_deductions"]) == "6000.00"
    assert value(result["other_deductions"]) == "600.00"
    assert value(result["basic_salary"]) == "28000.00"  # the basis says monthly: no conversion
    assert result["pay_base"].needs_check and result["existing_deductions"].needs_check
    assert result["other_deductions"].needs_check
    assert "semi-monthly" in result["pay_base"].check_reasons[0]
    assert not result["basic_salary"].needs_check


def test_weekly_payslip_without_contributions_uses_the_government_tables(policy):
    result = figures(card(pay_frequency={"value": "weekly"}, gross_pay={"value": "6000"}, contributions={}),
                     policy)
    # a week: SSS 300.00 (5% of a 26,000 credit, x 12/52), PhilHealth 161.54 (2.5% of 28,000 basic),
    # Pag-IBIG 46.15 (200 a month), tax 102.65 (weekly table on 5,492.31); (6,000 - 610.34) x 52 / 12
    assert value(result["pay_base"]) == "23355.19"
    reasons = " ".join(result["pay_base"].check_reasons)
    assert "weekly" in reasons and "No tax or government contributions" not in reasons
    note = " ".join(result["pay_base"].notes)
    assert "government tables: withholding tax, sss contribution, philhealth contribution, pag-ibig contribution" in note


def test_only_missing_items_come_from_the_government_tables(policy):
    shown = card(contributions={"sss": {"value": "1125", "confidence": 0.97}})
    result = figures(shown, policy)
    # SSS as printed; PhilHealth 700 and Pag-IBIG 200 from the tables; tax on 30,000 - 2,025 = 27,975: 1,071.30
    assert value(result["pay_base"]) == "26903.70"
    assert "withholding tax, philhealth contribution, pag-ibig contribution" in " ".join(result["pay_base"].notes)
    assert figures(card(), policy)["pay_base"].notes == [
        "Gross pay minus withholding tax and SSS, PhilHealth and Pag-IBIG contributions."]


def test_low_confidence_source_is_named(policy):
    result = figures(card(gross_pay={"confidence": 0.61}), policy)
    pay_base = result["pay_base"]
    assert pay_base.needs_check and pay_base.confidence == 0.61
    assert "Gross pay needs checking (61% confidence)" in pay_base.check_reasons


def test_fields_checked_or_typed_by_hr_dont_count(policy):
    confirmed = figures(card(gross_pay={"confidence": 0.61, "confirmed": True}), policy)["pay_base"]
    assert not confirmed.needs_check and confirmed.confidence == 0.97
    typed = figures(card(gross_pay={"value": "30000", "confidence": None}), policy)["pay_base"]
    assert not typed.needs_check


def test_gross_missing_rebuilds_from_net(policy):
    result = figures(card(gross_pay={"value": None}), policy)["pay_base"]
    assert value(result) == "26425.00"  # 22,625 + 3,000 loans + 300 canteen + 500 MP2
    assert result.needs_check and "rebuilt from net pay" in result.check_reasons[0]


def test_gross_and_net_missing(policy):
    result = figures(card(gross_pay={"value": None}, net_pay={"value": None}), policy)["pay_base"]
    assert result.value is None and result.needs_check


def test_totals_that_dont_add_up_are_flagged(policy):
    result = figures(card(total_deductions={"value": "7000"}), policy)["pay_base"]
    assert result.needs_check and "doesn't match its net pay" in result.check_reasons[-1]


def test_unknown_frequency_is_treated_as_monthly_and_flagged(policy):
    result = figures(card(pay_frequency={"value": None, "confidence": None}), policy)
    assert value(result["pay_base"]) == "26425.00"
    assert "Pay frequency not found" in result["pay_base"].check_reasons[0]


def test_no_deductions_means_zero_and_nothing_to_check(policy):
    result = figures(card(pay_frequency={"value": "semi_monthly"}, loans={}, other_deductions=[],
                          net_pay={"value": "26425"}), policy)
    for key in ("existing_deductions", "other_deductions"):
        assert value(result[key]) == "0.00" and not result[key].needs_check and result[key].confidence is None


def test_loan_without_an_amount_needs_a_check(policy):
    result = figures(card(loans={"sss": {"value": None, "confidence": 0.9}}), policy)["existing_deductions"]
    assert result.needs_check and "SSS loan has no amount" in result.check_reasons[0]


def test_categories_moved_by_hr_are_respected(make_policy):
    strict = make_policy(count_other_deductions=False)
    others = [
        {"label": "Coop loan", "category": "COOP_LOAN", "value": "400", "confidence": 0.95},
        {"label": "Canteen", "category": "OTHER_DEDUCTION", "value": "300", "confidence": 0.95},
        {"label": "Tax adj.", "category": "WITHHOLDING_TAX", "value": "100", "confidence": 0.95},
    ]
    result = figures(card(other_deductions=others), strict)
    assert value(result["existing_deductions"]) == "3400.00"  # loans + coop loan
    assert value(result["other_deductions"]) == "0.00"  # canteen not counted by this policy
    assert any("counts loans only" in note for note in result["other_deductions"].notes)
    assert value(result["pay_base"]) == "26325.00"  # the tax line counts as tax


@pytest.mark.parametrize("basic, basis, frequency, expected, flagged", [
    ("1000", "daily_rate", "monthly", "21750.00", False),  # x 261 / 12
    ("14000", "per_cutoff", "semi_monthly", "28000.00", True),
    ("28000", None, "monthly", "28000.00", True),
    ("14000", None, "semi_monthly", "28000.00", True),
])
def test_basic_salary(policy, basic, basis, frequency, expected, flagged):
    form = card(basic_salary={"value": basic}, basic_salary_basis={"value": basis, "confidence": 0.95},
                pay_frequency={"value": frequency})
    result = figures(form, policy)["basic_salary"]
    assert value(result) == expected and result.needs_check is flagged


def test_hr_can_confirm_or_type_over_a_figure(policy):
    result = figures(card(pay_frequency={"value": "semi_monthly"}), policy)
    apply_overrides(result, {
        "pay_base": MonthlyOverride(value="50000"),
        "existing_deductions": MonthlyOverride(confirmed=True),
    })
    pay_base, existing = result["pay_base"], result["existing_deductions"]
    assert value(pay_base) == "50000.00" and pay_base.overridden and not pay_base.needs_check
    assert str(pay_base.computed_value) == "52850.00"
    assert value(existing) == "6000.00" and existing.confirmed and not existing.needs_check
    assert result["other_deductions"].needs_check  # confirming one figure doesn't confirm the others
    assert pay_base.to_json()["computed_value"] == "52850.00"


def test_prefill_from_a_real_summary(policy):
    extraction = PayslipExtraction.model_validate({
        "is_payslip": True,
        "pay_frequency": {"value": "Monthly", "confidence": 0.97},
        "basic_salary": {"value": "₱28,000.00", "confidence": 0.97},
        "basic_salary_basis": {"value": "monthly", "confidence": 0.9},
        "gross_pay": {"value": 30000, "confidence": 0.98},
        "total_deductions": {"value": 7375, "confidence": 0.95},
        "net_pay": {"value": 22625, "confidence": 0.98},
        "deductions": [
            {"raw_label": "W/Tax", "category": "WITHHOLDING_TAX", "amount": 1500, "confidence": 0.97},
            {"raw_label": "SSS", "category": "SSS_CONTRIBUTION", "amount": 1125, "confidence": 0.97},
            {"raw_label": "PhilHealth", "category": "PHILHEALTH_CONTRIBUTION", "amount": 750, "confidence": 0.97},
            {"raw_label": "HDMF", "category": "PAGIBIG_CONTRIBUTION", "amount": 200, "confidence": 0.97},
            {"raw_label": "SSS Sal Loan", "category": "SSS_SALARY_LOAN", "amount": 1000, "confidence": 0.96},
            {"raw_label": "Company Loan", "category": "COMPANY_LOAN", "amount": 2000, "confidence": 0.93},
            {"raw_label": "Canteen", "category": "OTHER_DEDUCTION", "amount": 300, "confidence": 0.9},
            {"raw_label": "MP2", "category": "PAGIBIG_MP2", "amount": 500, "confidence": 0.95},
        ],
    })
    summary = build_summary(extraction, checks={}, threshold=THRESHOLD)
    prefill = prefill_from_summary(summary, policy, THRESHOLD)
    assert prefill["pay_base"]["value"] == "26425.00"
    assert prefill["existing_deductions"]["value"] == "3000.00"
    assert prefill["other_deductions"]["value"] == "300.00"
    assert prefill["basic_salary"]["value"] == "28000.00"
    assert prefill["pay_base"]["needs_check"] is False
    assert set(prefill["pay_base"]) >= {"label", "confidence", "check_reasons", "notes", "breakdown"}


def test_money_taken_without_a_line_counts_as_an_other_deduction(policy):
    result = figures(card(net_pay={"value": "22125"}), policy)  # ₱500 less than every deduction shown explains
    other = result["other_deductions"]
    assert value(other) == "800.00"  # canteen 300 + 500 not itemized
    assert ("Not itemized on the payslip", "500.00") in [(line["label"], line["amount"]) for line in other.breakdown]
    assert other.needs_check and "net pay is ₱500.00 lower" in other.check_reasons[-1]
    assert result["pay_base"].check_reasons == []  # the gap explains the totals, so they aren't flagged twice
    assert value(figures(card(), policy)["other_deductions"]) == "300.00"  # nothing missing: nothing added
