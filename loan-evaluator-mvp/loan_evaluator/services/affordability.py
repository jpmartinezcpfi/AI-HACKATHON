"""The loan math: how much an employee can borrow, over how many months, without being overburdened.

Pure functions on Decimal, no AI: the same figures always give the same verdict. AI reads the salary card
and explains the result; this module decides it; HR makes the final decision.

Rules, all read from the loan policy:
- Existing deductions plus the new installments for a month may not go above the deduction limit (70% of
  monthly net pay in CPFI's policy 3.17). Exactly at the limit is within it; the comparison is exact.
- Installments are rounded UP to the next centavo and the last installment is adjusted, so the employee
  never pays more than the loan (plus interest, when the policy charges any).
- Loan amounts offered are rounded DOWN to the policy's step (₱100).
- Optional rules (off in CPFI's policy): employment status, minimum months of service, a cap of N months
  of basic salary, and a minimum pay that must be left after all loan deductions.
- A figure that is missing or impossible stops the verdict ("Needs HR check"). A figure that is only unsure
  (low confidence, converted from semi-monthly pay, an unnamed lender) doesn't: the verdict comes out right
  away, marked provisional, with the figures HR should check before deciding.
- Loan types (CPFI 3.17: Salary Loan and Emergency Loan): when the policy lists them, the verdict gives the
  largest loan of each type that fits the deduction limit, up to the maximum for the employee's job level,
  with its own term, interest and installments per month (semi-monthly: two a month). A loan of the same type
  already on the payslip either blocks a new one until it is fully paid (Salary Loan) or counts against the
  maximum (Emergency Loan). The service rule and the purposes are listed for HR to confirm.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import Enum
from typing import Any, Mapping

from ..policy import InterestRule, JobLevel, LoanPolicy, LoanProduct

CENT = Decimal("0.01")
ONE_DECIMAL = Decimal("0.1")
HUNDRED = Decimal(100)
_MAX_STEPS_BACK = 1000


class Verdict(str, Enum):
    AFFORDABLE = "AFFORDABLE"
    DECLINED = "DECLINED"
    NEEDS_HR_CHECK = "NEEDS_HR_CHECK"


class Reason(str, Enum):
    WITHIN_LIMIT = "WITHIN_LIMIT"  # the request fits
    HAS_ROOM = "HAS_ROOM"  # no request entered; there is room for a new loan
    OVER_LIMIT = "OVER_LIMIT"
    LOW_REMAINING_PAY = "LOW_REMAINING_PAY"
    NO_ROOM = "NO_ROOM"
    TERM_TOO_LONG = "TERM_TOO_LONG"
    TERM_NOT_OFFERED = "TERM_NOT_OFFERED"
    OVER_BASIC_MULTIPLE = "OVER_BASIC_MULTIPLE"
    STATUS_NOT_ELIGIBLE = "STATUS_NOT_ELIGIBLE"
    TENURE_TOO_SHORT = "TENURE_TOO_SHORT"
    NOT_AVAILABLE = "NOT_AVAILABLE"  # loan types: none can be offered (a loan still being paid, maximum used up)
    CHECK_FIGURES = "CHECK_FIGURES"


# ---------------------------------------------------------------- formatting shared with the explanations

def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def money_str(value: Decimal | None) -> str | None:
    return None if value is None else f"{cents(value):.2f}"


def peso(value: Decimal) -> str:
    return f"₱{cents(value):,.2f}"


def percent_str(value: Decimal) -> str:
    return f"{value:.1f}%"


# ---------------------------------------------------------------- inputs

@dataclass(frozen=True)
class FigureCheck:
    """A monthly figure HR still has to check before the tool gives a verdict."""

    key: str
    label: str
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExistingLoan:
    """A company loan of one type already on the payslip (the form's Existing loans row)."""

    monthly: Decimal | None = None  # deducted a month
    balance: Decimal | None = None  # still owed, when the payslip shows it


@dataclass(frozen=True)
class AssessmentInput:
    pay_base: Decimal | None
    existing_deductions: Decimal | None
    basic_salary: Decimal | None = None
    figures_to_check: tuple[FigureCheck, ...] = ()
    employment_status: str | None = None
    date_hired: date | None = None
    amount: Decimal | None = None
    term_months: int | None = None
    today: date = field(default_factory=date.today)
    job_level: str | None = None  # a key from the policy's job_levels; None: the policy's default level
    existing_loans: Mapping[str, ExistingLoan] = field(default_factory=dict)  # by Existing loans row key


@dataclass(frozen=True)
class Terms:
    """How one kind of loan is repaid: interest, installments a month, and the step loan amounts round to."""

    interest: InterestRule
    amount_step: Decimal
    installments_per_month: int = 1


def terms_for(product: LoanProduct, policy: LoanPolicy) -> Terms:
    return Terms(product.interest, policy.amount_step, product.installments_per_month)


# ---------------------------------------------------------------- results

@dataclass(frozen=True)
class Schedule:
    installment: Decimal  # the regular installment (each month, or each payday when semi-monthly)
    last_installment: Decimal  # adjusted so the total paid is exact
    total_repayment: Decimal
    total_interest: Decimal
    installments_per_month: int = 1
    count: int = 0  # how many installments in all

    @property
    def highest(self) -> Decimal:
        return max(self.installment, self.last_installment)

    @property
    def monthly(self) -> Decimal:
        """The most deducted in one month: what counts against the deduction limit."""
        return self.highest * self.installments_per_month


@dataclass(frozen=True)
class LoanOption:
    amount: Decimal
    term_months: int
    schedule: Schedule
    total_deductions: Decimal  # existing deductions + the new installment, per month
    deduction_percent: Decimal  # of the pay base, 1 decimal, for display
    remaining_pay: Decimal  # pay base minus all loan deductions
    room_after: Decimal  # how much more a month could still be deducted under every rule
    within_limit: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "amount": money_str(self.amount),
            "term_months": self.term_months,
            "installments_per_month": self.schedule.installments_per_month,
            "installments": self.schedule.count,
            "monthly_installment": money_str(self.schedule.monthly),
            "installment": money_str(self.schedule.installment),
            "last_installment": money_str(self.schedule.last_installment),
            "total_repayment": money_str(self.schedule.total_repayment),
            "total_interest": money_str(self.schedule.total_interest),
            "total_deductions": money_str(self.total_deductions),
            "deduction_percent": f"{self.deduction_percent:.1f}",
            "remaining_pay": money_str(self.remaining_pay),
            "room_after": money_str(self.room_after),
            "within_limit": self.within_limit,
        }


@dataclass(frozen=True)
class CounterOffer:
    kind: str  # "lower_amount": same term, smaller loan; "change_term": same amount, another term
    option: LoanOption

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.option.to_json()}


@dataclass(frozen=True)
class RuleResult:
    key: str  # employment_status, tenure, basic_multiple, min_remaining_pay
    label: str
    passed: bool | None  # None: couldn't be checked (a detail is missing)
    detail: str

    def to_json(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "passed": self.passed, "detail": self.detail}


@dataclass
class ProductResult:
    """The largest loan of one type (Salary Loan, Emergency Loan) the employee can take, or why there is none.

    status: "available"; "existing_loan" (one is still being paid and must be fully paid first);
    "max_used" (the balance still owed already uses the maximum); "no_room" (nothing fits the deduction
    limit); "not_eligible" (not enough months of service, when the date hired is known).
    limited_by, when available: "policy_max" (the maximum for the job level), "existing_balance" (what is
    left of the maximum after the balance still owed), or "deduction_limit".
    """

    key: str
    name: str
    term_months: int
    installments_per_month: int
    installments: int
    interest: str
    max_amount: Decimal  # the policy maximum for the job level
    section: str
    conditions: list[str] = field(default_factory=list)
    status: str = "no_room"
    available_max: Decimal | None = None  # the maximum left after an existing loan of this type
    existing_balance: Decimal | None = None
    balance_assumed: bool = False  # the payslip doesn't show the balance: the most it could be is used
    min_service_months: int | None = None
    option: LoanOption | None = None
    limited_by: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key, "name": self.name, "status": self.status, "term_months": self.term_months,
            "installments_per_month": self.installments_per_month, "installments": self.installments,
            "interest": self.interest, "max_amount": money_str(self.max_amount),
            "available_max": money_str(self.available_max), "existing_balance": money_str(self.existing_balance),
            "balance_assumed": self.balance_assumed, "min_service_months": self.min_service_months,
            "limited_by": self.limited_by, "option": self.option.to_json() if self.option else None,
            "conditions": list(self.conditions), "section": self.section,
        }


@dataclass
class Assessment:
    verdict: Verdict
    reason: Reason
    mode: str  # "request" (an amount and term were entered) or "capacity" (largest loan per term)
    limit_percent: str
    pay_base: Decimal | None = None
    existing_deductions: Decimal | None = None
    basic_salary: Decimal | None = None
    limit_amount: Decimal | None = None
    max_installment: Decimal | None = None
    existing_percent: Decimal | None = None
    binding_rule: str | None = None  # what sets the room: "limit" or "min_remaining_pay"
    cap_amount: Decimal | None = None  # loan cap from the basic-salary rule, when it is on
    request_amount: Decimal | None = None
    request_term: int | None = None
    result: LoanOption | None = None
    largest_loans: list[LoanOption] = field(default_factory=list)
    counter_offers: list[CounterOffer] = field(default_factory=list)
    checks: list[FigureCheck] = field(default_factory=list)
    rules: list[RuleResult] = field(default_factory=list)
    allowed_terms: list[int] = field(default_factory=list)
    employment_status: str | None = None
    tenure_months: int | None = None
    provisional: bool = False  # worked out on figures HR hasn't checked yet (see checks)
    products: list[ProductResult] = field(default_factory=list)  # loan types, when the policy has them
    job_level: JobLevel | None = None
    job_level_assumed: bool = False  # not chosen: the policy's default level (the lowest maximums)
    all_fit_together: bool | None = None  # can the employee take every available loan type at once?

    @property
    def available_products(self) -> list[ProductResult]:
        return [product for product in self.products if product.status == "available"]

    @property
    def best_offer(self) -> LoanOption | None:
        """The most the employee can borrow, paid over the longest term (a longer term never lowers it).
        With loan types: the first one available (the Salary Loan, when the employee can take one)."""
        if self.products:
            available = self.available_products
            return available[0].option if available else None
        return self.largest_loans[-1] if self.largest_loans else None

    def to_json(self) -> dict[str, Any]:
        best = self.best_offer
        return {
            "verdict": self.verdict.value,
            "reason": self.reason.value,
            "mode": self.mode,
            "limit_percent": self.limit_percent,
            "pay_base": money_str(self.pay_base),
            "existing_deductions": money_str(self.existing_deductions),
            "basic_salary": money_str(self.basic_salary),
            "limit_amount": money_str(self.limit_amount),
            "max_installment": money_str(self.max_installment),
            "existing_percent": None if self.existing_percent is None else f"{self.existing_percent:.1f}",
            "binding_rule": self.binding_rule,
            "cap_amount": money_str(self.cap_amount),
            "request": None if self.request_amount is None and self.request_term is None else {
                "amount": money_str(self.request_amount), "term_months": self.request_term},
            "result": self.result.to_json() if self.result else None,
            "largest_loans": [option.to_json() for option in self.largest_loans],
            "best_offer": best.to_json() if best else None,
            "counter_offers": [offer.to_json() for offer in self.counter_offers],
            "checks": [{"key": c.key, "label": c.label, "reasons": list(c.reasons)} for c in self.checks],
            "rules": [rule.to_json() for rule in self.rules],
            "allowed_terms": list(self.allowed_terms),
            "employment_status": self.employment_status,
            "tenure_months": self.tenure_months,
            "provisional": self.provisional,
            "products": [product.to_json() for product in self.products],
            "job_level": None if self.job_level is None else {
                "key": self.job_level.key, "label": self.job_level.label, "assumed": self.job_level_assumed},
            "all_fit_together": self.all_fit_together,
        }


# ---------------------------------------------------------------- installments

def _per_month(terms) -> int:
    return getattr(terms, "installments_per_month", 1)


def schedule_for(amount: Decimal, months: int, terms: "LoanPolicy | Terms") -> Schedule:
    """Installments for a loan: monthly, or twice a month for a semi-monthly loan type.

    No interest: amount ÷ number of installments, rounded up to the centavo. Flat (add-on) interest: the
    year's rate on the whole amount for the whole term is added first (8% a year over 12 months adds 8%).
    """
    if months <= 0:
        raise ValueError("months must be more than zero")
    amount = cents(amount)
    per_month = _per_month(terms)
    count = months * per_month
    method, rate = terms.interest.method, terms.interest.annual_rate
    if method == "amortized" and rate > 0:
        return _amortized(amount, count, rate / (12 * per_month), per_month)
    total = amount
    if method == "flat" and rate > 0:
        total = cents(amount * (1 + rate * Decimal(months) / 12))
    installment = (total / count).quantize(CENT, rounding=ROUND_CEILING)
    last = total - installment * (count - 1)
    if last <= 0:  # only for loans of a few pesos over many installments: round down, the last one carries it
        installment = (total / count).quantize(CENT, rounding=ROUND_FLOOR)
        last = total - installment * (count - 1)
    return Schedule(installment, last, total, total - amount, per_month, count)


def _amortized(amount: Decimal, count: int, period_rate: Decimal, per_month: int = 1) -> Schedule:
    growth = (1 + period_rate) ** count
    payment = (amount * period_rate * growth / (growth - 1)).quantize(CENT, rounding=ROUND_CEILING)
    balance, interest_total = amount, Decimal(0)
    for _ in range(count - 1):
        interest = cents(balance * period_rate)
        interest_total += interest
        balance = balance + interest - payment
    interest = cents(balance * period_rate)
    interest_total += interest
    last = balance + interest
    return Schedule(payment, last, payment * (count - 1) + last, interest_total, per_month, count)


def max_amount_for(max_installment: Decimal, months: int, terms: "LoanPolicy | Terms",
                   cap: Decimal | None = None) -> Decimal:
    """The largest loan, in whole steps of ₱100, whose deductions in any month stay at or below max_installment
    (a month's room; a semi-monthly loan deducts two installments a month)."""
    if max_installment <= 0:
        return Decimal(0)
    per_month = _per_month(terms)
    count = months * per_month
    per_installment = max_installment / per_month
    method, rate = terms.interest.method, terms.interest.annual_rate
    if method == "amortized" and rate > 0:
        r = rate / (12 * per_month)
        growth = (1 + r) ** count
        estimate = per_installment * (growth - 1) / (r * growth)
    elif method == "flat" and rate > 0:
        estimate = per_installment * count / (1 + rate * Decimal(months) / 12)
    else:
        estimate = per_installment * count
    if cap is not None:
        estimate = min(estimate, cap)
    step = terms.amount_step
    amount = ((estimate / step).to_integral_value(rounding=ROUND_FLOOR) * step).quantize(CENT)
    for _ in range(_MAX_STEPS_BACK):  # the estimate is within a step; this makes sure
        if amount <= 0:
            return Decimal(0)
        if schedule_for(amount, months, terms).monthly <= max_installment:
            return amount
        amount -= step
    return Decimal(0)


def months_between(start: date, end: date) -> int:
    """Whole months from start to end (hired 15 Jan, today 14 Mar: 1 month)."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return months


# ---------------------------------------------------------------- the verdict

def assess(inputs: AssessmentInput, policy: LoanPolicy) -> Assessment:
    """Order: missing figures, eligibility, room, then the request (term, cap, limit).

    Raises ValueError for a request the page should have stopped: an amount without a term, or an amount
    of zero or less. A term without an amount is fine: the page shows the largest loan per term.
    """
    requested = inputs.amount is not None
    if requested and (inputs.term_months is None or inputs.term_months <= 0):
        raise ValueError("Choose a term (number of months) for the requested amount.")
    if requested and inputs.amount <= 0:
        raise ValueError("Enter a loan amount above zero, or leave it blank.")
    assessment = Assessment(
        verdict=Verdict.NEEDS_HR_CHECK, reason=Reason.CHECK_FIGURES,
        mode="request" if requested else "capacity", limit_percent=policy.limit_percent,
        pay_base=inputs.pay_base, existing_deductions=inputs.existing_deductions,
        basic_salary=inputs.basic_salary, request_amount=inputs.amount,
        request_term=inputs.term_months, allowed_terms=policy.allowed_terms,
        employment_status=(inputs.employment_status or "").strip() or None,
    )
    if inputs.date_hired is not None and inputs.date_hired <= inputs.today:
        assessment.tenure_months = months_between(inputs.date_hired, inputs.today)
    rules = policy.optional_rules

    problems, checks = _sort_checks(inputs, policy)
    assessment.rules = _eligibility_rules(inputs, policy)
    for rule in assessment.rules:
        if rule.passed is None:
            problems.append(FigureCheck(rule.key, rule.label, (rule.detail,)))
    if problems:  # nothing to work it out from
        assessment.checks = problems + checks
        return assessment
    assessment.checks = checks
    assessment.provisional = bool(checks)

    pay_base, existing = inputs.pay_base, inputs.existing_deductions
    limit_exact = policy.max_deduction_ratio * pay_base
    assessment.limit_amount = cents(limit_exact)
    assessment.existing_percent = _display_percent(existing / pay_base, policy, existing > limit_exact)
    room_limit = (limit_exact - existing).quantize(CENT, rounding=ROUND_FLOOR)
    max_installment, binding = room_limit, "limit"
    if rules.min_remaining_pay is not None:
        room_remaining = (pay_base - existing - rules.min_remaining_pay).quantize(CENT, rounding=ROUND_FLOOR)
        if room_remaining < max_installment:
            max_installment, binding = room_remaining, "min_remaining_pay"
    assessment.max_installment = max(max_installment, Decimal(0)).quantize(CENT)
    assessment.binding_rule = binding
    if rules.max_loan_multiple_of_basic is not None:
        assessment.cap_amount = cents(inputs.basic_salary * rules.max_loan_multiple_of_basic)

    failed = [rule for rule in assessment.rules if rule.passed is False]
    if failed:
        assessment.verdict = Verdict.DECLINED
        assessment.reason = (Reason.STATUS_NOT_ELIGIBLE if failed[0].key == "employment_status"
                             else Reason.TENURE_TOO_SHORT)
        return assessment

    def option(amount: Decimal, months: int, terms: Terms | None = None) -> LoanOption:
        return _option(amount, months, pay_base, existing, limit_exact, max_installment, policy, terms)

    if policy.products:  # loan types: the largest loan of each type (any requested amount is left out)
        assessment.mode, assessment.request_amount, assessment.request_term = "capacity", None, None
        return _assess_products(assessment, inputs, policy, max_installment, option)

    for months in policy.allowed_terms:
        largest = max_amount_for(max_installment, months, policy, assessment.cap_amount)
        if largest > 0:
            assessment.largest_loans.append(option(largest, months))
    if requested:
        assessment.result = option(inputs.amount, inputs.term_months)

    if not assessment.largest_loans:
        assessment.verdict, assessment.reason = Verdict.DECLINED, Reason.NO_ROOM
        return assessment
    if not requested:
        assessment.verdict, assessment.reason = Verdict.AFFORDABLE, Reason.HAS_ROOM
        return assessment

    amount, term = inputs.amount, inputs.term_months
    if term not in policy.allowed_terms:
        assessment.verdict = Verdict.DECLINED
        assessment.reason = Reason.TERM_TOO_LONG if term > policy.max_term_months else Reason.TERM_NOT_OFFERED
        assessment.counter_offers = _term_offers(amount, assessment, max_installment, policy, option)
        return assessment
    if assessment.cap_amount is not None and amount > assessment.cap_amount:
        assessment.verdict, assessment.reason = Verdict.DECLINED, Reason.OVER_BASIC_MULTIPLE
        lower = max_amount_for(max_installment, term, policy, assessment.cap_amount)
        assessment.counter_offers = [CounterOffer("lower_amount", option(lower, term))] if lower > 0 else []
        return assessment
    if assessment.result.within_limit:
        assessment.verdict, assessment.reason = Verdict.AFFORDABLE, Reason.WITHIN_LIMIT
        return assessment

    assessment.verdict = Verdict.DECLINED
    over_limit = existing + assessment.result.schedule.highest > limit_exact
    assessment.reason = Reason.OVER_LIMIT if over_limit else Reason.LOW_REMAINING_PAY
    offers = []
    lower = max_amount_for(max_installment, term, policy, assessment.cap_amount)
    if 0 < lower < amount:
        offers.append(CounterOffer("lower_amount", option(lower, term)))
    longer = _shortest_term_that_fits(amount, [t for t in policy.allowed_terms if t > term], max_installment,
                                      policy)
    if longer is not None:
        offers.append(CounterOffer("change_term", option(amount, longer)))
    assessment.counter_offers = offers
    return assessment


def _sort_checks(inputs: AssessmentInput, policy: LoanPolicy) -> tuple[list[FigureCheck], list[FigureCheck]]:
    """(problems that stop the verdict: a figure missing or impossible,
        checks that leave it provisional: a figure HR should look at before deciding)."""
    relevant = {"pay_base", "existing_deductions", "other_deductions"}
    if policy.optional_rules.max_loan_multiple_of_basic is not None:
        relevant.add("basic_salary")
    given = [check for check in inputs.figures_to_check if check.key in relevant]
    problems: list[FigureCheck] = []

    def missing(key: str, label: str, reason: str) -> None:
        # the check that came with the figure usually says why it is missing; keep it
        problems.append(next((c for c in given if c.key == key), FigureCheck(key, label, (reason,))))

    def impossible(key: str, label: str, reason: str) -> None:
        problems.append(FigureCheck(key, label, (reason,)))

    if inputs.pay_base is None:
        missing("pay_base", policy.pay_base_long_label, "Missing; type the monthly amount in")
    elif inputs.pay_base <= 0:
        impossible("pay_base", policy.pay_base_long_label, "Must be more than zero")
    if inputs.existing_deductions is None:
        missing("existing_deductions", "Monthly existing deductions", "Missing; type 0 if there are none")
    elif inputs.existing_deductions < 0:
        impossible("existing_deductions", "Monthly existing deductions", "Can't be negative")
    if "basic_salary" in relevant:
        if inputs.basic_salary is None:
            missing("basic_salary", "Monthly basic salary", "Needed for the loan cap; type the monthly amount in")
        elif inputs.basic_salary <= 0:
            impossible("basic_salary", "Monthly basic salary", "Must be more than zero")
    stopped = {problem.key for problem in problems}
    return problems, [check for check in given if check.key not in stopped]


def _eligibility_rules(inputs: AssessmentInput, policy: LoanPolicy) -> list[RuleResult]:
    rules = policy.optional_rules
    results = []
    if rules.eligible_employment_statuses is not None:
        allowed = ", ".join(rules.eligible_employment_statuses)
        status = (inputs.employment_status or "").strip()
        if not status:
            results.append(RuleResult("employment_status", "Employment status", None,
                                      "Choose the employee's status; the policy limits loans to: " + allowed))
        else:
            ok = status.casefold() in {s.strip().casefold() for s in rules.eligible_employment_statuses}
            results.append(RuleResult("employment_status", "Employment status", ok,
                                      f"{status}; the policy allows: {allowed}"))
    if rules.min_tenure_months is not None:
        needed = f"at least {rules.min_tenure_months} months of service"
        if inputs.date_hired is None:
            results.append(RuleResult("tenure", "Date hired", None, f"Enter the date hired; the policy needs {needed}"))
        elif inputs.date_hired > inputs.today:
            results.append(RuleResult("tenure", "Date hired", None, "The date hired is in the future; check it"))
        else:
            months = months_between(inputs.date_hired, inputs.today)
            results.append(RuleResult("tenure", "Length of service", months >= rules.min_tenure_months,
                                      f"{months} months; the policy needs {needed}"))
    return results


def _option(amount: Decimal, months: int, pay_base: Decimal, existing: Decimal, limit_exact: Decimal,
            max_installment: Decimal, policy: LoanPolicy, terms: Terms | None = None) -> LoanOption:
    schedule = schedule_for(amount, months, terms or policy)
    total = existing + schedule.monthly
    over = total > limit_exact
    return LoanOption(
        amount=cents(amount),
        term_months=months,
        schedule=schedule,
        total_deductions=total,
        deduction_percent=_display_percent(total / pay_base, policy, over),
        remaining_pay=pay_base - total,
        room_after=max_installment - schedule.monthly,
        within_limit=schedule.monthly <= max_installment,
    )


# ---------------------------------------------------------------- loan types (CPFI 3.17)

def _assess_products(assessment: Assessment, inputs: AssessmentInput, policy: LoanPolicy,
                     max_installment: Decimal, option) -> Assessment:
    level = policy.job_level(inputs.job_level)
    assessment.job_level_assumed = level is None
    assessment.job_level = level or policy.job_level(policy.default_job_level)
    for product in policy.products:
        assessment.products.append(_product_result(product, assessment, inputs, policy, max_installment, option))
    available = assessment.available_products
    if available:
        assessment.verdict, assessment.reason = Verdict.AFFORDABLE, Reason.HAS_ROOM
        together = sum((product.option.schedule.monthly for product in available), Decimal(0))
        assessment.all_fit_together = together <= max_installment
    elif max_installment <= 0 or any(product.status == "no_room" for product in assessment.products):
        assessment.verdict, assessment.reason = Verdict.DECLINED, Reason.NO_ROOM
    else:
        assessment.verdict, assessment.reason = Verdict.DECLINED, Reason.NOT_AVAILABLE
    return assessment


def _product_result(product: LoanProduct, assessment: Assessment, inputs: AssessmentInput, policy: LoanPolicy,
                    max_installment: Decimal, option) -> ProductResult:
    maximum = product.max_amount[assessment.job_level.key]
    result = ProductResult(
        key=product.key, name=product.name, term_months=product.term_months,
        installments_per_month=product.installments_per_month, installments=product.installment_count,
        interest=product.interest_text, max_amount=maximum, section=product.section,
        conditions=list(product.conditions), min_service_months=product.min_service_months,
    )
    if (product.min_service_months is not None and assessment.tenure_months is not None
            and assessment.tenure_months < product.min_service_months):
        result.status = "not_eligible"
        return result
    existing = inputs.existing_loans.get(product.existing_loan_row) if product.existing_loan_row else None
    if existing is not None and product.existing_loan == "must_be_paid":
        result.status = "existing_loan"
        return result
    available = maximum
    if existing is not None and product.existing_loan == "within_max":
        balance = existing.balance
        if balance is None:  # not on the payslip: the most it could be (the whole loan, or the whole maximum)
            result.balance_assumed = True
            balance = maximum if existing.monthly is None else min(cents(existing.monthly * product.term_months),
                                                                   maximum)
        result.existing_balance = cents(balance)
        available = max(maximum - balance, Decimal(0))
    result.available_max = cents(available)
    if available < policy.amount_step:
        result.status = "max_used"
        return result
    terms = terms_for(product, policy)
    amount = max_amount_for(max_installment, product.term_months, terms, available)
    if amount <= 0:
        result.status = "no_room"
        return result
    result.status = "available"
    result.option = option(amount, product.term_months, terms)
    if amount + policy.amount_step > available:
        result.limited_by = "existing_balance" if available < maximum else "policy_max"
    else:
        result.limited_by = "deduction_limit"
    return result


def _display_percent(ratio: Decimal, policy: LoanPolicy, over_limit: bool) -> Decimal:
    """One decimal, half-up; a share just over the limit shows as over it (40.01% is 40.1%, never 40.0%)."""
    percent = ratio * HUNDRED
    shown = percent.quantize(ONE_DECIMAL, rounding=ROUND_HALF_UP)
    if over_limit and shown <= policy.max_deduction_ratio * HUNDRED:
        shown = percent.quantize(ONE_DECIMAL, rounding=ROUND_CEILING)
    return shown


def _shortest_term_that_fits(amount: Decimal, terms: list[int], max_installment: Decimal,
                             policy: LoanPolicy) -> int | None:
    for months in terms:  # term_options are sorted, shortest first
        if schedule_for(amount, months, policy).highest <= max_installment:
            return months
    return None


def _term_offers(amount: Decimal, assessment: Assessment, max_installment: Decimal, policy: LoanPolicy,
                 option) -> list[CounterOffer]:
    """The requested term isn't offered: the same amount at the shortest term that fits, or else the
    largest loan at the longest term."""
    if assessment.cap_amount is None or amount <= assessment.cap_amount:
        fits = _shortest_term_that_fits(amount, policy.allowed_terms, max_installment, policy)
        if fits is not None:
            return [CounterOffer("change_term", option(amount, fits))]
    longest = policy.allowed_terms[-1]
    lower = max_amount_for(max_installment, longest, policy, assessment.cap_amount)
    return [CounterOffer("lower_amount", option(min(lower, amount), longest))] if lower > 0 else []
