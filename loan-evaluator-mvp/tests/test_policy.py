"""The loan policy files: the rules load, reject bad values, and agree with the text the AI quotes."""
import json

import pytest

from loan_evaluator.policy import (
    PolicyError, find_heading, load_policy, load_policy_text, policy_from_config, policy_headings, policy_sections,
)


@pytest.fixture
def text() -> str:
    return load_policy_text()


def test_sample_policy_loads(policy):
    assert policy.is_sample
    assert policy.limit_percent == "40%"
    assert policy.allowed_terms == [3, 6, 12, 18, 24]
    assert policy.max_term_months == 24
    assert policy.interest.method == "none"
    assert policy.pay_base == "net_before_loans"
    assert policy.public()["is_sample"] is True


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
    data = json.loads(load_policy.__wrapped__().model_dump_json())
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
    data = json.loads(load_policy.__wrapped__().model_dump_json())
    data["max_deduction_ratio"] = "0.35"
    path = tmp_path / "official.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert policy_from_config({"LOAN_POLICY_RULES": str(path)}).limit_percent == "35%"
    assert policy_from_config({}).limit_percent == "40%"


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
