"""Loan policy: the rules (loan_policy.json) and the text HR and the AI read (loan_policy.md).

The JSON is the single source of truth for the math. The Markdown is what the AI quotes when it explains
a verdict or answers a policy question. tests/test_policy.py checks that the two agree on the key numbers.
Point LOAN_POLICY_RULES / LOAN_POLICY_TEXT in .env at other files to use a different policy.
"""
import json
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

POLICY_DIR = Path(__file__).resolve().parent
DEFAULT_RULES = POLICY_DIR / "loan_policy.json"
DEFAULT_TEXT = POLICY_DIR / "loan_policy.md"
_HEADING = re.compile(r"^#{2,3}\s+(.+?)\s*$", re.MULTILINE)


class PolicyError(Exception):
    """The policy files are missing or invalid. Raised at startup so the problem is seen right away."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InterestRule(_Strict):
    method: Literal["none", "flat", "amortized"] = "none"
    annual_rate: Decimal = Decimal("0")  # 0.12 means 12% a year

    @field_validator("annual_rate")
    @classmethod
    def _rate_range(cls, value: Decimal) -> Decimal:
        if not Decimal("0") <= value <= Decimal("1"):
            raise ValueError("annual_rate must be between 0 and 1 (0.12 means 12% a year)")
        return value


class OptionalRules(_Strict):
    max_loan_multiple_of_basic: Decimal | None = None  # e.g. 2 = loan up to 2 months of basic salary
    min_remaining_pay: Decimal | None = None  # pay that must be left after all loan deductions
    eligible_employment_statuses: list[str] | None = None  # e.g. ["Regular"]
    min_tenure_months: int | None = None

    @field_validator("max_loan_multiple_of_basic", "min_remaining_pay")
    @classmethod
    def _positive(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value <= 0:
            raise ValueError("must be more than zero, or null to turn the rule off")
        return value

    @field_validator("min_tenure_months")
    @classmethod
    def _tenure(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("must be zero or more, or null to turn the rule off")
        return value

    @field_validator("eligible_employment_statuses")
    @classmethod
    def _statuses(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and not [s for s in value if s.strip()]:
            raise ValueError("list at least one status, or use null to turn the rule off")
        return value


class PolicySections(_Strict):
    """Headings in loan_policy.md, used as the source shown under each explanation."""

    eligibility: str
    limit: str
    terms: str
    interest: str
    counter_offers: str
    decision: str


class JobLevel(_Strict):
    """A job level with its own loan maximums. keywords: words in the position or job grade that point to it."""

    key: str
    label: str
    keywords: list[str] = []


class LoanProduct(_Strict):
    """A loan type with its own term, interest and maximum per job level (e.g. Salary Loan, Emergency Loan).

    existing_loan: what a loan of the same type already on the payslip means for a new one:
      "must_be_paid": no new loan until it is fully paid; "within_max": the balance still owed plus the new
      loan must stay within the maximum; "ignore": nothing.
    existing_loan_row: the row in the form's Existing loans table that holds this loan.
    """

    key: str
    name: str
    term_months: int
    installments_per_month: int = 1
    interest: InterestRule = InterestRule()
    min_service_months: int | None = None
    max_amount: dict[str, Decimal]
    existing_loan: Literal["must_be_paid", "within_max", "ignore"] = "ignore"
    existing_loan_row: str | None = None
    conditions: list[str] = []
    section: str

    @field_validator("term_months")
    @classmethod
    def _term(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("must be more than zero")
        return value

    @field_validator("installments_per_month")
    @classmethod
    def _installments(cls, value: int) -> int:
        if value not in (1, 2):
            raise ValueError("must be 1 (monthly) or 2 (semi-monthly)")
        return value

    @field_validator("max_amount")
    @classmethod
    def _maximums(cls, value: dict[str, Decimal]) -> dict[str, Decimal]:
        if not value or any(amount <= 0 for amount in value.values()):
            raise ValueError("give a maximum above zero for every job level")
        return value

    @property
    def installment_count(self) -> int:
        return self.term_months * self.installments_per_month

    @property
    def interest_text(self) -> str:
        if self.interest.method == "none" or self.interest.annual_rate == 0:
            return "no interest"
        return f"{(self.interest.annual_rate * 100).normalize():f}% interest a year"


class LoanPolicy(_Strict):
    name: str
    version: str
    is_sample: bool = False
    note: str | None = None
    max_deduction_ratio: Decimal
    pay_base: Literal["net_before_loans", "take_home", "basic_salary"] = "net_before_loans"
    count_other_deductions: bool = True
    exclude_from_existing_deductions: list[str] = ["PAGIBIG_MP2"]
    term_options: list[int]
    max_term_months: int
    interest: InterestRule = InterestRule()
    amount_step: Decimal = Decimal("100")
    days_per_year: int = 261
    employment_statuses: list[str] = ["Regular", "Probationary", "Contractual", "Project-based"]
    optional_rules: OptionalRules = OptionalRules()
    sections: PolicySections
    # Loan types (optional). With them, the verdict gives the largest loan of each type instead of per term.
    job_levels: list[JobLevel] = []
    default_job_level: str | None = None  # used until HR chooses one: the level with the lowest maximums
    products: list[LoanProduct] = []

    @field_validator("max_deduction_ratio")
    @classmethod
    def _ratio(cls, value: Decimal) -> Decimal:
        if not Decimal("0") < value <= Decimal("1"):
            raise ValueError("must be more than 0 and at most 1 (0.40 means 40%)")
        return value

    @field_validator("amount_step")
    @classmethod
    def _step(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("must be more than zero")
        return value

    @field_validator("days_per_year")
    @classmethod
    def _days(cls, value: int) -> int:
        if not 200 <= value <= 366:
            raise ValueError("must be between 200 and 366")
        return value

    @model_validator(mode="after")
    def _terms(self) -> "LoanPolicy":
        if self.max_term_months <= 0:
            raise ValueError("max_term_months must be more than zero")
        if not self.term_options:
            raise ValueError("term_options needs at least one term")
        if any(t <= 0 for t in self.term_options) or self.term_options != sorted(set(self.term_options)):
            raise ValueError("term_options must be positive, without repeats, from shortest to longest")
        if self.term_options[-1] > self.max_term_months:
            raise ValueError("term_options can't go above max_term_months")
        return self

    @model_validator(mode="after")
    def _products(self) -> "LoanPolicy":
        if not self.products:
            return self
        levels = [level.key for level in self.job_levels]
        if not levels or len(set(levels)) != len(levels):
            raise ValueError("products need job_levels, each with its own key")
        if self.default_job_level not in levels:
            raise ValueError("default_job_level must be one of the job_levels keys")
        keys = [product.key for product in self.products]
        if len(set(keys)) != len(keys):
            raise ValueError("each product needs its own key")
        for product in self.products:
            if set(product.max_amount) != set(levels):
                raise ValueError(f"{product.name}: max_amount needs exactly one amount for each job level")
        return self

    # ---- loan types and job levels

    def job_level(self, key: str | None):
        return next((level for level in self.job_levels if level.key == key), None)

    def detect_job_level(self, *texts: str | None) -> tuple[JobLevel | None, str | None]:
        """The job level a position or job grade points to, and the words that matched.

        The longest matching keyword wins ("department manager" over "manager"); on a tie, the lower level.
        """
        best: tuple[int, int, JobLevel, str] | None = None
        for rank, level in enumerate(self.job_levels):
            for keyword in level.keywords:
                pattern = r"(?<![a-z0-9])" + re.escape(keyword.casefold()) + r"(?![a-z0-9])"
                for text in texts:
                    if text and re.search(pattern, text.casefold()):
                        candidate = (len(keyword), -rank, level, keyword)
                        if best is None or candidate[:2] > best[:2]:
                            best = candidate
        return (best[2], best[3]) if best else (None, None)

    # ---- wording used in explanations and on the page

    @property
    def limit_percent(self) -> str:
        percent = (self.max_deduction_ratio * 100).normalize()
        return f"{percent:f}%"

    @property
    def pay_base_label(self) -> str:
        return {"net_before_loans": "net pay", "take_home": "take-home pay", "basic_salary": "basic salary"}[
            self.pay_base]

    @property
    def pay_base_long_label(self) -> str:
        return {
            "net_before_loans": "Monthly net pay before loans",
            "take_home": "Monthly take-home pay",
            "basic_salary": "Monthly basic salary",
        }[self.pay_base]

    @property
    def allowed_terms(self) -> list[int]:
        return [t for t in self.term_options if t <= self.max_term_months]

    def public(self) -> dict:
        """What the page shows about the policy."""
        return {
            "name": self.name,
            "version": self.version,
            "is_sample": self.is_sample,
            "limit_percent": self.limit_percent,
            "pay_base_label": self.pay_base_label,
            "term_options": self.allowed_terms,
            "max_term_months": self.max_term_months,
            "employment_statuses": self.employment_statuses,
            "job_levels": [{"key": level.key, "label": level.label} for level in self.job_levels],
            "default_job_level": self.default_job_level,
            "products": [{"key": p.key, "name": p.name, "term_months": p.term_months,
                          "installments_per_month": p.installments_per_month, "interest": p.interest_text,
                          "section": p.section} for p in self.products],
        }


@lru_cache(maxsize=8)
def load_policy(rules_path: str | None = None) -> LoanPolicy:
    path = Path(rules_path) if rules_path else DEFAULT_RULES
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyError(f"Couldn't read the loan policy rules at {path}: {exc}") from exc
    try:
        return LoanPolicy.model_validate(data)
    except ValidationError as exc:
        raise PolicyError(f"The loan policy rules in {path.name} are invalid:\n{exc}") from exc


@lru_cache(maxsize=8)
def load_policy_text(text_path: str | None = None) -> str:
    path = Path(text_path) if text_path else DEFAULT_TEXT
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyError(f"Couldn't read the loan policy text at {path}: {exc}") from exc


def policy_headings(text: str) -> list[str]:
    return [match.group(1).strip() for match in _HEADING.finditer(text)]


def policy_sections(text: str) -> dict[str, str]:
    """Heading -> the text under it, up to the next heading."""
    matches = list(_HEADING.finditer(text))
    return {
        match.group(1).strip(): text[match.end():matches[i + 1].start() if i + 1 < len(matches) else len(text)].strip()
        for i, match in enumerate(matches)
    }


def find_heading(reference: str | None, text: str) -> str | None:
    """Match a section name the AI gave to a real heading; None when it doesn't name one."""
    if not reference:
        return None
    wanted = " ".join(reference.split()).casefold()
    headings = policy_headings(text)
    for heading in headings:
        if heading.casefold() == wanted:
            return heading
    for heading in headings:  # "Deduction limit" or "Section 3. Deduction limit" still point at "3. Deduction limit"
        bare = re.sub(r"^\d+(?:\.\d+)*[.)]?\s+", "", heading).casefold()  # "3.17.2 Salary Loan" -> "salary loan"
        if bare and (bare == wanted or bare in wanted or (len(wanted) >= 6 and wanted in heading.casefold())):
            return heading
    return None


def policy_from_config(config) -> LoanPolicy:
    return load_policy(config.get("LOAN_POLICY_RULES") or None)


def policy_text_from_config(config) -> str:
    return load_policy_text(config.get("LOAN_POLICY_TEXT") or None)
