"""Withholding tax and SSS, PhilHealth and Pag-IBIG contributions from the government tables (employee share)."""
import json
from decimal import Decimal

import pytest

from loan_evaluator.policy import PolicyError
from loan_evaluator.schemas import PayFrequency as F
from loan_evaluator.services.government import (
    government_items, load_government_rates, pagibig_employee, philhealth_employee, sss_employee,
    sss_salary_credit, withholding_tax,
)
from tests.conftest import D


@pytest.fixture
def rates():
    return load_government_rates()


@pytest.mark.parametrize("pay, credit, employee", [
    ("4000", "5000", "250.00"),  # below ₱5,250: the lowest credit
    ("5249.99", "5000", "250.00"),
    ("5250", "5500", "275.00"),
    ("20250", "20500", "1025.00"),
    ("34749.99", "34500", "1725.00"),
    ("34750", "35000", "1750.00"),
    ("120000", "35000", "1750.00"),  # the highest credit
])
def test_sss_salary_credit_and_employee_share(rates, pay, credit, employee):
    assert sss_salary_credit(D(pay), rates) == D(credit)
    assert sss_employee(D(pay), rates) == D(employee)


@pytest.mark.parametrize("basic, employee", [("8000", "250.00"), ("42000", "1050.00"), ("150000", "2500.00")])
def test_philhealth_counts_from_the_floor_to_the_ceiling(rates, basic, employee):
    assert philhealth_employee(D(basic), rates) == D(employee)


@pytest.mark.parametrize("pay, employee", [("1500", "15.00"), ("5000", "100.00"), ("42000", "200.00")])
def test_pagibig_rate_and_cap(rates, pay, employee):
    assert pagibig_employee(D(pay), rates) == D(employee)


@pytest.mark.parametrize("taxable, frequency, tax", [
    ("20833", F.MONTHLY, "0.00"),
    ("25000", F.MONTHLY, "625.05"),  # 15% of the 4,167 over 20,833
    ("41000", F.MONTHLY, "3408.40"),  # 1,875 + 20% of the 7,667 over 33,333
    ("100000", F.MONTHLY, "16875.05"),
    ("10417", F.SEMI_MONTHLY, "0.00"),
    ("20500", F.SEMI_MONTHLY, "1704.10"),  # 937.50 + 20% of the 3,833 over 16,667
    ("5492.31", F.WEEKLY, "102.65"),
    ("25000", None, "625.05"),  # pay frequency unknown: the monthly table
])
def test_withholding_tax_tables(rates, taxable, frequency, tax):
    assert withholding_tax(D(taxable), frequency, rates) == D(tax)


def test_items_for_a_monthly_salary(rates):
    items = government_items(D("44000"), D("42000"), F.MONTHLY, {}, rates)
    assert {key: str(item.amount) for key, item in items.items()} == {
        "withholding_tax": "3408.40", "sss": "1750.00", "philhealth": "1050.00", "pagibig": "200.00"}
    assert all(item.used for item in items.values())
    assert "35,000 monthly salary credit" in items["sss"].basis
    assert "RA 10963" in items["withholding_tax"].source


def test_items_for_a_semi_monthly_payslip_use_what_the_card_shows(rates):
    items = government_items(D("22000"), D("42000"), F.SEMI_MONTHLY, {"sss": D("875")}, rates)
    assert items["sss"].amount == D("875.00") and items["sss"].used is False  # the card shows it
    assert (items["philhealth"].amount, items["pagibig"].amount) == (D("525.00"), D("100.00"))  # half a month each
    assert items["withholding_tax"].amount == D("1704.10")  # semi-monthly table on 22,000 - 1,500
    assert items["withholding_tax"].monthly == D("3408.20")


def test_without_gross_pay_there_is_no_tax_and_basic_salary_is_used(rates):
    items = government_items(None, D("30000"), F.MONTHLY, {}, rates)
    assert set(items) == {"sss", "philhealth", "pagibig"}
    assert items["sss"].amount == D("1500.00")
    assert government_items(None, None, F.MONTHLY, {}, rates) == {}


def test_basic_salary_missing_falls_back_to_gross_pay(rates):
    items = government_items(D("30000"), None, F.MONTHLY, {}, rates)
    assert items["philhealth"].amount == D("750.00") and "gross pay" in items["philhealth"].basis


def test_bad_rates_file_is_rejected(tmp_path):
    data = json.loads(load_government_rates.__wrapped__().model_dump_json())
    data["withholding_tax"]["tables"]["monthly"].reverse()
    path = tmp_path / "rates.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PolicyError, match="out of order"):
        load_government_rates(str(path))
    with pytest.raises(PolicyError, match="Couldn't read"):
        load_government_rates(str(tmp_path / "nowhere.json"))


def test_rates_file_names_its_sources(rates):
    assert rates.sss.employee_rate == Decimal("0.05") and "2024-006" in rates.sss.source
    assert "2025-0002" in rates.philhealth.source and "460" in rates.pagibig.source
