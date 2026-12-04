"""Turn the salary card, as HR left it in the form, into the monthly figures the policy math uses.

The figures: net pay before loans (the pay base), existing deductions (loans from a known lender: SSS,
Pag-IBIG, company, coop, cash advance), other deductions (everything else that is deducted every pay:
a loan whose lender the payslip doesn't name, canteen, uniform), and basic salary. The loan rules add
existing and other deductions together; the page shows them apart, with their own confidence, so an
unclear deduction stands out.

Each figure carries the lowest confidence of the fields it comes from (fields HR checked or typed in
don't count) and the reasons HR should check it: a low-confidence source, a semi-monthly or weekly
payslip converted to monthly, a pay base rebuilt from net pay, totals that don't add up, or a loan
whose lender isn't named. HR can confirm a figure as shown, or type over it.

Withholding tax and SSS, PhilHealth and Pag-IBIG contributions the salary card doesn't show are worked out
from the government tables (services/government.py), so the pay base isn't overstated.

When the printed net pay is lower than gross pay minus every deduction shown (a deduction the card leaves out
of its columns, or one the AI didn't read), the difference is counted as an other deduction, flagged for HR:
money the employee doesn't take home can't count as room for a new loan. reconcile() lays out, step by step,
how the payslip's gross pay becomes the net pay before loans and then its printed net pay.
"""
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace
from typing import Any

from ..policy import LoanPolicy
from ..schemas import DeductionCategory as C
from ..schemas import MonthlyOverride, PayFrequency, PayslipForm, SalaryBasis
from .government import GovernmentItem, GovernmentRates, government_items, load_government_rates

CENT = Decimal("0.01")
TOTALS_TOLERANCE = Decimal("1.00")
UNLISTED_LABEL = "Not itemized on the payslip"

LOAN_LABELS = {"sss": "SSS loan", "pagibig": "Pag-IBIG loan", "salary_loan": "Company salary loan",
               "emergency_loan": "Company emergency loan", "company": "Other company loan / cash advance",
               "other": "Other loan (unclassified)"}
KNOWN_LOAN_ROWS = ("sss", "pagibig", "salary_loan", "emergency_loan", "company")
CONTRIBUTION_LABELS = {"withholding_tax": "Withholding tax", "sss": "SSS contribution",
                       "philhealth": "PhilHealth contribution", "pagibig": "Pag-IBIG contribution"}
KNOWN_LOAN_CATEGORIES = {C.SSS_SALARY_LOAN, C.SSS_CALAMITY_LOAN, C.PAGIBIG_MPL, C.PAGIBIG_CALAMITY_LOAN,
                         C.PAGIBIG_HOUSING_LOAN, C.COMPANY_LOAN, C.CASH_ADVANCE, C.COOP_LOAN}
STATUTORY_KEYS = {C.WITHHOLDING_TAX: "withholding_tax", C.SSS_CONTRIBUTION: "sss",
                  C.PHILHEALTH_CONTRIBUTION: "philhealth", C.PAGIBIG_CONTRIBUTION: "pagibig"}
STATUTORY_CATEGORIES = set(STATUTORY_KEYS)
MONTHLY_KEYS = ("pay_base", "existing_deductions", "other_deductions", "basic_salary")
UNNAMED_LENDER = "the payslip doesn't say whose loan this is; confirm it"


@dataclass
class MonthlyFigure:
    key: str
    label: str
    value: Decimal | None = None
    confidence: float | None = None  # lowest unconfirmed source confidence; None when none applies
    check_reasons: list[str] = field(default_factory=list)  # why HR should check it
    notes: list[str] = field(default_factory=list)  # assumptions that don't need checking
    breakdown: list[dict[str, str]] = field(default_factory=list)
    overridden: bool = False
    confirmed: bool = False
    computed_value: Decimal | None = None  # what the salary card gave, when HR typed over it

    @property
    def needs_check(self) -> bool:
        return not self.confirmed and (self.value is None or bool(self.check_reasons))

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "value": _money(self.value),
            "confidence": None if self.confidence is None else round(self.confidence, 2),
            "needs_check": self.needs_check,
            "check_reasons": list(self.check_reasons),
            "notes": list(self.notes),
            "breakdown": list(self.breakdown),
            "overridden": self.overridden,
            "confirmed": self.confirmed,
            "computed_value": _money(self.computed_value),
        }


class _Sources:
    """Tracks the fields one figure is built from: their lowest confidence, and which need checking."""

    def __init__(self, threshold: float):
        self.threshold = threshold
        self.confidence: float | None = None
        self.reasons: list[str] = []

    def use(self, label: str, item: Any) -> None:
        if item is None or getattr(item, "value", None) is None or item.confirmed or item.confidence is None:
            return
        self.confidence = item.confidence if self.confidence is None else min(self.confidence, item.confidence)
        if item.confidence < self.threshold:
            self.reasons.append(f"{label} needs checking ({round(item.confidence * 100)}% confidence)")


def compute_monthly(payslip: PayslipForm, policy: LoanPolicy, threshold: float,
                    rates: GovernmentRates | None = None) -> dict[str, MonthlyFigure]:
    factor, factor_reason = frequency_factor(payslip.pay_frequency.value)
    basic = _basic_salary(payslip, policy, threshold, factor, factor_reason)
    government = government_for(payslip, basic.value, rates) if policy.pay_base == "net_before_loans" else {}
    unlisted = unlisted_deductions(payslip, government) if policy.pay_base == "net_before_loans" else None
    existing, other = _deduction_figures(payslip, policy, threshold, factor, factor_reason, unlisted)
    figures = {
        "existing_deductions": existing,
        "other_deductions": other,
        "basic_salary": basic,
    }
    if policy.pay_base == "net_before_loans":
        figures["pay_base"] = _net_before_loans(payslip, policy, threshold, factor, factor_reason, government,
                                                unlisted)
    elif policy.pay_base == "take_home":
        figures["pay_base"] = _take_home(payslip, policy, threshold, factor, factor_reason)
    else:
        base = _basic_salary(payslip, policy, threshold, factor, factor_reason)
        base.key, base.label = "pay_base", policy.pay_base_long_label
        figures["pay_base"] = base
    return {key: figures[key] for key in MONTHLY_KEYS}


def apply_overrides(figures: dict[str, MonthlyFigure],
                    overrides: dict[str, MonthlyOverride]) -> dict[str, MonthlyFigure]:
    for key, override in overrides.items():
        figure = figures.get(key)
        if figure is None:
            continue
        if override.value is not None:
            value = override.value.quantize(CENT, rounding=ROUND_HALF_UP)
            if value != figure.value:
                figure.computed_value = figure.value
                figure.overridden = True
                figure.notes = ["Entered by HR."]
            figure.value = value
            figure.confirmed = True
            figure.check_reasons = []
            figure.confidence = None
        elif override.confirmed:
            figure.confirmed = True
    return figures


# ---------------------------------------------------------------- government tables

def shown_statutory(payslip: PayslipForm) -> dict[str, Decimal | None]:
    """Withholding tax and contributions per pay period, as the salary card (or HR) gives them."""
    shown: dict[str, Decimal | None] = {key: None for key in STATUTORY_KEYS.values()}
    for key, item in payslip.contributions.items():
        if item.value is not None:
            shown[key] = (shown[key] or Decimal(0)) + item.value
    for line in payslip.other_deductions:
        if line.value is not None and line.category in STATUTORY_KEYS:
            key = STATUTORY_KEYS[line.category]
            shown[key] = (shown[key] or Decimal(0)) + line.value
    return shown


def _statutory_used(payslip: PayslipForm, government: dict[str, GovernmentItem]) -> dict[str, Decimal | None]:
    """Per pay period: what the payslip (or HR) shows, else the government-table amount."""
    shown = shown_statutory(payslip)
    return {key: value if value is not None else (government[key].amount if key in government else None)
            for key, value in shown.items()}


def unlisted_deductions(payslip: PayslipForm, government: dict[str, GovernmentItem]) -> Decimal | None:
    """Per pay period: how much lower the printed net pay is than gross pay minus every deduction shown.

    None when there is no such gap, when gross or net pay is missing, or when the withholding tax isn't on
    the payslip (the table's tax is an estimate, too rough to find a gap with).
    """
    gross, net = payslip.gross_pay.value, payslip.net_pay.value
    if gross is None or net is None or shown_statutory(payslip)["withholding_tax"] is None:
        return None
    statutory = sum((value for value in _statutory_used(payslip, government).values() if value is not None),
                    Decimal(0))
    loans = sum((item.value for item in payslip.loans.values() if item.value is not None), Decimal(0))
    other = sum((line.value for line in payslip.other_deductions
                 if line.value is not None and line.category not in STATUTORY_CATEGORIES), Decimal(0))
    gap = gross - statutory - loans - other - net
    return gap if gap > TOTALS_TOLERANCE else None


def reconcile(payslip: PayslipForm, policy: LoanPolicy, threshold: float,
              rates: GovernmentRates | None = None) -> dict[str, Any] | None:
    """For the page: from the payslip's gross pay to the net pay before loans, then to its printed net pay.

    Monthly amounts, before any figure HR typed in. None when the pay base isn't built from gross pay.
    """
    if policy.pay_base != "net_before_loans" or payslip.gross_pay.value is None:
        return None
    rates = rates or load_government_rates()
    factor, _ = frequency_factor(payslip.pay_frequency.value)
    figures = compute_monthly(payslip, policy, threshold, rates)
    government = government_for(payslip, figures["basic_salary"].value, rates)
    shown, used = shown_statutory(payslip), _statutory_used(payslip, government)

    def month(value: Decimal | None) -> Decimal:
        return (value or Decimal(0)) * factor

    tax = month(used["withholding_tax"])
    contributions = month(sum((used[key] or Decimal(0) for key in ("sss", "philhealth", "pagibig")), Decimal(0)))
    estimated = [key for key, value in shown.items() if value is None and used[key] is not None]
    existing, other = figures["existing_deductions"].value or Decimal(0), figures["other_deductions"].value or Decimal(0)
    not_counted = month(sum((line.value for line in payslip.other_deductions if line.value and (
        line.category.value in policy.exclude_from_existing_deductions
        or (not policy.count_other_deductions and line.category not in KNOWN_LOAN_CATEGORIES
            and line.category is not C.OTHER_LOAN and line.category not in STATUTORY_CATEGORIES))), Decimal(0)))
    pay_base = figures["pay_base"].value or Decimal(0)
    after = pay_base - existing - other - not_counted
    rows = [
        {"label": "Gross pay", "amount": _money(month(payslip.gross_pay.value))},
        {"label": "Withholding tax", "amount": _money(-tax),
         "note": "government table" if "withholding_tax" in estimated else None},
        {"label": "SSS, PhilHealth and Pag-IBIG", "amount": _money(-contributions),
         "note": "partly from the government table" if set(estimated) - {"withholding_tax"} else None},
        {"label": "Net pay before loans", "amount": _money(pay_base), "total": True,
         "note": f"the {policy.limit_percent} limit is worked out on this"},
        {"label": "Existing deductions", "amount": _money(-existing)},
        {"label": "Other deductions", "amount": _money(-other)},
    ]
    if not_counted:
        rows.append({"label": "Not counted (voluntary savings)", "amount": _money(-not_counted)})
    rows.append({"label": "Net pay after all deductions", "amount": _money(after), "total": True})
    net, total = payslip.net_pay.value, payslip.total_deductions.value
    printed_net = None if net is None else month(net)
    gap = unlisted_deductions(payslip, government)
    return {
        "rows": rows,
        "per_month_note": None if factor == 1 else f"{payslip.pay_frequency.value.value.replace('_', '-')} payslip, "
                                                     f"so every amount is a month's: × {_factor_text(factor)}",
        "printed_net": _money(printed_net),
        "printed_total_deductions": None if total is None else _money(month(total)),
        "unlisted": None if gap is None else _money(month(gap)),
        "matches": printed_net is not None and abs(after - printed_net) <= TOTALS_TOLERANCE * factor,
    }


def _factor_text(factor: Decimal) -> str:
    return f"{factor:f}" if factor == factor.to_integral_value() else "52 ÷ 12"


def government_for(payslip: PayslipForm, monthly_basic: Decimal | None,
                   rates: GovernmentRates | None = None) -> dict[str, GovernmentItem]:
    """What the government tables give for this salary; items the payslip doesn't show are marked used."""
    return government_items(payslip.gross_pay.value, monthly_basic, payslip.pay_frequency.value,
                            shown_statutory(payslip), rates or load_government_rates())


def government_json(payslip: PayslipForm, policy: LoanPolicy, rates: GovernmentRates | None = None) -> dict[str, Any]:
    """For the page: the table amount for each item, per pay period, so the form can fill in missing ones."""
    rates = rates or load_government_rates()
    factor, factor_reason = frequency_factor(payslip.pay_frequency.value)
    basic = _basic_salary(payslip, policy, 0.0, factor, factor_reason).value
    items = government_for(payslip, basic, rates)
    return {"as_of": rates.as_of, "items": {key: item.to_json() for key, item in items.items()}}


# ---------------------------------------------------------------- the figures

def frequency_factor(frequency: PayFrequency | None) -> tuple[Decimal, str | None]:
    """How many pay periods make a month, and why HR should check the converted amounts (None: no need)."""
    if frequency == PayFrequency.MONTHLY:
        return Decimal(1), None
    if frequency == PayFrequency.SEMI_MONTHLY:
        return Decimal(2), ("Converted from a semi-monthly payslip (×2); some deductions appear on only one "
                            "cutoff, so check the monthly amount")
    if frequency == PayFrequency.WEEKLY:
        return Decimal(52) / Decimal(12), "Converted from a weekly payslip (×52 ÷ 12); check the monthly amount"
    return Decimal(1), "Pay frequency not found, so the amounts are treated as monthly"


def _frequency_label(payslip: PayslipForm) -> str:
    """The pay frequency isn't shown on the page, so a reason to check it says what the AI read."""
    frequency = payslip.pay_frequency.value
    return f"Pay frequency ({frequency.value.replace('_', '-')})" if frequency else "Pay frequency"


def _start(key: str, label: str, threshold: float, payslip: PayslipForm,
           factor_reason: str | None) -> tuple[MonthlyFigure, _Sources]:
    figure = MonthlyFigure(key=key, label=label)
    sources = _Sources(threshold)
    sources.use(_frequency_label(payslip), payslip.pay_frequency)
    if factor_reason:
        figure.check_reasons.append(factor_reason)
    return figure, sources


def _finish(figure: MonthlyFigure, sources: _Sources, value: Decimal | None) -> MonthlyFigure:
    figure.value = None if value is None else value.quantize(CENT, rounding=ROUND_HALF_UP)
    figure.confidence = sources.confidence
    figure.check_reasons = sources.reasons + figure.check_reasons
    return figure


def _statutory_items(payslip: PayslipForm) -> list[tuple[str, Any]]:
    items = [(CONTRIBUTION_LABELS[key], item) for key, item in payslip.contributions.items()
             if item.value is not None]
    items += [(line.label or "Deduction", line) for line in payslip.other_deductions
              if line.value is not None and line.category in STATUTORY_CATEGORIES]
    return items


def _net_before_loans(payslip: PayslipForm, policy: LoanPolicy, threshold: float, factor: Decimal,
                      factor_reason: str | None,
                      government: dict[str, GovernmentItem] | None = None,
                      unlisted: Decimal | None = None) -> MonthlyFigure:
    figure, sources = _start("pay_base", policy.pay_base_long_label, threshold, payslip, factor_reason)
    gross, net = payslip.gross_pay.value, payslip.net_pay.value
    statutory = _statutory_items(payslip)
    value: Decimal | None = None
    if gross is not None:
        sources.use("Gross pay", payslip.gross_pay)
        for label, item in statutory:
            sources.use(label, item)
        filled = [item for item in (government or {}).values() if item.used]
        statutory += [(item.label, SimpleNamespace(value=item.amount, confidence=None, confirmed=True))
                      for item in filled]
        value = (gross - sum((item.value for _, item in statutory), Decimal(0))) * factor
        if filled:
            names = ", ".join(item.label.lower() for item in filled)
            figure.notes.append(f"Not on the salary card, so worked out from the government tables: {names}.")
        if not statutory:
            figure.check_reasons.append("No tax or government contributions found, so the pay base may be too high")
    elif net is not None:
        sources.use("Net pay", payslip.net_pay)
        added = Decimal(0)
        for key, item in payslip.loans.items():
            if item.value is not None:
                sources.use(LOAN_LABELS[key], item)
                added += item.value
        for line in payslip.other_deductions:
            if line.value is not None and line.category not in STATUTORY_CATEGORIES:
                sources.use(line.label or "Deduction", line)
                added += line.value
        value = (net + added) * factor
        figure.check_reasons.append("Gross pay not found, so this was rebuilt from net pay plus loan and other "
                                    "deductions")
    else:
        figure.check_reasons.append("Gross pay and net pay are both missing; type the monthly amount in")
    figure.check_reasons.extend(_totals_problem(payslip, unlisted))
    figure.notes.append("Gross pay minus withholding tax and SSS, PhilHealth and Pag-IBIG contributions.")
    return _finish(figure, sources, value)


def _take_home(payslip: PayslipForm, policy: LoanPolicy, threshold: float, factor: Decimal,
               factor_reason: str | None) -> MonthlyFigure:
    figure, sources = _start("pay_base", policy.pay_base_long_label, threshold, payslip, factor_reason)
    net = payslip.net_pay.value
    if net is None:
        figure.check_reasons.append("Net pay is missing; type the monthly amount in")
        return _finish(figure, sources, None)
    sources.use("Net pay", payslip.net_pay)
    figure.check_reasons.extend(_totals_problem(payslip))
    return _finish(figure, sources, net * factor)


class _Pile:
    """One deduction figure being built: what it counts, from which fields, and why to check it."""

    def __init__(self, key: str, label: str, threshold: float):
        self.figure = MonthlyFigure(key=key, label=label)
        self.sources = _Sources(threshold)
        self.counted: list[tuple[str, Decimal]] = []

    def add(self, label: str, item: Any) -> None:
        self.sources.use(label, item)
        self.counted.append((label, item.value))

    def finish(self, payslip: PayslipForm, factor: Decimal, factor_reason: str | None, empty_note: str) -> MonthlyFigure:
        if self.counted:  # the pay frequency only matters when there is something to convert
            self.sources.use(_frequency_label(payslip), payslip.pay_frequency)
            if factor_reason:
                self.figure.check_reasons.append(factor_reason)
            self.figure.breakdown = [{"label": label, "amount": _money(amount * factor)}
                                     for label, amount in self.counted]
        else:
            self.figure.notes.append(empty_note)
        return _finish(self.figure, self.sources, sum((amount for _, amount in self.counted), Decimal(0)) * factor)


def _deduction_figures(payslip: PayslipForm, policy: LoanPolicy, threshold: float, factor: Decimal,
                       factor_reason: str | None,
                       unlisted: Decimal | None = None) -> tuple[MonthlyFigure, MonthlyFigure]:
    """(existing deductions: loans from a known lender, other deductions: everything else counted)."""
    existing = _Pile("existing_deductions", "Monthly existing deductions", threshold)
    other = _Pile("other_deductions", "Monthly other deductions", threshold)

    for key in (*KNOWN_LOAN_ROWS, "other"):
        item = payslip.loans.get(key)
        if item is None:
            continue
        pile = existing if key in KNOWN_LOAN_ROWS else other
        if item.value is None:
            pile.figure.check_reasons.append(f"{LOAN_LABELS[key]} has no amount; type the amount deducted")
        elif item.value:
            pile.add(LOAN_LABELS[key], item)
            if key == "other" and not item.confirmed:
                other.figure.check_reasons.append(f"{LOAN_LABELS[key]}: {UNNAMED_LENDER}")

    for line in payslip.other_deductions:
        if not line.value or line.category in STATUTORY_CATEGORIES:
            continue
        label = line.label or "Other deduction"
        if line.category.value in policy.exclude_from_existing_deductions:
            other.figure.notes.append(f"{label} isn't counted (voluntary savings, not a loan).")
        elif line.category in KNOWN_LOAN_CATEGORIES:
            existing.add(label, line)
        elif line.category is C.OTHER_LOAN:
            other.add(label, line)
            if not line.confirmed:
                other.figure.check_reasons.append(f"{label}: {UNNAMED_LENDER}")
        elif policy.count_other_deductions:
            other.add(label, line)
        else:
            other.figure.notes.append(f"{label} isn't counted (this policy counts loans only).")

    if unlisted is not None:  # money the payslip takes from the pay without a column or line for it
        other.add(UNLISTED_LABEL, SimpleNamespace(value=unlisted, confidence=None, confirmed=False))
        other.figure.check_reasons.append(
            f"{UNLISTED_LABEL}: net pay is ₱{unlisted:,.2f} lower than gross pay minus every deduction shown, so the "
            "difference is counted as a deduction; find out what it is (a loan?)")

    return (existing.finish(payslip, factor, factor_reason, "No loans from a known lender on this payslip."),
            other.finish(payslip, factor, factor_reason, "No other deductions on this payslip."))


def _basic_salary(payslip: PayslipForm, policy: LoanPolicy, threshold: float, factor: Decimal,
                  factor_reason: str | None) -> MonthlyFigure:
    figure = MonthlyFigure(key="basic_salary", label="Monthly basic salary")
    sources = _Sources(threshold)
    basic, basis = payslip.basic_salary.value, payslip.basic_salary_basis.value
    if basic is None:
        figure.check_reasons.append("Basic salary not found; type the monthly amount in")
        return _finish(figure, sources, None)
    sources.use("Basic salary", payslip.basic_salary)
    sources.use("Basic salary basis", payslip.basic_salary_basis)
    if basis == SalaryBasis.MONTHLY:
        value = basic
    elif basis == SalaryBasis.DAILY_RATE:
        value = basic * Decimal(policy.days_per_year) / Decimal(12)
        figure.notes.append(f"Daily rate × {policy.days_per_year} days ÷ 12 months.")
    elif basis == SalaryBasis.PER_CUTOFF:
        sources.use(_frequency_label(payslip), payslip.pay_frequency)
        if factor_reason:
            figure.check_reasons.append(factor_reason)
        value = basic * factor
    elif payslip.pay_frequency.value == PayFrequency.MONTHLY:
        figure.check_reasons.append("Salary basis not found, so basic salary is treated as monthly")
        value = basic
    else:
        sources.use(_frequency_label(payslip), payslip.pay_frequency)
        figure.check_reasons.append("Salary basis not found, so basic salary is treated as per cutoff")
        value = basic * factor
    return _finish(figure, sources, value)


def _totals_problem(payslip: PayslipForm, unlisted: Decimal | None = None) -> list[str]:
    gross, total, net = payslip.gross_pay.value, payslip.total_deductions.value, payslip.net_pay.value
    if gross is None or total is None or net is None:
        return []
    tax = shown_statutory(payslip)["withholding_tax"] or Decimal(0)  # some cards print the tax outside the total
    gap = unlisted or Decimal(0)  # counted under other deductions, with its own reason
    for difference in (gross - total - net, gross - total - tax - net, gross - total - gap - net,
                       gross - total - tax - gap - net):
        if abs(difference) <= TOTALS_TOLERANCE:
            return []
    return ["The payslip's gross pay minus total deductions doesn't match its net pay"]


# ---------------------------------------------------------------- from the extraction (prefill)

def payslip_from_summary(summary: dict[str, Any]) -> PayslipForm:
    """The form as the AI filled it, before any HR edits."""
    fields = summary.get("fields") or {}

    def item(name: str) -> dict[str, Any]:
        entry = fields.get(name) or {}
        found = entry.get("found")
        return {"value": entry.get("value") if found else None, "confidence": entry.get("confidence")}

    loans = {row["key"]: {"value": row.get("amount"), "confidence": row.get("confidence"),
                          "balance": row.get("balance")}
             for row in summary.get("loans") or [] if row.get("has_loan")}
    contributions = {row["key"]: {"value": row.get("amount"), "confidence": row.get("confidence")}
                     for row in summary.get("contributions") or [] if row.get("amount") is not None}
    others = [{"label": line.get("raw_label"), "category": line.get("category"), "value": line.get("amount"),
               "confidence": line.get("confidence")} for line in summary.get("other_deductions") or []]
    return PayslipForm.model_validate({
        "pay_frequency": item("pay_frequency"),
        "gross_pay": item("gross_pay"),
        "net_pay": item("net_pay"),
        "total_deductions": item("total_deductions"),
        "basic_salary": item("basic_salary"),
        "basic_salary_basis": item("basic_salary_basis"),
        "loans": loans,
        "contributions": contributions,
        "other_deductions": others,
    })


def monthly_json(figures: dict[str, MonthlyFigure]) -> dict[str, dict[str, Any]]:
    return {key: figure.to_json() for key, figure in figures.items()}


def prefill_from_summary(summary: dict[str, Any], policy: LoanPolicy, threshold: float) -> dict[str, Any]:
    return monthly_json(compute_monthly(payslip_from_summary(summary), policy, threshold))


def _money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value.quantize(CENT, rounding=ROUND_HALF_UP):.2f}"
