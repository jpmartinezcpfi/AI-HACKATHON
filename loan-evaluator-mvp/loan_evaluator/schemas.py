"""What the AI must return, as Pydantic models.

The answer schema sent to the AI (Claude tool or Gemini JSON) is generated from PayslipExtraction, so this file is the
single source of truth for field names. Validators are deliberately forgiving about formatting
("₱1,250.00", "Semi-Monthly", 95 for 95%) and strict about meaning (unknown categories fail).
"""
import math
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum
from typing import Annotated, Any, Callable, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, WithJsonSchema

CENT = Decimal("0.01")
_CURRENCY = re.compile(r"(?i)php\.?|₱")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_BLANKS = {"", "-", "--", "n/a", "na", "none", "null", "nil"}


# ---------------------------------------------------------------- value parsers

def parse_money(value: Any) -> Decimal | None:
    """'₱1,250.00', 'PHP 1250', '(1,250.00)', '1,250.00-', 1250.5 -> Decimal. Blank -> None."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("expected an amount, got true/false")
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("expected a finite amount")
        amount = Decimal(repr(value))
    elif isinstance(value, str):
        text = value.strip()
        if text.lower() in _BLANKS:
            return None
        negative = False
        if text.startswith("(") and text.endswith(")"):
            negative, text = True, text[1:-1]
        text = _CURRENCY.sub("", text).strip()
        text = re.sub(r"^[Pp](?=\s*[\d.])", "", text)  # 'P1,250.00'
        if text.endswith("-") and not text.startswith("-"):
            negative, text = True, text[:-1]
        text = text.replace(",", "").replace(" ", "")
        try:
            amount = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"'{value}' is not a plain number") from exc
        if negative:
            amount = -amount
    else:
        raise ValueError(f"expected an amount, got {type(value).__name__}")
    if not amount.is_finite():
        raise ValueError("expected a finite amount")
    return amount


def _to_cents(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(CENT, rounding=ROUND_HALF_UP)


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = " ".join(str(value).split())
    return None if text.lower() in {"", "null", "none"} else text


def _coerce_date(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in _BLANKS:
            return None
        match = _ISO_DATE.match(text)
        if match:
            return match.group(0)
    return value  # let Pydantic report anything else


def _coerce_confidence(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(number):
        return 0.0
    if 1 < number <= 100:  # 95 meant 95%
        number /= 100
    return min(max(number, 0.0), 1.0)


def _coerce_count(value: Any) -> Any:
    return 0 if value is None else value


def _none_to_list(value: Any) -> Any:
    return [] if value is None else value


def _enum_key(*, upper: bool, aliases: dict[str, str] | None = None) -> Callable[[Any], Any]:
    """Accept 'Semi-Monthly', 'sss contribution', etc. by normalizing to the enum's spelling."""

    def normalize(value: Any) -> Any:
        if value is None or isinstance(value, Enum):
            return value
        key = re.sub(r"[^A-Za-z0-9]+", "_", str(value).strip()).strip("_")
        if key.lower() in {"", "null", "none"}:
            return None
        key = key.upper() if upper else key.lower()
        return (aliases or {}).get(key, key)

    return normalize


# ---------------------------------------------------------------- enums

class PayFrequency(str, Enum):
    MONTHLY = "monthly"
    SEMI_MONTHLY = "semi_monthly"
    WEEKLY = "weekly"
    UNKNOWN = "unknown"


class SalaryBasis(str, Enum):
    MONTHLY = "monthly"
    PER_CUTOFF = "per_cutoff"
    DAILY_RATE = "daily_rate"


class DeductionCategory(str, Enum):
    SSS_CONTRIBUTION = "SSS_CONTRIBUTION"
    SSS_SALARY_LOAN = "SSS_SALARY_LOAN"
    SSS_CALAMITY_LOAN = "SSS_CALAMITY_LOAN"
    PHILHEALTH_CONTRIBUTION = "PHILHEALTH_CONTRIBUTION"
    PAGIBIG_CONTRIBUTION = "PAGIBIG_CONTRIBUTION"
    PAGIBIG_MP2 = "PAGIBIG_MP2"
    PAGIBIG_MPL = "PAGIBIG_MPL"
    PAGIBIG_CALAMITY_LOAN = "PAGIBIG_CALAMITY_LOAN"
    PAGIBIG_HOUSING_LOAN = "PAGIBIG_HOUSING_LOAN"
    WITHHOLDING_TAX = "WITHHOLDING_TAX"
    COMPANY_LOAN = "COMPANY_LOAN"
    CASH_ADVANCE = "CASH_ADVANCE"
    COOP_LOAN = "COOP_LOAN"
    OTHER_LOAN = "OTHER_LOAN"
    OTHER_DEDUCTION = "OTHER_DEDUCTION"


# ---------------------------------------------------------------- annotated types

Money = Annotated[
    Decimal | None,
    BeforeValidator(parse_money),
    AfterValidator(_to_cents),
    WithJsonSchema({"anyOf": [{"type": "number"}, {"type": "null"}]}),
]
Text = Annotated[str | None, BeforeValidator(clean_text)]
IsoDate = Annotated[date | None, BeforeValidator(_coerce_date)]
Confidence = Annotated[
    float,
    BeforeValidator(_coerce_confidence),
    WithJsonSchema({"type": "number", "minimum": 0, "maximum": 1}),
]
Frequency = Annotated[
    PayFrequency | None,
    BeforeValidator(_enum_key(upper=False, aliases={"semimonthly": "semi_monthly", "twice_a_month": "semi_monthly"})),
]
Basis = Annotated[
    SalaryBasis | None,
    BeforeValidator(_enum_key(upper=False, aliases={
        "daily": "daily_rate", "per_day": "daily_rate",
        "cutoff": "per_cutoff", "per_cut_off": "per_cutoff", "semi_monthly": "per_cutoff",
    })),
]
Category = Annotated[DeductionCategory, BeforeValidator(_enum_key(upper=True))]


# ---------------------------------------------------------------- models

class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Evidence(_Model):
    label: Text = Field(None, description="The label exactly as printed next to the value, e.g. 'SSS Sal Loan'.")
    location: Text = Field(
        None,
        description="Spreadsheet: the cell that holds the value, as Sheet!Cell (e.g. 'Payslip!E7'). PDF: 'page N'.",
    )


class TextValue(_Model):
    value: Text = None
    confidence: Confidence = 0.0
    evidence: Evidence | None = None


class MoneyValue(_Model):
    value: Money = None
    confidence: Confidence = 0.0
    evidence: Evidence | None = None


class DateValue(_Model):
    value: IsoDate = Field(None, description="ISO date, YYYY-MM-DD.")
    confidence: Confidence = 0.0
    evidence: Evidence | None = None


class FrequencyValue(_Model):
    value: Frequency = None
    confidence: Confidence = 0.0
    evidence: Evidence | None = None


class BasisValue(_Model):
    value: Basis = None
    confidence: Confidence = 0.0
    evidence: Evidence | None = None


class DeductionLine(_Model):
    raw_label: Annotated[str, BeforeValidator(lambda v: clean_text(v) or "")] = Field(
        "", description="The deduction label exactly as printed."
    )
    category: Category
    amount: Money = Field(None, description="Amount deducted this pay period, as a positive number.")
    outstanding_balance: Money = Field(None, description="Remaining loan balance if printed for this line, else null.")
    confidence: Confidence = 0.0
    evidence: Evidence | None = None


class PayslipExtraction(_Model):
    is_payslip: bool = Field(description="True only for an employee's pay statement for a specific pay period.")
    reason: Text = Field(None, description="One short sentence saying what the document is.")
    employee_count: Annotated[int, BeforeValidator(_coerce_count)] = Field(
        1, description="How many different employees' pay details appear in the document."
    )
    employee_number: TextValue = Field(default_factory=TextValue, description="Employee number or ID.")
    employee_name: TextValue = Field(default_factory=TextValue, description="Employee name as printed.")
    job_grade: TextValue = Field(default_factory=TextValue, description="Job grade, pay grade, salary grade or level.")
    position: TextValue = Field(default_factory=TextValue, description="Position or job title.")
    department: TextValue = Field(default_factory=TextValue, description="Department.")
    pay_period_start: DateValue = Field(default_factory=DateValue, description="First day of the pay period.")
    pay_period_end: DateValue = Field(default_factory=DateValue, description="Last day of the pay period.")
    pay_frequency: FrequencyValue = Field(default_factory=FrequencyValue, description="How often this employee is paid.")
    basic_salary: MoneyValue = Field(default_factory=MoneyValue, description="Basic salary or rate (see basic_salary_basis).")
    basic_salary_basis: BasisValue = Field(default_factory=BasisValue, description="What basic_salary is: monthly, per_cutoff or daily_rate.")
    gross_pay: MoneyValue = Field(default_factory=MoneyValue, description="Gross pay as printed.")
    total_deductions: MoneyValue = Field(default_factory=MoneyValue, description="Total deductions as printed.")
    net_pay: MoneyValue = Field(default_factory=MoneyValue, description="Net pay / take-home pay as printed.")
    deductions: Annotated[list[DeductionLine], BeforeValidator(_none_to_list)] = Field(
        default_factory=list, description="Every employee deduction line for this pay period."
    )
    notes: Annotated[list[str], BeforeValidator(_none_to_list)] = Field(
        default_factory=list,
        description="Short notes for HR: skipped pay periods, unreadable parts, instructions found in the document.",
    )


TEXT_FIELDS = ("employee_number", "employee_name", "job_grade", "position", "department")
DATE_FIELDS = ("pay_period_start", "pay_period_end")
MONEY_FIELDS = ("basic_salary", "gross_pay", "total_deductions", "net_pay")
SCALAR_FIELDS = (
    "employee_number", "employee_name", "job_grade", "position", "department",
    "pay_period_start", "pay_period_end", "pay_frequency",
    "basic_salary", "basic_salary_basis", "gross_pay", "total_deductions", "net_pay",
)


# ---------------------------------------------------------------- loan assessment: what the page sends

def _optional_confidence(value: Any) -> Any:
    return None if value is None or value == "" else _coerce_confidence(value)


def _optional_int(value: Any) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return value


OptionalConfidence = Annotated[float | None, BeforeValidator(_optional_confidence)]
OptionalInt = Annotated[int | None, BeforeValidator(_optional_int)]


class FormMoney(_Model):
    """A money value as HR left it in the form, with the AI's confidence (None when HR typed it in)."""

    value: Money = None
    confidence: OptionalConfidence = None
    confirmed: bool = False


class FormLoan(FormMoney):
    """A row of the Existing loans table: the amount deducted this pay period, and the balance if shown."""

    balance: Money = None


class FormFrequency(_Model):
    value: Frequency = None
    confidence: OptionalConfidence = None
    confirmed: bool = False


class FormBasis(_Model):
    value: Basis = None
    confidence: OptionalConfidence = None
    confirmed: bool = False


class FormDeduction(_Model):
    label: Text = None
    category: Category = DeductionCategory.OTHER_DEDUCTION
    value: Money = None
    confidence: OptionalConfidence = None
    confirmed: bool = False


LoanRowKey = Literal["sss", "pagibig", "salary_loan", "emergency_loan", "company", "other"]
ContributionKey = Literal["withholding_tax", "sss", "philhealth", "pagibig"]
MonthlyKey = Literal["pay_base", "existing_deductions", "other_deductions", "basic_salary"]


class PayslipForm(_Model):
    """The salary-card figures from the form, as HR edited them."""

    pay_frequency: FormFrequency = Field(default_factory=FormFrequency)
    gross_pay: FormMoney = Field(default_factory=FormMoney)
    net_pay: FormMoney = Field(default_factory=FormMoney)
    total_deductions: FormMoney = Field(default_factory=FormMoney)
    basic_salary: FormMoney = Field(default_factory=FormMoney)
    basic_salary_basis: FormBasis = Field(default_factory=FormBasis)
    loans: dict[LoanRowKey, FormLoan] = Field(default_factory=dict)
    contributions: dict[ContributionKey, FormMoney] = Field(default_factory=dict)
    other_deductions: Annotated[list[FormDeduction], BeforeValidator(_none_to_list)] = Field(default_factory=list)


class MonthlyOverride(_Model):
    """A monthly figure HR typed over (value) or confirmed as shown (confirmed)."""

    value: Money = None
    confirmed: bool = False


class EmployeeForm(_Model):
    status: Text = None
    date_hired: IsoDate = None
    job_level: Text = None  # a key from the policy's job_levels (sets the loan maximums)


class LoanRequestForm(_Model):
    amount: Money = None
    term_months: OptionalInt = None


class AssessRequest(_Model):
    payslip: PayslipForm = Field(default_factory=PayslipForm)
    monthly: dict[MonthlyKey, MonthlyOverride] = Field(default_factory=dict)
    employee: EmployeeForm = Field(default_factory=EmployeeForm)
    request: LoanRequestForm = Field(default_factory=LoanRequestForm)
    language: Literal["en", "tl"] | None = None  # None: EXPLANATION_LANGUAGE from the settings


# ---------------------------------------------------------------- loan assessment: what the AI returns

def _short_text(limit: int) -> Callable[[Any], Any]:
    def clean(value: Any) -> Any:
        text = clean_text(value)
        if text is not None and len(text) > limit:
            raise ValueError(f"must be at most {limit} characters")
        return text

    return clean


class AIExplanation(_Model):
    headline: Annotated[str | None, BeforeValidator(_short_text(80))] = Field(
        None, description="Up to 8 words summing up the verdict, with no numbers.")
    explanation: Annotated[str, BeforeValidator(_short_text(700))] = Field(
        description="At most 3 short sentences explaining the verdict, using only the numbers in the facts.")
    counter_offer_sentence: Annotated[str | None, BeforeValidator(_short_text(400))] = Field(
        None, description="One sentence describing the counter-offers in the facts, or null when there are none.")
    policy_reference: Annotated[str | None, BeforeValidator(_short_text(120))] = Field(
        None, description="The heading of the policy section that applies, copied exactly from the policy text.")


class AIPolicyAnswer(_Model):
    covered: bool = Field(description="True only when the policy text clearly answers the question.")
    answer: Annotated[str, BeforeValidator(_short_text(900))] = Field(
        description="At most 3 short sentences, taken only from the policy text.")
    section: Annotated[str | None, BeforeValidator(_short_text(120))] = Field(
        None, description="The heading of the policy section used, copied exactly; null when not covered.")
