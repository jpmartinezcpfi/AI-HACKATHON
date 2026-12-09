"""The loan policy files: the rules load, reject bad values, and agree with the text the AI quotes.

The app's policy is CPFI's 3.17 Loans; the SAMPLE policy from the pitch deck stays as a test fixture for
the general loan math."""
import json

import pytest

from loan_evaluator.policy import (
    PolicyError, find_heading, load_policy, load_policy_text, policy_from_config, policy_headings, policy_sections,
)
from tests.sample_policy import SAMPLE_RULES, sample_policy_text


@pytest.fixture
def text() -> str:
    return sample_policy_text()


@pytest.fixture
def cpfi_text() -> str:
    return load_policy_text()


# ---------------------------------------------------------------- CPFI 3.17 Loans (the app's policy)

def test_cpfi_policy_loads(cpfi):
    assert not cpfi.is_sample
    assert cpfi.limit_percent == "70%" and cpfi.pay_base == "net_before_loans"
    assert [p.key for p in cpfi.products] == ["salary"]  # the verdict offers the Salary Loan only
    assert [level.label for level in cpfi.job_levels] == [
        "Rank and File", "Supervisor", "Section Manager", "Department Manager", "Executive"]
    assert cpfi.default_job_level == "rank_and_file"
    (salary,) = cpfi.products
    assert (salary.term_months, salary.installments_per_month, salary.installment_count) == (12, 2, 24)
    assert salary.interest.method == "flat" and str(salary.interest.annual_rate) == "0.08"
    assert salary.existing_loan == "must_be_paid" and salary.min_service_months == 12
    public = cpfi.public()
    assert [p["name"] for p in public["products"]] == ["Salary Loan"]
    assert public["products"][0]["interest"] == "8% interest a year"


def test_cpfi_rules_and_text_agree(cpfi, cpfi_text):
    sections = {heading: " ".join(body.split()) for heading, body in policy_sections(cpfi_text).items()}
    headings = policy_headings(cpfi_text)
    for heading in [*cpfi.sections.model_dump().values(), *(p.section for p in cpfi.products)]:
        assert heading in headings
    assert "shall not exceed 70% of net pay" in sections["3.17.1 Loans and the deduction limit"]
    salary = sections["3.17.2 Salary Loan"]
    assert "8% per annum" in salary and "24 equal semi-monthly installments" in salary
    assert "one (1) year of service" in salary and "fully paid" in salary and "pre-terminated" in salary
    assert not any("Emergency" in heading for heading in headings)  # left out of the text the verdict quotes
    for product, heading in ((cpfi.products[0], "3.17.2.3 Salary Loan maximum amounts"),):
        for level in cpfi.job_levels:
            assert f"{level.label}: ₱{product.max_amount[level.key]:,.0f}" in sections[heading]


@pytest.mark.parametrize("position, grade, level, matched", [
    ("Production Supervisor", None, "supervisor", "supervisor"),
    ("HR Manager", None, "section_manager", "manager"),  # a plain "Manager": the lower manager level
    ("Department Manager, Finance", None, "department_manager", "department manager"),
    ("Assistant Manager", None, "section_manager", "assistant manager"),
    ("Vice President for Sales", None, "executive", "vice president"),
    ("General Manager", None, "executive", "general manager"),
    ("Machine Operator", "Rank and File", "rank_and_file", "rank and file"),
    ("Executive Assistant", None, None, None),  # "executive" alone isn't a level
    ("Account Executive", "RF-3", None, None),
    (None, None, None, None),
])
def test_job_level_from_the_position(cpfi, position, grade, level, matched):
    found, words = cpfi.detect_job_level(position, grade)
    assert (found.key if found else None, words) == (level, matched)


def test_products_must_name_every_job_level(tmp_path):
    data = json.loads(load_policy.__wrapped__().model_dump_json())
    del data["products"][0]["max_amount"]["executive"]
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PolicyError, match="one amount for each job level"):
        load_policy(str(path))


# ---------------------------------------------------------------- the SAMPLE policy (test fixture)

def test_sample_policy_loads(policy):
    assert policy.is_sample
    assert policy.limit_percent == "40%"
    assert policy.allowed_terms == [3, 6, 12, 18, 24]
    assert policy.max_term_months == 24
    assert policy.interest.method == "none"
    assert policy.pay_base == "net_before_loans"
    assert policy.public()["is_sample"] is True and policy.products == []


def test_every_section_named_in_the_rules_is_a_heading_in_the_text(policy, text):
    headings = policy_headings(text)
    for heading in policy.sections.model_dump().values():
        assert heading in headings


def test_rules_and_text_agree_on_the_numbers(policy, text):
    sections = {heading: " ".join(body.split()) for heading, body in policy_sections(text).items()}
    terms = [str(t) for t in policy.allowed_terms]
    terms_sentence = ", ".join(terms[:-1]) + " or " + terms[-1] + " months"
    assert f"{policy.limit_percent} of the employee's monthly net pay before loan deductions" in sections[
        policy.sections.limit]
    assert "exactly " + policy.limit_percent in sections[policy.sections.limit]
    assert terms_sentence in sections[policy.sections.terms]
    assert f"The longest term is {policy.max_term_months} months" in sections[policy.sections.terms]
    assert f"{policy.limit_percent} limit" in sections[policy.sections.counter_offers]
    assert f"longer than {policy.max_term_months} months" in sections[policy.sections.counter_offers]
    assert f"nearest ₱{policy.amount_step.normalize():f}" in sections[policy.sections.counter_offers]
    assert "no interest" in sections[policy.sections.interest]
    assert "MP2" in sections[policy.sections.limit] and "PAGIBIG_MP2" in policy.exclude_from_existing_deductions
    assert "SAMPLE" in text and policy.is_sample


def test_optional_rules_are_off_in_the_sample(policy, text):
    rules = policy.optional_rules
    assert rules.eligible_employment_statuses is None and rules.min_tenure_months is None
    assert rules.max_loan_multiple_of_basic is None and rules.min_remaining_pay is None
    eligibility = " ".join(policy_sections(text)[policy.sections.eligibility].split())
    assert "no employment-status or length-of-service" in eligibility


@pytest.mark.parametrize("change, message", [
    ({"max_deduction_ratio": "0"}, "more than 0"),
    ({"max_deduction_ratio": "1.5"}, "at most 1"),
    ({"term_options": [12, 6]}, "shortest to longest"),
    ({"term_options": [6, 36]}, "max_term_months"),
    ({"amount_step": "0"}, "more than zero"),
    ({"interest": {"method": "flat", "annual_rate": "2"}}, "between 0 and 1"),
    ({"unknown_setting": True}, "Extra inputs"),
])
def test_bad_rules_are_rejected_at_load(tmp_path, change, message):
    data = json.loads(load_policy.__wrapped__(SAMPLE_RULES).model_dump_json())
    data.update(change)
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PolicyError, match=message):
        load_policy(str(path))


def test_missing_policy_file(tmp_path):
    with pytest.raises(PolicyError, match="Couldn't read"):
        load_policy(str(tmp_path / "nowhere.json"))
    with pytest.raises(PolicyError, match="Couldn't read"):
        load_policy_text(str(tmp_path / "nowhere.md"))


def test_policy_from_config_uses_the_configured_file(tmp_path):
    data = json.loads(load_policy.__wrapped__(SAMPLE_RULES).model_dump_json())
    data["max_deduction_ratio"] = "0.35"
    path = tmp_path / "official.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert policy_from_config({"LOAN_POLICY_RULES": str(path)}).limit_percent == "35%"
    assert policy_from_config({}).limit_percent == "70%"  # blank: CPFI 3.17 Loans


@pytest.mark.parametrize("reference, heading", [
    ("3. Deduction limit", "3. Deduction limit"),
    ("deduction limit", "3. Deduction limit"),
    ("Section 3. Deduction limit", "3. Deduction limit"),
    ("Loan terms", "4. Loan terms"),
    ("limit", None),  # too short to match on its own
    ("Penalties for late payment", None),
    (None, None),
    ("", None),
])
def test_find_heading(text, reference, heading):
    assert find_heading(reference, text) == heading


@pytest.mark.parametrize("reference, heading", [
    ("3.17.2 Salary Loan", "3.17.2 Salary Loan"),
    ("Salary Loan", "3.17.2 Salary Loan"),
    ("Emergency Loan", None),  # not in the text the verdict quotes any more
    ("Section 3.17.1 Loans and the deduction limit", "3.17.1 Loans and the deduction limit"),
    ("Car loans", None),
])
def test_find_heading_in_the_cpfi_policy(cpfi_text, reference, heading):
    assert find_heading(reference, cpfi_text) == heading
