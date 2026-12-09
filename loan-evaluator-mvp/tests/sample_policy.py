"""The SAMPLE policy from the pitch deck (one deduction limit, a choice of terms), kept for the tests of the
general loan math. The app's own policy is CPFI's 3.17 Loans, in loan_evaluator/policy/."""
from pathlib import Path

from loan_evaluator.policy import LoanPolicy, load_policy, load_policy_text

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE_RULES = str(FIXTURES / "sample_policy.json")
SAMPLE_TEXT = str(FIXTURES / "sample_policy.md")


def sample_policy() -> LoanPolicy:
    return load_policy(SAMPLE_RULES)


def sample_policy_text() -> str:
    return load_policy_text(SAMPLE_TEXT)
